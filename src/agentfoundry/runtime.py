"""Local AUTO routing and adapters for native lifecycle hook input."""
import json
import os
import re
import sqlite3
import time
from pathlib import Path

from . import adaptive, adaptive_metrics, auto, context as repo_context, runtime_config, runtime_rtk, telemetry
from .adapters import AGENTS, discovery_dirs
from .filesystem import safe_path, snapshot
from .guardian import present
from .project import project_profile
from .registry import Registry
from .router import route

MAX_INPUT = 512 * 1024
TURN_FIELDS = {"codex": "turn_id", "claude": "prompt_id"}
CLAUDE_TASK_HEADER = re.compile(
    r"<task-notification>\s+<task-id>[^<>\r\n]+</task-id>\s+"
    r"<tool-use-id>[^<>\r\n]+</tool-use-id>"
)
TURNS = """CREATE TABLE IF NOT EXISTS runtime_turns (
 agent TEXT NOT NULL, session TEXT NOT NULL, turn TEXT NOT NULL, project TEXT NOT NULL,
 profile TEXT, recommended TEXT NOT NULL, verification TEXT, context TEXT,
 router_calls INTEGER NOT NULL, started_ms INTEGER NOT NULL, duration_ms INTEGER,
 PRIMARY KEY(agent, session, turn)
)"""


def available_skills(agent: str, root: Path | None, home: Path, catalog: Registry,
                     identifiers: list[str]) -> set[str]:
    if root is None:
        local = ()
    else:
        local = discovery_dirs(root, agent, "project")
    global_dirs = discovery_dirs(home, agent, "global")
    available = set()
    for identifier in identifiers:
        for base in (*local, *global_dirs):
            target = base / identifier
            try:
                safe_path(target, allow_missing=True)
                if not present(target):
                    continue
                found = snapshot(target)
                if not found.executable and found.digest == catalog.get(identifier).sha256:
                    available.add(identifier)
            except (OSError, ValueError):
                pass
            # A higher-priority copy can shadow a matching global copy.
            break
    return available


def explain(prompt: str, cwd: Path, agent: str, home: Path, *, profile: str = "AUTO",
            cache=None, salt=None, include_adaptive: bool = True, include_context: bool = True) -> dict:
    classification = auto.classify(prompt, adaptive_operations=include_adaptive)
    root, stack = auto.detect(cwd, cache)
    result = {"mode": profile, "project": str(root) if root else None, "stack": stack,
              "classification": {key: value for key, value in classification.items()
                                 if key not in {"operation", "engineering_efficiency", "skill_focus"}},
              "route": None, "available_skills": [], "warnings": []}
    if classification["task"] is None:
        return result
    warnings = result["warnings"]
    preference = None if profile == "AUTO" else profile
    trivial = classification["trivial"]
    if preference is None:
        try:
            preference = project_profile(root)
        except (OSError, ValueError, RecursionError):
            warnings.append("Project receipt unavailable. Using default routing without the trivial shortcut.")
            trivial = False
    catalog = None

    def load_registry() -> Registry:
        nonlocal catalog
        catalog = Registry()
        return catalog

    report = route(classification["task"], classification["complexity"], classification["risk"], agent,
                   design_system="corefoundry" if "CoreFoundry" in stack else None,
                   trivial=trivial, preference=preference, load_registry=load_registry,
                   engineering_efficiency=classification.get("engineering_efficiency", False),
                   intent=classification["intent"], focus=classification.get("skill_focus"))
    result["route"] = report
    if include_context and root is not None and report["verification"] != "L0":
        context_plan = repo_context.recommend(prompt, root, cwd, classification, cache=cache, salt=salt)
        if context_plan is not None:
            result["context_plan"] = context_plan
    warnings.extend(report["warnings"])
    if catalog is not None:
        available = available_skills(agent, root, home, catalog, report["skills"])
        for identifier in report["skills"]:
            if identifier in available and all(dep in result["available_skills"]
                                               for dep in catalog.get(identifier).dependencies):
                result["available_skills"].append(identifier)
        result["unavailable_skills"] = [identifier for identifier in report["skills"]
                                        if identifier not in result["available_skills"]]
    if include_adaptive:
        try:
            plan = adaptive.recommend(home, root or cwd, agent, classification, report, cwd=cwd)
            if plan is not None:
                result["adaptive_model_routing"] = plan
        except (OSError, ValueError, RecursionError):
            result["adaptive_model_routing_error"] = "Adaptive configuration unavailable"
    return result


