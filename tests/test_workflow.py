import sqlite3
from pathlib import Path

import pytest

from agentfoundry import adaptive, instructions, runtime, runtime_config


@pytest.mark.parametrize("agent,variable,filename", [("codex", "CODEX_HOME", "AGENTS.md"),
                                                        ("claude", "CLAUDE_CONFIG_DIR", "CLAUDE.md")])
def test_instructions_preserve_user_content_and_refuse_drift(tmp_path, monkeypatch, agent, variable, filename):
    home = tmp_path / "home"
    home.mkdir()
    custom = tmp_path / "custom"
    custom.mkdir()
    monkeypatch.setenv(variable, str(custom))
    target = custom / filename
    target.write_bytes(b"Personal rules\r\n")
    original = target.read_bytes()
    assert instructions.configure(home, agent, True)["action"] == "append"
    assert target.read_bytes() == original
    instructions.configure(home, agent, True, apply=True)
    installed = target.read_bytes()
    assert installed.startswith(original)
    assert instructions.configure(home, agent, True, apply=True)["action"] == "unchanged"
    target.write_bytes(installed + b"Later personal edit\n")
    instructions.configure(home, agent, False, apply=True)
    assert target.read_bytes() == original + b"Later personal edit\n"
    instructions.configure(home, agent, True, apply=True)
    target.write_bytes(target.read_bytes().replace(b"mandatory engineering workflow", b"edited workflow"))
    with pytest.raises(ValueError, match="changed"):
        instructions.configure(home, agent, False)


def test_unmanaged_marker_is_not_adopted(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    path = tmp_path / ".codex" / "AGENTS.md"
    path.parent.mkdir()
    path.write_bytes(instructions.block("codex"))
    with pytest.raises(ValueError, match="Unmanaged"):
        instructions.configure(tmp_path, "codex", True)


def test_activation_counts_do_not_invent_correlation(tmp_path, monkeypatch):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    project = tmp_path / "project"
    project.mkdir()
    data = {"cwd": str(project), "hook_event_name": "UserPromptSubmit", "prompt": "Review the code"}
    assert runtime.event("codex", data, tmp_path)
    data.update(session_id="session", turn_id="turn")
    assert runtime.event("codex", data, tmp_path)
    with sqlite3.connect(tmp_path / ".agentfoundry" / "metrics.sqlite") as conn:
        rows = conn.execute("SELECT kind, correlated, count FROM activation_counts ORDER BY kind, correlated").fetchall()
        assert rows == [("guidance_generated", 0, 1), ("guidance_generated", 1, 1),
                        ("hook_execution", 0, 1), ("hook_execution", 1, 1)]
        assert conn.execute("SELECT count(*) FROM runtime_turns").fetchone()[0] == 1


@pytest.mark.parametrize("mode", ["OFF", "SHADOW", "NATIVE"])
def test_fallback_respects_modes_and_project_opt_out(tmp_path, monkeypatch, mode):
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setattr(adaptive, "native_gate", lambda *args: None)
    project = tmp_path / "project"
    project.mkdir()
    launcher = tmp_path / "agentfoundry.exe"
    launcher.touch()
    runtime_config.configure(tmp_path, ("codex",), True, launcher, apply=True)
    if mode != "OFF":
        adaptive.configure(tmp_path, None, "codex", mode, apply=True)
    result = runtime.fallback("Review the code", project, "codex", tmp_path)
    assert result["state"] == "routed" and result["guidance"]
    if mode != "NATIVE":
        assert result["model_guidance"] is None
    runtime_config.project_policy(tmp_path, project, False, apply=True)
    assert runtime.fallback("Review the code", project, "codex", tmp_path)["state"] == "disabled"
    runtime_config.configure(tmp_path, ("codex",), False, launcher, apply=True)
    assert runtime.fallback("Review the code", project.parent, "codex", tmp_path)["state"] == "disabled"
