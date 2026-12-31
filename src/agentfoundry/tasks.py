"""Local task ledger. Native capture never decides acceptance or routing."""
import hashlib
import json
import re
import sqlite3
import time
from pathlib import Path

from . import __version__
from . import telemetry as tm

CLOSED = ("completed", "failed", "abandoned")
STATES = ("initiated", "in_progress", "paused", "awaiting_acceptance", "unknown", *CLOSED)
KINDS = ("criterion", "build", "test", "security", "failure", "correction", "acceptance")
DDL = (
    """CREATE TABLE IF NOT EXISTS task_v1(
    id TEXT PRIMARY KEY, project TEXT NOT NULL, state TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER)""",
    """CREATE TABLE IF NOT EXISTS binding_v1(
    agent TEXT, session TEXT, task TEXT REFERENCES task_v1(id), since INTEGER NOT NULL,
    PRIMARY KEY(agent,session))""",
    """CREATE TABLE IF NOT EXISTS event_v1(
    agent TEXT, session TEXT, turn TEXT, kind TEXT, at INTEGER NOT NULL,
    task TEXT REFERENCES task_v1(id), version TEXT, config TEXT, usage TEXT,
    PRIMARY KEY(agent,session,turn,kind))""",
    """CREATE TABLE IF NOT EXISTS evidence_v1(
    task TEXT REFERENCES task_v1(id), kind TEXT, source TEXT, result TEXT, digest TEXT, at INTEGER,
    PRIMARY KEY(task,kind,source,result,digest))""",
    """CREATE TABLE IF NOT EXISTS state_v1(
    seq INTEGER PRIMARY KEY, task TEXT REFERENCES task_v1(id), state TEXT, at INTEGER)""",
    """CREATE TABLE IF NOT EXISTS attribution_v2(
    agent TEXT, session TEXT, turn TEXT, basis TEXT, PRIMARY KEY(agent,session,turn))""",
    """CREATE TABLE IF NOT EXISTS owners_v2(
    agent TEXT, session TEXT, item TEXT, turn TEXT, PRIMARY KEY(agent,session,item))""",
    """CREATE TABLE IF NOT EXISTS cursor_v2(
    agent TEXT, session TEXT, identity TEXT, offset INTEGER, data TEXT,
    PRIMARY KEY(agent,session))""",
    """CREATE TABLE IF NOT EXISTS facts_v2(
    agent TEXT, session TEXT, turn TEXT, data TEXT, PRIMARY KEY(agent,session,turn))""",
    "CREATE INDEX IF NOT EXISTS task_project_v2 ON task_v1(project)",
    "CREATE INDEX IF NOT EXISTS task_events_v1 ON event_v1(task,kind)",
)


def parser(commands):
    p = commands.add_parser("task", help="Local task ledger and scientific export")
    p.add_argument("action", choices=("start", "bind", "state", "accept", "evidence", "show",
                                      "list", "coverage", "export", "sync", "rollback", "assign"))
    p.add_argument("key", nargs="?")
    p.add_argument("--project", type=Path, default=Path.cwd())
    p.add_argument("--db", type=Path)
    p.add_argument("--session")
    p.add_argument("--turn", help="Pseudonymous turn from task export")
    p.add_argument("--by-id", action="store_true")
    p.add_argument("--close", action="store_true", help="Close when accepting")
    p.add_argument("--agent", choices=("codex", "claude"))
    p.add_argument("--state", choices=STATES)
    p.add_argument("--kind", choices=KINDS[:-1])
    p.add_argument("--source", choices=("agent", "tool", "verified"), default="agent")
    p.add_argument("--result", choices=("pass", "fail", "pending"))
    p.add_argument("--file", type=Path)
    p.add_argument("--logs", type=Path)
    p.add_argument("--backtest", action="store_true")
    p.add_argument("--yes", action="store_true")


def version():
    return __version__


TICKET = re.compile(r"^\s*([A-Z][A-Z0-9]{1,15}-[0-9]{1,10}(?:\.[0-9]+)*)(?=\s|:|$)")


def initialize(c):
    for sql in DDL:
        c.execute(sql)


