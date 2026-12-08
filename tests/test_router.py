"""Exercise routing policy, dependency resolution, and project receipt failures."""
import json
from dataclasses import replace
from itertools import product

import pytest

from agentfoundry import router
from agentfoundry.cli import main
from agentfoundry.registry import Registry
from agentfoundry.router import LEVELS, PROFILES, TASKS, route

QUALITY = "engineering-quality-gate"
EFFICIENCY = "token-efficient-engineering"
REVIEW = "ce-code-review"
SIMPLIFY = "ce-simplify-code"
VERIFICATION_FLOORS = {"low": 0, "medium": 2, "high": 3}
RISK_FLOORS = {"low": 0, "medium": 3, "high": 4}


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_routing_matrix(agent):
    registry = Registry()
    cases = product(TASKS, LEVELS, LEVELS, (False, True), (None, *PROFILES), (None, "corefoundry"))
    for task, complexity, risk, trivial, preference, design_system in cases:
        inputs = (task, complexity, risk, agent)
        options = dict(trivial=trivial, preference=preference, design_system=design_system, registry=registry)
        result = route(*inputs, **options)
        case = (inputs, trivial, preference, design_system, result)
        assert result == route(*inputs, **options), case
        level = int(result["verification"][1:])
        assert level >= max(VERIFICATION_FLOORS[complexity], RISK_FLOORS[risk]), case
        if task == "audit" or risk == "high" or preference == "DEEP_AUDIT":
            assert (result["profile"], level) == ("DEEP_AUDIT", 4), case
        elif trivial and complexity == risk == "low" and task not in {"review", "simplify"}:
            assert (result["profile"], level, result["skills"]) == ("LIGHT", 0, []), case
        if task in {"review", "simplify"}:
            assert (REVIEW if task == "review" else SIMPLIFY) in result["skills"], case
            assert level >= 2, case
        assert len(result["skills"]) == len(set(result["skills"])), case
        assert result["degraded"] is False, case
        for index, identifier in enumerate(result["skills"]):
            entry = registry.get(identifier)
            assert entry.status == "approved" and agent in entry.compatibility, case
            assert set(entry.dependencies) <= set(result["skills"][:index]), case
            if entry.activation == "manual":
                assert (task, identifier) in {("review", REVIEW), ("simplify", SIMPLIFY)}, case


def test_engineering_profile_can_omit_efficiency_skill(monkeypatch):
    monkeypatch.setitem(router.PROFILE_SKILLS, "ENGINEERING", (QUALITY,))
    report = route("code", "medium", "low", "codex")
    assert report["skills"] == [QUALITY]
    assert not report["degraded"]


def test_optional_skill_is_reported_without_degrading():
    report = route("code", "medium", "low", "codex")
    assert report["skills"] == [QUALITY]
    assert report["discarded"] == []
    assert report["skipped"] == [{"id": EFFICIENCY, "reason": "Optional skill requires high complexity"}]
    assert not report["degraded"]


def test_selected_efficiency_skill_failure_degrades_high_complexity_route():
    registry = Registry()
    del registry.entries[EFFICIENCY]
    report = route("code", "high", "low", "codex", registry=registry)
    assert report["verification"] == "L3"
    assert report["skills"] == [QUALITY]
    assert report["degraded"]
    assert report["skipped"] == []
    assert report["discarded"] == [{"id": EFFICIENCY, "reason": "Missing skill in catalog"}]


def test_manual_dependency_requires_task_authorization():
    registry = Registry()
    registry.entries[QUALITY] = replace(registry.get(QUALITY), dependencies=[EFFICIENCY, REVIEW])
    registry._validate_graph()

    report = route("code", "medium", "low", "codex", registry=registry)
    assert report["skills"] == []
    assert report["degraded"]
    reasons = {item["id"]: item["reason"] for item in report["discarded"]}
    assert "manual" in reasons[REVIEW].lower()
    assert REVIEW in reasons[QUALITY]

    report = route("review", "medium", "low", "codex", registry=registry)
    assert report["skills"] == [EFFICIENCY, REVIEW, QUALITY, "differential-review"]
    assert report["discarded"] == []
    assert not report["degraded"]


def test_unrelated_upstream_skill_cannot_be_promoted_to_automatic_selection():
    registry = Registry()
    for entry in (registry.get(REVIEW), replace(registry.get("ponytail"), repository="https://github.com/other/ponytail")):
        with pytest.raises(ValueError, match="lacks immutable review evidence"):
            registry._validate(replace(entry, activation="on-demand"))


