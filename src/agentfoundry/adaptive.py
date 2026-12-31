"""Adaptive routing, native definitions and recoverable ownership."""
import errno
import json
import re
import tomllib
from pathlib import Path

from . import model_registry, runtime_config, telemetry
from .adapters import AGENTS
from .filesystem import safe_path
from .model_registry import native_gate
from .project import _read_optional

MODES = ("OFF", "SHADOW", "NATIVE")
PREFIX = "agentfoundry-amr-"
ROLES = {
    "reader": ("ECONOMY", "read", "Locate files, symbols and evidence in the assigned scope."),
    "worker": ("STANDARD", "implement", "Perform one bounded implementation step in the assigned files."),
    "builder": ("STANDARD", "implement", "Implement and verify one cohesive change in the assigned scope."),
    "architect": ("ADVANCED", "reason", "Analyze a complex design or high-risk change and report tradeoffs."),
    "reviewer": ("ECONOMY", "read", "Inspect the assigned diff for defects and report evidence."),
}
READ_ONLY = {"reader", "reviewer", "architect"}
HANDOFF = ("Include the objective, scope, relevant files and symbols, constraints, evidence, uncertainties, "
           "and expected result. "
           "Pass a compact brief and return findings with file references and verification. "
           "Keep the conversation history in the parent.")


def _path(home: Path, project: Path | None, agent: str) -> Path:
    if project is None:
        key = "global-" + runtime_config._project_key(runtime_config.client_dir(home, agent))
    else:
        key = runtime_config._project_key(project)
    return home / ".agentfoundry" / "adaptive" / f"{key}-{agent}.json"


