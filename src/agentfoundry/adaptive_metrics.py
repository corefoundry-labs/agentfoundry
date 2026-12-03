"""Allowlisted routing decisions and separately attributed child observations."""
import json
import os
import stat
import time
from pathlib import Path

from . import adaptive, model_registry, runtime_config, telemetry
from .filesystem import safe_path
from .project import _read_optional

RECOMMENDATIONS = """CREATE TABLE IF NOT EXISTS amr_recommendations (
 agent TEXT NOT NULL, session TEXT NOT NULL, turn TEXT NOT NULL, project TEXT NOT NULL,
 mode TEXT NOT NULL, action TEXT NOT NULL, tier TEXT, model TEXT, effort TEXT, role TEXT,
 reason TEXT NOT NULL, verification TEXT NOT NULL, escalated INTEGER NOT NULL,
 PRIMARY KEY(agent, session, turn)
)"""
OBSERVATIONS = """CREATE TABLE IF NOT EXISTS amr_observations (
 agent TEXT NOT NULL, session TEXT NOT NULL, child TEXT NOT NULL, turn TEXT, project TEXT NOT NULL,
 role TEXT NOT NULL, mode TEXT NOT NULL, invoked_ms INTEGER, stopped_ms INTEGER, model_observed TEXT,
 total_tokens INTEGER, duration_ms INTEGER, outcome TEXT,
 PRIMARY KEY(agent, session, child)
)"""


def record(conn, agent: str, session: str, turn: str, project: str, plan: dict) -> None:
    conn.execute(RECOMMENDATIONS)
    conn.execute("INSERT OR IGNORE INTO amr_recommendations VALUES (:agent,:session,:turn,:project,:mode,"
                 ":action,:tier,:model,:effort,:role,:reason,:verification,:escalated)",
                 dict(plan, agent=agent, session=session, turn=turn, project=project,
                      escalated=plan["tier"] == "ADVANCED"))


def _child_transcript(home: Path, agent: str, data: dict, session: str, child: str) -> Path | None:
    raw = data.get("agent_transcript_path")
    if not isinstance(raw, str) or len(raw) > 4096:
        return None
    path = Path(raw)
    client = runtime_config.client_dir(home, agent)
    roots = ("sessions", "archived_sessions") if agent == "codex" else ("projects",)
    if path.suffix != ".jsonl" or not any(path.is_relative_to(client / part) for part in roots):
        return None
    if agent == "claude":
        identifier = child.removeprefix("agent-")
        if (path.name != f"agent-{identifier}.jsonl" or path.parent.name != "subagents"
                or path.parent.parent.name != session):
            return None
    return safe_path(path)


def _observed_metrics(path: Path, agent: str, session: str, child: str,
                      turn: str | None) -> tuple[str | None, int | None]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4 * 1024 * 1024:
        return None, None
    run = telemetry.Run()
    matched = False
    header = agent == "codex"
    complete = True
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            return None, None
        budget = info.st_size
        while budget > 0:
            line = stream.readline(min(budget, 512 * 1024 + 1))
            budget -= len(line)
            if not line.endswith(b"\n"):
                complete = False
                break
            try:
                item = telemetry.mapping(json.loads(line))
            except (ValueError, RecursionError):
                if header:
                    return None, None
                continue
            if agent == "codex":
                payload = telemetry.mapping(item.get("payload"))
                kind = item.get("type")
                subtype = payload.get("type")
                if header:
                    if kind != "session_meta" or payload.get("id") != child:
                        return None, None
                    header = False
                    continue
                # The child transcript can contain a copy of the parent's history.
                if kind == "turn_context":
                    matched = turn is not None and payload.get("turn_id") == turn
                    if matched:
                        telemetry._codex(run, item, None)
                elif kind == "event_msg" and subtype in {"task_started", "task_complete", "turn_aborted"}:
                    matched = False
                elif matched and kind == "event_msg" and subtype == "token_count":
                    telemetry._codex(run, item, None)
            elif item.get("sessionId") == session and item.get("type") == "assistant":
                telemetry._claude(run, item, None)
    model, *_ = run.record()
    usage = run.totals if agent == "codex" else telemetry.sums(run.details.values())
    total = (usage["input_tokens"] + usage["output_tokens"]
             if agent == "codex" and {"input_tokens", "output_tokens"} <= usage.keys() else None)
    # A total is meaningful only when each unique Claude message has all required token counts.
    keys = ("input_tokens", "cached_input_tokens", "cache_creation_input_tokens", "output_tokens")
    if agent == "claude" and run.details and all(all(key in value for key in keys) for value in run.details.values()):
        total = sum(usage[key] for key in keys)
    return model, total if complete else None


