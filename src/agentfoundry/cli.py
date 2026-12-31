"""JSON-first command line for local inspection and controlled mutations."""
import argparse
import json
import sqlite3
import sys
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory

from . import adaptive, adaptive_metrics, auto, harness, insights, instructions, model_registry, native, runtime, runtime_config, runtime_rtk, setup, telemetry
from .adapters import AGENTS, find_project, log_dir
from .filesystem import find_executable, read_regular
from .guardian import Guardian
from .project import global_matches, initialize, project_profile, project_status, promotion_plan, rollback_project
from .registry import Registry, unique_object
from .router import LEVELS, PROFILES, TASKS, profile_skills, route

def database_path(explicit: Path | None) -> Path:
    return explicit.absolute() if explicit is not None else Path.home() / ".agentfoundry" / "metrics.sqlite"


def emit(value, *, compact: bool = False) -> None:
    print(json.dumps(value, separators=(",", ":")) if compact else json.dumps(value, indent=2))


def require_confirmation(args, plan) -> bool:
    if not args.apply:
        return False
    if args.yes:
        return True
    if not sys.stdin.isatty():
        raise ValueError("Use --apply --yes after inspecting a dry run")
    print(json.dumps(plan, indent=2), file=sys.stderr)
    try:
        return input("Apply the displayed plan? [y/N] ").strip().lower() in {"y", "yes"}
    except EOFError as exc:
        raise ValueError("Use --apply --yes after inspecting a dry run") from exc


def scope_args(parser) -> None:
    parser.add_argument("--agent", choices=AGENTS, required=True)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--project", type=Path, help="Project root. Defaults to the current directory.")
    scope.add_argument("--global", dest="global_scope", action="store_true", help="Current user's home")


def mutation_intent(parser) -> None:
    intent = parser.add_mutually_exclusive_group()
    intent.add_argument("--dry-run", action="store_true", help="Validate and show the plan, the default.")
    intent.add_argument("--apply", action="store_true", help="Request a write after validating the plan.")
    parser.add_argument("--yes", action="store_true", help="Confirm --apply noninteractively.")


def mutation_args(parser) -> None:
    scope_args(parser)
    mutation_intent(parser)


def current_project(explicit: Path | None) -> Path | None:
    return explicit.absolute() if explicit is not None else find_project(Path.cwd())


