"""Local ingestion of sampled Codex and Claude structured accounting fields."""
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .adapters import AGENTS, find_project
from .filesystem import linklike, safe_path

TOKEN_FIELDS = ("input_tokens", "cached_input_tokens", "cache_creation_input_tokens",
                "output_tokens", "reasoning_tokens")
METRICS = (*TOKEN_FIELDS, "duration_ms", "tool_calls")
CODEX_KEYS = dict(input_tokens="input_tokens", cached_input_tokens="cached_input_tokens",
                  cache_creation_input_tokens="cache_write_input_tokens",
                  output_tokens="output_tokens", reasoning_tokens="reasoning_output_tokens")
CLAUDE_KEYS = dict(input_tokens="input_tokens", cached_input_tokens="cache_read_input_tokens",
                   cache_creation_input_tokens="cache_creation_input_tokens", output_tokens="output_tokens")
CLAUDE_MODEL = r"claude(?:[-.][A-Za-z0-9]+){1,12}"
CODEX_MODEL = r"(?:gpt|codex|o[1-9])[-.A-Za-z0-9]{0,70}"
COLUMNS = ", ".join(METRICS)
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS metric_secret (singleton INTEGER PRIMARY KEY CHECK(singleton=1), key BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
  agent TEXT NOT NULL, run_id TEXT NOT NULL, model TEXT,
  {', '.join(name + ' INTEGER' for name in METRICS)},
  PRIMARY KEY (agent, run_id)
);
CREATE TABLE IF NOT EXISTS run_projects (
  agent TEXT NOT NULL, run_id TEXT NOT NULL, project_id TEXT NOT NULL,
  PRIMARY KEY (agent, run_id, project_id)
);
CREATE TABLE IF NOT EXISTS run_times (
  agent TEXT NOT NULL, run_id TEXT NOT NULL, started_ms INTEGER NOT NULL,
  last_seen_ms INTEGER NOT NULL, finished_ms INTEGER,
  PRIMARY KEY (agent, run_id)
);
"""
ISO_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})", re.ASCII)
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
TOTAL_INPUT = ("CASE WHEN agent = 'claude' THEN "
               "input_tokens + cached_input_tokens + cache_creation_input_tokens ELSE input_tokens END")

def mapping(obj) -> dict:
    return obj if isinstance(obj, dict) else {}


def number(value) -> int | None:
    return value if type(value) is int and 0 <= value <= 10**13 else None


def tokens(source: dict, keys: dict) -> dict[str, int]:
    return {out: n for out, key in keys.items() if (n := number(source.get(key))) is not None}


def sums(records) -> dict[str, int]:
    output = {}
    for record in records:
        for key, value in record.items():
            output[key] = output.get(key, 0) + value
    return output


def stable_id(value) -> str | None:
    if isinstance(value, str) and 0 < len(value) <= 250:
        return value
    return None


def timestamp_ms(stamp: object) -> int | None:
    if isinstance(stamp, str) and ISO_TIMESTAMP.fullmatch(stamp):
        try:
            since_epoch = datetime.fromisoformat(stamp) - EPOCH
            ms = (since_epoch.days * 86400 + since_epoch.seconds) * 1000 + since_epoch.microseconds // 1000
            return ms if 0 <= ms < 253402300800000 else None
        except (ValueError, OverflowError, OSError):
            pass
    return None


def utc_stamp(ms: int | None) -> str | None:
    if type(ms) is not int or not 0 <= ms < 253402300800000:
        return None
    seconds, millis = divmod(ms, 1000)
    stamp = datetime.fromtimestamp(seconds, UTC).replace(microsecond=millis * 1000)
    return stamp.isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass
class Run:
    models: set[str] = field(default_factory=set)
    totals: dict[str, int] = field(default_factory=dict)
    details: dict[object, dict] = field(default_factory=dict)
    duration: dict[object, int] = field(default_factory=dict)
    calls: set[str] = field(default_factory=set)
    found_calls: bool = False
    projects: set[str] = field(default_factory=set)
    started_ms: int | None = None
    last_seen_ms: int | None = None

    def observe_timestamp(self, stamp: object) -> None:
        if (ms := timestamp_ms(stamp)) is not None:
            self.started_ms = ms if self.started_ms is None else min(self.started_ms, ms)
            self.last_seen_ms = ms if self.last_seen_ms is None else max(self.last_seen_ms, ms)

    def model(self, value, pattern: str) -> None:
        if isinstance(value, str) and len(value) <= 80 and re.fullmatch(pattern, value):
            self.models.add(value)

    def record(self) -> tuple:
        values = self.totals or sums(self.details.values())
        model = next(iter(self.models)) if len(self.models) == 1 else "mixed" if self.models else None
        return (
            model, *(values.get(key) for key in TOKEN_FIELDS),
            sum(self.duration.values()) if self.duration else None,
            len(self.calls) if self.found_calls else None,
        )


def _codex(run: Run, obj: dict, key: object) -> None:
    payload = mapping(obj.get("payload"))
    kind = obj.get("type")
    subtype = payload.get("type")
    if kind == "turn_context":
        run.model(payload.get("model"), CODEX_MODEL)
    elif kind == "event_msg" and subtype == "token_count":
        info = mapping(payload.get("info"))
        values = tokens(mapping(info.get("total_token_usage")), CODEX_KEYS)
        # Totals are cumulative within a session. Replays and duplicate sources may contain older totals.
        for metric, total in values.items():
            run.totals[metric] = max(total, run.totals.get(metric, 0))
        # last_token_usage may describe a context snapshot, so it cannot supply a session total.
    elif kind == "event_msg" and subtype in {"task_complete", "turn_complete"}:
        ms = number(payload.get("duration_ms", payload.get("durationMs")))
        if ms is not None:
            turn = stable_id(payload.get("turn_id"))
            run.duration[("turn", turn) if turn else key] = ms
    elif kind == "response_item" and subtype in {"function_call", "custom_tool_call", "web_search_call", "mcp_call"}:
        call = stable_id(payload.get("call_id")) or stable_id(payload.get("id"))
        if call:
            run.calls.add(call)
            run.found_calls = True


def _claude(run: Run, obj: dict, key: object) -> None:
    msg = mapping(obj.get("message"))
    if obj.get("type") == "assistant":
        message = stable_id(msg.get("id"))
        usage = tokens(mapping(msg.get("usage")), CLAUDE_KEYS)
        run.model(msg.get("model"), CLAUDE_MODEL)
        if message and usage:
            saved = run.details.setdefault(message, {})
            for metric, value in usage.items():
                saved[metric] = max(saved.get(metric, 0), value)
        if isinstance(msg.get("content"), list):
            run.found_calls = True
            for part in msg["content"]:
                part = mapping(part)
                if part.get("type") in {"tool_use", "server_tool_use"}:
                    if call := stable_id(part.get("id")):
                        run.calls.add(call)
    ms = number(obj.get("durationMs"))
    if ms is not None:
        uid = stable_id(obj.get("uuid"))
        run.duration[("uuid", uid) if uid else key] = ms


def _files(root: Path, agent: str):
    safe_path(root)
    if not root.is_dir():
        raise ValueError("Log root must be a directory")
    for folder, dirs, files in os.walk(root, followlinks=False):
        base = Path(folder)
        dirs[:] = [name for name in sorted(dirs) if not linklike((base / name).lstat())]
        if agent == "claude" and base != root:
            dirs.clear()  # Project conversations only. Subagent threads have different attribution.
        for name in sorted(files):
            path = base / name
            if path.suffix == ".jsonl" and not linklike(path.lstat()):
                yield path


def _runs(root: Path, agent: str) -> dict[str, Run]:
    runs: dict[str, Run] = {}
    for path in _files(root, agent):
        active = None
        info = safe_path(path).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            continue
        with path.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError("Log changed identity during collection")
            line_no = 0
            while line := stream.readline(16 * 1024 * 1024 + 1):
                line_no += 1
                if len(line) > 16 * 1024 * 1024:
                    while line and not line.endswith(b"\n"):
                        line = stream.readline(16 * 1024 * 1024 + 1)
                    continue
                try:
                    item = mapping(json.loads(line))
                except (UnicodeError, ValueError, RecursionError):
                    continue
                if agent == "codex" and item.get("type") == "session_meta":
                    active = stable_id(mapping(item.get("payload")).get("id"))
                if agent == "claude":
                    active = stable_id(item.get("sessionId"))
                if active is None:
                    continue
                run = runs.setdefault(active, Run())
                stamp = stable_id(item.get("timestamp"))
                run.observe_timestamp(stamp)
                payload = mapping(item.get("payload"))
                cwd = item.get("cwd")
                if agent == "codex":
                    cwd = payload.get("cwd") if item.get("type") in {"session_meta", "turn_context"} else None
                if isinstance(cwd, str) and len(cwd) <= 32767 and "\x00" not in cwd:
                    path = Path(cwd)
                    if path.is_absolute() and not path.drive.startswith("\\\\"):
                        run.projects.add(cwd)
                key = (stamp, item.get("type"), payload.get("type")) if stamp else ("line", path.name, line_no)
                if not all(isinstance(value, (str, int, type(None))) for value in key):
                    continue
                if agent == "codex":
                    _codex(run, item, key)
                else:
                    _claude(run, item, key)
    return runs


@contextmanager
def database(path: Path, *, create: bool = True, missing_ok: bool = False, timeout: float = 5):
    exists = False
    for file in (path, *(path.with_name(path.name + suffix) for suffix in ("-wal", "-shm", "-journal"))):
        safe_path(file, allow_missing=create or missing_ok or file != path)
        try:
            info = file.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Database and journal files must be regular and unshared")
        exists = exists or file == path
    if not create and missing_ok and not exists:
        yield None
        return
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    mode = "rwc" if create else "ro"
    conn = sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=timeout)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def metric_salt(conn) -> bytes:
    conn.execute("INSERT OR IGNORE INTO metric_secret VALUES (1, ?)", (secrets.token_bytes(32),))
    return conn.execute("SELECT key FROM metric_secret WHERE singleton=1").fetchone()[0]


def observation_id(salt: bytes, agent: str, identifier: str) -> str:
    return hmac.new(salt, (agent + "\0" + identifier).encode(), hashlib.sha256).hexdigest()


def save_times(conn, agent: str, alias: str, started_ms: int, last_seen_ms: int,
               finished_ms: int | None = None) -> None:
    conn.execute(
        "INSERT INTO run_times VALUES (?, ?, ?, ?, ?) ON CONFLICT(agent,run_id) DO UPDATE SET "
        "started_ms = min(run_times.started_ms, excluded.started_ms), "
        "last_seen_ms = max(run_times.last_seen_ms, excluded.last_seen_ms), "
        "finished_ms = CASE WHEN run_times.finished_ms IS NULL THEN excluded.finished_ms "
        "WHEN excluded.finished_ms IS NULL THEN run_times.finished_ms "
        "ELSE max(run_times.finished_ms, excluded.finished_ms) END",
        (agent, alias, started_ms, last_seen_ms, finished_ms),
    )


def save_run(conn, agent: str, alias: str, obs: Run, salt: bytes) -> bool:
    if obs.started_ms is not None:
        save_times(conn, agent, alias, obs.started_ms, obs.last_seen_ms)
    record = obs.record()
    if not any(value is not None for value in record[1:]):
        return False
    conn.execute(
        f"INSERT INTO runs (agent, run_id, model, {COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        f"ON CONFLICT(agent, run_id) DO UPDATE SET model = COALESCE(excluded.model,runs.model), "
        + ", ".join(
            f"{name}=CASE WHEN runs.{name} IS NULL THEN excluded.{name} "
            f"WHEN excluded.{name} IS NULL THEN runs.{name} ELSE max(runs.{name},excluded.{name}) END"
            for name in METRICS
        ),
        (agent, alias, *record),
    )
    for cwd in obs.projects:
        conn.execute("INSERT OR IGNORE INTO run_projects VALUES (?, ?, ?)",
                     (agent, alias, project_id(Path(cwd), salt, conn=conn)))
    return True


def collect(path: Path, agent: str, root: Path) -> int:
    if agent not in AGENTS:
        raise ValueError("Unknown agent")
    observations = _runs(root, agent)
    with database(path) as conn:
        conn.executescript(SCHEMA)
        salt = metric_salt(conn)
        return sum(save_run(conn, agent, observation_id(salt, agent, key), obs, salt)
                   for key, obs in observations.items())


def collect_incremental(conn, agent: str, path: Path, session: str, project_alias: str, salt: bytes,
                        approved: set[str]) -> None:
    """Read a bounded append-only slice and commit its checkpoint with its metrics."""
    safe_path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return
    alias = observation_id(salt, agent, session)
    identity = observation_id(salt, agent, f"file:{info.st_dev}:{info.st_ino}")
    conn.execute("CREATE TABLE IF NOT EXISTS runtime_checkpoints ("
                 "agent TEXT, session TEXT, identity TEXT, offset INTEGER, data TEXT, PRIMARY KEY(agent,session))")
    saved = conn.execute("SELECT identity, offset, data FROM runtime_checkpoints WHERE agent=? AND session=?",
                         (agent, alias)).fetchone()
    state, offset = {}, 0
    if saved and saved[0] == identity and 0 <= saved[1] <= info.st_size:
        offset, state = saved[1], json.loads(saved[2])
    details, duration, calls = state.get("details", {}), state.get("duration", {}), set(state.get("calls", ()))
    if agent == "codex":
        details = {}  # Older checkpoints may contain non-additive context snapshots.
    run = Run(models=set(state.get("models", ())), totals=state.get("totals", {}),
              found_calls=state.get("found_calls", False))
    if len(details) + len(duration) + len(calls) > 30000:
        return
    skill_events = {}
    invocations = {name: count for name, count in mapping(state.get("skill_calls")).items()
                   if name in approved and type(count) is int and count > 0}
    observed = set(state.get("observed", ())) & approved
    active = state.get("matched", False)
    dropping = state.get("dropping", False)
    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            return
        stream.seek(offset)
        while stream.tell() - offset < 4 * 1024 * 1024:
            start = stream.tell()
            line = stream.readline(512 * 1024 + 1)
            if not line:
                break
            if not line.endswith(b"\n"):
                if len(line) > 512 * 1024:
                    dropping = True
                    continue
                stream.seek(start)
                break
            if dropping:
                dropping = False
                continue
            try:
                item = mapping(json.loads(line))
            except (ValueError, RecursionError):
                continue
            payload = mapping(item.get("payload"))
            if agent == "codex" and item.get("type") == "session_meta":
                active = payload.get("id") == session
            if agent == "claude":
                active = item.get("sessionId") == session
            if not active:
                continue
            stamp = stable_id(item.get("timestamp"))
            run.observe_timestamp(stamp)
            key = (stamp, item.get("type"), payload.get("type")) if stamp else ("offset", start)
            if not all(isinstance(value, (str, int, type(None))) for value in key):
                continue
            if agent == "codex":
                _codex(run, item, key)
            else:
                _claude(run, item, key)
                parts = mapping(item.get("message")).get("content")
                if item.get("type") == "assistant" and isinstance(parts, list):
                    for part in map(mapping, parts):
                        if (part.get("type"), part.get("name")) == ("tool_use", "Skill"):
                            skill = mapping(part.get("input")).get("skill")
                            if isinstance(skill, str) and skill in approved:
                                observed.add(skill)
                                if call := stable_id(part.get("id")):
                                    skill_events.setdefault(call, skill)
        new_offset = stream.tell()
    if not state and not active and not (run.models or run.details or run.totals or run.calls):
        return
    if new_offset == offset:
        return

    def redact_key(key):
        return observation_id(salt, agent, repr(key))

    # Deduplicate replays against earlier slices before writing pseudonymous keys.
    for key, values in run.details.items():
        entry = details.setdefault(redact_key(key), {})
        for field, value in values.items():
            entry[field] = max(value, entry.get(field, 0))
    run.details = details
    duration.update((redact_key(key), value) for key, value in run.duration.items())
    run.duration = duration
    for call, skill in skill_events.items():
        if redact_key(call) not in calls:
            invocations[skill] = invocations.get(skill, 0) + 1
    run.calls = calls | {redact_key(key) for key in run.calls}
    if save_run(conn, agent, alias, run, salt):
        conn.execute("INSERT OR IGNORE INTO run_projects VALUES (?, ?, ?)", (agent, alias, project_alias))
    data = dict(models=sorted(run.models), totals=run.totals, details=run.details, duration=run.duration,
                calls=sorted(run.calls), found_calls=run.found_calls, observed=sorted(observed),
                skill_calls=invocations,
                matched=active if agent == "codex" else False, dropping=dropping)
    conn.execute("INSERT OR REPLACE INTO runtime_checkpoints VALUES (?, ?, ?, ?, ?)",
                 (agent, alias, identity, new_offset, json.dumps(data, separators=(",", ":"))))


VIEWS = {
    "agent-model": ("agent", "model"),
    "agent": ("agent",),
    "model": ("model",),
    "session": ("agent", "run_id", "model"),
}
RUN_ID = re.compile(r"[0-9a-f]{64}")


def _has_runs(conn) -> bool:
    return bool(conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone())


def project_id(path: Path, salt: bytes, *, resolve: bool = True, conn=None) -> str:
    """Keep v1 hashes. Never treat an enclosing user profile as a temporary project's root."""
    from .auto import _manifests
    path = Path(os.path.abspath(path))
    def fingerprint(folder):
        normalized = os.path.normcase(str(folder))
        return hmac.new(salt, ("project\0" + normalized).encode(), hashlib.sha256).hexdigest()

    if not resolve:
        return fingerprint(path)
    boundaries = {Path.home(), *(Path(os.path.abspath(os.environ[k])) for k in
                    ("TMP", "TEMP", "TMPDIR") if os.environ.get(k))}
    if os.name == "nt":
        boundaries.update(x for x in path.parents if x.parent.name.casefold() == "users")
    known = conn is not None and conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='task_v1'").fetchone()
    previous = manifest = None
    for folder in (path, *path.parents):
        if folder in boundaries or folder == folder.parent:
            break
        if (folder/".git").exists() or (folder/".agentfoundry/project.json").is_file() or any(
                (folder/d/".agentfoundry/project").is_dir() for d in (".agents", ".claude")):
            return fingerprint(folder)
        if known and previous is None and conn.execute(
                "SELECT 1 FROM task_v1 WHERE project=? LIMIT 1", (fingerprint(folder),)).fetchone():
            previous = folder
        if _manifests(folder):
            manifest = folder
    return fingerprint(previous or manifest or path)


