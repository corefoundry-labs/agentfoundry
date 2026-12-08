import sqlite3
import subprocess

import pytest

from agentfoundry import runtime


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_context_explain_and_native_hook(tmp_path, monkeypatch, agent):
    home = tmp_path / "home"
    home.mkdir()
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / ".git").mkdir()
    (repo / "src" / "ledger.py").write_text("from .entries import Entry\n\ndef post_entry(): pass\n")
    (repo / "src" / "entries.py").write_text("class Entry: pass\n")
    (repo / "src" / "secrets.py").write_text("PRIVATE_CONTENT = 1\n")
    prompt = "Fix the bug in post_entry in src/ledger.py"
    report = runtime.explain(prompt, repo, agent, home)
    plan = report["context_plan"]
    assert plan["scope"] == "focused"
    assert plan["paths"][:2] == ["src/ledger.py", "src/entries.py"]
    assert plan["symbols"] == ["post_entry"]
    assert "src/secrets.py" not in plan["paths"]
    assert report["route"]["verification"] == "L2"
    monkeypatch.setattr(runtime.runtime_config, "project_enabled", lambda *_: True)
    turn_key = "turn_id" if agent == "codex" else "prompt_id"
    request = {"hook_event_name": "UserPromptSubmit", "cwd": str(repo), "prompt": prompt,
               "session_id": "test-session", turn_key: "test-turn"}
    output = runtime.event(agent, request, home)["hookSpecificOutput"]["additionalContext"]
    assert "src/ledger.py" in output and "PRIVATE_CONTENT" not in output
    with sqlite3.connect(home / ".agentfoundry" / "metrics.sqlite") as conn:
        saved, = conn.execute("SELECT context FROM runtime_turns").fetchone()
    assert "2 paths, 0 changed" in saved
    assert "ledger.py" not in saved and "post_entry" not in saved
    assert runtime.explain(prompt, repo, agent, home)["context_plan"] == plan

    def unexpected_scan(*args):
        pytest.fail("A replay must not scan the repository again")

    monkeypatch.setattr(runtime.repo_context, "recommend", unexpected_scan)
    replay = runtime.event(agent, request, home)["hookSpecificOutput"]["additionalContext"]
    assert "2 paths, 0 changed" in replay and "ledger.py" not in replay


def test_git_changes_and_bounded_expansion(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    changed = tmp_path / "module.py"
    changed.write_text("def calculate(): pass\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "module.py"], check=True)
    plan = runtime.explain("Review the diff across the entire repository", tmp_path, "codex", tmp_path)["context_plan"]
    assert plan["scope"] == "expanded"
    assert plan["paths"] == ["module.py"]
    assert plan["changed"] == 1
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=Context Test",
                    "-c", "user.email=test@example.invalid", "-c", "core.hooksPath=.git/disabled-hooks",
                    "commit", "--no-gpg-sign", "-qm", "fixture"], check=True)
    changed.write_text("def calculate(): return 2\n")
    (tmp_path / ".env").write_text("LOCAL_SECRET=not-for-guidance\n")
    unstaged = runtime.explain("Review the diff", tmp_path, "codex", tmp_path)["context_plan"]
    assert unstaged["paths"] == ["module.py"] and unstaged["changed"] == 1
    for prompt in ("Fix a typo in README", "Edita el audio del documental", "git status"):
        assert "context_plan" not in runtime.explain(prompt, tmp_path, "codex", tmp_path)
