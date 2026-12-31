"""Ownership-aware global client instructions."""
from pathlib import Path

from . import runtime_config
from .project import _read_optional, _write_instruction

BEGIN = b"<!-- agentfoundry:workflow:v1:begin -->"
END = b"<!-- agentfoundry:workflow:v1:end -->"


def _legacy_block(agent: str) -> bytes:
    return (f"""<!-- agentfoundry:workflow:v1:begin -->
## AgentFoundry mandatory engineering workflow
For applicable technical tasks, before planning or work use the AUTO guidance for this request.
If none was delivered, send the current task on standard input to `agentfoundry workflow --agent {agent}`
once, then follow its result. Do not route again if AUTO already supplied guidance. Never put private
task text in command arguments. Follow the selected profile; load selected relevant skills using native
client mechanisms; prioritize suggested context and verify knowledge before reuse; complete the stated
verification. Follow native model delegation only when recommended, supported and authorized. Do not
duplicate delegation. Respect higher-priority instructions, permissions, project opt-outs and client
limits. Reassess if the task materially changes. If disabled or unavailable, continue safely and report
the relevant limitation. Do not load the entire skill catalog.
<!-- agentfoundry:workflow:v1:end -->""").encode()


def block(agent: str) -> bytes:
    return BEGIN + f"""
## AgentFoundry mandatory engineering workflow
Before technical work or planning, follow this request's AUTO guidance. Only if absent,
pipe the task once via stdin to `agentfoundry workflow --agent {agent}` and follow the result.
Never pass private text as arguments. Honor profile and checks. Natively load only relevant
selected skills, never the catalog. Prioritize suggested context and verify knowledge before reuse.
Use native delegation only if recommended, supported and authorized. Never duplicate it.
Respect higher-priority instructions,
permissions, opt-outs and client limits. Reassess material changes. If disabled or unavailable,
proceed safely and report limitations.
""".encode() + END


def configure(home: Path, agent: str, enable: bool, *, apply: bool = False) -> dict:
    path = runtime_config.client_dir(home, agent) / ("AGENTS.md" if agent == "codex" else "CLAUDE.md")
    receipt = home / ".agentfoundry" / f"instructions-{agent}.json"
    raw, record = runtime_config._load(receipt)
    before = _read_optional(path)
    current = before or b""
    expected = block(agent)
    if record:
        if record != {"version": 1, "agent": agent}:
            raise ValueError(f"Invalid instructions ownership receipt for {agent}")
        # Respect earlier installations, including exact uninstall boundaries.
        if _legacy_block(agent) in current:
            expected = _legacy_block(agent)
        if current.count(BEGIN) != 1 or current.count(END) != 1 or current.count(expected) != 1:
            raise ValueError(f"Managed instructions changed in {path}; review conflict")
    elif BEGIN in current or END in current or b"agentfoundry:workflow:" in current:
        raise ValueError(f"Unmanaged AgentFoundry instructions in {path}")
    if enable and not record:
        # A fixed prefix belongs to the block and makes removal exact even after user edits.
        addition = b"\n\n" + expected + b"\n"
        after = current + addition
        action = "append" if before is not None else "create"
    elif not enable and record:
        addition = b"\n\n" + expected + b"\n"
        if current.count(addition) != 1:
            raise ValueError(f"Managed instructions boundaries changed in {path}")
        after = current.replace(addition, b"", 1)
        action = "remove"
    else:
        return {"agent": agent, "path": str(path), "action": "unchanged"}
    if apply:
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_instruction(path, before, after)
        try:
            runtime_config._put(receipt, raw, runtime_config._data({"version": 1, "agent": agent} if enable else {}))
        except (OSError, ValueError):
            _write_instruction(path, after, current)
            raise
    return {"agent": agent, "path": str(path), "action": action}