def _selection(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != {"mode", "models", "created_dirs"}:
        raise ValueError("Invalid adaptive ownership state")
    if (value["mode"] not in (*MODES, "INHERIT") or not isinstance(value["models"], dict)
            or type(value["created_dirs"]) is not int or not 0 <= value["created_dirs"] <= 2
            or value["mode"] != "NATIVE" and value["created_dirs"] != 0):
        raise ValueError("Invalid adaptive ownership state")
    return value


def _state(home: Path, project: Path | None, agent: str) -> tuple[bytes | None, dict, dict | None]:
    raw, record = runtime_config._load(_path(home, project, agent))
    if raw is None:
        return None, {"mode": "OFF", "models": model_registry.registry(agent), "created_dirs": 0}, None
    if set(record) != {"schema", "current", "pending"} or type(record["schema"]) is not int or record["schema"] != 1:
        raise ValueError("Invalid adaptive ownership receipt")
    current = _selection(record["current"])
    pending = _selection(record["pending"]) if record["pending"] is not None else None
    if current["mode"] == "INHERIT" or (project is None and pending and pending["mode"] == "INHERIT"):
        raise ValueError("Invalid adaptive inheritance state")
    for item in (current, pending):
        if item is not None:
            if project is None and item["created_dirs"] > 1:
                raise ValueError("Invalid global adaptive directory ownership")
            model_registry.registry(agent, item["models"])
    return raw, current, pending


def _effective(home: Path, project: Path | None, agent: str) -> tuple[Path | None, dict, dict | None]:
    raw, current, pending = _state(home, project, agent)
    if project is None or raw is not None:
        return project, current, pending
    _, current, pending = _state(home, None, agent)
    return None, current, pending


def _definition(agent: str, role: str, models: dict) -> bytes:
    tier, _, description = ROLES[role]
    entry = models[tier]
    name = PREFIX + role
    trigger = ("AgentFoundry pilot role. Use only when Adaptive Model Routing recommends this role for the "
               f"current parent turn or the user explicitly names it. {description}")
    instruction = (description + " Stay within the parent authorization and preserve its verification level. "
                   "Do not spawn agents or invoke another AI client. " + HANDOFF)
    if role in READ_ONLY:
        instruction += " Read only. Do not write files, run commands that change state, or call tools that mutate."
    quote = json.dumps
    if agent == "codex":
        fields = {"name": name, "description": trigger, "developer_instructions": instruction, "model": entry["model"]}
        if entry["effort"]:
            fields["model_reasoning_effort"] = entry["effort"]
        lines = [f"{key} = {quote(value)}" for key, value in fields.items()]
        if role in READ_ONLY:
            lines += ["[features]", "apps = false", "plugins = false", "request_permissions_tool = false"]
    else:
        tools = "Read, Grep, Glob" if role in READ_ONLY else "Read, Grep, Glob, Edit, Write, Bash"
        lines = ["---", f"name: {name}", f"description: {quote(trigger)}",
                 f"model: {entry['model']}", f"tools: {tools}"]
        if entry["effort"]:
            lines.append(f"effort: {entry['effort']}")
        lines += ["---", instruction]
    return ("\n".join(lines) + "\n").encode()


def _folder(home: Path, project: Path | None, agent: str) -> Path:
    return (runtime_config.client_dir(home, agent) if project is None else project / f".{agent}") / "agents"


def _files(folder: Path, agent: str, state: dict) -> dict[Path, bytes]:
    if state["mode"] != "NATIVE":
        return {}
    extension = ".toml" if agent == "codex" else ".md"
    return {folder / (PREFIX + role + extension): _definition(agent, role, state["models"])
            for role in ROLES}


def _preflight(before: dict, after: dict, *, recovering: bool = False) -> dict:
    observed = {}
    for path in dict.fromkeys((*before, *after)):
        raw = _read_optional(path)
        owned = before.get(path)
        if raw != owned and (not recovering or raw != after.get(path)):
            problem = "Unmanaged file collision" if owned is None else "Managed file missing or changed"
            raise ValueError(f"{problem}: {path}")
        observed[path] = raw
    return observed


def _check_names(folder: Path, agent: str, owned: dict) -> None:
    if not _read_directory(folder):
        return
    reserved = {PREFIX + role for role in ROLES}
    extension = ".toml" if agent == "codex" else ".md"
    remaining = 512
    def fail(error):
        raise error

    for directory, dirs, names in folder.walk(on_error=fail, follow_symlinks=False):
        remaining -= len(dirs) + len(names)
        if remaining < 0:
            raise ValueError("Too many entries to verify native agent ownership")
        # Refuse linked discovery folders through the same checks used for managed files.
        for name in dirs:
            safe_path(directory / name)
        for name in names:
            path = directory / name
            if path.suffix.lower() != extension or path in owned:
                continue
            if path.stem.casefold() in reserved:
                raise ValueError(f"Unmanaged native agent name collision: {path}")
            if safe_path(path).stat().st_size > 256 * 1024:
                raise ValueError(f"Agent definition exceeds the inspection limit: {path}")
            raw = _read_optional(path)
            if raw is None:
                continue
            textual = raw.decode("utf-8-sig")
            if agent == "codex":
                try:
                    declared = tomllib.loads(textual).get("name")
                except tomllib.TOMLDecodeError:
                    continue
            else:
                lines = textual.splitlines()
                header = lines[1:lines.index("---", 1)] if lines and lines[0] == "---" and "---" in lines[1:] else ()
                match = next((m for line in header if (m := re.fullmatch(
                    r"""name\s*:\s*['"]?([\w-]+)['"]?\s*(?:#.*)?""", line))), None)
                declared = match[1] if match else None
            if isinstance(declared, str) and declared.casefold() in reserved:
                raise ValueError(f"Unmanaged native agent name collision: {path}")


def _finish(folder: Path, agent: str, current: dict, pending: dict, *, recovering=False) -> None:
    before, after = _files(folder, agent, current), _files(folder, agent, pending)
    observed = _preflight(before, after, recovering=recovering)
    for path, raw in observed.items():
        runtime_config._apply_settings(path, raw, after.get(path))
    if not after:
        for directory in (folder, folder.parent)[:current["created_dirs"]]:
            try:
                safe_path(directory).rmdir()
            except FileNotFoundError:
                continue
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST) and getattr(exc, "winerror", None) != 145:
                    raise


def _receipt(path: Path, raw: bytes | None, current: dict, pending=None, *, global_scope: bool) -> None:
    value = {"schema": 1, "current": current, "pending": pending}
    remove = current["mode"] == ("OFF" if global_scope else "INHERIT") and pending is None
    updated = None if remove else runtime_config._data(value)
    runtime_config._apply_settings(path, raw, updated)


def _validate_scope(home: Path, project: Path | None, agent: str) -> None:
    if agent not in AGENTS or (project is not None and (project == home or not safe_path(project).is_dir())):
        raise ValueError("Select an explicit local project directory and client")


def status(home: Path, project: Path | None, agent: str) -> dict:
    _validate_scope(home, project, agent)
    source, current, pending = _effective(home, project, agent)
    enabled = project is None or runtime_config.project_enabled(home, project)
    return {"feature": "adaptive-model-routing", "agent": agent, "project": str(project) if project else None,
            "source": "project" if source is not None else "global",
            "mode": current["mode"], "registry": current["models"],
            "pending_mode": pending["mode"] if pending else None,
            "project_enabled": enabled, "effective_mode": current["mode"] if enabled and pending is None else "OFF",
            "files": [str(path) for path in _files(_folder(home, source, agent), agent, current)]}


