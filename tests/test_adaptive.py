import io
import json
import sqlite3
import tomllib
from types import SimpleNamespace

import pytest

from agentfoundry import adaptive, adaptive_metrics, model_registry, runtime, runtime_config, telemetry
from agentfoundry.cli import main


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    project, home = tmp_path / "project", tmp_path / "home"
    project.mkdir()
    home.mkdir()
    (project / ".git").mkdir()
    for variable in ("CODEX_HOME", "CLAUDE_CONFIG_DIR", "OPENAI_BASE_URL", "ANTHROPIC_BASE_URL",
                     "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
                     "CLAUDE_CODE_SUBAGENT_MODEL"):
        monkeypatch.delenv(variable, raising=False)
    return project, home


def submit(project, agent="codex", prompt="Review this code diff", turn="first"):
    return dict(cwd=str(project), hook_event_name="UserPromptSubmit", session_id="private-session",
                prompt=prompt, **{runtime.TURN_FIELDS[agent]: turn})


def test_cli_global_configuration_defaults_to_both_clients(workspace, monkeypatch, capsys):
    _, home = workspace
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    command = ["feature", "enable", "adaptive-model-routing", "--mode", "NATIVE"]
    assert main(command) == 0
    assert set(json.loads(capsys.readouterr().out)) == {"codex", "claude"}
    assert not list(home.iterdir())
    assert main([*command, "--apply", "--yes"]) == 0
    assert all(adaptive.status(home, None, agent)["mode"] == "NATIVE" for agent in ("codex", "claude"))


@pytest.mark.parametrize(("agent", "variable"), [("codex", "CODEX_HOME"), ("claude", "CLAUDE_CONFIG_DIR")])
def test_global_ownership_is_bound_to_client_discovery_root(workspace, monkeypatch, agent, variable):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    client = home / "custom-client"
    monkeypatch.setenv(variable, str(client))
    adaptive.configure(home, None, agent, "NATIVE", apply=True)
    assert len(list((client / "agents").iterdir())) == 5
    monkeypatch.delenv(variable)
    assert adaptive.status(home, project, agent)["effective_mode"] == "OFF"
    adaptive.configure(home, None, agent, "OFF", apply=True)
    assert len(list((client / "agents").iterdir())) == 5
    monkeypatch.setenv(variable, str(client))
    adaptive.configure(home, None, agent, "OFF", apply=True)
    assert not (client / "agents").exists()
    assert client.is_dir()


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_global_native_is_inherited_and_project_exceptions_are_reversible(workspace, monkeypatch, capsys, agent):
    project, home = workspace
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    feature = "adaptive-model-routing"
    enable = ["feature", "enable", feature, "--agent", agent, "--mode", "NATIVE"]
    assert main(enable) == 0
    assert not list(home.iterdir())
    assert main([*enable, "--apply", "--yes"]) == 0
    assert len(list((home / f".{agent}" / "agents").iterdir())) == 5
    fresh = home / "unrelated-parent" / "fresh"
    fresh.mkdir(parents=True)
    # Definitions outside the AUTO project root must not interfere with inheritance.
    ancestor_agents = fresh.parent / f".{agent}" / "agents"
    ancestor_agents.mkdir(parents=True)
    extension = ".toml" if agent == "codex" else ".md"
    (ancestor_agents / ("agentfoundry-amr-reviewer" + extension)).write_text("outside the project")
    for folder in (project, fresh):
        assert not (folder / f".{agent}").exists()
        assert adaptive.status(home, folder, agent)["source"] == "global"
        assert "agentfoundry-amr-reviewer" in str(runtime.event(agent, submit(folder, agent, turn=folder.name), home))

    turn = submit(project, agent, turn=project.name)
    child = dict(turn, hook_event_name="SubagentStart", agent_id="global-child",
                 agent_type="agentfoundry-amr-reviewer")
    runtime.event(agent, child, home)
    assert len(adaptive_metrics.rows(home / ".agentfoundry" / "metrics.sqlite")["subagents"]) == 1

    local = ["feature", "disable", feature, "--agent", agent, "--project", str(project)]
    assert main([*local, "--apply", "--yes"]) == 0
    assert adaptive.status(home, project, agent)["source"] == "project"
    assert "agentfoundry-amr" not in str(runtime.event(agent, turn, home))
    assert main([*local, "--inherit", "--apply", "--yes"]) == 0
    assert "agentfoundry-amr-reviewer" in str(runtime.event(agent, turn, home))

    adaptive.configure(home, project, agent, "SHADOW", apply=True)
    assert adaptive.status(home, project, agent)["effective_mode"] == "SHADOW"
    assert "agentfoundry-amr" not in str(runtime.event(agent, turn, home))
    runtime_config.project_policy(home, fresh, False, apply=True)
    assert adaptive.status(home, fresh, agent)["effective_mode"] == "OFF"
    assert runtime.event(agent, submit(fresh, agent), home) == {}
    adaptive.configure(home, None, agent, "OFF", apply=True)
    assert adaptive.status(home, None, agent)["effective_mode"] == "OFF"
    assert adaptive.status(home, project, agent)["effective_mode"] == "SHADOW"


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_global_native_refuses_collisions_and_drift(workspace, monkeypatch, agent):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    adaptive.configure(home, None, agent, "NATIVE", apply=True)
    prompt = "Review this code diff"
    nested = project / "nested"
    nested.mkdir()
    plan = runtime.explain(prompt, nested, agent, home)["adaptive_model_routing"]
    assert plan["action"] == "delegate"
    extension = ".toml" if agent == "codex" else ".md"
    local = nested / f".{agent}" / "agents" / ("foreign" + extension)
    local.parent.mkdir(parents=True)
    local.write_text('name = "agentfoundry-amr-reviewer"\n' if agent == "codex" else
                     '---\nname: agentfoundry-amr-reviewer\n---\n')
    plan = runtime.explain(prompt, nested, agent, home)["adaptive_model_routing"]
    assert plan["action"] == "direct" and plan["reason"] == "native_unavailable"
    local.unlink()

    adaptive.configure(home, project, agent, "NATIVE", apply=True)
    assert adaptive.status(home, project, agent)["source"] == "project"
    assert runtime.explain(prompt, project, agent, home)["adaptive_model_routing"]["action"] == "delegate"
    adaptive.configure(home, project, agent, "INHERIT", apply=True)
    assert adaptive.status(home, project, agent)["source"] == "global"
    assert not (project / f".{agent}").exists()
    global_file = home / f".{agent}" / "agents" / ("agentfoundry-amr-reviewer" + extension)
    global_file.write_text("modified")
    assert runtime.explain(prompt, project, agent, home)["adaptive_model_routing"]["action"] == "direct"
    with pytest.raises(ValueError, match="Managed file missing or changed"):
        adaptive.configure(home, None, agent, "OFF", apply=True)
    assert global_file.read_text() == "modified"