@pytest.mark.parametrize("problem", ["missing", "incompatible", "unapproved", "cycle"])
def test_unresolved_transitive_dependency_degrades_route(problem):
    registry = Registry()
    registry.entries[QUALITY] = replace(registry.get(QUALITY), dependencies=[EFFICIENCY])
    registry.entries[EFFICIENCY] = replace(registry.get(EFFICIENCY), dependencies=[SIMPLIFY])
    dependency = registry.get(SIMPLIFY)
    if problem == "missing":
        del registry.entries[SIMPLIFY]
    elif problem == "incompatible":
        registry.entries[SIMPLIFY] = replace(dependency, activation="on-demand", compatibility=["claude"])
    elif problem == "unapproved":
        registry.entries[SIMPLIFY] = replace(dependency, status="candidate", activation="blocked")
    else:
        registry.entries[SIMPLIFY] = replace(dependency, activation="on-demand", dependencies=[QUALITY])

    report = route("code", "medium", "medium", "codex", registry=registry)
    assert report["verification"] == "L3"
    assert report["degraded"] and report["skills"] == []
    reasons = {item["id"]: item["reason"] for item in report["discarded"]}
    assert problem in reasons[SIMPLIFY].lower()
    assert EFFICIENCY in reasons[QUALITY]


def test_missing_explicit_skill_preserves_verification_and_other_skills():
    registry = Registry()
    del registry.entries[SIMPLIFY]
    report = route("simplify", "low", "low", "codex", trivial=True, registry=registry)
    assert report["verification"] == "L2"
    assert report["skills"] == [QUALITY]
    assert report["degraded"]
    assert any(item["id"] == SIMPLIFY for item in report["discarded"])


def test_unreadable_catalog_preserves_required_verification(monkeypatch):
    def broken_catalog():
        raise ValueError("Cycle or missing dependency")

    monkeypatch.setattr("agentfoundry.router.Registry", broken_catalog)
    report = route("audit", "low", "low", "codex")
    assert (report["profile"], report["verification"], report["skills"]) == ("DEEP_AUDIT", "L4", [])
    assert report["degraded"]
    assert any(item["id"] == QUALITY and "catalog" in item["reason"].lower() for item in report["discarded"])
    assert report["warnings"] == ["Skill catalog unavailable."]


@pytest.fixture
def project_receipt(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    receipt = tmp_path / ".agentfoundry" / "project.json"
    receipt.parent.mkdir()
    monkeypatch.chdir(tmp_path)
    return receipt


def test_cli_honors_deep_audit_preference_with_trivial(project_receipt, capsys):
    project_receipt.write_text(
        json.dumps(dict(schema=1, profile="DEEP_AUDIT", instructions={}, skills={"codex": {}, "claude": {}})),
        encoding="utf-8",
    )
    assert main(["route", "general", "--agent", "codex", "--complexity", "low", "--trivial"]) == 0
    output = capsys.readouterr()
    assert output.err == ""
    assert json.loads(output.out)["verification"] == "L4"


@pytest.mark.parametrize("kind", ["invalid-json", "missing-profile", "bad-schema", "bad-skill-digest"])
def test_invalid_project_receipt_warns_on_route_and_blocks_mutations(project_receipt, capsys, kind):
    receipt = dict(schema=1, profile=None, instructions={}, skills={"codex": {}, "claude": {}})
    if kind == "missing-profile":
        del receipt["profile"]
    elif kind == "bad-schema":
        receipt["schema"] = True
    elif kind == "bad-skill-digest":
        receipt["skills"]["codex"][QUALITY] = "invalid"
    original = b"{" if kind == "invalid-json" else json.dumps(receipt).encode()
    project_receipt.write_bytes(original)

    for task, options, expected_level in (
        ("audit", ["--trivial"], "L4"),
        ("review", ["--risk", "high"], "L4"),
        ("general", ["--complexity", "low", "--trivial"], "L1"),
    ):
        assert main(["route", task, "--agent", "codex", *options]) == 0
        output = capsys.readouterr()
        assert "warning" in output.err.lower()
        assert json.loads(output.out)["verification"] == expected_level

    for command in (
        ["init"], ["init", "--rollback"],
        ["skills", "install", QUALITY, "--agent", "codex"],
    ):
        assert main([*command, "--apply", "--yes"]) == 1
        assert capsys.readouterr().err.startswith("agentfoundry: ")
    assert project_receipt.read_bytes() == original
    assert not (project_receipt.parents[1] / "AGENTS.md").exists()
    assert not (project_receipt.parents[1] / ".agents").exists()
