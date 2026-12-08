import json
import os
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from agentfoundry import auto, runtime, runtime_config, runtime_rtk


@pytest.mark.parametrize(("prompt", "task", "risk", "trivial"), [
    ("Please review this diff for regressions", "review", "low", False),
    ("No hagas una auditoría. Simplifica el código del router", "simplify", "low", False),
    ("Corrige esta errata en el README", "general", "low", True),
    ("Fix", "general", "medium", False),
    ("Implement a production database migration", "code", "high", False),
    ("Diseña la interfaz de un panel", "design", "low", False),
    ("Edita el audio del documental", None, "low", False),
    ("Analiza los resultados de mi investigación científica", None, "low", False),
    ("Borra la base de datos", "general", "high", False),
])
def test_classification(prompt, task, risk, trivial):
    result = auto.classify(prompt)
    assert (result["task"], result["risk"], result["trivial"]) == (task, risk, trivial)


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_auto_selects_reviewed_engineering_skills_with_existing_quality_gate(tmp_path, monkeypatch, agent):
    from agentfoundry.guardian import Guardian
    from agentfoundry.registry import Registry

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    project = tmp_path / "project"
    project.mkdir()
    (project / ".git").mkdir()
    guardian = Guardian(Registry(), home, agent, "global")
    guardian.sync(["engineering-quality-gate", "token-efficient-engineering", "ponytail", "caveman"], apply=True)

    for prompt, level in (
        ("Implement a backend API endpoint with tests", "L2"),
        ("Refactor the backend API across the monorepo", "L3"),
        ("Corrige este bug en la API", "L2"),
    ):
        result = runtime.explain(prompt, project, agent, home)
        assert {"ponytail", "caveman", "engineering-quality-gate"} <= set(result["available_skills"])
        assert result["route"]["verification"] == level
        if level == "L3":
            assert "token-efficient-engineering" in result["available_skills"]

    for prompt in (
        "Implement a pipeline for scientific research", "Refactor the video pipeline",
        "Implement tests for the design system", "Refactor the frontend for accessibility",
        "Add tests for the Figma integration", "Refactor the RNA-seq pipeline",
        "Implement a security fix for the API", "Review this code diff",
        "Diseña la interfaz del dashboard", "Fix a typo in the README",
    ):
        result = runtime.explain(prompt, project, agent, home)
        assert not {"ponytail", "caveman"} & set((result["route"] or {}).get("skills", [])), prompt

    (guardian.skills / "caveman" / "SKILL.md").write_text("local edit", encoding="utf-8")
    result = runtime.explain("Refactor the backend API", project, agent, home)
    assert "ponytail" in result["available_skills"]
    assert "caveman" not in result["available_skills"] and "caveman" in result["unavailable_skills"]


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_auto_composes_globally_installed_specialists(tmp_path, monkeypatch, agent):
    from agentfoundry import adaptive
    from agentfoundry.guardian import Guardian
    from agentfoundry.registry import Registry

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    adaptive.configure(home, None, agent, "NATIVE", apply=True)
    project = tmp_path / "project"
    project.mkdir()
    (project / ".git").mkdir()
    cases = [
        ("Fix this recurring API bug", "L2", {"variant-analysis"}),
        ("Review this diff", "L2", {"ce-code-review", "differential-review"}),
        ("Test the invariants in this critical logic", "L2",
         {"property-based-testing", "security-and-hardening"}),
        ("Audit insecure defaults and API footguns", "L4", {"insecure-defaults"}),
        ("Review this diff for API footguns", "L4", {"ce-code-review", "sharp-edges"}),
    ]
    quality = "engineering-quality-gate"
    guardian = Guardian(Registry(), home, agent, "global")
    identifiers = {quality}.union(*(expected for _, _, expected in cases))
    if agent == "claude":
        identifiers.add("systematic-debugging")
        cases[0][2].add("systematic-debugging")
    guardian.sync(sorted(identifiers), apply=True)
    for prompt, level, expected in cases:
        result = runtime.explain(prompt, project, agent, home)
        baseline = runtime.explain(prompt, project, agent, home, include_adaptive=False)
        assert result["route"] == baseline["route"]
        assert result["available_skills"] == baseline["available_skills"]
        assert adaptive.status(home, project, agent)["source"] == "global"
        assert set(result["available_skills"]) == expected | {quality}
        assert result["route"]["verification"] == level
        assert result["route"]["security_floor"] == "Keep mandatory controls."
        assert not result["route"]["degraded"]
    assert not (project / ".agents").exists()
    assert not (project / ".claude").exists()