def test_modes_reuse_auto_without_changing_verification(workspace):
    project, home = workspace
    prompt = "Review this code diff"
    off = runtime.explain(prompt, project, "codex", home)
    assert "adaptive_model_routing" not in off
    adaptive.configure(home, project, "codex", "SHADOW", apply=True)
    shadow = runtime.explain(prompt, project, "codex", home)
    assert shadow["route"] == off["route"]
    assert shadow["adaptive_model_routing"]["model"] == "gpt-6-luna"
    assert shadow["adaptive_model_routing"]["action"] == "delegate"
    assert runtime.event("codex", submit(project), home) == runtime._output(runtime._context(off))
    with sqlite3.connect(home / ".agentfoundry" / "metrics.sqlite") as conn:
        assert conn.execute("SELECT mode, model FROM amr_recommendations").fetchall() == [
            ("SHADOW", "gpt-6-luna")]
    runtime_config.project_policy(home, project, False, apply=True)
    assert "adaptive_model_routing" not in runtime.explain(prompt, project, "codex", home)
    assert runtime.event("codex", submit(project), home) == {}


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_native_files_and_replay_rollback(workspace, monkeypatch, agent):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    plan = adaptive.configure(home, project, agent, "NATIVE")
    assert not (project / f".{agent}").exists()
    assert len(plan["files"]) == 5
    adaptive.configure(home, project, agent, "NATIVE", apply=True)
    folder = project / f".{agent}" / "agents"
    reader = next(folder.glob("*reader.*"))
    if agent == "codex":
        definition = tomllib.loads(reader.read_text())
        assert definition["model"] == "gpt-6-luna"
        assert "sandbox_mode" not in definition
        assert definition["features"]["request_permissions_tool"] is False
        assert definition["features"]["apps"] is False
    else:
        assert "tools: Read, Grep, Glob\n" in reader.read_text()
    request = submit(project, agent)
    initial = runtime.event(agent, request, home)
    assert "agentfoundry-amr-reviewer" in str(initial)
    assert runtime.event(agent, request, home) == initial
    adaptive.configure(home, project, agent, "OFF", apply=True)
    assert not reader.exists()
    assert "agentfoundry-amr" not in str(runtime.event(agent, request, home))
    assert adaptive.status(home, project, agent)["mode"] == "OFF"