def guardian_for(args, catalog: Registry, *, read_only: bool = False) -> Guardian:
    project = None if args.global_scope else current_project(args.project)
    if project is None:
        if not (read_only or args.global_scope):
            raise ValueError("No project detected. Select --project or use explicit --global.")
        return Guardian(catalog, Path.home(), args.agent, "global")
    return Guardian(catalog, project, args.agent)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="agentfoundry", description=__doc__)
    root.add_argument("--version", action="version", version="%(prog)s " + version("agentfoundry"))
    commands = root.add_subparsers(dest="command", required=True)
    from . import tasks
    tasks.parser(commands)
    efficiency = commands.add_parser("efficiency", help="Offline trajectory analysis or JSON simulation")
    efficiency.add_argument("action", choices=("history", "simulate", "evaluate", "backtest"))
    efficiency.add_argument("--steps", action="store_true", help="Include usage intervals in history")
    efficiency.add_argument("--db", type=Path)
    for client in ("codex", "claude"):
        efficiency.add_argument("--" + client, type=Path)
    commands.add_parser("doctor")
    onboarding = commands.add_parser("setup", help="Configure AgentFoundry globally for detected clients.")
    onboarding.add_argument("--agent", choices=(*AGENTS, "both"), help="Select clients (default: detected).")
    onboarding.add_argument("--amr", action="store_true", help="Enable NATIVE AMR where it is off.")
    mutation_intent(onboarding)
    for action in ("enable", "disable"):
        integration = commands.add_parser(action)
        scope = integration.add_mutually_exclusive_group()
        scope.add_argument("--agent", choices=AGENTS, help="Defaults to both clients")
        scope.add_argument("--project", type=Path, help="Set a project policy in global AgentFoundry state")
        if action == "enable":
            integration.add_argument("--rtk", type=Path, help="Install the pinned local Windows RTK binary")
        integration.add_argument("--adaptive-events", action="store_true",
                                 help="On enable, add subagent hooks. On disable, remove only those hooks.")
        mutation_intent(integration)
    feature = commands.add_parser("feature").add_subparsers(dest="action", required=True)
    for action in ("status", "probe", "enable", "disable"):
        adaptive_command = feature.add_parser(action)
        adaptive_command.add_argument("feature", choices=("adaptive-model-routing",))
        adaptive_command.add_argument("--agent", choices=AGENTS, help="Limit global configuration to one client.")
        adaptive_command.add_argument("--project", type=Path, help="Override or inspect a project. Default: global scope.")
        if action in {"enable", "disable"}:
            mutation_intent(adaptive_command)
        if action == "enable":
            adaptive_command.add_argument("--mode", type=str.upper, choices=("SHADOW", "NATIVE"), default="SHADOW")
            adaptive_command.add_argument("--registry", type=Path, help="Model registry JSON for this client and scope.")
        if action == "disable":
            adaptive_command.add_argument("--inherit", action="store_true", help="Remove the override for --project.")
    explanation = commands.add_parser("explain")
    explanation.add_argument("prompt", nargs="?", help="Read the task from stdin if omitted")
    explanation.add_argument("--agent", choices=AGENTS, default="codex")
    explanation.add_argument("--profile", choices=("AUTO", *PROFILES), default="AUTO")
    explanation.add_argument("--project", type=Path)
    workflow = commands.add_parser("workflow", help="Route a task read from standard input when AUTO guidance is absent.")
    workflow.add_argument("--agent", choices=AGENTS, required=True)
    workflow.add_argument("--project", type=Path)
    hook = commands.add_parser("runtime-hook")
    hook.add_argument("agent", choices=AGENTS)
    rtk = commands.add_parser("rtk")
    rtk.add_argument("operation", choices=tuple(runtime_rtk.COMMANDS))
    rtk.add_argument("--raw", action="store_true")
    init = commands.add_parser("init")
    status = commands.add_parser("status")
    init.add_argument("--project", type=Path, help="Defaults to the detected project")
    init.add_argument("--profile", choices=PROFILES)
    init.add_argument("--rollback", action="store_true", help="Reverse this project's managed onboarding")
    status_scope = status.add_mutually_exclusive_group()
    status_scope.add_argument("--project", type=Path, help="Check this project")
    status_scope.add_argument("--global", dest="global_scope", action="store_true", help="Check only global skills")
    status.add_argument("--probe", action="store_true", help="Query isolated native catalogs without a model turn.")
    status.add_argument("--json", action="store_true")
    status.add_argument("--promotion-plan", action="store_true", help="Plan global promotion without writing.")
    mutation_intent(init)
    scope_args(commands.add_parser("inventory"))
    skills = commands.add_parser("skills").add_subparsers(dest="action", required=True)
    listing = skills.add_parser("list")
    listing.add_argument("--status", choices=("approved", "candidate", "pending"))
    skill_inspect = skills.add_parser("inspect")
    skill_inspect.add_argument("id")
    scope_args(skill_inspect)
    scope_args(skills.add_parser("audit"))
    for name in ("install", "uninstall", "restore"):
        mutation = skills.add_parser(name)
        mutation.add_argument("identifier")
        mutation_args(mutation)
    sync = skills.add_parser("sync")
    sync.add_argument("identifiers", nargs="*")
    sync.add_argument("--profile", choices=PROFILES)
    mutation_args(sync)

    routing = commands.add_parser("route")
    routing.add_argument("task", choices=TASKS)
    routing.add_argument("--agent", choices=AGENTS, required=True)
    routing.add_argument("--complexity", choices=LEVELS, default="medium")
    routing.add_argument("--risk", choices=LEVELS, default="low")
    routing.add_argument("--design-system", choices=("corefoundry",))
    routing.add_argument("--trivial", action="store_true")

    accounting = commands.add_parser("telemetry").add_subparsers(dest="action", required=True)
    collector = accounting.add_parser("collect")
    collector.add_argument("--agent", choices=("all", *AGENTS), default="all")
    collector.add_argument("--logs", type=Path, help="Read an explicit log directory instead of the default.")
    usage = accounting.add_parser("summary")
    usage.add_argument("--json", action="store_true")
    usage.add_argument("--by", choices=tuple(telemetry.VIEWS), default="agent-model")
    usage.add_argument("--agent", choices=AGENTS)
    usage.add_argument("--project", type=Path, help="Filter by the recorded project directory")
    usage.add_argument("--model")
    usage.add_argument("--session", help="Pseudonymous run ID from --by session")
    usage_compare = accounting.add_parser("compare")
    usage_compare.add_argument("baseline")
    usage_compare.add_argument("comparison")
    adaptive_report = accounting.add_parser("adaptive")
    adaptive_report.add_argument("--agent", choices=AGENTS)
    adaptive_report.add_argument("--session", help="Pseudonymous parent session ID")
    for subparser in (collector, usage, usage_compare, adaptive_report):
        subparser.add_argument("--db", type=Path)

    benchmarks = commands.add_parser("benchmark").add_subparsers(dest="action", required=True)
    compare = benchmarks.add_parser("compare")
    compare.add_argument("--file", type=Path, help="Compare a JSON fixture instead of stored evaluations.")
    record = benchmarks.add_parser("record")
    record.add_argument("--case", required=True)
    record.add_argument("--variant", required=True, choices=("with-skills", "without-skills"))
    for name in harness.METRICS:
        record.add_argument("--" + name.replace("_", "-"), type=float if name in {"quality", "originality"} else int)
    for subparser in (record, compare):
        subparser.add_argument("--db", type=Path)
    return root


