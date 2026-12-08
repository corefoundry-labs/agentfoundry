"""Regression coverage for trust boundaries and measurement semantics."""
import json
from pathlib import Path

import pytest

from agentfoundry.guardian import Guardian, snapshot
from agentfoundry.registry import Registry
from agentfoundry.router import route
from agentfoundry.telemetry import collect, summary
from agentfoundry.harness import compare

ROOT = Path(__file__).resolve().parents[1]


def test_catalog():
    registry = Registry(ROOT)
    assert len(registry.entries) == 37
    assert len([entry for entry in registry.entries.values() if entry.origin == "agentfoundry"]) == 7
    assert not registry.audit()
    for name, license_id in (("ponytail", "MIT"), ("caveman", "Apache-2.0")):
        entry = registry.get(name)
        source = registry.upstream(name)
        assert (entry.revision, entry.license, entry.activation) == (source["revision"], license_id, "on-demand")
        assert entry.repository == source["repository"]
        assert not entry.dependencies
        assert not registry.checked_source(name).executable


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_managed_lifecycle(tmp_path, agent):
    guardian = Guardian(Registry(ROOT), tmp_path, agent)
    identifier = "engineering-quality-gate"
    assert guardian.install(identifier, apply=False)["action"] == "install"
    assert not guardian.skills.exists()
    guardian.install(identifier, apply=True)
    assert guardian.install(identifier, apply=True)["action"] == "unchanged"
    result = guardian.uninstall(identifier, apply=True)
    assert not (guardian.skills / identifier).exists()
    guardian.restore(result["transaction"], apply=True)
    assert (guardian.skills / identifier / "SKILL.md").exists()


def test_unmanaged_and_traversal(tmp_path):
    guardian = Guardian(Registry(ROOT), tmp_path, "codex")
    with pytest.raises(ValueError):
        guardian.install("../outside", apply=True)
    target = guardian.skills / "engineering-quality-gate"
    target.mkdir(parents=True)
    (target / "SKILL.md").write_text("mine")
    with pytest.raises(ValueError):
        guardian.install(target.name, apply=True)
    with pytest.raises(ValueError):
        guardian.uninstall(target.name, apply=True)
    assert (target / "SKILL.md").read_text() == "mine"


def test_snapshot_rejects_script_and_report(tmp_path):
    (tmp_path / "SKILL.md").write_text("---\nname: demo\ndescription: Demonstration\n---\n")
    (tmp_path / "hook.ps1").write_text("echo example")
    assert snapshot(tmp_path).executable == ("hook.ps1",)


def test_snapshot_refuses_potential_secrets(tmp_path):
    (tmp_path / ".env").write_text("SYNTHETIC=fixture")
    with pytest.raises(ValueError, match="credential artifact"):
        snapshot(tmp_path)


def test_route_enforces_risk_and_compatibility():
    assert route("bug", "low", "low", "codex", trivial=True)["skills"] == []
    high = route("design", "low", "high", "claude", trivial=True)
    assert high["profile"] == "DEEP_AUDIT" and high["verification"] == "L4"
    assert "engineering-quality-gate" in high["skills"]
    assert "corefoundry-design-system" not in high["skills"]
    foundry = route("design", "medium", "low", "claude", design_system="corefoundry")
    assert "corefoundry-design-system" in foundry["skills"]


def test_telemetry_is_private_and_idempotent(tmp_path):
    logs = ROOT / "tests" / "fixtures" / "telemetry"
    database = tmp_path / "test.sqlite"
    for _ in range(2):
        assert collect(database, "codex", logs / "codex") == 1
        assert collect(database, "claude", logs / "claude") == 1
    data = {row["agent"]: row for row in summary(database)}
    assert data["codex"]["input_tokens"] == 26
    assert data["codex"]["reasoning_tokens"] == 5
    assert data["codex"]["duration_ms"] == 125
    assert data["codex"]["tool_calls"] == 1
    assert data["claude"]["input_tokens"] == 30
    assert data["claude"]["cached_input_tokens"] == 8
    assert data["claude"]["cache_creation_input_tokens"] == 2
    assert data["claude"]["output_tokens"] == 9
    assert data["claude"]["reasoning_tokens"] is None
    assert data["claude"]["tool_calls"] == 1
    assert b"SECRET_SENTINEL" not in database.read_bytes()


def test_compare():
    path = ROOT / "tests" / "fixtures" / "benchmark.json"
    result = compare(json.loads(path.read_text()))
    assert result["delta"]["tokens"] == -100
    assert result["delta"]["originality"] is None
    assert result["cases"] == 1
