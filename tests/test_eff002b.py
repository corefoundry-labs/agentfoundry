import json
from pathlib import Path
import sqlite3

import pytest

from agentfoundry import instructions, runtime, runtime_config


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_scope_and_emissions(tmp_path, agent, monkeypatch):
    for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(key, raising=False)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    launcher = tmp_path / "agentfoundry.exe"
    launcher.touch()
    runtime_config.configure(tmp_path, (agent,), True, launcher, apply=True)
    prompt = "Implement a feature in one file only"
    result = runtime.explain(prompt, repo, agent, tmp_path)
    route = result["route"]
    assert route["skills"] == ["engineering-quality-gate", "ponytail", "caveman"]
    assert route["verification"] == "L2"
    for other in ("Implement a feature", "Implement a single-file parser",
                  "Implement a feature not in one file only", "Implement architecture in one file only"):
        assert "incremental-implementation" in runtime.explain(other, repo, agent, tmp_path)["route"]["skills"]
    data = dict(cwd=str(repo), prompt=prompt, hook_event_name="UserPromptSubmit", session_id="session",
                **{runtime.TURN_FIELDS[agent]: "turn"})
    guidance = runtime.event(agent, data, tmp_path)["hookSpecificOutput"]["additionalContext"]
    assert "incremental-implementation" not in guidance
    assert runtime.fallback(prompt, repo, agent, tmp_path)["guidance"] == guidance
    with sqlite3.connect(tmp_path / ".agentfoundry/metrics.sqlite") as conn:
        assert conn.execute("SELECT mechanism,eligible,selected,redundant,available FROM skill_efficiency "
                            "ORDER BY mechanism").fetchall() == [("fallback", 4, 3, 1, 0), ("native", 4, 3, 1, 0)]


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_migration_setup_and_restore(tmp_path, monkeypatch, agent):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools"))
    from compact_managed_blocks import migrate
    for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(key, raising=False)
    path = Path(instructions.configure(tmp_path, agent, True, apply=True)["path"])
    compact = b"user\r\n" + path.read_bytes() + b"personal"
    legacy = compact.replace(instructions.block(agent), instructions._legacy_block(agent))
    path.write_bytes(legacy)
    assert migrate(tmp_path, agent)["action"] == "compact" and path.read_bytes() == legacy
    migrate(tmp_path, agent, apply=True)
    assert instructions.configure(tmp_path, agent, True, apply=True)["action"] == "unchanged"
    assert path.read_bytes() == compact
    path.write_bytes(compact + b" edit")
    assert migrate(tmp_path, agent, rollback=True)["action"] == "restore"
    assert path.read_bytes() == compact + b" edit"
    migrate(tmp_path, agent, rollback=True, apply=True)
    assert path.read_bytes() == legacy + b" edit"


def test_skill_calls_are_not_reads(tmp_path, monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    path = tmp_path / ".claude/projects/test.jsonl"
    path.parent.mkdir(parents=True)
    data = dict(cwd=str(tmp_path), hook_event_name="Stop", session_id="session", transcript_path=str(path))
    skill = "engineering-quality-gate"
    with path.open("w") as stream:
        for call in ("private-one", "private-one", "private-two"):
            part = dict(type="tool_use", name="Skill", id=call, input=dict(skill=skill))
            print(json.dumps(dict(type="assistant", sessionId="session", message=dict(content=[part]))), file=stream)
            stream.flush()
            runtime.event("claude", data, tmp_path)
    with sqlite3.connect(tmp_path / ".agentfoundry/metrics.sqlite") as conn:
        raw, = conn.execute("SELECT data FROM runtime_checkpoints").fetchone()
        assert json.loads(raw)["skill_calls"] == {skill: 2}
        assert "private-" not in raw