def _skills(args, catalog: Registry):
    match args.action:
        case "list":
            return [asdict(entry) for entry in catalog.entries.values() if not args.status or args.status == entry.status]
        case "inspect":
            entry = catalog.get(args.id)
            installations = guardian_for(args, catalog, read_only=True).inventory()
            candidates = catalog.detected(args.agent)
            return {**asdict(entry), "upstream_review": catalog.upstream(entry.id), "installations": [
                row for row in installations + candidates if row["id"] == entry.id
            ]}
        case "audit":
            guardian = guardian_for(args, catalog, read_only=True)
            return {**guardian.audit(),
                    "external_candidates": catalog.detected(args.agent) if guardian.scope == "global" else []}

    guardian = guardian_for(args, catalog)
    if guardian.scope == "project":
        project_profile(guardian.root)
    if args.action == "sync":
        if args.profile and args.identifiers:
            raise ValueError("Choose a profile or skill identifiers")
        if not args.profile and not args.identifiers:
            raise ValueError("Supply a profile or at least one identifier")
        argument = profile_skills(args.profile) if args.profile else args.identifiers
    else:
        argument = args.identifier

    if args.yes and not args.apply:
        raise ValueError("--yes requires --apply")
    operation = getattr(guardian, args.action)
    plan = operation(argument, apply=False)
    if require_confirmation(args, plan):
        if guardian.scope == "project" and not args.yes:
            project_profile(guardian.root)
        return {"applied": True, "result": operation(argument, apply=True)}
    if args.apply:
        raise ValueError("Operation cancelled")
    return {"applied": False, "result": plan}