def observe(home: Path, project: Path, agent: str, data: dict, session: str, turn: str | None) -> None:
    child = telemetry.stable_id(data.get("agent_id"))
    name = data.get("agent_type")
    if not child or child == session or not isinstance(name, str) or not name.startswith(adaptive.PREFIX):
        return
    role = name.removeprefix(adaptive.PREFIX)
    if role not in adaptive.ROLES:
        return
    _, state, pending = adaptive._state(home, project, agent)
    if state["mode"] != "NATIVE" or pending:
        return
    files = adaptive._files(project, agent, state)
    target = next(path for path in files if path.stem == name)
    if _read_optional(target) != files[target]:
        return
    stopped = data["hook_event_name"] == "SubagentStop"
    now = time.time_ns() // 1_000_000
    model, total = None, None
    if stopped:
        try:
            path = _child_transcript(home, agent, data, session, child)
            if path:
                model, total = _observed_metrics(path, agent, session, child, turn)
        except (OSError, ValueError):
            pass
        if model is None and agent == "codex":
            model = model_registry.model_id(agent, data.get("model"), aliases=False)
    with telemetry.database(home / ".agentfoundry" / "metrics.sqlite", timeout=0.15) as conn:
        for statement in (telemetry.SCHEMA.split(";")[0], OBSERVATIONS):
            conn.execute(statement)
        conn.execute("BEGIN IMMEDIATE")
        salt = telemetry.metric_salt(conn)
        parent = telemetry.observation_id(salt, agent, session)
        subagent = telemetry.observation_id(salt, parent, child)
        # Codex sends a shared root session ID and the child's turn ID.
        turn_alias = telemetry.observation_id(salt, parent, turn) if turn and agent == "claude" else None
        project_alias = telemetry.project_id(project, salt, resolve=False)
        conn.execute(
            "INSERT INTO amr_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,NULL,?) "
            "ON CONFLICT(agent,session,child) DO UPDATE SET "
            "turn=COALESCE(amr_observations.turn,excluded.turn),"
            "invoked_ms=COALESCE(amr_observations.invoked_ms,excluded.invoked_ms),"
            "stopped_ms=COALESCE(amr_observations.stopped_ms,excluded.stopped_ms),"
            "model_observed=COALESCE(amr_observations.model_observed,excluded.model_observed),"
            "total_tokens=COALESCE(amr_observations.total_tokens,excluded.total_tokens),"
            "outcome=COALESCE(amr_observations.outcome,excluded.outcome)",
            (agent, parent, subagent, turn_alias, project_alias, role, "NATIVE", None if stopped else now,
             now if stopped else None, model, total, "finished_responding" if stopped else None),
        )
        conn.execute("UPDATE amr_observations SET duration_ms=stopped_ms-invoked_ms "
                     "WHERE agent=? AND session=? AND child=? AND stopped_ms>=invoked_ms AND duration_ms IS NULL",
                     (agent, parent, subagent))


def rows(db: Path, *, agent=None, session=None) -> dict:
    result = {"recommendations": [], "subagents": []}
    with telemetry.database(db, create=False, missing_ok=True) as conn:
        if conn is None:
            return result
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name, table, order in (("recommendations", "amr_recommendations", "turn"),
                                   ("subagents", "amr_observations", "child")):
            if table not in tables:
                continue
            result[name] = [dict(row) for row in conn.execute(
                f"SELECT * FROM {table} WHERE (? IS NULL OR agent=?) AND (? IS NULL OR session=?) "
                f"ORDER BY agent, session, {order}",
                (agent, agent, session, session))]
    return result
