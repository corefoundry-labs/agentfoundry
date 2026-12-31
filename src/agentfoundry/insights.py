"""Read-only aggregates over existing routing and transcript evidence."""
import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

from . import runtime, telemetry
from .adapters import AGENTS

CONTEXT_COUNTS = re.compile(r" (?:Context recommendation \()?(focused|expanded)\)?: ([0-8]) paths, "
                            r"([0-8]) changed(?:; actual context not observed)?\.")
KNOWLEDGE_COUNTS = re.compile(r" (?:Knowledge references|Refs): ([0-3]) suggested, ([0-3]) cache hits, ([0-8]) obsolete excluded\.")
LIMITATIONS = [
    "Recommendations are not executions. Skill observations are sampled Claude session evidence, not per-turn counts.",
    "AMR child observations are separate from parent-session models; a stop is not a verified task result.",
    "Context recommendations are counts only. Actual model context, provider quota and savings are not observed.",
    "Token fields use each provider's accounting. Do not compare or combine them across providers.",
    "Project activity is pseudonymous; a session linked to several projects can appear in each.",
]


def _week(stamp):
    if utc := telemetry.utc_stamp(stamp):
        day = date.fromisoformat(utc[:10])
        return (day - timedelta(days=day.weekday())).isoformat()
    return None


def _json(value):
    try:
        return json.loads(value)
    except (ValueError, TypeError, RecursionError):
        return None


