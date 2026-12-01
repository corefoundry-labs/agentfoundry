from pathlib import Path

from agentfoundry.guardian import Guardian
from agentfoundry.project import initialize, project_status, promotion_plan
from agentfoundry.registry import Registry
from agentfoundry.router import route

ROOT = Path(__file__).resolve().parents[1]
SKILL = "engineering-quality-gate"


def test_inherited_skill_is_not_copied(tmp_path, monkeypatch):
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    registry = Registry(ROOT)
    Guardian(registry, home, "codex", "global").install(SKILL, apply=True)
    result = initialize(project, registry, apply=True)
    assert SKILL in result["inherited"]["codex"]
    assert not (project / ".agents" / "skills" / SKILL).exists()
    assert SKILL in project_status(project, registry)["agents"]["codex"]["inherited"]


def test_promotion_keeps_foreign_collision_and_continues(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    path = tmp_path / ".agents" / "skills" / SKILL
    path.mkdir(parents=True)
    (path / "SKILL.md").write_text("foreign", encoding="utf-8")
    rows = promotion_plan(Registry(ROOT))["codex"]
    assert next(row for row in rows if row["id"] == SKILL)["action"] == "blocked"
    assert any(row["action"] == "install" for row in rows)
    assert (path / "SKILL.md").read_text() == "foreign"


def test_router_only_loads_registry_when_a_skill_is_needed(monkeypatch):
    def unexpected():
        raise AssertionError("light route should not open the catalog")
    monkeypatch.setattr("agentfoundry.router.Registry", unexpected)
    assert route("general", "low", "low", "codex", trivial=True)["skills"] == []


def test_medium_route_uses_quality_gate_without_extra_efficiency_skill():
    report = route("bug", "medium", "low", "codex")
    assert report["skills"] == [SKILL]
    assert report["verification"] == "L2"
    assert route("bug", "medium", "high", "codex")["verification"] == "L4"


def test_review_and_simplification_use_scoped_adaptations():
    assert "ce-code-review" in route("review", "medium", "low", "codex")["skills"]
    assert "ce-simplify-code" in route("simplify", "medium", "low", "claude")["skills"]
    assert route("review", "medium", "high", "claude")["verification"] == "L4"
