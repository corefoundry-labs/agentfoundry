import sqlite3
from pathlib import Path

import pytest

from agentfoundry import insights, instructions, runtime, runtime_config


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_compact_emission_is_self_contained_and_private(tmp_path, agent, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    project = tmp_path / "repo"
    other = tmp_path / "other"
    for repo in (project, other):
        (repo / ".git").mkdir(parents=True)
    field = runtime.TURN_FIELDS[agent]
    request = dict(cwd=str(project), prompt="Implement a production database migration SECRET_SENTINEL",
                   hook_event_name="UserPromptSubmit", session_id="session")
    db = home / ".agentfoundry" / "metrics.sqlite"
    original = runtime._guidance

    def warnings(*args, **kwargs):
        result = original(*args, **kwargs)
        result["warnings"].extend(["AtenciÃ³n."] * 2)
        return result

    monkeypatch.setattr(runtime, "_guidance", warnings)

    def submit(turn):
        data = {**request, field: turn} if turn else request
        text = runtime.event(agent, data, home)["hookSpecificOutput"]["additionalContext"]
        assert "L4" in text and "negative/security checks" in text and text.count("AtenciÃ³n.") == 1
        return text

    first = submit("one")
    assert first == submit("two") == submit("two")
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM runtime_turns").fetchone() == (2,)
        assert conn.execute("SELECT sum(bytes), sum(chars), sum(deduplicated) FROM efficiency_v1").fetchone() == (
            len(first.encode()) * 3, len(first) * 3, 3)
        assert conn.execute("SELECT emissions FROM efficiency_v1 WHERE reason='repeat_unconfirmed'").fetchone() == (2,)
        assert all(not row[0] or "AgentFoundry" not in row[0] for row in conn.execute("SELECT context FROM runtime_turns"))
        conn.execute("UPDATE runtime_turns SET context='UNTRUSTED historical text'")
    assert "UNTRUSTED" not in submit("one")
    request["cwd"] = str(other)
    submit("three")
    request["session_id"] = "restart"
    submit("four")
    submit(None)
    rows = insights.report(db)["clients"][agent]["efficiency"]
    assert {r["reason"] for r in rows} >= {"project_changed", "first", "missing_ids", "repeat_unconfirmed"}
    assert all(r["estimated_tokens"] == (r["chars"] + 3) // 4 and r["elapsed_us"] > 0 for r in rows)
    assert insights.report(db, session="session")["clients"][agent]["efficiency"] is None
    assert b"SECRET_SENTINEL" not in db.read_bytes() and "AtenciÃ³n".encode() not in db.read_bytes()


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_legacy_block_removal_and_fallback(tmp_path, monkeypatch, agent):
    for key in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(key, raising=False)
    home = tmp_path / "home"
    project = tmp_path / "repo"
    home.mkdir()
    project.mkdir()
    path = instructions.configure(home, agent, True, apply=True)["path"]
    path = Path(path)
    compact = instructions.block(agent)
    legacy = instructions._legacy_block(agent)
    assert len(compact) < len(legacy) and b"stdin" in compact and b"opt-outs" in compact
    path.write_bytes(b"Personal\n\n" + legacy + b"\n")
    assert instructions.configure(home, agent, True, apply=True)["action"] == "unchanged"
    instructions.configure(home, agent, False, apply=True)
    assert path.read_bytes() == b"Personal"
    launcher = home / "agentfoundry.exe"
    launcher.touch()
    runtime_config.configure(home, (agent,), True, launcher, apply=True)
    result = runtime.fallback("Audit the code for security issues", project, agent, home)
    assert "L4" in result["guidance"]
    db = home / ".agentfoundry" / "metrics.sqlite"
    row, = insights.report(db)["clients"][agent]["efficiency"]
    assert row["reason"] == "fallback" and row["bytes"] == len(result["guidance"].encode())
    with sqlite3.connect(db) as conn:
        conn.execute("DROP TABLE efficiency_v1")
    assert insights.report(db)["clients"][agent]["efficiency"] is None

    def failed(*args):
        raise sqlite3.OperationalError("blocked")

    monkeypatch.setattr(runtime, "_measure", failed)
    assert runtime.fallback("Audit the code for security issues", project, agent, home) == result


def test_replay_recomputes_risk_and_available_skills(tmp_path, monkeypatch):
    project = tmp_path / "project"
    project.mkdir()
    request = dict(cwd=str(project), prompt="Implement a backend API endpoint", session_id="same",
                   turn_id="same", hook_event_name="UserPromptSubmit")
    monkeypatch.setattr(runtime, "available_skills", lambda *args: {"engineering-quality-gate"})
    first = runtime.event("codex", request, tmp_path)["hookSpecificOutput"]["additionalContext"]
    assert "L2" in first and "Natively load" in first
    monkeypatch.setattr(runtime, "available_skills", lambda *args: set())
    request["prompt"] = "Implement a production database migration"
    second = runtime.event("codex", request, tmp_path)["hookSpecificOutput"]["additionalContext"]
    assert "L4" in second and "Natively load" not in second and "Degraded" in second

