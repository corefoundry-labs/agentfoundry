"""Adopt AgentFoundry with scoped plans and reversible instruction changes."""
import hashlib
import os
import stat
import tempfile
import uuid
from pathlib import Path

from .adapters import AGENTS, discovery_dirs
from .filesystem import move_exclusive, read_regular, safe_path, snapshot, validate_id
from .guardian import Guardian, metadata, present, store
from .registry import HEX, Registry
from .router import PROFILES

ROUTING_MARKER = "<!-- agentfoundry:project-routing -->"
ROUTING_BLOCK = """<!-- agentfoundry:project-routing -->
Use the native AgentFoundry AUTO guidance when the client provides it. Load each relevant
recommended skill through the client. If guidance is unavailable, use the project
instructions and apply all safety and verification requirements.
"""
LEGACY_ROUTING_BLOCK = """<!-- agentfoundry:project-routing -->
For substantive work or review, run `agentfoundry route TASK --agent CLIENT --complexity LEVEL --risk LEVEL` once.
Use task and client names from the CLI, and low/medium/high levels. Load each relevant recommended skill once.
Skip routing for routine low-risk requests. If routing is unavailable, apply project checks and all safety controls.
"""
INSTRUCTIONS = {
    "AGENTS.md": "# Project instructions\n\n" + ROUTING_BLOCK,
    "CLAUDE.md": "@AGENTS.md\n",
}


def _instructions(root: Path) -> dict[str, str | None]:
    result = {}
    for filename in INSTRUCTIONS:
        path = safe_path(root / filename, allow_missing=True)
        result[filename] = read_regular(path).decode("utf-8-sig") if present(path) else None
    return result


def _routed(text: str | None) -> bool:
    normalized = (text or "").replace("\r\n", "\n")
    return any(block.strip() in normalized for block in (ROUTING_BLOCK, LEGACY_ROUTING_BLOCK))


def _includes_canonical(text: str | None) -> bool:
    return bool(text and any(line.strip() in {"@AGENTS.md", "@./AGENTS.md"} for line in text.splitlines()))


def _receipt_path(root: Path) -> Path:
    return safe_path(root / ".agentfoundry" / "project.json", allow_missing=True)


def _receipt(root: Path) -> dict | None:
    path = _receipt_path(root)
    if not present(path):
        return None
    record = metadata(path)
    if not {"schema", "profile", "instructions", "skills"} <= record.keys():
        raise ValueError("Incomplete AgentFoundry project receipt")
    schema, profile = record["schema"], record["profile"]
    instructions, skills = record["instructions"], record["skills"]
    if (type(schema) is not int or schema != 1 or profile not in (None, *PROFILES)
            or not isinstance(instructions, dict) or instructions.keys() - INSTRUCTIONS.keys()
            or not isinstance(skills, dict) or skills.keys() != set(AGENTS)):
        raise ValueError("Invalid AgentFoundry project receipt")
    for agent_skills in skills.values():
        if not isinstance(agent_skills, dict):
            raise ValueError("Invalid AgentFoundry skills in project receipt")
        for identifier, digest in agent_skills.items():
            validate_id(identifier)
            if not isinstance(digest, str) or not HEX.fullmatch(digest):
                raise ValueError("Invalid AgentFoundry skill digest in project receipt")
    for change in instructions.values():
        if (not isinstance(change, dict) or set(change) != {"before", "after", "size"}
                or not isinstance(change["after"], str) or not HEX.fullmatch(change["after"])
                or change["before"] is not None and (
                    not isinstance(change["before"], str) or not HEX.fullmatch(change["before"]))
                or type(change["size"]) is not int or change["size"] < 0):
            raise ValueError("Invalid AgentFoundry instruction receipt")
    return record


def project_profile(root: Path | None) -> str | None:
    record = _receipt(root) if root is not None else None
    return record["profile"] if record else None


def _digest(data: bytes | None) -> str | None:
    return hashlib.sha256(data).hexdigest() if data is not None else None


def _read_optional(path: Path) -> bytes | None:
    safe_path(path, allow_missing=True)
    return read_regular(path) if present(path) else None