def verify_global(home: Path, agent: str) -> str:
    """Verify the global receipt and native definitions without running a client."""
    _validate_scope(home, None, agent)
    _, current, pending = _state(home, None, agent)
    if pending is not None:
        raise ValueError("An adaptive change is still pending.")
    if current["mode"] == "NATIVE":
        folder = _folder(home, None, agent)
        owned = _files(folder, agent, current)
        _preflight(owned, owned)
        _check_names(folder, agent, owned)
    return current["mode"]


def configure(home: Path, project: Path | None, agent: str, mode: str, models=None, *, apply=False) -> dict:
    _validate_scope(home, project, agent)
    global_scope = project is None
    if mode not in MODES and (global_scope or mode != "INHERIT"):
        raise ValueError("Invalid adaptive mode")
    if project is not None and mode in {"NATIVE", "SHADOW"} and not runtime_config.project_enabled(home, project):
        raise ValueError("AUTO is disabled for this project")
    path = _path(home, project, agent)
    folder = _folder(home, project, agent)
    if not global_scope and folder == _folder(home, None, agent):
        raise ValueError("Project and global native discovery directories overlap")
    if mode == "NATIVE":
        # Do the bounded capability probe outside the writer transaction.
        _, active, interrupted = _effective(home, project, agent)
        approved = model_registry.registry(agent, models if models is not None else (interrupted or active)["models"])
        native_gate(home, project, agent, approved)
    else:
        approved = None

    def operation() -> dict:
        raw, current, interrupted = _state(home, project, agent)
        if interrupted and apply:
            _finish(folder, agent, current, interrupted, recovering=True)
            _receipt(path, raw, interrupted, global_scope=global_scope)
            raw, current, interrupted = _state(home, project, agent)
        base = interrupted or current
        default = base["models"]
        if raw is None and not global_scope and mode in {"NATIVE", "SHADOW"} and models is None:
            _, inherited, pending_global = _state(home, None, agent)
            default = (pending_global or inherited)["models"]
        registry = model_registry.registry(agent, models if models is not None else default)
        if approved is not None and approved != registry:
            raise ValueError("Registry changed during native capability verification. Retry.")
        owned_dirs = 0
        if mode == "NATIVE":
            if base["mode"] == "NATIVE":
                owned_dirs = base["created_dirs"]
            else:
                directories = (folder,) if global_scope else (folder, folder.parent)
                owned_dirs = sum(not _read_directory(directory) for directory in directories)
        next_state = {"mode": mode, "models": registry, "created_dirs": owned_dirs}
        before, after = _files(folder, agent, base), _files(folder, agent, next_state)
        if interrupted:
            _preflight(_files(folder, agent, current), before, recovering=True)
        else:
            _preflight(before, after)
        if mode == "NATIVE":
            _check_names(folder, agent, before)
            if not global_scope:
                _check_global_names(home, agent)
        changes = [{"path": str(target), "action": "remove" if target not in after else
                    "create" if target not in before else "unchanged" if before[target] == after[target] else "update"}
                   for target in dict.fromkeys((*before, *after))]
        remove = mode == ("OFF" if global_scope else "INHERIT")
        changed = raw is not None if remove else raw is None or next_state != current
        if apply and changed:
            _receipt(path, raw, current, next_state, global_scope=global_scope)
            journal = _read_optional(path)
            try:
                _finish(folder, agent, current, next_state)
            except (OSError, ValueError):
                # Undo only files matching either journaled version. Unknown edits remain untouched.
                _finish(folder, agent, next_state, current, recovering=True)
                _receipt(path, journal, current if raw is not None or global_scope else
                         {**current, "mode": "INHERIT"}, global_scope=global_scope)
                raise
            _receipt(path, journal, next_state, global_scope=global_scope)
        return {"feature": "adaptive-model-routing", "agent": agent, "project": str(project) if project else None,
                "scope": "global" if global_scope else "project", "mode": mode,
                "registry": registry, "applied": apply, "files": changes,
                "pending_recovery": interrupted is not None}

    if not apply:
        return operation()
    # SQLite's process lock is released even on interruption. The receipt journals file changes.
    with telemetry.database(home / ".agentfoundry" / "adaptive-lock.sqlite") as conn:
        conn.execute("BEGIN IMMEDIATE")
        return operation()


def _read_directory(directory: Path) -> bool:
    safe_path(directory, allow_missing=True)
    if directory.is_dir():
        return True
    if directory.exists():
        raise ValueError(f"Expected a directory: {directory}")
    return False


def _check_global_names(home: Path, agent: str) -> dict[Path, bytes]:
    _, current, pending = _state(home, None, agent)
    if pending is not None:
        raise ValueError("Global adaptive configuration has a pending change")
    folder = _folder(home, None, agent)
    files = _files(folder, agent, current)
    _preflight(files, files)
    _check_names(folder, agent, files)
    return files