def identify(c, agent, session, turn, project, prompt, now):
    match = TICKET.match(prompt[:128])
    named = tm.observation_id(tm.metric_salt(c), project, "task:" + match[1]) if match else None
    prior = c.execute("SELECT task FROM event_v1 WHERE agent=? AND session=? "
                      "AND kind='UserPromptSubmit' LIMIT 1", (agent, session)).fetchone()
    basis = "ambiguous" if prior else "provisional"
    if named:
        row = c.execute("SELECT state FROM task_v1 WHERE id=?", (named,)).fetchone()
        if not row or row[0] in ("initiated", "in_progress"):
            basis = "ticket"
        else:
            named, basis = None, "ambiguous"
    key = named or tm.observation_id(tm.metric_salt(c), project, "auto:" + session + turn)
    if c.execute("INSERT OR IGNORE INTO task_v1 VALUES(?,?,?, ?,NULL)",
                 (key, project, "initiated", now)).rowcount:
        transition(c, key, "initiated", now)
    if c.execute("SELECT state FROM task_v1 WHERE id=?", (key,)).fetchone()[0] == "initiated":
        transition(c, key, "in_progress", now)
    return key, basis


def capture(c, agent, session, turn, kind, now, project=None, profile=None, context=None, plan=None, prompt=""):
    c.execute("SAVEPOINT task_capture")
    try:
        initialize(c)
        row = c.execute("SELECT t.id,t.project,t.state FROM binding_v1 b JOIN task_v1 t ON t.id=b.task "
                        "WHERE agent=? AND session=? AND t.end IS NULL", (agent, session)).fetchone()
        task = None
        if kind == "UserPromptSubmit":
            if row and row[1] == project and row[2] in ("initiated", "in_progress"):
                task, basis = row[0], "explicit"
                if row[2] == "initiated":
                    transition(c, task, "in_progress", now)
            elif row:
                task, _ = identify(c, agent, session, turn, project, "", now)
                basis = "conflict"
            else:
                task, basis = identify(c, agent, session, turn, project, prompt, now)
            c.execute("INSERT OR IGNORE INTO attribution_v2 VALUES(?,?,?,?)",
                      (agent, session, turn, basis))
        elif turn:
            matched = c.execute("SELECT task FROM event_v1 WHERE agent=? AND session=? AND turn=? "
                                "AND kind='UserPromptSubmit'", (agent, session, turn)).fetchone()
            task = matched[0] if matched else None
        config = hashlib.sha256(json.dumps([profile, context, plan], sort_keys=True).encode()).hexdigest()
        c.execute("INSERT OR IGNORE INTO event_v1 VALUES(?,?,?,?,?,?,?,?,NULL)",
                  (agent, session, turn or "", kind, now, task, version(), config))
    except (ValueError, TypeError, OSError, ImportError, sqlite3.Error, RecursionError):
        c.execute("ROLLBACK TO task_capture")
    finally:
        c.execute("RELEASE task_capture")


def transition(c, key, state, now):
    if state not in STATES:
        raise ValueError("Specify --state")
    end = now if state in CLOSED else None
    c.execute("UPDATE task_v1 SET state=?,end=? WHERE id=?", (state, end, key))
    c.execute("INSERT INTO state_v1(task,state,at) VALUES(?,?,?)", (key, state, now))
    if end is not None:
        c.execute("DELETE FROM binding_v1 WHERE task=?", (key,))


def record(c, key, args, now):
    digest = ""
    kind, source, result = args.kind, args.source, args.result
    if args.action == "accept":
        kind, source, result = "acceptance", "human", "pass"
        if not args.yes:
            raise ValueError("Explicit human declaration requires --yes")
    elif not kind or not result or (source != "agent" and not args.file):
        raise ValueError("Specify kind, result and a local artifact for tool/verified evidence")
    if args.file:
        from .filesystem import read_regular
        raw = read_regular(args.file.absolute())
        if source == "verified":
            from .registry import unique_object
            receipt = json.loads(raw, object_pairs_hook=unique_object)
            if (not isinstance(receipt, dict) or receipt.get("task") != key
                    or receipt.get("kind") != kind or receipt.get("result") != result
                    or not isinstance(receipt.get("checks"), list) or not receipt["checks"]
                    or any(type(v) is not bool for v in receipt["checks"])
                    or result != ("pass" if all(receipt["checks"]) else "fail")):
                raise ValueError("Receipt does not substantiate the task, checks and result")
        digest = hashlib.sha256(raw).hexdigest()
    c.execute("INSERT OR IGNORE INTO evidence_v1 VALUES(?,?,?,?,?,?)",
              (key, kind, source, result, digest, now))


