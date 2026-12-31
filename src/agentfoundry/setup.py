"""One-time global onboarding using the existing ownership-aware writers."""
import sqlite3
import sys
from pathlib import Path

from . import adaptive, instructions, native, runtime_config
from .adapters import AGENTS
from .guardian import Guardian
from .project import selected
from .registry import Registry

NAMES = {"codex": "Codex", "claude": "Claude Code"}


def _ask(prompt):
    try:
        return input(prompt).strip().lower()
    except (EOFError, KeyboardInterrupt) as exc:
        raise ValueError("Setup cancelled") from exc


def run(args):
    if args.yes and not args.apply:
        raise ValueError("--yes requires --apply")
    interactive = sys.stdin.isatty() and not (args.dry_run or args.yes)
    if args.apply and not (args.yes or interactive):
        raise ValueError("Use --apply --yes to consent to unattended setup.")

    requested = (args.agent,) if args.agent in AGENTS else AGENTS
    agents = tuple(agent for agent in requested if native.resolve_executable(agent)[0])
    if not agents:
        raise ValueError("No Codex or Claude Code client detected for this selection. Run agentfoundry doctor.")
    if args.agent == "both" and agents != AGENTS:
        raise ValueError("Both clients were requested, but one was not detected. Run agentfoundry doctor.")
    if interactive and len(agents) == 2 and args.agent is None:
        choice = _ask("Detected Codex and Claude Code. Select codex, claude, or both [both]: ")
        if choice in AGENTS:
            agents = (choice,)
        elif choice not in {"", "both"}:
            raise ValueError("Choose codex, claude, or both.")

    home, launcher = Path.home(), Path(sys.argv[0]).absolute()
    catalog = Registry()
    amr = args.amr
    states = {agent: adaptive.status(home, None, agent) for agent in agents}
    if interactive and not amr and any(state["mode"] == "OFF" and not state["pending_mode"]
                                       for state in states.values()):
        amr = _ask("Enable optional native model routing (AMR) where it is off? [y/N]: ") in {"y", "yes"}

    operations = {}
    for agent, state in states.items():
        mode = state["pending_mode"] or state["mode"]
        if amr and mode == "OFF" and state["pending_mode"] is None:
            mode = "NATIVE"
        operations[agent] = mode
        try:
            guardian = Guardian(catalog, home, agent, "global")
            skills = guardian.sync(selected(catalog, agent), apply=False, reuse_existing=True)
            hooks = runtime_config.configure(home, (agent,), True, launcher, apply=False,
                                             adaptive_events=mode == "NATIVE")["hooks"][0]
            instruction = instructions.configure(home, agent, True)
            if mode != state["mode"] or state["pending_mode"] is not None:
                adaptive.configure(home, None, agent, mode, apply=False)
            else:
                adaptive.verify_global(home, agent)
        except (OSError, ValueError) as exc:
            raise ValueError(f"{NAMES[agent]} preflight: {exc}") from exc

        print(f"{NAMES[agent]}: AUTO {hooks['action']} ({hooks['path']}), AMR {state['mode']} -> {mode}")
        print(f"  instructions {instruction['action']}: {instruction['path']}")
        for skill in skills:
            print(f"  {skill['action']}: {skill['target']}")

    if not (interactive or args.apply):
        print("Preview only. Use setup in a terminal or add --apply --yes.")
        return 0
    if interactive and _ask("Apply this global setup? [y/N]: ") not in {"y", "yes"}:
        raise ValueError("Setup cancelled")

    for agent, mode in operations.items():
        step = "skills"
        try:
            guardian = Guardian(catalog, home, agent, "global")
            identifiers = selected(catalog, agent)
            guardian.sync(identifiers, apply=True, reuse_existing=True)
            step = "AUTO"
            runtime_config.configure(home, (agent,), True, launcher, apply=True,
                                     adaptive_events=mode == "NATIVE")
            step = "instructions"
            instructions.configure(home, agent, True, apply=True)
            step = "AMR"
            state = states[agent]
            if mode != state["mode"] or state["pending_mode"] is not None:
                adaptive.configure(home, None, agent, mode, apply=True)
            step = "verification"
            hooks = runtime_config.status(home)[agent]
            skills = guardian.sync(identifiers, apply=False, reuse_existing=True)
            installed_mode = adaptive.verify_global(home, agent)
            if (not hooks["configured"] or (mode == "NATIVE" and not hooks.get("adaptive_events"))
                    or any(skill["action"] == "install" for skill in skills) or installed_mode != mode):
                raise ValueError("Configuration does not match the planned setup.")
        except (OSError, ValueError, sqlite3.Error, RecursionError) as exc:
            raise ValueError(f"{NAMES[agent]} {step}: {exc}. Completed steps may remain; rerun setup after resolving it.") from exc

        print(f"{NAMES[agent]}: verified local configuration. Open a new {NAMES[agent]} session.")
        if agent == "codex":
            print("  Review AgentFoundry hooks in /hooks and approve them if required.")
    return 0
