import json
import sqlite3
from pathlib import Path

import pytest

from agentfoundry import cli, telemetry


def parse(*args):
    return cli.parser().parse_args(args)


@pytest.mark.parametrize("location,scope", [("home", "global"), ("repo", "project"), ("plain", "global")])
def test_read_only_commands_resolve_scope(tmp_path, monkeypatch, location, scope):
    for name in ("repo", "plain"):
        (tmp_path / name).mkdir()
    (tmp_path / "repo" / ".git").mkdir()
    (tmp_path / "repo" / "nested").mkdir()
    home, cwd = tmp_path, tmp_path if location == "home" else tmp_path / location
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.chdir(cwd / "nested" if scope == "project" else cwd)
    assert cli.run(parse("status", "--probe"))["scope"] == scope
    for by in ("agent", "model"):
        result = cli.run(parse("telemetry", "summary", "--by", by))
        assert result["runs"] == [] and result["message"]
    assert not (home / ".agentfoundry").exists()
    assert not (cwd / ".agents").exists()
    if scope == "global":
        with pytest.raises(ValueError, match="project|--global"):
            cli.run(parse("skills", "install", "engineering-quality-gate", "--agent", "codex", "--apply", "--yes"))
        with pytest.raises(ValueError, match="project"):
            cli.run(parse("init", "--apply", "--yes"))


def test_existing_metrics_survive_project_attribution(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    logs = tmp_path / "logs"
    logs.mkdir()
    db = tmp_path / "data" / "metrics.sqlite"
    data = [
        '{"type":"session_meta","payload":{"id":"private-session"}}',
        '{"type":"turn_context","payload":{"model":"gpt-fixture"}}',
        '{"type":"event_msg","payload":{"type":"token_count","info":{"total_token_usage":{"input_tokens":10}}}}',
    ]
    (logs / "run.jsonl").write_text("\n".join(data), encoding="utf-8")
    telemetry.collect(db, "codex", logs)
    before = telemetry.summary(db, by="session")
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE IF EXISTS run_projects")
    assert telemetry.summary(db, project=repo) == []
    data[0] = json.dumps({"type": "session_meta", "payload": {"id": "private-session", "cwd": str(repo)}})
    (logs / "run.jsonl").write_text("\n".join(data), encoding="utf-8")
    for _ in range(2):
        telemetry.collect(db, "codex", logs)
    assert telemetry.summary(db, by="session", project=repo, model="gpt-fixture",
                             agent="codex", session=before[0]["run_id"]) == before
    assert telemetry.summary(db, project=tmp_path) == []
    assert telemetry.summary(db, model="gpt-other") == []
    assert str(repo).encode() not in db.read_bytes()


def test_claude_multi_project_session_counts_once(tmp_path):
    projects = [tmp_path / "a", tmp_path / "b"]
    for project in projects:
        project.mkdir()
        (project / ".git").mkdir()
    logs = tmp_path / "logs"
    logs.mkdir()
    events = [
        {"sessionId": "one", "type": "assistant", "cwd": str(project),
         "message": {"id": f"m{index}", "model": "claude-fixture", "usage": {"input_tokens": 5}}}
        for index, project in enumerate(projects)
    ]
    (logs / "run.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
    db = tmp_path / "metrics.sqlite"
    assert telemetry.collect(db, "claude", logs) == 1
    for project in (*projects, None):
        rows = telemetry.summary(db, by="agent", project=project)
        assert rows[0]["runs"] == 1 and rows[0]["input_tokens"] == 10


def test_summary_correlates_utc_session_and_auto_turn_without_mixing_scopes(tmp_path, monkeypatch, capsys):
    from agentfoundry import runtime

    logs = tmp_path / "logs"
    logs.mkdir()
    db = tmp_path / ".agentfoundry" / "metrics.sqlite"
    events = [
        {"sessionId": "second", "type": "assistant", "timestamp": "2026-01-02T00:00:00Z",
         "message": {"id": "m2", "usage": {"input_tokens": 7}}},
        {"sessionId": "first", "type": "assistant", "timestamp": "2026-01-01T01:00:00+01:00",
         "message": {"id": "m1", "usage": {"input_tokens": 5, "cache_read_input_tokens": 3,
                                             "cache_creation_input_tokens": 2, "output_tokens": 4}}},
    ]
    (logs / "sample.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
    assert telemetry.collect(db, "claude", logs) == 2
    monkeypatch.setattr(runtime.runtime_config, "project_enabled", lambda *_: True)
    monkeypatch.setattr(runtime.time, "time_ns", lambda: 1767225600000 * 1_000_000)
    hook = dict(cwd=str(tmp_path), session_id="first", prompt_id="turn-1", prompt="Fix a bug in the repository")
    runtime.event("claude", dict(hook, hook_event_name="UserPromptSubmit"), tmp_path)
    monkeypatch.setattr(runtime.time, "time_ns", lambda: 1767225602000 * 1_000_000)
    runtime.event("claude", dict(hook, hook_event_name="SessionEnd"), tmp_path)
    args = ("telemetry", "summary", "--db", str(db), "--by", "session")
    report = cli.run(parse(*args))
    first, second = report["runs"]
    assert first["started_at"] == "2026-01-01T00:00:00.000Z"
    assert first["finished_at"] == "2026-01-01T00:00:02.000Z"
    assert first["input_tokens"] == 5 and first["total_input_tokens"] == 10
    assert first["reasoning_tokens"] is None and second["finished_at"] is None
    turn, = report["runtime_turns"]
    assert turn["session"] == first["run_id"] and len(turn["turn"]) == 64
    assert turn["duration_ms"] == 2000 and turn["finished_at"] == first["finished_at"]
    assert "input_tokens" not in turn and report["actual_provider_quota"] is None
    assert cli.run(parse(*args, "--session", first["run_id"]))["runtime_turns"] == [turn]
    assert cli.main(list(args)) == 0
    out = capsys.readouterr().out
    assert first["run_id"][:12] in out and first["run_id"] not in out and "--json" in out
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE run_times")
    legacy = cli.run(parse(*args))["runs"][0]
    assert legacy["run_id"] == first["run_id"]
    assert legacy["started_at"] == first["started_at"] and legacy["finished_at"] is None


def test_codex_uses_cumulative_fields_and_does_not_sum_context_snapshots(tmp_path):
    events = [
        {"type": "session_meta", "payload": {"id": "snapshot-only"}},
        *[{"type": "event_msg", "payload": {"type": "token_count",
           "info": {"last_token_usage": {"input_tokens": count}}}} for count in (40, 41)],
        {"type": "session_meta", "payload": {"id": "cumulative"}},
        *[{"type": "event_msg", "payload": {"type": "token_count",
           "info": {"total_token_usage": {"input_tokens": count, "cached_input_tokens": 3,
                                           "cache_write_input_tokens": 2, "output_tokens": 6,
                                           "reasoning_output_tokens": 4},
                    "last_token_usage": {"input_tokens": 40}}}} for count in (25, 25, 19)],
    ]
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "sample.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
    db = tmp_path / "metrics.sqlite"
    for _ in range(2):
        assert telemetry.collect(db, "codex", logs) == 1
    row, = telemetry.summary(db, by="session")
    assert (row["input_tokens"], row["total_input_tokens"], row["cached_input_tokens"],
            row["cache_creation_input_tokens"], row["output_tokens"], row["reasoning_tokens"]) == (25, 25, 3, 2, 6, 4)