def test_foreign_collision_is_never_adopted(workspace, monkeypatch):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    path = project / ".claude" / "agents" / "agentfoundry-amr-worker.md"
    path.parent.mkdir(parents=True)
    path.write_text("foreign")
    with pytest.raises(ValueError, match="Unmanaged"):
        adaptive.configure(home, project, "claude", "NATIVE", apply=True)
    assert path.read_text() == "foreign"
    assert list(path.parent.iterdir()) == [path]


def test_cli_dry_run_uses_project_scope(workspace, monkeypatch, capsys):
    project, home = workspace
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    command = ["feature", "enable", "adaptive-model-routing", "--mode", "shadow",
               "--agent", "claude", "--project", str(project)]
    assert main(command) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "SHADOW"
    assert not list(home.iterdir())
    assert main([*command, "--apply", "--yes"]) == 0
    assert adaptive.status(home, project, "claude")["mode"] == "SHADOW"
    assert adaptive.status(home, project, "codex")["mode"] == "OFF"


@pytest.mark.parametrize(("prompt", "action", "tier", "role"), [
    ("Fix this typo in README", "direct", None, None),
    ("git diff --check", "local", None, None),
    ("Map the monorepo", "delegate", "ECONOMY", "reader"),
    ("Explore the architecture of the entire repository", "delegate", "ECONOMY", "reader"),
    ("Explora la arquitectura de todo el repositorio sin hacer cambios", "delegate", "ECONOMY", "reader"),
    ("Explore the repository architecture. Read app/main.py and app/router.py.", "direct", None, None),
    ("Read app/main.py and list its imports", "direct", None, None),
    ("Extract the architecture and entry point from app/main.py", "direct", None, None),
    ("Read the architecture design described in app/main.py", "direct", None, None),
    ("Read the implementation architecture from app/main.py", "direct", None, None),
    ("Show the current architecture from app/main.py", "direct", None, None),
    ("Lee la arquitectura descrita en app/main.py", "direct", None, None),
    ("Design the cross-service architecture", "delegate", "ADVANCED", "architect"),
    ("Implement the cross-service architecture", "direct", "ADVANCED", None),
    ("Evaluate architectural trade-offs across multiple services", "delegate", "ADVANCED", "architect"),
    ("Explore the production repository architecture and credentials", "direct", "ADVANCED", None),
    ("Review this code diff", "delegate", "ECONOMY", "reviewer"),
    ("Implement a feature", "direct", "STANDARD", None),
    ("Implement an isolated feature", "delegate", "STANDARD", "builder"),
    ("Fix an isolated bug", "delegate", "STANDARD", "worker"),
    ("Implement a production database migration", "direct", "ADVANCED", None),
    ("Review the monorepo architecture", "delegate", "ADVANCED", "architect"),
])
def test_operation_policy(workspace, prompt, action, tier, role):
    project, home = workspace
    base = runtime.explain(prompt, project, "claude", home)["route"]
    adaptive.configure(home, project, "claude", "SHADOW", apply=True)
    result = runtime.explain(prompt, project, "claude", home)
    plan = result["adaptive_model_routing"]
    assert result["route"] == base
    assert (plan["action"], plan["tier"], plan["role"]) == (action, tier, role)
    assert plan["provider"] == "claude"
    assert plan["delegation_limit"] in (0, 1)


