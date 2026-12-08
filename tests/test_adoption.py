"""Verify adoption without overwriting project files."""
import json
from pathlib import Path

import pytest

from agentfoundry.project import LEGACY_ROUTING_BLOCK, initialize, project_status, rollback_project
from agentfoundry.registry import Registry
from agentfoundry.router import route
from agentfoundry.telemetry import collect, compare_runs, summary

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))


def test_reviewed_upstreams_are_pinned_and_skills_are_scoped():
    registry = Registry(ROOT)
    upstream = [entry for entry in registry.entries.values() if entry.origin != "agentfoundry"]
    assert len(upstream) == 30
    assert all(len(registry.upstream(entry.id)["revision"]) == 40 for entry in upstream)
    assert registry.get("frontend-design").compatibility == ["codex"]
    assert registry.get("emil-design-eng").compatibility == ["codex", "claude"]
    assert registry.get("playwright-interactive").activation == "blocked"


def test_init_dry_run_is_read_only_and_apply_is_idempotent(tmp_path):
    registry = Registry(ROOT)
    before = initialize(tmp_path, registry, apply=False)
    assert [path.name for path in tmp_path.iterdir()] == ["home"]
    assert before["instructions"]["AGENTS.md"] == "create"
    initialize(tmp_path, registry, apply=True)
    result = project_status(tmp_path, registry)
    assert result["instructions"]["codex_routing"] is True
    assert result["instructions"]["claude_import"] is True
    for agent in ("codex", "claude"):
        assert len(result["agents"][agent]["managed"]) >= 7
        assert result["agents"][agent]["discovery"] == "unverified"
    after = initialize(tmp_path, registry, apply=True)
    assert all(item["action"] == "unchanged" for items in after["agents"].values() for item in items)


def test_init_preserves_existing_agentfoundry_routing(tmp_path):
    instructions = tmp_path / "AGENTS.md"
    instructions.write_text(LEGACY_ROUTING_BLOCK)
    original = instructions.read_bytes()
    registry = Registry(ROOT)
    initialize(tmp_path, registry, apply=True)
    assert project_status(tmp_path, registry)["instructions"]["codex_routing"]
    assert instructions.read_bytes() == original


def test_init_preserves_existing_instructions_and_preflights_both_agents(tmp_path):
    agents = tmp_path / "AGENTS.md"
    claude = tmp_path / "CLAUDE.md"
    agents.write_text("Keep me")
    claude.write_text("Existing Claude rules")
    registry = Registry(ROOT)
    target = tmp_path / ".claude" / "skills" / "engineering-quality-gate"
    target.mkdir(parents=True)
    with pytest.raises(ValueError, match="No managed installation"):
        initialize(tmp_path, registry, apply=True)
    assert not (tmp_path / ".agents").exists()
    assert agents.read_text() == "Keep me"
    assert claude.read_text() == "Existing Claude rules"


def test_status_detects_modified_skill(tmp_path):
    registry = Registry(ROOT)
    initialize(tmp_path, registry, apply=True)
    path = tmp_path / ".claude" / "skills" / "engineering-quality-gate" / "SKILL.md"
    path.write_text("different")
    result = project_status(tmp_path, registry)["agents"]["claude"]
    assert "engineering-quality-gate" in result["drifted"]
    assert "engineering-quality-gate" not in result["managed"]


@pytest.mark.parametrize("profile", ["DESIGN", "ENGINEERING"])
def test_onboarding_preserves_rules_and_rolls_back(tmp_path, profile):
    originals = {"AGENTS.md": b"# Existing\r\nKeep rules.\r\n", "CLAUDE.md": b"# Local rules\n"}
    for name, contents in originals.items():
        (tmp_path / name).write_bytes(contents)
    registry = Registry(ROOT)
    preview = initialize(tmp_path, registry, apply=False, profile=profile)
    assert set(preview["instructions"].values()) == {"append"}
    initialize(tmp_path, registry, apply=True, profile=profile)
    initialize(tmp_path, registry, apply=True, profile=profile)
    assert project_status(tmp_path, registry)["profile"] == profile
    assert (tmp_path / "CLAUDE.md").read_bytes().count(b"@AGENTS.md") == 1
    assert (tmp_path / "AGENTS.md").read_bytes().startswith(originals["AGENTS.md"])
    assert route("general", "medium", "low", "codex", preference=profile)["profile"] == profile
    assert route("general", "low", "high", "codex", preference=profile)["verification"] == "L4"
    rollback_project(tmp_path, registry, apply=True)
    for name, contents in originals.items():
        assert (tmp_path / name).read_bytes() == contents


def test_rollback_protects_changed_instructions(tmp_path):
    registry = Registry(ROOT)
    initialize(tmp_path, registry, apply=True)
    rules = tmp_path / "AGENTS.md"
    rules.write_bytes(rules.read_bytes() + b"New owner change\n")
    with pytest.raises(ValueError, match="changed"):
        rollback_project(tmp_path, registry, apply=True)
    assert rules.read_bytes().endswith(b"New owner change\n")


def test_session_views_and_comparison(tmp_path):
    root = tmp_path / "logs"
    root.mkdir()
    for index in (1, 2):
        events = [
            {"type": "session_meta", "payload": {"id": f"secret-original-id-{index}"}},
            {"type": "turn_context", "payload": {"model": "gpt-fixture"}},
            {"type": "event_msg", "payload": {"type": "token_count", "info": {
                "total_token_usage": {"input_tokens": index * 10, "output_tokens": index}
            }}},
        ]
        (root / f"run-{index}.jsonl").write_text("\n".join(map(json.dumps, events)), encoding="utf-8")
    db = tmp_path / "local.sqlite"
    assert collect(db, "codex", root) == 2
    assert summary(db, by="agent")[0]["runs"] == 2
    assert summary(db, by="model")[0]["input_tokens"] == 30
    first, second = sorted(summary(db, by="session", agent="codex"), key=lambda row: row["input_tokens"])
    assert summary(db, by="session", agent="claude") == []
    delta = compare_runs(db, first["run_id"], second["run_id"])["delta"]
    assert delta["input_tokens"] == 10
    assert delta["cached_input_tokens"] is None
    assert b"secret-original-id" not in db.read_bytes()