def summary(path: Path, *, by: str = "agent-model", agent: str | None = None,
            model: str | None = None, session: str | None = None, project: Path | None = None) -> list[dict]:
    if by not in VIEWS or (agent is not None and agent not in AGENTS):
        raise ValueError("Invalid telemetry view or agent")
    dimensions = ", ".join(VIEWS[by])
    if session is not None and not RUN_ID.fullmatch(session):
        raise ValueError("Specify a pseudonymous session ID from --by session")
    with database(path, create=False, missing_ok=True) as conn:
        if conn is None or not _has_runs(conn):
            return []
        filters, parameters = [], []
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for field, value in (("agent", agent), ("model", model), ("run_id", session)):
            if value is not None:
                filters.append(f"{field} = ?")
                parameters.append(value)
        if project is not None:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not {"metric_secret", "run_projects"} <= tables:
                return []
            secret = conn.execute("SELECT key FROM metric_secret WHERE singleton=1").fetchone()
            if secret is None:
                return []
            filters.append("EXISTS (SELECT 1 FROM run_projects p WHERE p.agent = runs.agent "
                           "AND p.run_id = runs.run_id AND p.project_id = ?)")
            parameters.append(project_id(project, secret[0], conn=conn))
        where = " WHERE " + " AND ".join(filters) if filters else ""
        if by == "session":
            query = f"SELECT {dimensions}, {COLUMNS}, {TOTAL_INPUT} AS total_input_tokens FROM runs{where}"
            columns = ["r.*"]
            joins = []
            starts = []
            if "run_times" in tables:
                joins.append("LEFT JOIN run_times t USING(agent, run_id)")
                starts.append("t.started_ms")
                columns.append("CASE WHEN t.finished_ms >= t.last_seen_ms THEN t.finished_ms END AS finished_ms")
            else:
                columns.append("NULL AS finished_ms")
            if "runtime_turns" in tables:
                joins.append("LEFT JOIN (SELECT agent, session AS run_id, min(started_ms) AS started_ms "
                             "FROM runtime_turns WHERE router_calls > 0 GROUP BY agent, session) a USING(agent, run_id)")
                starts.append("a.started_ms")
            # Earlier databases may have AUTO timing even before transcript dates were collected.
            if len(starts) == 2:
                first, second = starts
                started = f"coalesce(min({first}, {second}), {first}, {second})"
            else:
                started = next(iter(starts), "NULL")
            columns.append(f"{started} AS session_started_ms")
            query = f"SELECT {', '.join(columns)} FROM ({query}) r {' '.join(joins)}"
            query += " ORDER BY session_started_ms IS NULL, session_started_ms, agent, run_id"
        else:
            sums = ", ".join(f"SUM({name}) AS {name}" for name in METRICS)
            query = (f"SELECT {dimensions}, count(*) AS runs, {sums}, "
                     f"CASE WHEN count({TOTAL_INPUT}) = count(*) THEN sum({TOTAL_INPUT}) END AS total_input_tokens "
                     f"FROM runs{where} GROUP BY {dimensions} ORDER BY {dimensions}")
        rows = [dict(row) for row in conn.execute(query, parameters)]
        if by == "session":
            for row in rows:
                row["started_at"] = utc_stamp(row.pop("session_started_ms"))
                row["finished_at"] = utc_stamp(row.pop("finished_ms"))
        return rows


def compare_runs(path: Path, baseline: str, comparison: str) -> dict:
    if baseline == comparison or any(not RUN_ID.fullmatch(x) for x in (baseline, comparison)):
        raise ValueError("Specify two distinct pseudonymous session IDs")
    with database(path, create=False) as conn:
        rows = conn.execute(
            f"SELECT agent, run_id, model, {COLUMNS} FROM runs WHERE run_id IN (?, ?)",
            (baseline, comparison),
        ).fetchall() if _has_runs(conn) else []
    indexed = {row["run_id"]: dict(row) for row in rows}
    if baseline not in indexed or comparison not in indexed:
        raise ValueError("One or both sessions are absent")
    a, b = indexed[baseline], indexed[comparison]
    if a["agent"] != b["agent"]:
        raise ValueError("Compare sessions from the same agent because token accounting differs by client")
    delta = {key: b[key] - a[key] if None not in (a[key], b[key]) else None for key in METRICS}
    return {"baseline": a, "comparison": b, "delta": delta}