@pytest.mark.parametrize("prompt, expected", [
    ("Explore the architecture of the repository. Read only app/main.py and app/router.py.",
     ("direct", None, None, "bounded_read", "L3")),
    ("Explore the architecture across multiple services in the repository.",
     ("delegate", "ECONOMY", "reader", "extensive_read", "L3")),
    ("Design a cross-service architecture for the repository.",
     ("delegate", "ADVANCED", "architect", "architectural_design", "L3")),
    ("Compare architecture trade-offs across multiple services in the repository.",
     ("delegate", "ADVANCED", "architect", "architectural_reasoning", "L3")),
    ("Explore the architecture of the production repository.",
     ("direct", "ADVANCED", None, "high_risk_or_verification", "L4")),
])
def test_semantic_routing_is_consistent_for_equivalent_provider_inputs(workspace, prompt, expected):
    project, home = workspace
    for agent in ("codex", "claude"):
        baseline = runtime.explain(prompt, project, agent, home)["route"]
        adaptive.configure(home, project, agent, "SHADOW", apply=True)
        result = runtime.explain(prompt, project, agent, home)
        assert result["route"] == baseline
        plan = result["adaptive_model_routing"]
        assert tuple(plan[key] for key in ("action", "tier", "role", "reason", "verification")) == expected


@pytest.mark.parametrize("report", ["The entry point is app/main.py.", "The architecture starts in app/main.py."])
def test_claude_completion_notification_does_not_route_again(workspace, monkeypatch, report):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    adaptive.configure(home, project, "claude", "NATIVE", apply=True)
    # The Claude extension sends a new prompt_id for the background child's completion.
    notification = (
        "<task-notification>\n<task-id>child-fixture</task-id>\n"
        "<tool-use-id>toolu_fixture</tool-use-id>\n<status>completed</status>\n"
        f"<result>{report}</result>\n</task-notification>"
    )
    request = submit(project, "claude", "Explore the entire repository architecture", "human")
    db = home / ".agentfoundry" / "metrics.sqlite"
    assert "agentfoundry-amr-reader" in str(runtime.event("claude", request, home))
    first = adaptive_metrics.rows(db)
    assert len(first["recommendations"]) == 1 and first["subagents"] == []
    callback = dict(request, prompt=notification, prompt_id="callback")
    assert "Adaptive model routing" not in str(runtime.event("claude", callback, home))
    runtime.event("claude", callback, home)
    assert adaptive_metrics.rows(db) == first
    composed = dict(callback, prompt=notification + "\nReview a production database migration.",
                    prompt_id="human-with-notification")
    runtime.event("claude", composed, home)
    assert {row["verification"] for row in adaptive_metrics.rows(db)["recommendations"]} == {"L3", "L4"}


def test_observed_claude_role_can_differ_from_recommendation(workspace, monkeypatch):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    adaptive.configure(home, project, "claude", "NATIVE", apply=True)
    request = submit(project, "claude", "Design a cross-service architecture for the repository")
    runtime.event("claude", request, home)
    db = home / ".agentfoundry" / "metrics.sqlite"
    initial = adaptive_metrics.rows(db)
    assert initial["recommendations"][0]["role"] == "architect"
    assert initial["subagents"] == []

    payload = dict(request, agent_type="agentfoundry-amr-reader", agent_id="child-fixture")
    for event in runtime_config.ADAPTIVE_EVENTS:
        runtime.event("claude", dict(payload, hook_event_name=event), home)
    after = adaptive_metrics.rows(db)
    assert after["recommendations"] == initial["recommendations"]
    observed, = after["subagents"]
    assert (observed["role"], observed["turn"], observed["model_observed"], observed["outcome"]) == (
        "reader", initial["recommendations"][0]["turn"], None, "finished_responding")


def test_no_nested_or_unbound_recommendation(workspace, monkeypatch):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    adaptive.configure(home, project, "codex", "NATIVE", apply=True)
    request = submit(project)
    assert "agentfoundry-amr-reviewer" in str(runtime.event("codex", request, home))
    assert "agentfoundry-amr" not in str(runtime.event("codex", dict(request, agent_id="child"), home))
    assert "agentfoundry-amr" not in str(runtime.event("codex", dict(request, turn_id=None), home))
    assert "adaptive_model_routing" not in runtime.explain("Edita el audio del documental", project, "codex", home)
    nested = project / "nested"
    nested.mkdir()
    runtime_config.project_policy(home, nested, False, apply=True)
    assert "adaptive_model_routing" not in runtime.explain(request["prompt"], nested, "codex", home)


