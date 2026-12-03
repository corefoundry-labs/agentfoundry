"""Project-scoped adaptive routing, native definitions and recoverable ownership."""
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


def _path(home: Path, project: Path, agent: str) -> Path:
    return home / ".agentfoundry" / "adaptive" / f"{runtime_config._project_key(project)}-{agent}.json"


def _selection(value: object) -> dict:
    if not isinstance(value, dict) or set(value) != {"mode", "models", "created_dirs"}:
        raise ValueError("Invalid adaptive ownership state")
    if (value["mode"] not in MODES or not isinstance(value["models"], dict)
            or type(value["created_dirs"]) is not int or not 0 <= value["created_dirs"] <= 2
            or value["mode"] != "NATIVE" and value["created_dirs"] != 0):
        raise ValueError("Invalid adaptive ownership state")
    return value


def _state(home: Path, project: Path, agent: str) -> tuple[bytes | None, dict, dict | None]:
    raw, record = runtime_config._load(_path(home, project, agent))
    if raw is None:
        return None, {"mode": "OFF", "models": model_registry.registry(agent), "created_dirs": 0}, None
    if set(record) != {"schema", "current", "pending"} or type(record["schema"]) is not int or record["schema"] != 1:
        raise ValueError("Invalid adaptive ownership receipt")
    current = _selection(record["current"])
    pending = _selection(record["pending"]) if record["pending"] is not None else None
    for item in (current, pending):
        if item is not None:
            model_registry.registry(agent, item["models"])
    return raw, current, pending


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


def _folder(project: Path, agent: str) -> Path:
    return project / f".{agent}" / "agents"


def _files(project: Path, agent: str, state: dict) -> dict[Path, bytes]:
    if state["mode"] != "NATIVE":
        return {}
    extension = ".toml" if agent == "codex" else ".md"
    return {_folder(project, agent) / (PREFIX + role + extension): _definition(agent, role, state["models"])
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
            if path.stem.casefold() in reserved or isinstance(declared, str) and declared.casefold() in reserved:
                raise ValueError(f"Unmanaged native agent name collision: {path}")


def _finish(project: Path, agent: str, current: dict, pending: dict, *, recovering=False) -> None:
    before, after = _files(project, agent, current), _files(project, agent, pending)
    observed = _preflight(before, after, recovering=recovering)
    for path, raw in observed.items():
        runtime_config._apply_settings(path, raw, after.get(path))
    if not after:
        folder = _folder(project, agent)
        for directory in (folder, folder.parent)[:current["created_dirs"]]:
            try:
                safe_path(directory).rmdir()
            except FileNotFoundError:
                continue
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.EEXIST) and getattr(exc, "winerror", None) != 145:
                    raise


def _receipt(path: Path, raw: bytes | None, current: dict, pending=None) -> None:
    value = {"schema": 1, "current": current, "pending": pending}
    updated = None if current["mode"] == "OFF" and pending is None else runtime_config._data(value)
    runtime_config._apply_settings(path, raw, updated)


def _validate_scope(home: Path, project: Path, agent: str) -> None:
    if agent not in AGENTS or project == home or not safe_path(project).is_dir():
        raise ValueError("Select an explicit local project directory and client")


def status(home: Path, project: Path, agent: str) -> dict:
    _validate_scope(home, project, agent)
    _, current, pending = _state(home, project, agent)
    enabled = runtime_config.project_enabled(home, project)
    return {"feature": "adaptive-model-routing", "agent": agent, "project": str(project),
            "mode": current["mode"], "registry": current["models"],
            "pending_mode": pending["mode"] if pending else None,
            "project_enabled": enabled, "effective_mode": current["mode"] if enabled and pending is None else "OFF",
            "files": [str(path) for path in _files(project, agent, current)]}