def test_hybrid_project_cache_invalidates(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "package.json").write_text('{"dependencies":{"react":"1","@playwright/test":"1"}}')
    child = tmp_path / "apps" / "desktop"
    child.mkdir(parents=True)
    (child / "Cargo.toml").write_text("[package]")
    (child / "tauri.conf.json").write_text("{}")
    with sqlite3.connect(":memory:") as conn:
        root, stacks = auto.detect(child, conn)
        assert root == tmp_path
        assert set(stacks) >= {"React", "Rust", "Tauri", "Playwright"}
        (tmp_path / "package.json").write_text('{"dependencies":{"vue":"2"}}')
        assert "React" not in auto.detect(child, conn)[1]
        assert "Vue" in auto.detect(child, conn)[1]


@pytest.mark.parametrize(("agent", "turn_field"), [("codex", "turn_id"), ("claude", "prompt_id")])
def test_hook_deduplicates_by_turn_without_storing_prompt(tmp_path, monkeypatch, agent, turn_field):
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setattr(runtime, "available_skills", lambda *_: set())
    prompt = "Revisa el diff. SYNTHETIC_PRIVATE_PROMPT"
    data = dict(cwd=str(project), prompt=prompt, session_id="session-1",
                hook_event_name="UserPromptSubmit", **{turn_field: "turn-1"})
    first = runtime.event(agent, data, home)
    context = first["hookSpecificOutput"]["additionalContext"]
    assert "ENGINEERING" in context and "SYNTHETIC_PRIVATE_PROMPT" not in context
    assert runtime.event(agent, data, home) == first
    data[turn_field] = "turn-2"
    runtime.event(agent, data, home)
    db = home / ".agentfoundry" / "metrics.sqlite"
    assert b"SYNTHETIC_PRIVATE_PROMPT" not in db.read_bytes()
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM runtime_turns").fetchone()[0] == 2
    assert list(project.iterdir()) == []


def test_config_merge_and_rollback_preserves_foreign_hooks(tmp_path):
    launch = tmp_path / "agentfoundry.exe"
    launch.touch()
    if os.name == "nt":
        launch = launch.with_suffix("")  # uv exposes argv[0] without the suffix on Windows.
    config = tmp_path / ".claude" / "settings.json"
    config.parent.mkdir()
    foreign = {"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "foreign"}]}]},
               "permissions": {"deny": ["Bash(git push:*)"]}}
    original = json.dumps(foreign).encode()
    config.write_bytes(original)
    runtime_config.configure(tmp_path, ("claude",), True, launch, apply=False)
    assert config.read_bytes() == original
    runtime_config.configure(tmp_path, ("claude",), True, launch, apply=True)
    current = json.loads(config.read_bytes())
    assert current["hooks"]["Stop"][0] == foreign["hooks"]["Stop"][0]
    assert current["permissions"] == foreign["permissions"]
    runtime_config.configure(tmp_path, ("claude",), False, launch, apply=True)
    assert json.loads(config.read_bytes()) == foreign