def test_switch_preserves_custom_registry_and_refuses_modified_agent(workspace, monkeypatch):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    models = model_registry.registry("codex")
    models["ADVANCED"]["model"] = "gpt-6.2-astra"
    adaptive.configure(home, project, "codex", "SHADOW", models, apply=True)
    adaptive.configure(home, project, "codex", "NATIVE", apply=True)
    folder = project / ".codex" / "agents"
    assert len(list(folder.iterdir())) == 5
    assert all(file["action"] == "unchanged"
               for file in adaptive.configure(home, project, "codex", "NATIVE", apply=True)["files"])
    file = folder / "agentfoundry-amr-architect.toml"
    original = file.read_bytes()
    assert tomllib.loads(original.decode())["model"] == "gpt-6.2-astra"
    file.write_bytes(original + b"\n# edited")
    with pytest.raises(ValueError, match="missing or changed"):
        adaptive.configure(home, project, "codex", "OFF", apply=True)
    assert file.read_bytes().endswith(b"# edited") and len(list(folder.iterdir())) == 5
    file.write_bytes(original)
    adaptive.configure(home, project, "codex", "SHADOW", apply=True)
    assert not folder.exists()
    assert adaptive.status(home, project, "codex")["registry"] == models


def test_refuses_foreign_declared_name_even_in_different_file(workspace, monkeypatch):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    path = project / ".codex" / "agents" / "custom.toml"
    path.parent.mkdir(parents=True)
    path.write_text('name = "agentfoundry-amr-reader"\n')
    with pytest.raises(ValueError, match="native agent name collision"):
        adaptive.configure(home, project, "codex", "NATIVE", apply=True)
    assert list(path.parent.iterdir()) == [path]


def test_apply_reverts_partial_write_and_resumes_interrupted_transition(workspace, monkeypatch):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    apply_settings = runtime_config._apply_settings

    def fail_worker(path, before, after):
        if "amr-worker" in path.name and after is not None:
            raise OSError("fixture write failure")
        apply_settings(path, before, after)

    with monkeypatch.context() as fixture:
        fixture.setattr(runtime_config, "_apply_settings", fail_worker)
        with pytest.raises(OSError, match="fixture write failure"):
            adaptive.configure(home, project, "claude", "NATIVE", apply=True)
    assert not (project / ".claude").exists()
    assert adaptive.status(home, project, "claude")["mode"] == "OFF"

    def interrupted_worker(path, before, after):
        if "amr-worker" in path.name and after is not None:
            raise KeyboardInterrupt
        apply_settings(path, before, after)

    with monkeypatch.context() as fixture:
        fixture.setattr(runtime_config, "_apply_settings", interrupted_worker)
        with pytest.raises(KeyboardInterrupt):
            adaptive.configure(home, project, "claude", "NATIVE", apply=True)
    assert adaptive.status(home, project, "claude")["pending_mode"] == "NATIVE"
    assert "adaptive_model_routing" not in runtime.explain("Review this code diff", project, "claude", home)
    adaptive.configure(home, project, "claude", "OFF", apply=True)
    assert adaptive.status(home, project, "claude")["pending_mode"] is None
    assert not (project / ".claude").exists()


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_observations_are_separate_replay_safe_and_private(workspace, monkeypatch, agent):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    adaptive.configure(home, project, agent, "NATIVE", apply=True)
    request = submit(project, agent)
    purpose = dict(request, agent_id="child-secret-id", agent_type="agentfoundry-amr-reviewer")
    session = request["session_id"]
    child = purpose["agent_id"]
    if agent == "claude":
        transcript = home / ".claude" / "projects" / "encoded" / session / "subagents" / f"agent-{child}.jsonl"
        assistant = {"type": "assistant", "sessionId": session, "message": {
            "id": "raw-message-id", "model": "claude-haiku-4-5", "usage": {
                "input_tokens": 2, "cache_read_input_tokens": 5, "cache_creation_input_tokens": 0, "output_tokens": 3},
            "content": "PRIVATE_FIXTURE_TEXT"}}
        lines = [assistant, assistant]
        model = "claude-haiku-4-5"
    else:
        transcript = home / ".codex" / "sessions" / "child.jsonl"
        lines = [{"type": "session_meta", "payload": {"id": child}},
                 {"type": "turn_context", "payload": {"model": "gpt-6-luna", "turn_id": request["turn_id"]}},
                 {"type": "event_msg", "payload": {"type": "token_count", "info": {
                     "total_token_usage": {"input_tokens": 7, "output_tokens": 3},
                     "last_token_usage": {"input_tokens": 99}}}}]
        model = "gpt-6-luna"
    transcript.parent.mkdir(parents=True)
    transcript.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    db = home / ".agentfoundry" / "metrics.sqlite"
    # Initialize historical accounting before the new hook runs.
    with telemetry.database(db) as conn:
        conn.executescript(telemetry.SCHEMA)
        conn.execute("INSERT INTO runs(agent, run_id, model, input_tokens) VALUES (?,?,?,?)",
                     (agent, "historical", model, 42))
    runtime.event(agent, request, home)
    start, stop = (dict(purpose, hook_event_name=event, agent_transcript_path=str(transcript),
                        last_assistant_message="PRIVATE_FIXTURE_TEXT") for event in runtime_config.ADAPTIVE_EVENTS)
    runtime.event(agent, start, home)
    invoked = adaptive_metrics.rows(db)["subagents"][0]
    assert invoked["invoked_ms"] is not None and invoked["stopped_ms"] is None
    runtime.event(agent, stop, home)
    once = adaptive_metrics.rows(db)
    runtime.event(agent, stop, home)
    runtime.event(agent, start, home)
    assert adaptive_metrics.rows(db) == once
    parent, observation = once["recommendations"][0], once["subagents"][0]
    assert observation["turn"] == (parent["turn"] if agent == "claude" else None)
    assert observation["session"] == parent["session"]
    assert (observation["model_observed"], observation["total_tokens"], observation["outcome"]) == (
        model, 10, "finished_responding")
    assert observation["duration_ms"] >= 0 and observation["child"] != child
    for private in (session, child, "raw-message-id", "PRIVATE_FIXTURE_TEXT", str(transcript)):
        assert private.encode() not in db.read_bytes()
    assert telemetry.summary(db, by="session")[0]["input_tokens"] == 42


