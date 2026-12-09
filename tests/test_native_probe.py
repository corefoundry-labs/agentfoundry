import json
import subprocess
import sys
from pathlib import Path

import pytest

from agentfoundry import native

FAKE = r'''
import json, subprocess, sys
args = sys.argv[1:]
flag = json.load(open(args[args.index("--settings") + 1]))
import os
user = json.load(open(os.path.join(os.environ["CLAUDE_CONFIG_DIR"], "settings.json")))
sys.stdin.readline()
if not flag.get("disableAllHooks"):  # mirrors verified Claude Code precedence
    for group in user.get("hooks", {}).get("SessionStart", []):
        for hook in group["hooks"]:
            subprocess.run(hook["command"], shell=True)
print(json.dumps({"type": "control_response", "response": {"subtype": "success", "request_id": "x",
      "response": {"commands": [{"name": "skill-a"}]}}}), flush=True)
sys.stdin.read()
'''
OBSERVED = {"model": "opus", "enabledPlugins": {"p@m": True}, "autoUpdatesChannel": "stable",
            "theme": "dark", "hooks": {}}


@pytest.fixture
def probe_env(tmp_path, monkeypatch):
    home, root = tmp_path / "home", tmp_path / "root"
    (home / ".claude").mkdir(parents=True)
    root.mkdir()
    fake = tmp_path / "fake.py"
    fake.write_text(FAKE, encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(native, "resolve_executable", lambda agent: ("fake", "explicit"))
    real = subprocess.Popen
    monkeypatch.setattr(native.subprocess, "Popen",
                        lambda args, **kw: real([sys.executable, str(fake), *args[1:]], **kw))
    return home / ".claude" / "settings.json", root, tmp_path


def run(root):
    return native.probe(root, "claude", {"skill-a"}, inherited={"skill-a": root})


def test_observed_global_settings_are_verified(probe_env):
    settings, root, _ = probe_env
    settings.write_text(json.dumps(OBSERVED), encoding="utf-8")
    assert run(root)["state"] == "verified"


def test_external_hook_does_not_run_and_settings_untouched(probe_env):
    settings, root, tmp = probe_env
    marker = tmp / "marker"
    command = f'"{sys.executable}" -c "open(r\'{marker}\', \'w\').write(\'x\')"'
    content = json.dumps({**OBSERVED, "hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": command}]}]}})
    settings.write_text(content, encoding="utf-8")
    assert run(root)["state"] == "verified"
    assert not marker.exists()
    assert settings.read_text(encoding="utf-8") == content


def test_unknown_fields_fail_closed_naming_properties_only(probe_env):
    settings, root, _ = probe_env
    settings.write_text(json.dumps({**OBSERVED, "env": {"TOKEN": "secret-value"}, "apiKeyHelper": "x"}), encoding="utf-8")
    result = run(root)
    assert result["state"] == "blocked"
    assert "apiKeyHelper, env" in result["reason"] and "secret-value" not in result["reason"]


def test_hook_event_from_client_aborts_probe(probe_env, monkeypatch):
    with pytest.raises(ValueError, match="hook"):
        native._no_hooks({"type": "system", "subtype": "hook_started"})