def run(args):
    if args.command == "task":
        from . import tasks
        return tasks.run(args, database_path(args.db))
    if args.command == "efficiency":
        from . import efficiency
        if args.action == "history":
            from .trajectories import history
            return history(database_path(args.db), args.codex, args.claude, args.steps)
        data = sys.stdin.read(1048577)
        if len(data) > 1048576:
            raise ValueError("Scenario too large")
        return efficiency.analyze(args.action, json.loads(data, object_pairs_hook=unique_object))
    if args.command == "feature":
        home = Path.home()
        project = None
        registry_path = getattr(args, "registry", None)
        if not args.agent and (args.project is not None or registry_path is not None):
            raise ValueError("--project and --registry require --agent")
        agents = (args.agent,) if args.agent else AGENTS
        if args.project is not None:
            cwd = args.project.absolute()
            # Use the same project boundary as the AUTO hook.
            root, _ = auto.detect(cwd)
            project = root or cwd
        if args.action in {"status", "probe"}:
            result = {agent: adaptive.status(home, project, agent) for agent in agents}
            if args.action == "probe":
                hooks = runtime_config.status(home, include_launcher=True)
                for agent, info in result.items():
                    info.update(capabilities=model_registry.probe(home, project, agent), runtime_hooks=hooks[agent])
            return result[args.agent] if args.agent else result
        if args.yes and not args.apply:
            raise ValueError("--yes requires --apply")
        registry = None
        mode = args.mode if args.action == "enable" else "INHERIT" if args.inherit else "OFF"
        if mode == "INHERIT" and project is None:
            raise ValueError("--inherit requires --project")
        if registry_path is not None:
            data = json.loads(read_regular(registry_path.absolute()), object_pairs_hook=unique_object)
            if data is None:
                raise ValueError("Registry must be an object")
            registry = model_registry.registry(args.agent, data)
        plans = {agent: adaptive.configure(home, project, agent, mode, registry) for agent in agents}
        if require_confirmation(args, plans[args.agent] if args.agent else plans):
            plans = {agent: adaptive.configure(home, project, agent, mode, registry, apply=True) for agent in agents}
        elif args.apply:
            raise ValueError("Operation cancelled")
        return plans[args.agent] if args.agent else plans
    if args.command in {"enable", "disable"}:
        if args.yes and not args.apply:
            raise ValueError("--yes requires --apply")
        enable = args.command == "enable"
        home = Path.home()
        agents = (args.agent,) if args.agent else AGENTS
        launcher = Path(sys.argv[0]).absolute()
        rtk = getattr(args, "rtk", None)
        adaptive_events = getattr(args, "adaptive_events", False)
        if args.project is not None and rtk is not None:
            raise ValueError("--rtk is a global installation option")
        if args.project is not None and adaptive_events:
            raise ValueError("--adaptive-events is a client integration option")
        if args.project is not None:
            cwd = args.project.absolute()
            root, _ = auto.detect(cwd)
            operation = lambda apply: runtime_config.project_policy(home, root or cwd, enable, apply=apply)
        else:
            def operation(apply):
                instruction_plan = []
                if not adaptive_events:
                    instruction_plan = [instructions.configure(home, agent, enable) for agent in agents]
                result = runtime_config.configure(home, agents, enable, launcher, apply=apply,
                                                  adaptive_events=adaptive_events)
                if apply and not adaptive_events:
                    instruction_plan = [instructions.configure(home, agent, enable, apply=True) for agent in agents]
                result["instructions"] = instruction_plan
                if rtk is not None:
                    result["rtk"] = str(runtime_rtk.binary(home))
                return result

        plan = operation(False)
        if rtk is not None:
            runtime_rtk.install(home, rtk.absolute(), apply=False)
        if require_confirmation(args, plan):
            if rtk is not None:
                runtime_rtk.install(home, rtk.absolute(), apply=True)
            return operation(True)
        if args.apply:
            raise ValueError("Operation cancelled")
        return plan
    if args.command == "explain":
        prompt = args.prompt if args.prompt is not None else sys.stdin.read(runtime.MAX_INPUT)
        cwd = args.project.absolute() if args.project else Path.cwd()
        return runtime.explain(prompt, cwd, args.agent, Path.home(), profile=args.profile)
    if args.command == "workflow":
        prompt = sys.stdin.read(runtime.MAX_INPUT + 1)
        if len(prompt) > runtime.MAX_INPUT:
            raise ValueError("Task exceeds input limit")
        return runtime.fallback(prompt, args.project.absolute() if args.project else Path.cwd(), args.agent, Path.home())
    if args.command == "telemetry":
        db = database_path(args.db)
        if args.action == "adaptive":
            return adaptive_metrics.rows(db, agent=args.agent, session=args.session)
        if args.action == "collect":
            if args.logs is not None and args.agent == "all":
                raise ValueError("--logs requires --agent codex or --agent claude")
            agents = {}
            for agent in AGENTS if args.agent == "all" else (args.agent,):
                logs = args.logs.absolute() if args.logs is not None else log_dir(Path.home(), agent)
                if args.logs is None and not logs.exists():
                    agents[agent] = {"runs_processed": 0, "state": "logs_missing"}
                    continue
                agents[agent] = {"runs_processed": telemetry.collect(db, agent, logs), "state": "collected"}
            return {"runs_processed": sum(row["runs_processed"] for row in agents.values()),
                    "basis": "observed_local_logs", "agents": agents}
        if args.action == "compare":
            return {"basis": "observed_local_logs",
                    **telemetry.compare_runs(db, args.baseline, args.comparison)}
        rows = telemetry.summary(db, by=args.by, agent=args.agent, model=args.model,
                                 session=args.session, project=args.project)
        result = {"basis": "observed_local_logs", "estimated_tokens": None,
                  "actual_provider_quota": None, "runs": rows}
        scope = dict(agent=args.agent, session=args.session, project=args.project, model=args.model)
        automatic = runtime.metrics(db, **scope)
        if automatic:
            result["runtime"] = automatic
            if args.by == "session":
                result["runtime_turns"] = runtime.metrics(db, **scope, by_turn=True)
        result["insights"] = insights.report(db, **scope)
        if not rows and not automatic:
            filtered = any(value is not None for value in (args.agent, args.model, args.session, args.project))
            result["message"] = ("No observed metrics match the filters." if filtered else
                                 "No observed metrics yet. Run agentfoundry telemetry collect.")
        return result
    if args.command == "benchmark":
        if args.action == "record":
            item = {"case": args.case, "with_skills": args.variant == "with-skills",
                    **{name: getattr(args, name) for name in harness.METRICS}}
            return harness.record(database_path(args.db), item)
        rows = json.loads(read_regular(args.file.absolute())) if args.file else harness.recorded(database_path(args.db))
        return harness.compare(rows)

    if args.command == "route":
        trivial = args.trivial
        warning = None
        try:
            preference = project_profile(current_project(None))
        except (ValueError, OSError, RecursionError):
            warning = "Project receipt unavailable. Using default routing without the trivial shortcut."
            preference, trivial = None, False
        report = route(args.task, args.complexity, args.risk, args.agent, trivial=trivial,
                       design_system=args.design_system, preference=preference)
        if warning:
            report["warnings"].insert(0, warning)
        for warning in report["warnings"]:
            print(f"agentfoundry: warning: {warning}", file=sys.stderr)
        return report
    catalog = Registry()
    if args.command in {"init", "status"}:
        project = None if getattr(args, "global_scope", False) else current_project(args.project)
        if args.command == "status":
            result = project_status(project, catalog)
            home = Path.home()
            result["runtime"] = runtime_config.status(home)
            result["global_instructions"] = {}
            for agent in AGENTS:
                try:
                    plan = instructions.configure(home, agent, True)
                    result["global_instructions"][agent] = "installed" if plan["action"] == "unchanged" else "absent"
                except (OSError, ValueError):
                    result["global_instructions"][agent] = "conflict"
            if project is not None:
                result["runtime_project_enabled"] = runtime_config.project_enabled(home, project)
            result["features"] = feature_states(home, project, result)
            if args.probe:
                if project is None:
                    with TemporaryDirectory(prefix="agentfoundry-global-status-") as directory:
                        probe_status(Path(directory), catalog, result)
                else:
                    probe_status(project, catalog, result)
            if args.promotion_plan:
                result["global_promotion"] = promotion_plan(catalog)
            return result
        if project is None:
            raise ValueError("No project detected. Select an existing directory with --project.")
        if args.yes and not args.apply:
            raise ValueError("--yes requires --apply")
        if args.rollback and args.profile:
            raise ValueError("--rollback cannot be combined with --profile")
        operation = rollback_project if args.rollback else initialize
        options = {} if args.rollback else {"profile": args.profile}
        plan = operation(project, catalog, apply=False, **options)
        if require_confirmation(args, plan):
            return {"applied": True, "result": operation(project, catalog, apply=True, **options)}
        if args.apply:
            raise ValueError("Operation cancelled")
        return {"applied": False, "result": plan}
    if args.command == "doctor":
        executables, sources = {}, {}
        for agent in AGENTS:
            try:
                executables[agent], sources[agent] = native.resolve_executable(agent)
            except ValueError as exc:
                executables[agent], sources[agent] = None, str(exc)
        return {"python": sys.version.split()[0], "sqlite": sqlite3.sqlite_version,
                "uv": find_executable("uv"), "rtk": find_executable("rtk"),
                "git": find_executable("git"), "node": find_executable("node"),
                **executables, "executable_sources": sources,
                "catalog_entries": len(catalog.entries), "catalog_issues": catalog.audit(),
                "runtime": runtime_config.status(Path.home())}
    if args.command == "inventory":
        guardian = guardian_for(args, catalog, read_only=True)
        return {"installations": guardian.inventory(),
                "external_candidates": catalog.detected(args.agent) if guardian.scope == "global" else []}
    if args.command == "skills":
        return _skills(args, catalog)
    raise ValueError("Unknown command")