def test_codex_child_scoped_hooks_use_fork_metadata_without_attributing_parent_usage(
        workspace, monkeypatch, capsys):
    project, home = workspace
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    monkeypatch.setattr("pathlib.Path.home", classmethod(lambda cls: home))
    adaptive.configure(home, project, "codex", "NATIVE", apply=True)
    parent = submit(project, turn="parent-turn")
    child, child_turn = "private-child", "child-turn"
    name = "agentfoundry-amr-reader"
    transcript = home / ".codex" / "sessions" / "child.jsonl"
    transcript.parent.mkdir(parents=True)

    def usage(count):
        return {"type": "event_msg", "payload": {"type": "token_count", "info": {
            "total_token_usage": {"input_tokens": count, "output_tokens": 2}}}}

    child_meta = {"id": child, "cwd": str(project), "source": {"subagent": {"thread_spawn": {
        "parent_thread_id": parent["session_id"], "agent_role": name}}}}
    lines = [{"type": "session_meta", "payload": child_meta},
             {"type": "session_meta", "payload": {"id": parent["session_id"]}},
             {"type": "turn_context", "payload": {"turn_id": parent["turn_id"], "model": "gpt-6.2-sol"}},
             usage(100),
             {"type": "event_msg", "payload": {"type": "task_started", "turn_id": child_turn}},
             {"type": "turn_context", "payload": {"turn_id": child_turn, "model": "gpt-6-luna"}},
             usage(8)]
    transcript.write_text("".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8")
    shared = dict(cwd=str(project), session_id=parent["session_id"], turn_id=child_turn, agent_id=child,
                  agent_type=name, model="gpt-6-luna", permission_mode="bypassPermissions")
    start = dict(shared, hook_event_name="SubagentStart", transcript_path=str(transcript))
    stop = dict(shared, hook_event_name="SubagentStop", transcript_path=None,
                agent_transcript_path=str(transcript), stop_hook_active=False,
                last_assistant_message="PRIVATE_FIXTURE_TEXT")

    def hook(payload):
        monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(json.dumps(payload).encode())))
        assert main(["runtime-hook", "codex"]) == 0
        capsys.readouterr()

    def rows():
        assert main(["telemetry", "adaptive", "--agent", "codex"]) == 0
        return json.loads(capsys.readouterr().out)

    hook(dict(parent, model="gpt-6.2-sol", permission_mode="bypassPermissions", transcript_path=None))
    hook(dict(start, session_id=child))
    assert rows()["subagents"] == []
    hook(start)
    started = rows()["subagents"][0]
    assert started["invoked_ms"] is not None and started["stopped_ms"] is None
    hook(stop)
    once = rows()
    hook(start)
    hook(stop)
    assert rows() == once
    observation = once["subagents"][0]
    assert len(once["recommendations"]) == len(once["subagents"]) == 1
    assert observation["session"] == once["recommendations"][0]["session"]
    assert observation["turn"] is None
    assert (observation["role"], observation["model_observed"], observation["total_tokens"],
            observation["outcome"]) == ("reader", "gpt-6-luna", 10, "finished_responding")
    db = home / ".agentfoundry" / "metrics.sqlite"
    for private in (child, child_turn, parent["session_id"], str(transcript), "PRIVATE_FIXTURE_TEXT"):
        assert private.encode() not in db.read_bytes()


