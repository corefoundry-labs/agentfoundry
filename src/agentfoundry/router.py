"""Deterministic local routing from task characteristics to approved skills."""
from collections.abc import Callable

from .adapters import AGENTS
from .registry import Registry

PROFILES = ("LIGHT", "ENGINEERING", "DESIGN", "DEEP_AUDIT")
TASKS = ("general", "code", "bug", "design", "audit", "handoff", "review", "simplify")
TASK_SKILLS = {"review": "ce-code-review", "simplify": "ce-simplify-code"}
LEVELS = ("low", "medium", "high")
EFFICIENCY_SKILL = "token-efficient-engineering"

VERIFICATION = {
    "L0": "Check output against the request.",
    "L1": "Run a relevant check or state the blocker.",
    "L2": "Test the changed path and normal entry point.",
    "L3": "Test the changed path, integration and regressions.",
    "L4": "Run the suite and negative/security checks. Report gaps.",
}

PROFILE_SKILLS = {
    "LIGHT": (),
    "ENGINEERING": (EFFICIENCY_SKILL, "engineering-quality-gate"),
    "DESIGN": ("product-design-identity", "anti-generic-ui-review"),
    "DEEP_AUDIT": ("engineering-quality-gate",),
}


def profile_skills(profile: str) -> list[str]:
    if profile not in PROFILE_SKILLS:
        raise ValueError(f"Unknown profile: {profile}")
    return list(PROFILE_SKILLS[profile])


def _resolve_skills(selected: list[str], agent: str, requested: str | None,
                    load_registry: Callable[[], Registry]) -> tuple[list[str], dict[str, str], list[str]]:
    if not selected:
        return [], {}, []
    try:
        catalog = load_registry()
    except (ValueError, OSError, RecursionError):
        warning = "Skill catalog unavailable."
        return [], dict.fromkeys(selected, warning), [warning]

    resolved: dict[str, None] = {}
    discarded: dict[str, str] = {}

    def resolve(identifier: str, batch: dict[str, None], pending: set[str]) -> str | None:
        if identifier in resolved or identifier in batch:
            return None
        if identifier in discarded:
            return discarded[identifier]
        if identifier in pending:
            return "Dependency cycle"

        try:
            entry = catalog.get(identifier)
        except ValueError:
            reason = "Missing skill in catalog"
        else:
            if entry.status != "approved":
                reason = "Unapproved skill"
            elif agent not in entry.compatibility:
                reason = f"Incompatible with {agent}"
            elif entry.activation == "manual" and identifier != requested:
                reason = "Manual activation requires an explicit request for this skill"
            elif entry.activation not in {"manual", "on-demand"}:
                reason = "Activation blocked"
            else:
                next_pending = pending | {identifier}
                for dependency in entry.dependencies:
                    failure = resolve(dependency, batch, next_pending)
                    if failure is not None:
                        reason = f"Unresolved dependency {dependency}: {failure}"
                        break
                else:
                    batch[identifier] = None
                    return None
        discarded[identifier] = reason
        return reason

    for identifier in selected:
        batch: dict[str, None] = {}
        # Commit the dependency order only when the whole requirement resolves.
        if resolve(identifier, batch, set()) is None:
            resolved.update(batch)
    return list(resolved), discarded, []


def route(task: str, complexity: str, risk: str, agent: str, *, trivial: bool = False,
          registry: Registry | None = None, design_system: str | None = None,
          preference: str | None = None, load_registry: Callable[[], Registry] | None = None,
          engineering_efficiency: bool = False, intent: str | None = None,
          focus: str | None = None, single_file: bool = False) -> dict:
    if task not in TASKS or complexity not in LEVELS or risk not in LEVELS or agent not in AGENTS:
        raise ValueError("Invalid routing inputs")
    if design_system not in {None, "corefoundry"}:
        raise ValueError("Invalid design system")
    if preference not in (None, *PROFILES):
        raise ValueError("Unknown project profile")

    requested = TASK_SKILLS.get(task)
    if risk == "high" or task == "audit" or preference == "DEEP_AUDIT" or focus in {
        "insecure-defaults", "sharp-edges",
    }:
        profile, level = "DEEP_AUDIT", "L4"
    elif trivial and complexity == risk == "low" and requested is None:
        profile, level = "LIGHT", "L0"
    elif task == "design":
        profile, level = "DESIGN", "L2"
    elif task == "general" and preference in {"ENGINEERING", "DESIGN"}:
        profile, level = preference, "L2"
    elif task == "general" and preference == "LIGHT" and risk == "low":
        profile, level = "LIGHT", "L1" if complexity == "low" else "L2"
    elif task != "general" or risk == "medium" or complexity != "low":
        profile, level = "ENGINEERING", "L2"
    else:
        profile, level = "LIGHT", "L1"

    if level != "L4" and (complexity == "high" or risk == "medium"):
        level = "L3"

    selected = profile_skills(profile)
    skip_efficiency = complexity != "high" and EFFICIENCY_SKILL in selected
    if skip_efficiency:
        selected = [identifier for identifier in selected if identifier != EFFICIENCY_SKILL]
    if profile == "DEEP_AUDIT" and task == "design":
        selected += profile_skills("DESIGN")
    if design_system == "corefoundry" and "anti-generic-ui-review" in selected:
        selected.insert(selected.index("anti-generic-ui-review"), "corefoundry-design-system")
    if profile != "LIGHT" and task == "handoff":
        selected.append("multi-agent-handoff")
    if requested:
        selected.append(requested)
    if profile != "LIGHT":
        if task == "bug" and agent == "claude":
            selected.append("systematic-debugging")
        if task == "review" and focus is None:
            selected.append("differential-review")
        if focus == "property-based-testing":
            selected.append("security-and-hardening")
        if focus:
            selected.append(focus)
        elif engineering_efficiency and profile == "ENGINEERING" and risk == "low":
            if intent == "feature development":
                selected.append("incremental-implementation")
            selected.extend(("ponytail", "caveman"))

    def catalog() -> Registry:
        if registry is not None:
            return registry
        return (load_registry or Registry)()

    skipped = []
    redundant = []
    # The optional slicing guide targets multi-file work. Keep dependency resolution authoritative.
    if single_file and complexity != "high" and "incremental-implementation" in selected and not focus:
        selected.remove("incremental-implementation")
        redundant.append("incremental-implementation")
    skills, discarded, warnings = _resolve_skills(selected, agent, requested, catalog)
    for identifier in redundant:
        if identifier not in skills and identifier not in discarded:
            skipped.append({"id": identifier, "redundant": True,
                            "reason": "Multi-file guidance outside single-file scope"})
    if skip_efficiency and EFFICIENCY_SKILL not in skills and EFFICIENCY_SKILL not in discarded:
        skipped.append({"id": EFFICIENCY_SKILL, "reason": "Optional skill requires high complexity"})

    return {
        "profile": profile, "verification": level, "checks": VERIFICATION[level],
        "skills": skills, "security_floor": "Keep mandatory controls.",
        "degraded": bool(discarded), "skipped": skipped, "warnings": warnings,
        "discarded": [{"id": identifier, "reason": reason} for identifier, reason in discarded.items()],
    }