def _skill_ids(value):
    if isinstance(value, list):
        return sorted({skill for skill in value
                       if isinstance(skill, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", skill)})
    return []


def _client():
    return {
        "auto": dict(turns=0, composed_turns=0, timed_turns=0, duration_ms=None,
                     skills_recommended_by_turn=Counter(), skill_sampled_sessions=0,
                     skills_observed_by_session=None, verification_results=None),
        "amr": dict(decisions=Counter(), models_recommended=Counter(), advanced_recommendations=0,
                    children_invoked=0, children_stopped=0, child_models_observed=Counter(),
                    children_with_tokens=0, child_tokens=None, children_with_duration=0, child_duration_ms=None),
        "context": dict(recommendations=Counter(), paths=0, changed_paths=0, actual_context=None),
        "knowledge": dict(references_suggested=0, metadata_cache_hits=0, obsolete_excluded=0, verified_reuse=None),
        "activation": None,
        "efficiency": None,
        "usage": dict(observed_sessions=0, models_observed=Counter(), sessions_with_token_fields=0,
                      sessions_with_duration=0, sessions_without_start=0),
        "projects": defaultdict(Counter),
        "weeks": defaultdict(Counter),
    }


def _add_measurement(group, row, value_key, count_key, total_key):
    value = row[value_key]
    if value is not None:
        group[count_key] += 1
        group[total_key] = (group[total_key] or 0) + value


def report(db: Path, *, agent=None, session=None, project=None, model=None) -> dict:
    clients = {name: _client() for name in AGENTS if agent is None or agent == name}
    with telemetry.database(db, create=False, missing_ok=True) as conn:
        if conn is not None:
            scope = dict(agent=agent, session=session, project=project, model=model)
            _read(conn, clients, scope)
    for client in clients.values():
        projects = client["projects"]
        client["projects"] = [{"project_id": project_id, **projects[project_id]} for project_id in sorted(projects)]
        weeks = client["weeks"]
        client["weeks"] = [{"week_start_utc": start, **weeks[start]} for start in sorted(weeks)[-8:]]
    return {"clients": clients, "limitations": LIMITATIONS,
            "model_filter_basis": "observed_parent_session" if model is not None else None}


def _read(conn, clients, filters):
    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    # These aggregate counters deliberately contain no session, project or model identifiers.
    if "efficiency_v1" in tables and not any(filters[key] is not None for key in ("session", "project", "model")):
        for row in conn.execute("SELECT agent, mechanism, reason, emissions, bytes, chars, elapsed_us, "
                                "deduplicated FROM efficiency_v1 ORDER BY agent, mechanism, reason"):
            if (row["agent"] in clients and row["mechanism"] in ("native", "fallback")
                    and row["reason"] in ("first", "changed", "project_changed", "repeat_unconfirmed",
                                          "storage_error", "missing_ids", "fallback", "unknown")
                    and all(type(n) is int and n >= 0 for n in tuple(row)[3:])):
                client = clients[row["agent"]]
                if client["efficiency"] is None:
                    client["efficiency"] = []
                client["efficiency"].append({**dict(row), "estimated_tokens": (row["chars"] + 3) // 4})
    if "activation_counts" in tables and not any(filters[key] is not None for key in ("session", "project", "model")):
        for client in clients.values():
            client["activation"] = []
        for row in conn.execute("SELECT agent, mechanism, kind, correlated, count FROM activation_counts"):
            if row["agent"] in clients:
                clients[row["agent"]]["activation"].append(dict(row))
    scope, args = runtime.metric_scope(conn, tables=tables, **filters)
    scope = f"({scope}) AND t.agent IN (?, ?)"
    args = [*args, *AGENTS]
    if "runtime_turns" in tables:
        for row in conn.execute(f"SELECT * FROM runtime_turns t WHERE ({scope}) AND router_calls > 0", args):
            client = clients[row["agent"]]
            auto = client["auto"]
            auto["turns"] += 1
            skills = _skill_ids(_json(row["recommended"]))
            auto["skills_recommended_by_turn"].update(skills)
            auto["composed_turns"] += len(skills) > 1
            _add_measurement(auto, row, "duration_ms", "timed_turns", "duration_ms")
            client["projects"][row["project"]]["auto_turns"] += 1
            if week := _week(row["started_ms"]):
                client["weeks"][week]["auto_turns"] += 1
            if match := CONTEXT_COUNTS.search(row["context"] or ""):
                scope_name, paths, changed = match.groups()
                context = client["context"]
                context["recommendations"][scope_name] += 1
                context["paths"] += int(paths)
                context["changed_paths"] += int(changed)
            if match := KNOWLEDGE_COUNTS.search(row["context"] or ""):
                suggested, hits, obsolete = map(int, match.groups())
                knowledge = client["knowledge"]
                knowledge["references_suggested"] += suggested
                knowledge["metadata_cache_hits"] += hits
                knowledge["obsolete_excluded"] += obsolete
    if "runtime_checkpoints" in tables and "claude" in clients:
        # A checkpoint covers a session. Do not multiply it by the number of turns.
        query = ("SELECT c.data FROM runtime_checkpoints c WHERE c.agent='claude' AND EXISTS "
                 "(SELECT 1 FROM runtime_turns t WHERE t.agent=c.agent AND t.session=c.session "
                 f"AND t.router_calls > 0 AND ({scope}))")
        if "runtime_turns" in tables:
            for (data,) in conn.execute(query, args):
                observed = telemetry.mapping(_json(data)).get("observed")
                if isinstance(observed, list):
                    auto = clients["claude"]["auto"]
                    auto["skill_sampled_sessions"] += 1
                    if auto["skills_observed_by_session"] is None:
                        auto["skills_observed_by_session"] = Counter()
                    auto["skills_observed_by_session"].update(_skill_ids(observed))
    if "amr_recommendations" in tables:
        for row in conn.execute(f"SELECT * FROM amr_recommendations t WHERE {scope}", args):
            client = clients[row["agent"]]
            amr = client["amr"]
            amr["decisions"][row["action"]] += 1
            amr["advanced_recommendations"] += bool(row["escalated"])
            if row["model"] is not None:
                amr["models_recommended"][row["model"]] += 1
            client["projects"][row["project"]]["amr_recommendations"] += 1
    if "amr_observations" in tables:
        for row in conn.execute(f"SELECT * FROM amr_observations t WHERE {scope}", args):
            client = clients[row["agent"]]
            amr = client["amr"]
            amr["children_invoked"] += row["invoked_ms"] is not None
            amr["children_stopped"] += row["stopped_ms"] is not None
            if row["model_observed"] is not None:
                amr["child_models_observed"][row["model_observed"]] += 1
            _add_measurement(amr, row, "total_tokens", "children_with_tokens", "child_tokens")
            _add_measurement(amr, row, "duration_ms", "children_with_duration", "child_duration_ms")
            client["projects"][row["project"]]["child_records"] += 1
    if "runs" in tables:
        _read_usage(conn, clients, tables, filters)


def _read_usage(conn, clients, tables, filters):
    scope, args = runtime.metric_scope(conn, tables=tables, run_rows=True, **filters)
    if scope == "0":
        return
    scope = f"({scope}) AND t.agent IN (?, ?)"
    args = [*args, *AGENTS]
    times = "LEFT JOIN run_times d USING(agent,run_id)" if "run_times" in tables else ""
    start = "d.started_ms" if times else "NULL"
    for row in conn.execute(f"SELECT t.*, {start} AS started_ms FROM runs t {times} WHERE {scope}", args):
        client = clients[row["agent"]]
        usage = client["usage"]
        usage["observed_sessions"] += 1
        usage["sessions_with_token_fields"] += any(row[key] is not None for key in telemetry.TOKEN_FIELDS)
        usage["sessions_with_duration"] += row["duration_ms"] is not None
        if row["model"] is not None:
            usage["models_observed"][row["model"]] += 1
        if week := _week(row["started_ms"]):
            client["weeks"][week]["observed_sessions"] += 1
        else:
            usage["sessions_without_start"] += 1
    if "run_projects" in tables:
        project_id = None
        if filters["project"] is not None:
            salt = conn.execute("SELECT key FROM metric_secret WHERE singleton=1").fetchone()[0]
            project_id = telemetry.project_id(filters["project"], salt)
        rows = conn.execute("SELECT t.agent, p.project_id, count(*) FROM runs t JOIN run_projects p "
                            f"USING(agent,run_id) WHERE ({scope}) AND (? IS NULL OR p.project_id=?) "
                            "GROUP BY t.agent,p.project_id", (*args, project_id, project_id))
        for agent, alias, count in rows:
            clients[agent]["projects"][alias]["observed_sessions"] = count