def test_adaptive_hook_removal_preserves_auto_and_foreign_hooks(workspace):
    _, home = workspace
    launcher = home / "agentfoundry.exe"
    launcher.touch()
    path = home / ".claude" / "settings.json"
    path.parent.mkdir()
    foreign = {"matcher": "Other", "hooks": [{"type": "command", "command": "foreign"}]}
    path.write_text(json.dumps({"hooks": {"SubagentStop": [foreign]}, "model": "sonnet"}))
    runtime_config.configure(home, ("claude",), True, launcher, apply=True)
    original = json.loads(path.read_bytes())
    runtime_config.configure(home, ("claude",), True, launcher, apply=True, adaptive_events=True)
    assert runtime_config.status(home)["claude"]["adaptive_events"] is True
    runtime_config.configure(home, ("claude",), False, launcher, apply=True, adaptive_events=True)
    assert json.loads(path.read_bytes()) == original
    assert runtime_config.status(home)["claude"]["configured"] is True


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_capability_probe_uses_only_offline_commands(workspace, monkeypatch, agent):
    project, home = workspace
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-secret")
    monkeypatch.setattr(model_registry.native, "resolve_executable", lambda _: ("fixture.exe", "vscode"))
    outputs = {
        ("--version",): "0.173.0-alpha.4.1",
        ("features", "list"): "multi_agent stable true\nhooks stable true\n",
        ("debug", "models", "--bundled"): json.dumps({"models": [
            {"slug": "gpt-6-luna", "visibility": "list", "supported_reasoning_levels": [{"effort": "low"}]},
            {"slug": "gpt-6.2-sol", "visibility": "list",
             "supported_reasoning_levels": [{"effort": "medium"}, {"effort": "high"}]}]}),
        ("--help",): "--agents <json-or-file>",
    }
    seen = []

    def local(args, **kwargs):
        assert "OPENAI_API_KEY" not in kwargs["env"]
        assert kwargs["cwd"] != str(project)
        seen.append(tuple(args[1:]))
        return SimpleNamespace(stdout=outputs[seen[-1]])

    monkeypatch.setattr(model_registry.subprocess, "run", local)
    result = model_registry.probe(home, project, agent)
    assert result["account_availability"] == "unknown" and result["execution"] == "unverified"
    assert result["model_turn"] is False and result["executable_source"] == "vscode"
    assert seen == ([("--version",), ("features", "list"), ("debug", "models", "--bundled")]
                    if agent == "codex" else [("--version",), ("--help",)])
    model_registry.native_gate(home, project, agent, model_registry.registry(agent))
    bad = model_registry.registry(agent)
    bad["ECONOMY"]["model"] = "gpt-not-in-catalog" if agent == "codex" else "claude-not-configured"
    with pytest.raises(ValueError, match="No local or documented client evidence"):
        model_registry.native_gate(home, project, agent, bad)
