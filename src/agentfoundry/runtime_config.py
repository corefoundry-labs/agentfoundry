"""Opt-in hooks in native user settings, with ownership-aware removal."""
import hashlib
import json
import os
import re
import shlex
from pathlib import Path

from .filesystem import read_regular, safe_path
from .guardian import present
from .project import _write_instruction
from .registry import unique_object

EVENTS = ("SessionStart", "UserPromptSubmit", "Stop", "SessionEnd")


def client_dir(home: Path, agent: str) -> Path:
    variable = "CODEX_HOME" if agent == "codex" else "CLAUDE_CONFIG_DIR"
    value = os.environ.get(variable)
    return safe_path(Path(value) if value else home / f".{agent}", allow_missing=True)


def _load(path: Path) -> tuple[bytes | None, dict]:
    safe_path(path, allow_missing=True)
    if not present(path):
        return None, {}
    raw = read_regular(path)
    value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise ValueError(f"Expected an object in {path.name}")
    return raw, value


def _data(obj: dict) -> bytes:
    return (json.dumps(obj, indent=2, ensure_ascii=False) + "\n").encode()


def _put(path: Path, before: bytes | None, after: bytes) -> None:
    if before != after:
        safe_path(path.parent, allow_missing=True).mkdir(parents=True, exist_ok=True)
        _write_instruction(path, before, after)


def _apply_settings(path: Path, before: bytes | None, after: bytes | None) -> None:
    if after is not None:
        _put(path, before, after)
    elif before is not None:
        if read_regular(path) != before:
            raise ValueError(f"{path.name} changed since preflight")
        path.unlink()


def _group(launcher: Path, agent: str, event: str) -> dict:
    executable = launcher.as_posix()
    if os.name == "nt":
        if not re.fullmatch(r"[\w ./:-]+", executable):
            raise ValueError("Launcher path contains unsupported shell characters")
        quoted = f'"{executable}"' if " " in executable else executable
    else:
        quoted = shlex.quote(executable)
    command = f"{quoted} runtime-hook {agent}"
    handler = {"type": "command", "command": command, "timeout": 2 if event == "SessionEnd" else 5}
    if agent == "claude" and os.name == "nt":
        handler.update(shell="powershell", command=f"& '{executable}' runtime-hook {agent}")
    if agent == "claude" and event == "Stop":
        handler["async"] = True
    return {"hooks": [handler]}


def _settings(home: Path, agent: str) -> Path:
    return client_dir(home, agent) / ("hooks.json" if agent == "codex" else "settings.json")


def _receipt(home: Path, agent: str) -> Path:
    return home / ".agentfoundry" / f"runtime-{agent}.json"