def run(args, db):
    from .task_dataset import dataset, scan, sync
    action = args.action
    scanned = scan(args) if action == "sync" else None
    read = action in ("show", "export", "coverage", "list")
    if action != "start" and not db.exists():
        raise ValueError("Initialize with task start")
    with tm.database(db, create=not read) as c:
        c.execute("PRAGMA foreign_keys=ON")
        c.execute("PRAGMA trusted_schema=OFF")
        c.execute("BEGIN" if read else "BEGIN IMMEDIATE")
        if action == "start":
            for sql in (*tm.SCHEMA.split(";"), *DDL):
                if sql.strip():
                    c.execute(sql)
            salt = tm.metric_salt(c)
        else:
            if not c.execute("SELECT 1 FROM sqlite_master WHERE name='task_v1'").fetchone():
                raise ValueError("Initialize with task start")
            secret = c.execute("SELECT key FROM metric_secret WHERE singleton=1").fetchone()
            if not secret or not isinstance(secret[0], bytes):
                raise ValueError("Missing task identity key")
            salt = secret[0]
        if action == "rollback":
            if not args.yes:
                raise ValueError("Export first. --yes removes all task data")
            for table in ("owners_v2", "cursor_v2", "facts_v2", "attribution_v2", "state_v1", "evidence_v1", "event_v1", "binding_v1", "task_v1"):
                c.execute("DROP TABLE IF EXISTS " + table)
            return {"removed": "task_v1"}
        if action == "sync":
            return sync(c, salt, scanned)
        project = tm.project_id(args.project, salt, conn=c)
        if read and action != "list":
            from .native_usage import tail_view
            args.tails = tail_view(c, salt, db)
        if action in ("list", "export", "coverage"):
            return dataset(c, args)
        if not tm.stable_id(args.key) or not args.key.strip():
            raise ValueError("Specify a stable feature, ticket or workflow key")
        key = tm.observation_id(salt, project, "task:" + args.key)
        # rc2 CLI could walk past the temporary workspace into a profile repository.
        # Expose that historical key for inspection only. Never silently merge sibling projects.
        if action in ("show", "start") and not args.by_id and not c.execute(
                "SELECT 1 FROM task_v1 WHERE id=?", (key,)).fetchone():
            old_root = tm.find_project(Path(args.project).absolute())
            if old_root:
                old_project = tm.project_id(old_root, salt, resolve=False)
                old_key = tm.observation_id(salt, old_project, "task:" + args.key)
                if old_project != project and c.execute(
                        "SELECT 1 FROM task_v1 WHERE id=? AND project=?", (old_key, old_project)).fetchone():
                    if action == "start":
                        raise ValueError("Historical project conflict. Inspect task show before binding.")
                    key = old_key
        if args.by_id:
            key = args.key
            if not c.execute("SELECT 1 FROM task_v1 WHERE project=? AND id=?", (project,key)).fetchone():
                raise ValueError("Unknown task for this project")
        row = c.execute("SELECT * FROM task_v1 WHERE id=?", (key,)).fetchone()
        now = time.time_ns() // 1_000_000
        if action == "start" and not row:
            c.execute("INSERT INTO task_v1 VALUES(?,?,?, ?,NULL)", (key, project, "initiated", now))
            transition(c, key, "initiated", now)
        elif not row:
            raise ValueError("Unknown task for this project")
        elif action == "show":
            return dataset(c, args, key)[0]
        elif row["end"] is not None and action not in ("accept", "evidence"):
            raise ValueError("Task already closed")
        if action == "assign":
            initialize(c)
            if not args.agent or not args.session or not args.turn:
                raise ValueError("Specify --agent and pseudonymous --session and --turn")
            ids = (args.agent, args.session, args.turn)
            original = c.execute("SELECT e.at FROM event_v1 e JOIN runtime_turns r USING(agent,session,turn) "
                                 "WHERE e.agent=? AND e.session=? AND e.turn=? AND e.kind='UserPromptSubmit' "
                                 "AND r.project=?", (*ids,project)).fetchone()
            if not original:
                raise ValueError("Unknown project turn")
            c.execute("UPDATE event_v1 SET task=? WHERE agent=? AND session=? AND turn=?", (key,*ids))
            c.execute("UPDATE task_v1 SET start=min(start,?) WHERE id=?", (original[0],key))
            c.execute("INSERT OR REPLACE INTO attribution_v2 VALUES(?,?,?,'corrected')", ids)
        elif action in ("start", "bind"):
            if not args.agent or not tm.stable_id(args.session):
                raise ValueError("Specify --agent and --session")
            session = tm.observation_id(salt, args.agent, args.session)
            c.execute("INSERT INTO binding_v1 VALUES(?,?,?,?) ON CONFLICT(agent,session) "
                      "DO UPDATE SET task=excluded.task,since=excluded.since WHERE task!=excluded.task",
                      (args.agent, session, key, now))
        elif action == "state":
            if args.state == "initiated":
                raise ValueError("Cannot reset task")
            if row["state"] != args.state:
                transition(c, key, args.state, now)
        else:
            record(c, key, args, now)
            if action == "accept" and args.close and row["end"] is None:
                transition(c, key, "completed", now)
        return dict(c.execute("SELECT * FROM task_v1 WHERE id=?", (key,)).fetchone())