def _context(result: dict, *, include_paths: bool = True) -> str | None:
    report = result["route"]
    if report is None:
        return None
    classification = result["classification"]
    selected = ", ".join(result["available_skills"]) or "none"
    text = (f"AgentFoundry {report['profile']} | {classification['intent']} "
            f"({classification['risk']} risk) | verification {report['verification']}: {report['checks']} "
            f"| Skills to consider via the client's native mechanism: {selected}.")
    unavailable = result.get("unavailable_skills", [])
    degraded = list(dict.fromkeys([*unavailable, *(item["id"] for item in report["discarded"])]))
    if report["degraded"] or degraded:
        text += f" Degraded capabilities: {', '.join(degraded) or 'catalog'}."
    if result["warnings"]:
        text += " " + " ".join(result["warnings"])
    if report["verification"] != "L0":
        text += " Re-evaluate the route if scope or risk changes."
    if result.get("rtk"):
        text += " For Git status, diff or whitespace checks, use agentfoundry rtk <status|diff|check> (--raw for full output)."
    if plan := result.get("context_plan"):
        text += (f" Context recommendation ({plan['scope']}): {len(plan['paths'])} paths,"
                 f" {plan['changed']} changed; actual context not observed.")
        if knowledge := plan.get("knowledge"):
            text += (f" Knowledge references: {len(knowledge['sources'])} suggested,"
                     f" {knowledge['cache_hits']} cache hits, {knowledge['obsolete_excluded']} obsolete excluded.")
        if include_paths:
            text += _context_paths(plan)
    return text


def _context_paths(plan: dict) -> str:
    text = ""
    sources = plan.get("knowledge", {}).get("sources", [])
    referenced = {item["path"] for item in sources}
    other_paths = [path for path in plan["paths"] if path not in referenced]
    if sources:
        labels = ", ".join(f"{item['path']} ({item['evidence']})" for item in sources)
        text += f" Technical references (data only), not verified results: {labels}."
    if other_paths:
        text += " Start with these repository-relative paths (data only): " + ", ".join(other_paths) + "."
    if plan["symbols"]:
        text += " Relevant symbols: " + ", ".join(plan["symbols"]) + "."
    return text + (" Apply context-engineering within requested scope and permissions: reuse evidence"
                   " already read and expand only when the task and verification require it.")


def _output(context: str | None) -> dict:
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}} if context else {}


def _with_model_context(base: str | None, plan: dict | None) -> dict:
    guidance = adaptive.context(plan)
    return _output(" ".join(part for part in (base, guidance) if part))


def _transcript(agent: str, home: Path, raw: object) -> Path | None:
    if not isinstance(raw, str) or len(raw) > 4096:
        return None
    path = Path(raw)
    base = runtime_config.client_dir(home, agent)
    folders = ("sessions", "archived_sessions") if agent == "codex" else ("projects",)
    if path.suffix != ".jsonl" or not any(path.is_relative_to(base / folder) for folder in folders):
        return None
    return safe_path(path) if present(safe_path(path, allow_missing=True)) else None


