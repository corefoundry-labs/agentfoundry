"""Replace only a recognized, owned EFF-001 instruction block."""
import argparse
import json
from importlib.metadata import version
from pathlib import Path

from agentfoundry import instructions as managed
from agentfoundry.project import _read_optional, _write_instruction


def migrate(home, agent, *, rollback=False, apply=False):
    plan = managed.configure(home, agent, True)
    if plan["action"] != "unchanged":
        raise ValueError("Existing managed block required")
    path = Path(plan["path"])
    before = _read_optional(path)
    old, new = managed._legacy_block(agent), managed.block(agent)
    if rollback:
        old, new = new, old
    if (not before or before.count(managed.BEGIN) != 1 or before.count(managed.END) != 1
            or sum(before.count(b"\n\n" + item + b"\n") for item in (old, new)) != 1):
        raise ValueError("Changed managed boundaries")
    if new in before:
        return {"agent": agent, "action": "unchanged"}
    if apply:
        _write_instruction(path, before, before.replace(old, new, 1))
    return {"agent": agent, "action": "restore" if rollback else "compact",
            "byte_delta": len(new)-len(old), "applied": apply}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", required=True, choices=("codex", "claude"))
    parser.add_argument("--rollback", action="store_true")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    # Both versions recognize v1 receipts and both exact blocks, leave legacy
    # blocks unchanged on enable, and recheck file bytes before replacement.
    if version("agentfoundry") not in ("1.3.0", "1.5.0rc1"):
        parser.error("Use the installed AgentFoundry 1.3.0 or 1.5.0rc1 interpreter")
    print(json.dumps(migrate(Path.home(), **vars(args))))