def probe_status(project: Path, catalog: Registry, result: dict) -> None:
    for agent, evidence in result["agents"].items():
        expected = set(evidence["managed"] + evidence["matching_unmanaged"] + evidence["inherited"])
        if expected:
            evidence["discovery"] = native.probe(project, agent, expected, inherited=global_matches(catalog, agent))


def feature_states(home: Path, project: Path | None, result: dict) -> dict:
    features = {}
    for agent, hooks in result["runtime"].items():
        enabled = hooks["configured"] and result.get("runtime_project_enabled", True)
        try:
            model = adaptive.status(home, project, agent)
            amr = {key: model[key] for key in ("source", "mode", "effective_mode", "pending_mode")}
        except (OSError, ValueError, RecursionError):
            amr = dict(source=None, mode=None, effective_mode=None, pending_mode=None)
        features[agent] = {
            "auto": dict(configured=hooks["configured"], enabled=enabled, execution=hooks["execution"]),
            "amr": {**amr, "hook_events_configured": hooks.get("adaptive_events", False)},
            "skill_composition": dict(enabled=enabled, activation="eligible AUTO routes"),
            "context_router": dict(enabled=enabled, activation="eligible repository tasks", actual_context=None),
        }
    return features


def show_status(result: dict) -> None:
    print(f"AgentFoundry status | {result['project'] or 'global'}")
    if result.get("profile"):
        print(f"Project profile: {result['profile']}")
    for agent, row in result["agents"].items():
        print(f"\n{agent}")
        print(f"  Installed files: {len(row['global_installed'])} global, "
              f"{len(row['managed'])} managed project, {len(row['matching_unmanaged'])} existing project")
        inherited = str(len(row["inherited"])) if result["scope"] == "project" else "applies in project scope"
        print(f"  Inherited: {inherited}")
        discovery = row["discovery"]
        if isinstance(discovery, dict):
            source = discovery.get("executable_source")
            detail = discovery.get("reason") or f"{len(discovery.get('discovered', []))} skills"
            print(f"  Discovery: {discovery['state']} ({detail}{', ' + source if source else ''})")
            if discovery.get("missing"):
                print(f"  Missing from native catalog: {', '.join(discovery['missing'])}")
        else:
            print("  Discovery: not checked (use --probe)")
        print("  Activation: not assessed by status (invocation and execution require a real turn)")
        hook_state = result["runtime"][agent]
        print(f"  AUTO hooks: {'configured' if hook_state['configured'] else 'not configured'} "
              f"({hook_state['execution']})")
        print(f"  Global workflow instructions: {result['global_instructions'][agent]}")
        features = result["features"][agent]
        amr = features["amr"]
        print(f"  AMR: {amr['effective_mode'] or 'unavailable'} ({amr['source'] or 'unknown source'})"
              f"; lifecycle hooks {'configured' if amr['hook_events_configured'] else 'not configured'}")
        for key, label in (("skill_composition", "Skill Composition"), ("context_router", "Context Router")):
            feature = features[key]
            print(f"  {label}: {feature['activation'] if feature['enabled'] else 'inactive in this scope'} (policy)")
        for key in ("drifted", "missing"):
            if row[key]:
                print(f"  {key.capitalize()}: {', '.join(row[key])}")
    for agent, entries in result.get("global_promotion", {}).items():
        print(f"\nGlobal promotion | {agent}")
        for item in entries:
            print(f"  {item['action']} {item['id']}: {item.get('reason') or item.get('target', '')}")


