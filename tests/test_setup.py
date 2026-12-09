from pathlib import Path

import pytest

from agentfoundry import adaptive, cli, native, runtime_config
from agentfoundry.adapters import AGENTS


@pytest.fixture
def onboarding(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    launcher = tmp_path / "agentfoundry.exe"
    launcher.touch()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr("sys.argv", [str(launcher)])
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(native, "resolve_executable", lambda agent: (agent, "PATH"))
    monkeypatch.setattr(adaptive, "native_gate", lambda *args: None)
    return home


def files(home):
    return {path.relative_to(home): path.read_bytes() for path in home.rglob("*") if path.is_file()}


@pytest.mark.parametrize("clients", [("codex",), ("claude",), AGENTS])
def test_setup_detects_installs_and_is_idempotent(onboarding, monkeypatch, clients):
    monkeypatch.setattr(native, "resolve_executable", lambda agent: (agent if agent in clients else None, None))
    assert cli.main(["setup", "--apply", "--yes"]) == 0
    assert {agent for agent, state in runtime_config.status(onboarding).items() if state["configured"]} == set(clients)
    assert all(adaptive.status(onboarding, None, agent)["mode"] == "OFF" for agent in clients)
    before = files(onboarding)
    assert cli.main(["setup", "--apply", "--yes"]) == 0
    assert files(onboarding) == before


def test_preview_and_cancel(onboarding, monkeypatch):
    assert cli.main(["setup", "--dry-run", "--amr"]) == 0
    assert not list(onboarding.iterdir())
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    answers = iter(["", "", "n"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert cli.main(["setup"]) == 1
    assert not list(onboarding.iterdir())


def test_no_clients(onboarding, monkeypatch, capsys):
    monkeypatch.setattr(native, "resolve_executable", lambda agent: (None, None))
    assert cli.main(["setup", "--apply", "--yes"]) == 1
    assert "No Codex or Claude Code" in capsys.readouterr().err
    assert not list(onboarding.iterdir())

def test_existing_native_partial_and_project_policy(onboarding):
    from agentfoundry.guardian import Guardian
    from agentfoundry.registry import Registry

    project = onboarding / "project"
    project.mkdir()
    runtime_config.project_policy(onboarding, project, False, apply=True)
    policy = (onboarding / ".agentfoundry" / "runtime-projects.json").read_bytes()
    adaptive.configure(onboarding, None, "codex", "NATIVE", apply=True)
    state = adaptive.status(onboarding, None, "codex")
    guardian = Guardian(Registry(), onboarding, "codex", "global")
    guardian.install("engineering-quality-gate", apply=True)
    manual = guardian.skills / "my-skill" / "SKILL.md"
    manual.parent.mkdir()
    manual.write_text("User content")
    assert cli.main(["setup", "--agent", "codex", "--apply", "--yes"]) == 0
    assert adaptive.status(onboarding, None, "codex") == state
    assert runtime_config.status(onboarding)["codex"]["adaptive_events"]
    assert (onboarding / ".agentfoundry" / "runtime-projects.json").read_bytes() == policy
    assert manual.read_text() == "User content"


def test_native_opt_in_and_existing_reviewed_skill(onboarding):
    from agentfoundry.guardian import Guardian
    from agentfoundry.registry import Registry

    catalog = Registry()
    guardian = Guardian(catalog, onboarding, "claude", "global")
    identifier = "engineering-quality-gate"
    target = guardian.skills / identifier
    for name, data in catalog.checked_source(identifier).files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    assert cli.main(["setup", "--agent", "claude", "--amr", "--apply", "--yes"]) == 0
    assert adaptive.verify_global(onboarding, "claude") == "NATIVE"
    assert not (guardian.receipts / f"{identifier}.json").exists()


def test_preflight_conflict_does_not_write_other_client(onboarding, capsys):
    target = onboarding / ".claude" / "skills" / "engineering-quality-gate" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("Private revision")
    before = files(onboarding)
    assert cli.main(["setup", "--agent", "both", "--apply", "--yes"]) == 1
    assert "Existing skill conflicts" in capsys.readouterr().err
    assert before == files(onboarding)


def test_apply_failure_is_reported_and_retryable(onboarding, monkeypatch, capsys):
    configure = runtime_config.configure

    def fail(*args, apply, **kwargs):
        if apply:
            raise OSError("fixture write failure")
        return configure(*args, apply=apply, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(runtime_config, "configure", fail)
        assert cli.main(["setup", "--agent", "codex", "--apply", "--yes"]) == 1
    assert "Codex AUTO: fixture write failure" in capsys.readouterr().err
    assert not runtime_config.status(onboarding)["codex"]["configured"]
    assert cli.main(["setup", "--agent", "codex", "--apply", "--yes"]) == 0


def test_noninteractive_requires_explicit_consent(onboarding, monkeypatch):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert cli.main(["setup", "--apply"]) == 1
    assert cli.main(["setup", "--agent", "claude"]) == 0
    assert not list(onboarding.iterdir())

def test_unmanaged_hook_from_other_launcher_is_not_duplicated(onboarding, capsys):
    import json

    settings = onboarding / ".codex" / "hooks.json"
    settings.parent.mkdir()
    old = onboarding / "older" / "agentfoundry.exe"
    group = runtime_config._group(old, "codex", "SessionStart")
    settings.write_text(json.dumps({"hooks": {"SessionStart": [group]}}))
    before = files(onboarding)
    assert cli.main(["setup", "--agent", "codex", "--apply", "--yes"]) == 1
    assert "unmanaged AgentFoundry" in capsys.readouterr().err
    assert before == files(onboarding)