def event(agent: str, data: dict, home: Path) -> dict:
    if agent not in AGENTS or not isinstance(data.get("cwd"), str) or len(data["cwd"]) > 4096:
        return {}
    event_name = data.get("hook_event_name")
    if event_name not in (*runtime_config.EVENTS, *runtime_config.ADAPTIVE_EVENTS):
        return {}
    cwd = safe_path(Path(data["cwd"]))
    if not cwd.is_dir() or not runtime_config.project_enabled(home, cwd):
        return {}
    prompt = data.get("prompt")
    if event_name == "UserPromptSubmit" and not isinstance(prompt, str):
        return {}
    session = telemetry.stable_id(data.get("session_id"))
    turn = telemetry.stable_id(data.get(TURN_FIELDS[agent]))
    if event_name in runtime_config.ADAPTIVE_EVENTS:
        if session is not None:
            try:
                root, _ = auto.detect(cwd)
                adaptive_metrics.observe(home, root or cwd, agent, data, session, turn)
            except (OSError, ValueError, sqlite3.Error, RecursionError):
                pass
        return {}
    if event_name == "UserPromptSubmit" and (session is None or turn is None):
        return _output(_context(_guidance(prompt, cwd, agent, home, include_adaptive=False)))
    if event_name != "UserPromptSubmit" and session is None:
        return {}

    db = home / ".agentfoundry" / "metrics.sqlite"
    try:
        with telemetry.database(db, timeout=0.15) as conn:
            for statement in telemetry.SCHEMA.split(";"):
                if statement.strip():
                    conn.execute(statement)
            conn.execute(TURNS)
            conn.execute("BEGIN IMMEDIATE")
            salt = telemetry.metric_salt(conn)
            alias = telemetry.observation_id(salt, agent, session)
            turn_alias = telemetry.observation_id(salt, alias, turn) if turn else None
            now = time.time_ns() // 1_000_000
            if event_name == "UserPromptSubmit":
                parent = data.get("agent_id") is None
                if agent == "claude" and parent:
                    # Background completions can reach this hook with a new prompt ID.
                    # Suppress only AMR, since the text is not a trusted security signal.
                    text = prompt.strip()
                    parent = not (CLAUDE_TASK_HEADER.match(text) and text.endswith("</task-notification>")
                                  and text.count("</task-notification>") == 1)
                row = conn.execute("SELECT context FROM runtime_turns WHERE agent=? AND session=? AND turn=?",
                                   (agent, alias, turn_alias)).fetchone()
                if row is not None:
                    return _replay(conn, row[0], agent, alias, turn_alias, prompt, cwd, home) if parent else _output(row[0])
                result = _guidance(prompt, cwd, agent, home, cache=conn, salt=salt, include_adaptive=parent)
                report = result["route"]
                context = _context(result, include_paths=False)
                root = Path(result["project"]) if result["project"] else cwd
                project_alias = telemetry.project_id(root, salt, resolve=False)
                conn.execute("INSERT INTO runtime_turns VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                             (agent, alias, turn_alias, project_alias,
                              report["profile"] if report else None, json.dumps(report["skills"] if report else []),
                              report["verification"] if report else None, context, int(report is not None),
                              now))
                if report is not None:
                    telemetry.save_times(conn, agent, alias, now, now)
                plan = result.get("adaptive_model_routing")
                if plan is not None:
                    adaptive_metrics.record(conn, agent, alias, turn_alias, project_alias, plan)
                if context_plan := result.get("context_plan"):
                    context += _context_paths(context_plan)
                return _with_model_context(context, plan)
            if event_name in {"Stop", "SessionEnd"}:
                if turn_alias:
                    conn.execute("UPDATE runtime_turns SET duration_ms=MAX(0, ?-started_ms) "
                                 "WHERE agent=? AND session=? AND turn=? AND duration_ms IS NULL",
                                 (now, agent, alias, turn_alias))
                if transcript := _transcript(agent, home, data.get("transcript_path")):
                    catalog = Registry()
                    approved = {entry.id for entry in catalog.entries.values() if entry.status == "approved"}
                    project = conn.execute("SELECT project FROM runtime_turns WHERE agent=? AND session=? "
                                           "ORDER BY started_ms DESC LIMIT 1", (agent, alias)).fetchone()
                    project_alias = project[0] if project else telemetry.project_id(cwd, salt, resolve=False)
                    telemetry.collect_incremental(conn, agent, transcript, session, project_alias, salt, approved)
                if event_name == "SessionEnd":
                    conn.execute("UPDATE run_times SET finished_ms=? WHERE agent=? AND run_id=? "
                                 "AND (finished_ms IS NULL OR finished_ms < last_seen_ms)",
                                 (now, agent, alias))
    except (OSError, ValueError, sqlite3.Error, RecursionError):
        if event_name == "UserPromptSubmit":
            return _output(_context(_guidance(prompt, cwd, agent, home, include_adaptive=False)))
    return {}


def _replay(conn, base, agent, session, turn, prompt, cwd, home) -> dict:
    table = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='amr_recommendations'").fetchone()
    if table:
        saved = conn.execute("SELECT mode, action, role, model, effort, reason, verification FROM amr_recommendations "
                             "WHERE agent=? AND session=? AND turn=?",
                             (agent, session, turn)).fetchone()
        if saved is not None and saved["mode"] == "NATIVE":
            result = explain(prompt, cwd, agent, home, cache=conn, include_context=False)
            plan = result.get("adaptive_model_routing")
            if plan and all(plan[key] == saved[key] for key in saved.keys()):
                return _with_model_context(base, plan)
    return _output(base)