def show_summary(result: dict) -> None:
    print("Telemetry | Observed local metrics (provider quota unavailable)")
    rows = result["runs"]
    if "message" in result:
        print(result["message"])
    if rows:
        _show_usage_rows(rows)
    turns = result.get("runtime_turns", [])
    if turns:
        print("\nAUTO turns")
        _show_usage_rows([{key: value for key, value in row.items() if key != "skills_recommended"} for row in turns])
    if turns or rows and "run_id" in rows[0]:
        print("Use --json for full pseudonymous session and turn IDs.")
    _show_insights(result["insights"])


def _count_labels(counts: dict | None) -> str:
    if counts is None:
        return "unavailable"
    ranked = sorted(counts, key=lambda name: (-counts[name], name))
    return ", ".join(f"{name} {counts[name]}" for name in ranked[:6]) or "none recorded"


def _show_insights(report: dict) -> None:
    if report["model_filter_basis"]:
        print("Model filter matches observed parent sessions, not recommendations or child models.")
    for agent, data in report["clients"].items():
        auto, amr, context, usage = (data[key] for key in ("auto", "amr", "context", "usage"))
        print(f"\nInsights | {agent}")
        for item in data.get("efficiency") or ():
            print(f"  Guidance {item['mechanism']} {item['reason']}: {item['emissions']} emissions, "
                  f"{item['bytes']} bytes, {item['chars']} chars, {item['estimated_tokens']} estimated tokens, "
                  f"{item['elapsed_us']} us total before recording, {item['deduplicated']} duplicate warnings removed")
        if data["activation"] is not None:
            for event in data["activation"]:
                print(f"  Activation {event['mechanism']} {event['kind']} "
                      f"({'correlated' if event['correlated'] else 'uncorrelated'}): {event['count']}")
        if not (auto["turns"] or amr["decisions"] or amr["children_invoked"] or amr["children_stopped"]
                or usage["observed_sessions"]):
            if data["activation"]:
                print("  No correlated routing or execution evidence.")
                continue
            print("  No matching evidence.")
            continue
        print(f"  AUTO: {auto['turns']} routed turns, {auto['composed_turns']} with multiple skills; "
              f"duration {auto['duration_ms'] if auto['duration_ms'] is not None else 'unavailable'} ms "
              f"({auto['timed_turns']} timed)")
        print(f"  Skills recommended (turns): {_count_labels(auto['skills_recommended_by_turn'])}")
        print(f"  Skills observed (sessions): {_count_labels(auto['skills_observed_by_session'])} "
              f"({auto['skill_sampled_sessions']} sampled)")
        print(f"  AMR recommendations: {_count_labels(amr['decisions'])}; "
              f"{amr['advanced_recommendations']} advanced-tier recommendations")
        print(f"  Models recommended: {_count_labels(amr['models_recommended'])}")
        print(f"  Models observed: sessions [{_count_labels(usage['models_observed'])}]; "
              f"children [{_count_labels(amr['child_models_observed'])}]")
        print(f"  Managed children: {amr['children_invoked']} starts, {amr['children_stopped']} stops; "
              f"tokens {amr['child_tokens'] if amr['child_tokens'] is not None else 'unavailable'} "
              f"({amr['children_with_tokens']} measured), "
              f"duration {amr['child_duration_ms'] if amr['child_duration_ms'] is not None else 'unavailable'} ms "
              f"({amr['children_with_duration']} timed)")
        print(f"  Sessions with token fields: {usage['sessions_with_token_fields']}/{usage['observed_sessions']}; "
              f"with duration: {usage['sessions_with_duration']}/{usage['observed_sessions']}")
        print(f"  Context recommendations: {_count_labels(context['recommendations'])}; "
              f"{context['paths']} paths ({context['changed_paths']} changed)")
        knowledge = data["knowledge"]
        print(f"  Knowledge reuse: {knowledge['references_suggested']} references suggested, "
              f"{knowledge['metadata_cache_hits']} metadata cache hits, "
              f"{knowledge['obsolete_excluded']} obsolete excluded; use not verified")
        for week in data["weeks"]:
            print(f"  Week {week['week_start_utc']} UTC: {week.get('observed_sessions', 0)} observed sessions, "
                  f"{week.get('auto_turns', 0)} routed turns")
        if usage["sessions_without_start"]:
            print(f"  Excluded from trend: {usage['sessions_without_start']} sessions without a start time")
        for project in data["projects"][:6]:
            print(f"  Project {project['project_id'][:12]}: {project.get('observed_sessions', 0)} observed sessions, "
                  f"{project.get('auto_turns', 0)} routed turns")
        if len(data["projects"]) > 6:
            print("  Use --json for all project IDs and counts.")
    for statement in report["limitations"]:
        print(f"- {statement}")