def _write_instruction(path: Path, before: bytes | None, updated: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".agentfoundry-", delete=False) as stream:
        temporary = Path(stream.name)
        stream.write(updated)
        stream.flush()
        os.fsync(stream.fileno())
    try:
        if _read_optional(path) != before:
            raise ValueError(f"{path.name} changed since preflight")
        if before is None:
            move_exclusive(temporary, path)
        else:
            temporary.chmod(stat.S_IMODE(path.stat().st_mode))
            os.replace(temporary, path)
    finally:
        if present(temporary):
            temporary.unlink()


def selected(catalog: Registry, agent: str) -> list[str]:
    return [entry.id for entry in catalog.entries.values()
            if entry.status == "approved" and agent in entry.compatibility]


def global_matches(catalog: Registry, agent: str) -> dict[str, Path]:
    matches = {}
    names = selected(catalog, agent)
    for base in discovery_dirs(Path.home(), agent, "global"):
        for identifier in names:
            location = base / identifier
            try:
                if present(location):
                    source = snapshot(location)
                    if not source.executable and source.digest == catalog.get(identifier).sha256:
                        matches[identifier] = location
            except (OSError, ValueError):
                continue
    return matches


def promotion_plan(catalog: Registry) -> dict:
    plans = {}
    for agent in AGENTS:
        guardian = Guardian(catalog, Path.home(), agent, "global")
        matches = global_matches(catalog, agent)
        plans[agent] = rows = []
        for identifier in selected(catalog, agent):
            if identifier in matches:
                rows.append({"id": identifier, "action": "reuse", "target": str(matches[identifier])})
                continue
            try:
                for base in discovery_dirs(Path.home(), agent, "global"):
                    if base != guardian.skills and present(base / identifier):
                        raise ValueError("An alternate native path already has this skill")
                rows.extend(guardian.sync([identifier], apply=False))
            except (OSError, ValueError) as exc:
                rows.append({"id": identifier, "action": "blocked", "reason": str(exc)})
    return plans


def initialize(root: Path, catalog: Registry, *, apply: bool, profile: str | None = None) -> dict:
    guardians = {agent: Guardian(catalog, root, agent) for agent in AGENTS}
    contents = _instructions(root)
    existing = _receipt(root)
    if profile is not None and profile not in PROFILES:
        raise ValueError("Unknown project profile")
    if existing and profile is not None and profile != existing["profile"]:
        raise ValueError("Rollback this onboarding before selecting a different profile")
    if not _routed(contents["AGENTS.md"]) and ROUTING_MARKER in (contents["AGENTS.md"] or ""):
        raise ValueError("Existing AgentFoundry routing block differs; review AGENTS.md before onboarding")
    inherited = {agent: sorted(global_matches(catalog, agent)) for agent in AGENTS}
    names = {agent: [name for name in selected(catalog, agent)
                     if name not in inherited[agent] or present(guardians[agent].skills / name)] for agent in AGENTS}
    plan = {agent: target.sync(names[agent], apply=False) for agent, target in guardians.items()}
    actions = {}
    for name, valid in (("AGENTS.md", _routed(contents["AGENTS.md"])),
                        ("CLAUDE.md", _includes_canonical(contents["CLAUDE.md"]))):
        actions[name] = "create" if contents[name] is None else "keep" if valid else "append"
    changes = {}
    for name, action in actions.items():
        if action == "keep":
            continue
        path = root / name
        before = _read_optional(path)
        block = INSTRUCTIONS[name] if before is None else ROUTING_BLOCK if name == "AGENTS.md" else "@AGENTS.md\n"
        sep = b"\r\n" if before and b"\r\n" in before else b"\n"
        body = block.encode().replace(b"\n", sep)
        updated = body if before is None else before + sep * 2 + body
        changes[name] = (before, updated)
    receipt = {
        "schema": 1, "profile": profile,
        "instructions": {name: {"before": _digest(before), "after": _digest(updated), "size": len(before or b"")}
                         for name, (before, updated) in changes.items()},
        "skills": {agent: {item["id"]: catalog.get(item["id"]).sha256 for item in plan[agent]
                           if item["action"] == "install"} for agent in AGENTS},
    }
    if existing:
        for name, (before, updated) in changes.items():
            planned = existing["instructions"].get(name, {})
            if (_digest(before), _digest(updated)) != (planned.get("before"), planned.get("after")):
                raise ValueError(f"{name} no longer matches the onboarding plan")
        for agent, skills in receipt["skills"].items():
            if any(existing["skills"][agent].get(name) != digest for name, digest in skills.items()):
                raise ValueError("Approved skills changed since onboarding; rollback before reinitializing")
    if apply:
        if not existing:
            receipt_path = _receipt_path(root)
            receipt_path.parent.mkdir(exist_ok=True)
            store(receipt_path, receipt)
        for name, (before, updated) in changes.items():
            _write_instruction(root / name, before, updated)
        for agent, target in guardians.items():
            if receipt["skills"][agent]:
                target.sync(names[agent], apply=True)
    return {"project": str(root), "profile": (existing or receipt)["profile"], "instructions": actions,
            "agents": plan, "inherited": inherited}