def _check_native_role(home: Path, source: Path | None, project: Path, cwd: Path,
                       agent: str, state: dict, role: str) -> None:
    folder = _folder(home, source, agent)
    global_folder = _folder(home, None, agent)
    global_files = _check_global_names(home, agent)
    files = _files(folder, agent, state)
    target = next((path for path in files if path.stem == PREFIX + role), None)
    if target is None or (source is None and global_files != files) or _read_optional(target) != files[target]:
        raise ValueError("Managed native definition unavailable")
    for directory in (cwd, *cwd.parents):
        local = _folder(home, directory, agent)
        if local != global_folder:
            _check_names(local, agent, files if local == folder else {})
        if directory == project:
            break


def recommend(home: Path, project: Path, agent: str, classification: dict, route: dict | None, *, cwd: Path) -> dict | None:
    if route is None:
        return None
    source, state, pending = _effective(home, project, agent)
    if pending is not None or state["mode"] == "OFF" or not runtime_config.project_enabled(home, cwd):
        return None
    task = classification["task"]
    operation = classification.get("operation")
    risk, complexity = classification["risk"], classification["complexity"]
    role, action, reason = None, "direct", "standard_work"
    tier = None
    if route["verification"] == "L0" or classification["trivial"]:
        reason = "trivial"
    elif operation == "mechanical check":
        action, reason = "local", "deterministic_check"
    elif risk == "high" or route["verification"] == "L4":
        tier, reason = "ADVANCED", "high_risk_or_verification"
        if complexity == "high" and task in {"audit", "review"}:
            role = "architect"
    elif operation == "bounded read":
        reason = "bounded_read"
    elif operation == "exploration":
        role, reason = "reader", "extensive_read"
    elif operation == "architectural implementation":
        tier, reason = ("ADVANCED" if complexity == "high" else "STANDARD"), "architectural_implementation"
    elif operation in {"architectural design", "architectural reasoning"}:
        reason = operation.replace(" ", "_")
        if complexity == "high":
            role = "architect"
        else:
            tier = "STANDARD"
    elif complexity == "high":
        role, reason = "architect", "complex_reasoning"
    elif task == "review" and risk == "low":
        role, reason = "reviewer", "bounded_review"
    elif operation == "implementation slice" and classification.get("single_file"):
        # One bounded deliverable gives a second writer no independent scope.
        tier, reason = "STANDARD", "single_file_direct"
    elif operation in ("bounded work", "implementation slice"):
        role, reason = ("worker" if operation == "bounded work" else "builder"), "independent_work"
    elif task in {"code", "bug", "design", "simplify"}:
        tier = "STANDARD"
    if role is not None:
        tier, capability, _ = ROLES[role]
        if capability in state["models"][tier]["capabilities"]:
            action = "delegate"
        else:
            role, tier, reason = None, None, "capability_missing"
    if state["mode"] == "NATIVE" and tier is not None:
        try:
            config = model_registry.configured(home, project, agent, include_cache=False)
            if config["provider_configuration"] != "default" or config["disabled_in_settings"]:
                raise ValueError("Native provider unavailable")
            if role is not None:
                _check_native_role(home, source, project, cwd, agent, state, role)
        except (OSError, ValueError, RecursionError):
            action, role, tier, reason = "direct", None, None, "native_unavailable"
    model = state["models"].get(tier, {})
    return {"mode": state["mode"], "provider": agent, "action": action, "tier": tier,
            "model": model.get("model"), "effort": model.get("effort"), "role": role, "reason": reason,
            "verification": route["verification"], "delegation_limit": int(action == "delegate"),
            "availability": "unknown", "execution": "unverified"}


def context(plan: dict | None) -> str | None:
    if plan is None or plan["mode"] != "NATIVE":
        return None
    if plan["action"] == "local":
        return "Adaptive model routing: prefer existing deterministic local tools."
    if plan["action"] != "delegate":
        if plan["model"] and plan["reason"] != "native_unavailable":
            return (f"Adaptive model routing: prefer direct. Optional if available: {plan['model']}"
                    + (f" ({plan['effort']} effort)." if plan["effort"] else "."))
        return None
    role = plan["role"]
    permission = (" Ensure the parent is in a read-only sandbox and inherited MCP tools cannot write. "
                  "Otherwise continue directly.") if plan["provider"] == "codex" and role in READ_ONLY else ""
    return (f"Adaptive model routing: consider at most one native {plan['provider']} delegation to {PREFIX}{role} "
            f"({plan['model']} configured). If unavailable or unnecessary, proceed directly. "
            f"Keep verification {plan['verification']}. Do not delegate again from the child.{permission} Brief: {HANDOFF}")
