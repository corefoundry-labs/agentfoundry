import json
from pathlib import Path

import pytest

from agentfoundry import cli, native


def test_codex_resolver_uses_verified_extension_when_path_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(native, "find_executable", lambda _: None)
    monkeypatch.delenv("AGENTFOUNDRY_CODEX_EXECUTABLE", raising=False)
    monkeypatch.setattr(native.platform, "machine", lambda: "AMD64")
    monkeypatch.setattr(native.platform, "system", lambda: "Windows")
    root = tmp_path / ".vscode" / "extensions"
    for version, publisher in [("1.9.0", "openai"), ("1.10.0", "OpenAI"), ("9.0.0", "unknown")]:
        folder = root / f"openai.chatgpt-{version}-win32-x64"
        path = folder / "bin" / "windows-x86_64" / "codex.exe"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"fixture")
        (folder / "package.json").write_text(json.dumps({
            "name": "chatgpt", "publisher": publisher, "version": version,
        }))
    executable, source = native.resolve_executable("codex")
    assert "1.10.0" in executable and source == "vscode"
    monkeypatch.setattr(native, "find_executable", lambda _: "path-codex")
    assert native.resolve_executable("codex") == ("path-codex", "PATH")
    monkeypatch.setenv("AGENTFOUNDRY_CODEX_EXECUTABLE", executable)
    assert native.resolve_executable("codex") == (executable, "explicit")
    monkeypatch.setenv("AGENTFOUNDRY_CODEX_EXECUTABLE", str(tmp_path / "missing.exe"))
    with pytest.raises(ValueError, match="AGENTFOUNDRY_CODEX_EXECUTABLE"):
        native.resolve_executable("codex")


@pytest.mark.parametrize("args,expected", [
    ([], ["codex", "claude"]), (["--agent", "all"], ["codex", "claude"]),
    (["--agent", "claude"], ["claude"]),
])
def test_collect_selects_agents(tmp_path, monkeypatch, args, expected):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    for folder in (".codex/sessions", ".claude/projects"):
        (tmp_path / folder).mkdir(parents=True)
    calls = []

    def collect(db, agent, _logs):
        calls.append((db, agent))
        return 1

    monkeypatch.setattr(cli.telemetry, "collect", collect)
    parsed = cli.parser().parse_args(["telemetry", "collect", *args])
    assert cli.run(parsed)["runs_processed"] == len(expected)
    assert [agent for _, agent in calls] == expected
    assert {db for db, _ in calls} == {tmp_path / ".agentfoundry" / "metrics.sqlite"}


def test_human_and_json_summary_and_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.chdir(tmp_path)
    assert cli.main(["status"]) == 0
    display = capsys.readouterr().out
    for label in ("Installed", "Inherited", "Discovery", "Activation"):
        assert label in display
    assert cli.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["scope"] == "global"
    assert cli.main(["telemetry", "summary"]) == 0
    assert "No observed metrics" in capsys.readouterr().out
    assert cli.main(["telemetry", "summary", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["runs"] == []


def test_collect_reports_absent_logs_without_creating_db(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    result = cli.run(cli.parser().parse_args(["telemetry", "collect"]))
    assert result["runs_processed"] == 0
    assert all(value["state"] == "logs_missing" for value in result["agents"].values())
    assert not (tmp_path / ".agentfoundry").exists()
    with pytest.raises(ValueError, match="--logs requires"):
        cli.run(cli.parser().parse_args(["telemetry", "collect", "--logs", str(tmp_path)]))