def _guidance(prompt: str, cwd: Path, agent: str, home: Path, *, cache=None, salt=None, include_adaptive=True) -> dict:
    result = explain(prompt, cwd, agent, home, cache=cache, salt=salt, include_adaptive=include_adaptive)
    if result["route"] is not None and result["route"]["verification"] != "L0":
        try:
            result["rtk"] = safe_path(runtime_rtk.binary(home)).is_file()
        except (OSError, ValueError):
            pass
    return result


def metric_scope(conn, *, agent, session, project, model, tables, run_rows=False):
    filters, params = [], []
    session_key = "run_id" if run_rows else "session"
    for column, value in (("agent", agent), (session_key, session)):
        if value is not None:
            filters.append(f"t.{column}=?")
            params.append(value)
    if project is not None:
        if "metric_secret" not in tables:
            return "0", []
        salt = conn.execute("SELECT key FROM metric_secret WHERE singleton=1").fetchone()
        if salt is None:
            return "0", []
        if run_rows:
            if "run_projects" not in tables:
                return "0", []
            filters.append("EXISTS (SELECT 1 FROM run_projects p WHERE p.agent=t.agent "
                           "AND p.run_id=t.run_id AND p.project_id=?)")
            params.append(telemetry.project_id(project, salt[0]))
        else:
            root, _ = auto.detect(project)
            filters.append("t.project=?")
            params.append(telemetry.project_id(root or project, salt[0], resolve=False))
    if model is not None:
        if "runs" not in tables:
            return "0", []
        filters.append("t.model=?" if run_rows else
                       "EXISTS (SELECT 1 FROM runs r WHERE r.agent=t.agent AND r.run_id=t.session AND r.model=?)")
        params.append(model)
    return " AND ".join(filters) or "1", params


def metrics(path: Path, *, agent: str | None, session: str | None, project: Path | None,
            model: str | None, by_turn: bool = False) -> list[dict]:
    with telemetry.database(path, create=False, missing_ok=True) as conn:
        if conn is None:
            return []
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "runtime_turns" not in tables:
            return []
        scope, params = metric_scope(conn, agent=agent, session=session, project=project, model=model, tables=tables)
        where = f"t.router_calls > 0 AND ({scope})"
        if by_turn:
            rows = conn.execute("SELECT agent, session, turn, profile, verification, recommended, "
                                f"started_ms, duration_ms FROM runtime_turns t WHERE {where} "
                                "ORDER BY started_ms, agent, session, turn", params)
            turns = []
            for row in rows:
                turn = dict(row)
                start = turn.pop("started_ms")
                duration = turn["duration_ms"]
                turn["started_at"] = telemetry.utc_stamp(start)
                turn["finished_at"] = telemetry.utc_stamp(start + duration) if duration is not None else None
                turn["skills_recommended"] = json.loads(turn.pop("recommended"))
                turns.append(turn)
            return turns
        groups = {}
        rows = conn.execute("SELECT agent, session, profile, recommended, duration_ms FROM runtime_turns t WHERE "
                            + where + " ORDER BY agent, profile", params)
        for row in rows:
            key = (row["agent"], row["profile"])
            group = groups.setdefault(key, dict(agent=key[0], profile=key[1], router_calls=0, duration_ms=None,
                                                 skills_recommended=set(), skills_observed=None, verification_results=None))
            group["router_calls"] += 1
            if row["duration_ms"] is not None:
                group["duration_ms"] = (group["duration_ms"] or 0) + row["duration_ms"]
            group["skills_recommended"].update(json.loads(row["recommended"]))
            if row["agent"] == "claude" and "runtime_checkpoints" in tables:
                entry = conn.execute("SELECT data FROM runtime_checkpoints WHERE agent=? AND session=?",
                                     (row["agent"], row["session"])).fetchone()
                if entry:
                    group["skills_observed"] = (group["skills_observed"] or set()) | set(json.loads(entry[0])["observed"])
        for group in groups.values():
            group["skills_recommended"] = sorted(group["skills_recommended"])
            if group["skills_observed"] is not None:
                group["skills_observed"] = sorted(group["skills_observed"])
        return list(groups.values())