def test_incremental_claude_checkpoint_deduplicates_and_drops_private_fields(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    logs = home / ".claude" / "projects" / "fixture"
    logs.mkdir(parents=True)
    transcript = logs / "session.jsonl"
    session, secret = "fixture-session", "e" * 64
    request = dict(cwd=str(project), session_id=session, prompt_id="fixture-turn",
                   hook_event_name="UserPromptSubmit", prompt="Review the diff")
    runtime.event("claude", request, home)
    stopped = dict(request, hook_event_name="Stop", transcript_path=str(transcript))

    def assistant(identifier, input_tokens):
        return json.dumps({"type": "assistant", "sessionId": session, "message": {
            "id": identifier, "model": "claude-sonnet-4-6", "usage": {"input_tokens": input_tokens},
            "content": [{"type": "text", "text": "PRIVATE TOOL RESULT"},
                        {"type": "tool_use", "name": "Skill", "id": "tool-1",
                         "input": {"skill": "engineering-quality-gate", "private": secret}}]}}).encode()

    first, second = assistant(secret, 12), assistant("other-message", 8)
    transcript.write_bytes(first + b"\n" + second[:40])
    assert runtime.event("claude", stopped, home) == {}
    with transcript.open("ab") as stream:
        stream.write(second[40:] + b"\n" + first + b"\n")
    assert runtime.event("claude", stopped, home) == {}
    assert runtime.event("claude", stopped, home) == {}
    db = home / ".agentfoundry" / "metrics.sqlite"
    from agentfoundry import telemetry

    assert telemetry.summary(db, by="session")[0]["input_tokens"] == 20
    report = runtime.metrics(db, agent="claude", session=None, project=None, model=None)[0]
    assert report["router_calls"] == 1
    assert report["skills_observed"] == ["engineering-quality-gate"]
    assert report["verification_results"] is None
    assert secret.encode() not in db.read_bytes()
    assert b"PRIVATE TOOL RESULT" not in db.read_bytes()


def test_project_disable_and_reenable_never_touch_project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = tmp_path / "project"
    nested = project / "nested"
    nested.mkdir(parents=True)
    home.mkdir()
    monkeypatch.setattr(runtime, "available_skills", lambda *_: set())
    request = dict(cwd=str(nested), session_id="s", turn_id="t", hook_event_name="UserPromptSubmit",
                   prompt="Audit permissions")
    runtime_config.project_policy(home, project, False, apply=True)
    assert runtime.event("codex", request, home) == {}
    runtime_config.project_policy(home, project, True, apply=True)
    assert "L4" in runtime.event("codex", request, home)["hookSpecificOutput"]["additionalContext"]
    assert list(nested.iterdir()) == []


def test_incremental_codex_uses_cumulative_accounting(tmp_path, monkeypatch):
    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir()
    home.mkdir()
    monkeypatch.delenv("CODEX_HOME", raising=False)
    logs = home / ".codex" / "sessions"
    logs.mkdir(parents=True)
    transcript = logs / "rollout-fixture.jsonl"
    session = "fixture-codex"
    events = [
        {"type": "session_meta", "payload": {"id": session}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": 12}}}},
    ]
    transcript.write_text("".join(json.dumps(item) + "\n" for item in events))
    event = dict(cwd=str(project), session_id=session, turn_id="t", hook_event_name="Stop",
                 transcript_path=str(transcript))
    runtime.event("codex", event, home)
    events[1]["payload"]["info"]["total_token_usage"]["input_tokens"] = 20
    with transcript.open("a") as stream:
        stream.write(json.dumps(events[1]) + "\n")
    runtime.event("codex", dict(event, hook_event_name="SessionEnd"), home)
    from agentfoundry import telemetry

    assert telemetry.summary(home / ".agentfoundry/metrics.sqlite", by="session")[0]["input_tokens"] == 20


def test_native_schema_does_not_block_or_continue(tmp_path):
    for agent in ("codex", "claude"):
        for name in ("SessionStart", "Stop", "SessionEnd"):
            assert runtime.event(agent, dict(cwd=str(tmp_path), hook_event_name=name), tmp_path) == {}


def test_auto_catalog_failure_is_reported_once(tmp_path, monkeypatch):
    calls = []

    def unavailable():
        calls.append(None)
        raise OSError("private path")

    monkeypatch.setattr(runtime, "Registry", unavailable)
    monkeypatch.setattr("agentfoundry.router.Registry", unavailable)
    report = runtime.explain("Fix a bug in the repository", tmp_path, "codex", tmp_path)
    assert len(calls) == 1
    assert report["route"]["verification"] == "L2"
    assert report["route"]["degraded"]
    assert report["route"]["skills"] == report["available_skills"] == []
    assert report["warnings"] == ["Skill catalog unavailable."]
    context = runtime._context(report)
    assert context.count("Skill catalog unavailable.") == 1
    assert "private path" not in context
    assert "token-efficient-engineering" not in context


def test_pinned_rtk_does_not_write_history_in_project(tmp_path, monkeypatch, capfd):
    pin = Path(__file__).resolve().parents[1] / ".agentfoundry/rtk/windows/rtk.exe"
    git = shutil.which("git")
    if os.name != "nt" or not pin.is_file() or not git:
        pytest.skip("The approved local Windows RTK binary and Git are required")
    home, repo = tmp_path / "home", tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    monkeypatch.setenv("USERPROFILE", str(home))
    runtime_rtk.install(home, pin, apply=True)
    subprocess.run([git, "init", "-q", str(repo)], check=True)
    file = repo / "fixture.txt"
    file.write_bytes(b"fixture\n")
    subprocess.run([git, "-C", str(repo), "add", file.name], check=True, capture_output=True)
    file.write_bytes(b"fixture with trailing whitespace \n")
    monkeypatch.chdir(repo)
    for operation, code in (("status", 0), ("diff", 1), ("check", 2)):
        for raw in (False, True):
            assert runtime_rtk.run(home, operation, raw=raw) == code
            result = capfd.readouterr()
            if operation == "check":
                assert "trailing whitespace" in result.out + result.err
    assert {path.name for path in repo.iterdir()} == {".git", file.name}