def _show_usage_rows(rows: list[dict]) -> None:
    labels = {"run_id": "Session", "session": "Session", "input_tokens": "Provider input",
              "total_input_tokens": "Total input", "cached_input_tokens": "Cache read",
              "cache_creation_input_tokens": "Cache created", "output_tokens": "Output",
              "reasoning_tokens": "Reasoning", "duration_ms": "Duration (ms)", "tool_calls": "Tools",
              "started_at": "Started (UTC)", "finished_at": "Finished (UTC)"}
    keys = list(rows[0])
    table = [[labels.get(key, key.capitalize()) for key in keys]]
    for row in rows:
        table.append([str(row[key])[:12] if key in {"run_id", "session", "turn"}
                      else str(row[key]) if row[key] is not None else "-" for key in keys])
    widths = [max(map(len, column)) for column in zip(*table)]
    for row in table:
        print("  ".join(value.ljust(width) for value, width in zip(row, widths)).rstrip())


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    if args.command == "runtime-hook":
        try:
            data = sys.stdin.buffer.read(runtime.MAX_INPUT + 1)
            response = runtime.event(args.agent, telemetry.mapping(json.loads(data)), Path.home()) if len(data) <= runtime.MAX_INPUT else {}
        except (OSError, ValueError, sqlite3.Error, RecursionError):
            response = {}
        emit(response, compact=True)
        return 0
    try:
        if args.command == "setup":
            return setup.run(args)
        if args.command == "rtk":
            return runtime_rtk.run(Path.home(), args.operation, raw=args.raw)
        result = run(args)
    except (ValueError, OSError, sqlite3.Error, RecursionError) as exc:
        print(f"agentfoundry: {exc}", file=sys.stderr)
        return 1
    if args.command == "status" and not args.json:
        show_status(result)
    elif args.command == "telemetry" and args.action == "summary" and not args.json:
        show_summary(result)
    else:
        emit(result, compact=args.command == "route")
    issues = isinstance(result, dict) and (result.get("issues") or result.get("catalog_issues"))
    return 1 if issues else 0


if __name__ == "__main__":
    raise SystemExit(main())