def configure(home: Path, project: Path, agent: str, mode: str, models=None, *, apply=False) -> dict:
    _validate_scope(home, project, agent)
    if mode not in MODES:
        raise ValueError("Invalid adaptive mode")
    if mode != "OFF" and not runtime_config.project_enabled(home, project):
        raise ValueError("AUTO is disabled for this project")
    path = _path(home, project, agent)
    if mode == "NATIVE":
        # Do the bounded capability probe outside the writer transaction.
        _, active, interrupted = _state(home, project, agent)
        approved = model_registry.registry(agent, models if models is not None else (interrupted or active)["models"])
        native_gate(home, project, agent, approved)
    else:
        approved = None

    def operation() -> dict:
        raw, current, interrupted = _state(home, project, agent)
        if interrupted and apply:
            _finish(project, agent, current, interrupted, recovering=True)
            _receipt(path, raw, interrupted)
            raw, current, interrupted = _state(home, project, agent)
        base = interrupted or current
        registry = model_registry.registry(agent, models if models is not None else base["models"])
        if approved is not None and approved != registry:
            raise ValueError("Registry changed during native capability verification. Retry.")
        folder = _folder(project, agent)
        missing = sum(_read_directory(directory) is False for directory in (folder, folder.parent))
        owned_dirs = (base["created_dirs"] if base["mode"] == "NATIVE" else missing) if mode == "NATIVE" else 0
        next_state = {"mode": mode, "models": registry, "created_dirs": owned_dirs}
        before, after = _files(project, agent, base), _files(project, agent, next_state)
        if interrupted:
            _preflight(_files(project, agent, current), before, recovering=True)
        else:
            _preflight(before, after)
        if mode == "NATIVE":
            _check_names(folder, agent, before)
            _check_names(runtime_config.client_dir(home, agent) / "agents", agent, {})
        changes = [{"path": str(target), "action": "remove" if target not in after else
                    "create" if target not in before else "unchanged" if before[target] == after[target] else "update"}
                   for target in dict.fromkeys((*before, *after))]
        if apply and next_state != current and (mode != "OFF" or current["mode"] != "OFF"):
            _receipt(path, raw, current, next_state)
            journal = _read_optional(path)
            try:
                _finish(project, agent, current, next_state)
            except (OSError, ValueError):
                # Undo only files matching either journaled version. Unknown edits remain untouched.
                _finish(project, agent, next_state, current, recovering=True)
                _receipt(path, journal, current)
                raise
            _receipt(path, journal, next_state)
        return {"feature": "adaptive-model-routing", "agent": agent, "project": str(project), "mode": mode,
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


def recommend(home: Path, project: Path, agent: str, classification: dict, route: dict | None, *, cwd: Path) -> dict | None:
    if route is None:
        return None
    _, state, pending = _state(home, project, agent)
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
                files = _files(project, agent, state)
                path = next(path for path in files if path.stem == PREFIX + role)
                _check_names(_folder(project, agent), agent, files)
                _check_names(runtime_config.client_dir(home, agent) / "agents", agent, {})
                if _read_optional(path) != files[path]:
                    raise ValueError("Managed native definition unavailable")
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
        return "Adaptive model routing recommends the existing deterministic local tools for this operation."
    if plan["action"] != "delegate":
        if plan["model"] and plan["reason"] != "native_unavailable":
            return (f"Adaptive model routing suggests direct execution. If selecting a model for this "
                    f"{plan['provider']} task, consider {plan['model']} if available.")
        return None
    role = plan["role"]
    permission = (" Ensure the parent is in a read-only sandbox and inherited MCP tools cannot write. "
                  "Otherwise continue directly.") if plan["provider"] == "codex" and role in READ_ONLY else ""
    return (f"Adaptive model routing suggests at most one native {plan['provider']} delegation to {PREFIX}{role} "
            f"with configured model {plan['model']}. Continue directly if unavailable or unnecessary. "
            f"Keep verification {plan['verification']}. Do not delegate again from the child.{permission} Brief: {HANDOFF}")
