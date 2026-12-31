import sqlite3

import pytest

from agentfoundry import adaptive, context, runtime, runtime_config


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_direct_slice_and_evidence(tmp_path, monkeypatch, agent):
    for name in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(name, raising=False)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    launcher = tmp_path / "agentfoundry.exe"
    launcher.touch()
    runtime_config.configure(tmp_path, (agent,), True, launcher, apply=True)
    monkeypatch.setattr(adaptive, "native_gate", lambda *_: None)
    adaptive.configure(tmp_path, None, agent, "NATIVE", apply=True)
    prompt = "Implement an isolated feature in one file only"
    request = dict(cwd=str(repo), prompt=prompt, hook_event_name="UserPromptSubmit",
                   session_id="session", **{runtime.TURN_FIELDS[agent]: "turn"})
    result = runtime.explain(prompt, repo, agent, tmp_path)
    plan = result["adaptive_model_routing"]
    assert plan["execution"] == "unverified" and plan["delegation_limit"] == 0
    text = runtime.event(agent, request, tmp_path)["hookSpecificOutput"]["additionalContext"]
    assert result["route"]["checks"] in text and "prefer direct" in text
    assert plan["model"] in text and (not plan["effort"] or plan["effort"] in text)
    fallback = runtime.fallback(prompt, repo, agent, tmp_path)
    assert fallback["guidance"] + " " + fallback["model_guidance"] == text
    runtime.event(agent, request, tmp_path)
    with sqlite3.connect(tmp_path / ".agentfoundry/metrics.sqlite") as db:
        assert db.execute("SELECT profile, action, tier, model, effort, reason, r.verification, escalated "
                          "FROM runtime_turns r JOIN amr_recommendations USING(agent,session,turn,project)"
                          ).fetchall() == [("ENGINEERING", "direct", "STANDARD", plan["model"],
                                            plan["effort"], "single_file_direct", "L2", 0)]
        emissions, elapsed = db.execute("SELECT sum(emissions),sum(elapsed_us) FROM efficiency_v1 "
                          "WHERE mechanism='native'").fetchone()
        assert emissions == 2 and elapsed > 0
        assert db.execute("SELECT sum(emissions) FROM efficiency_v1 WHERE reason='repeat_unconfirmed'"
                          ).fetchone() == (1,)
    for other, action, tier in [
        ("Implement an isolated feature", "delegate", "STANDARD"),
        ("Implement an isolated feature not in one file only", "delegate", "STANDARD"),
        ("Implement an isolated security feature in one file only", "direct", "ADVANCED"),
        ("Map the monorepo", "delegate", "ECONOMY"),
        ("Audit production architecture", "delegate", "ADVANCED"),
        ("Implementa una funcionalidad aislada en un solo archivo", "direct", "STANDARD"),
    ]:
        info = runtime.explain(other, repo, agent, tmp_path)
        decision = info["adaptive_model_routing"]
        assert (decision["action"], decision["tier"]) == (action, tier)
        if tier == "ADVANCED":
            assert info["route"]["verification"] == "L4"


@pytest.mark.parametrize("level,scope,changed,hint", [
    ("L1", "focused", 0, "Start focused"), ("L2", "focused", 2, "interactions"),
    ("L2", "expanded", 0, "dependencies"), ("L3", "focused", 1, "dependencies"),
    ("L4", "focused", 0, "dependencies"),
])
def test_scope_never_caps_checks(level, scope, changed, hint):
    text = context.check_scope(dict(scope=scope, changed=changed), level)
    assert hint in text and "Expand as needed" in text and "Verify refs before reuse" in text