def configure(home: Path, agents: tuple[str, ...], enable: bool, launcher: Path, *, apply: bool) -> dict:
    if os.name == "nt" and launcher.name.casefold() == "agentfoundry":
        launcher = launcher.with_suffix(".exe")
    if enable and (launcher.name.casefold() not in {"agentfoundry", "agentfoundry.exe"}
                   or not safe_path(launcher).is_file()):
        raise ValueError("An installed AgentFoundry launcher is required")
    plan = []
    changes = []
    for agent in agents:
        settings, receipt = _settings(home, agent), _receipt(home, agent)
        raw, conf = _load(settings)
        previous_receipt, record = _load(receipt)
        groups = {event: _group(launcher, agent, event) for event in EVENTS} if enable else {}
        if record:
            if (set(record) != {"launcher", "created_keys", "created_file", "state"}
                    or record["state"] != "enabled" or type(record["created_file"]) is not bool):
                raise ValueError("Invalid runtime ownership receipt")
            recorded = Path(record["launcher"]) if isinstance(record["launcher"], str) else Path()
            safe_path(recorded, allow_missing=True)
            created = record["created_keys"]
            if not isinstance(created, list) or any(key not in ("hooks", *EVENTS) for key in created):
                raise ValueError("Invalid runtime ownership receipt")
            owned = {event: _group(recorded, agent, event) for event in EVENTS}
            created_file = record["created_file"]
        else:
            owned, created = {}, []
            created_file = raw is None
        if not enable and not owned:
            plan.append({"agent": agent, "path": str(settings), "action": "unchanged"})
            continue
        hooks = conf.get("hooks", {})
        if not isinstance(hooks, dict) or any(not isinstance(hooks.get(event, []), list) for event in EVENTS):
            raise ValueError(f"Unexpected hooks structure in {settings.name}")
        for event, group in owned.items():
            if hooks.get(event, []).count(group) != 1:
                raise ValueError(f"AgentFoundry {agent} {event} hook changed. Review the configuration.")
        if enable and groups == owned:
            plan.append({"agent": agent, "path": str(settings), "action": "unchanged"})
            continue
        if not owned:
            created = [key for key in ("hooks", *EVENTS) if key not in (conf if key == "hooks" else hooks)]
        for event in EVENTS:
            entries = hooks.get(event, [])
            if event in owned:
                index = entries.index(owned[event])
                if enable:
                    entries[index] = groups[event]
                else:
                    entries.pop(index)
            elif enable:
                if groups[event] in entries:
                    raise ValueError(f"An unmanaged AgentFoundry {agent} {event} hook already exists")
                entries.append(groups[event])
            if entries or event not in created:
                hooks[event] = entries
            else:
                hooks.pop(event, None)
        if hooks or "hooks" not in created:
            conf["hooks"] = hooks
        else:
            conf.pop("hooks", None)
        # Keep an inert receipt on disable so no other process's file is deleted.
        next_record = ({"state": "enabled", "launcher": str(launcher), "created_keys": created,
                        "created_file": created_file} if enable else {})
        plan.append({"agent": agent, "path": str(settings), "action": "enable" if enable else "disable"})
        updated = None if not enable and not conf and created_file else _data(conf)
        changes.append((settings, raw, updated, receipt, previous_receipt, _data(next_record)))
    if apply:
        for settings, raw, updated, receipt, previous_receipt, next_record in changes:
            _apply_settings(settings, raw, updated)
            try:
                _put(receipt, previous_receipt, next_record)
            except (OSError, ValueError):
                _apply_settings(settings, updated, raw)
                raise
    return {"applied": apply, "hooks": plan, "codex_trust": "Review with /hooks" if enable and "codex" in agents else None}


def _project_key(path: Path) -> str:
    return hashlib.sha256(os.fsencode(os.path.normcase(path))).hexdigest()


def project_enabled(home: Path, cwd: Path) -> bool:
    _, policies = _load(home / ".agentfoundry" / "runtime-projects.json")
    return not any(_project_key(path) in policies for path in (cwd, *cwd.parents))


def project_policy(home: Path, root: Path, enable: bool | None = None, *, apply: bool = False) -> dict:
    safe_path(root)
    if not root.is_dir():
        raise ValueError("Project path must be a directory")
    path = home / ".agentfoundry" / "runtime-projects.json"
    raw, policies = _load(path)
    key = _project_key(root)
    enabled = key not in policies
    if enable is not None and enable != enabled and apply:
        if enable:
            policies.pop(key, None)
        else:
            policies[key] = False
        _put(path, raw, _data(policies))
    return {"project": str(root), "enabled": enabled if enable is None else enable, "applied": apply}


def status(home: Path) -> dict:
    result = {}
    for agent in ("codex", "claude"):
        try:
            _, record = _load(_receipt(home, agent))
            _, settings = _load(_settings(home, agent))
            configured = record.get("state") == "enabled"
            if configured:
                hooks = settings.get("hooks", {})
                launcher = Path(record["launcher"])
                configured = all(_group(launcher, agent, event) in hooks.get(event, []) for event in EVENTS)
            result[agent] = {"configured": configured, "execution": "unverified"}
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            result[agent] = {"configured": False, "execution": "configuration error"}
    return result