def rollback_project(root: Path, catalog: Registry, *, apply: bool) -> dict:
    guardians = {agent: Guardian(catalog, root, agent) for agent in AGENTS}
    record = _receipt(root)
    if record is None:
        raise ValueError("No AgentFoundry onboarding receipt for this project")
    instructions = {}
    for name, change in record["instructions"].items():
        path = root / name
        current = _read_optional(path)
        if _digest(current) == change["before"]:
            continue
        if current is None or _digest(current) != change["after"]:
            raise ValueError(f"{name} changed after onboarding; preserve those edits before rollback")
        before = None if change["before"] is None else current[:change["size"]]
        if _digest(before) != change["before"]:
            raise ValueError(f"Invalid onboarding receipt for {name}")
        instructions[name] = (current, before)
    skills = {}
    for agent, guardian in guardians.items():
        skills[agent] = []
        for name, digest in record["skills"][agent].items():
            catalog.get(name)
            if present(guardian.skills / name):
                plan = guardian.uninstall(name, apply=False)
                if plan["sha256"] != digest:
                    raise ValueError(f"Managed skill changed after onboarding: {name}")
                skills[agent].append(plan)
    if apply:
        stash = safe_path(root / ".agentfoundry" / "quarantine" / uuid.uuid4().hex, allow_missing=True)
        stash.mkdir(parents=True)
        for name, (current, before) in instructions.items():
            path = root / name
            if before is None:
                if _read_optional(path) != current:
                    raise ValueError(f"{name} changed since preflight")
                move_exclusive(path, stash / name)
            else:
                _write_instruction(path, current, before)
        for agent, guardian in guardians.items():
            skills[agent] = [guardian.uninstall(item["id"], apply=True) for item in skills[agent]]
        move_exclusive(_receipt_path(root), stash / "project.json")
    return {"project": str(root), "instructions": list(instructions), "agents": skills}


def project_status(root: Path | None, catalog: Registry) -> dict:
    rules = _instructions(safe_path(root)) if root is not None else None
    agents = {}
    for agent in AGENTS:
        rows = {row["id"]: row for row in Guardian(catalog, root, agent).inventory()} if root is not None else {}
        available = global_matches(catalog, agent)
        managed, ready, drifted, missing = [], [], [], []
        inherited = []
        for name in selected(catalog, agent):
            row = rows.get(name)
            if row is None:
                (inherited if name in available else missing).append(name)
            elif row.get("sha256") != catalog.get(name).sha256:
                drifted.append(name)
            elif row.get("protected"):
                ready.append(name)
            else:
                managed.append(name)
        agents[agent] = {
            "managed": managed, "matching_unmanaged": ready, "drifted": drifted, "missing": missing,
            "inherited": inherited,
            "global_installed": sorted(available),
            "discovery": "unverified", "activation": "unverified",
            "invocation": "unverified", "execution": "unverified",
        }
    return {
        "scope": "global" if root is None else "project",
        "profile": project_profile(root),
        "project": str(root) if root is not None else None,
        "instructions": None if rules is None else {
            "codex_routing": _routed(rules["AGENTS.md"]),
            "claude_import": _includes_canonical(rules["CLAUDE.md"]),
        },
        "agents": agents,
    }
