"""Read-only, allowlisted projections of native traces and runtime correlations."""
import json
import os
import stat
from collections import Counter
from pathlib import Path

from . import telemetry as tm
from .efficiency import backtest


class Trace:
    def __init__(self, agent):
        self.agent = agent
        self.run = tm.Run()
        self.turns = set()
        self.events = set()
        self.flags = set()
        self.points = []
        self.child = False
        self.efforts = set()
        self.message_times = {}
        self.active_turn = None
        self.message_turns = {}

    def add(self, item):
        run = self.run
        stamp = tm.timestamp_ms(item.get("timestamp"))
        if stamp is None:
            self.flags.add("missing_time")
        elif run.last_seen_ms is not None and stamp < run.last_seen_ms:
            self.flags.add("out_of_order")
        run.observe_timestamp(item.get("timestamp"))
        kind = item.get("type")
        p = tm.mapping(item.get("payload"))
        sub = p.get("type")
        uid = tm.stable_id(item.get("uuid"))
        if self.agent == "claude":
            msg = tm.mapping(item.get("message"))
            if kind == "user" and uid and not item.get("isMeta"):
                content = msg.get("content")
                if isinstance(content, str) or (isinstance(content, list) and
                        any(tm.mapping(x).get("type") == "text" for x in content)):
                    self.turns.add(uid)
                    self.active_turn = uid
            if kind == "system" and item.get("subtype") == "compact_boundary" and uid:
                self.events.add(("compact", uid))
            if kind == "assistant" and (not tm.stable_id(msg.get("id")) or not msg.get("usage")):
                self.flags.add("partial_message")
            if kind == "assistant" and (mid := tm.stable_id(msg.get("id"))):
                self.message_times.setdefault(mid, stamp)
                self.message_turns.setdefault(mid, self.active_turn)
            tm._claude(run, item if uid else {**item, "durationMs": None}, uid)
            return
        if kind == "session_meta":
            self.child |= "subagent" in tm.mapping(p.get("source"))
        if kind == "turn_context":
            effort = p.get("effort")
            if effort in ("minimal", "low", "medium", "high", "xhigh"):
                self.efforts.add(effort)
        if kind == "compacted" and stamp is not None:
            self.events.add(("compact", stamp))
        if kind == "event_msg":
            turn = tm.stable_id(p.get("turn_id"))
            if sub == "task_started" and turn:
                self.turns.add(turn)
                self.active_turn = turn
            if sub in ("task_complete", "turn_complete", "turn_aborted") and turn:
                self.events.add(("aborted" if sub == "turn_aborted" else "ended", turn))
            if sub == "token_count":
                info = tm.mapping(p.get("info"))
                current = tm.tokens(tm.mapping(info.get("total_token_usage")), tm.CODEX_KEYS)
                if not current and info:
                    self.flags.add("missing_total")
                if current:
                    if any(current[k] < run.totals.get(k, 0) for k in current):
                        self.flags.add("counter_regression")
                    elif any(v > run.totals.get(k, 0) for k, v in current.items()
                             if k in ("input_tokens", "output_tokens")):
                        self.points.append((stamp, current, self.active_turn, len(run.calls)))
        tm._codex(run, item, stamp)

    def intervals(self):
        turns = {}
        if self.agent == "claude":
            for mid, usage in self.run.details.items():
                turn = self.message_turns[mid]
                yield dict(time=tm.utc_stamp(self.message_times[mid]), usage=usage,
                           inferred_turn=turns.setdefault(turn, len(turns)+1) if turn else None)
        else:
            previous = {}
            for stamp, current, turn, calls in self.points:
                delta = {k: v - previous.get(k, 0) for k, v in current.items()
                         if not previous or k in previous}
                yield dict(time=tm.utc_stamp(stamp), usage=delta, calls_so_far=calls,
                           inferred_turn=turns.setdefault(turn, len(turns)+1) if turn else None)
                previous = current

    def summary(self):
        r = self.run
        records = list(r.details.values()) if self.agent == "claude" else [r.totals]

        def total(key):
            if records and all(key in row for row in records):
                return sum(row[key] for row in records)
            return None

        inp, read, write, out = map(total, tm.TOKEN_FIELDS[:4])
        uncached = inp
        if self.agent == "codex":
            uncached = None if None in (inp, read, write) else inp - read - write
            if uncached is not None and uncached < 0:
                self.flags.add("invalid_cache")
                uncached = None
        else:
            inp = None if None in (inp, read, write) else inp + read + write
        counts = Counter(k for k, _ in self.events)
        return dict(agent=self.agent, child=self.child, model_count=len(r.models) or None,
                    efforts=sorted(self.efforts) or None, turns=len(self.turns) or None,
                    events=dict(counts), calls=len(r.calls) if r.found_calls else None,
                    duration_ms=r.record()[-2], usage_updates=len(self.points or r.details) or None,
                    input=inp, read=read, write=write, uncached=uncached, output=out,
                    flags=sorted(self.flags), start=tm.utc_stamp(r.started_ms), end=tm.utc_stamp(r.last_seen_ms))


def collect(root, agent, traces, issues, factory=Trace):
    for path in tm._files(root, agent):
        info = tm.safe_path(path).lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            issues["skipped_files"] += 1
            continue
        active = None
        with path.open("rb") as stream:
            if not os.path.samestat(info, os.fstat(stream.fileno())):
                raise ValueError("Log identity changed")
            limit = 16 * 1024 * 1024
            while line := stream.readline(limit + 1):
                if len(line) > limit:
                    while line and not line.endswith(b"\n"):
                        line = stream.readline(limit + 1)
                    issues["oversize"] += 1
                    continue
                try:
                    item = tm.mapping(json.loads(line))
                except (ValueError, RecursionError):
                    issues["invalid"] += 1
                    continue
                if agent == "claude":
                    active = tm.stable_id(item.get("sessionId"))
                elif item.get("type") == "session_meta":
                    active = tm.stable_id(tm.mapping(item.get("payload")).get("id"))
                if active and active.isascii():
                    key = agent, active
                    if key not in traces:
                        traces[key] = factory(agent)
                    traces[key].add(item)


def correlate(db, traces):
    with tm.database(db.absolute(), create=False, missing_ok=True) as c:
        if c is None:
            return None
        c.execute("PRAGMA trusted_schema=OFF")
        tables = {x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        counts = {}
        for name in ("runtime_turns", "runs", "amr_recommendations", "amr_observations", "activation_counts"):
            counts[name] = c.execute("SELECT count(*) FROM " + name).fetchone()[0] if name in tables else None
        if {"metric_secret", "runtime_turns"} <= tables:
            key = c.execute("SELECT key FROM metric_secret WHERE singleton=1").fetchone()
            if key and isinstance(key[0], bytes):
                for (agent, sid), row in traces.items():
                    alias = tm.observation_id(key[0], agent, sid)
                    columns = {x[1] for x in c.execute("PRAGMA table_info(runtime_turns)")}
                    if {"profile", "project", "recommended", "duration_ms"} <= columns:
                        fields = c.execute(
                            "SELECT count(distinct project), count(profile), count(recommended), "
                            "count(duration_ms) FROM runtime_turns WHERE agent=? AND session=?",
                            (agent, alias)).fetchone()
                        row["coverage"] = dict(zip(("projects", "profile", "recommendations", "duration"), fields))
                    for table in ("runtime_turns", "amr_recommendations", "amr_observations"):
                        if table in tables:
                            row[table] = c.execute("SELECT count(*) FROM " + table +
                                                   " WHERE agent=? AND session=?", (agent, alias)).fetchone()[0]
        return counts


def history(db, codex=None, claude=None, steps=False):
    traces, issues = {}, Counter()
    if codex is None and claude is None:
        codex, claude = Path.home()/".codex/sessions", Path.home()/".claude/projects"
    for agent, root in (("codex", codex), ("claude", claude)):
        if root and root.is_dir():
            collect(root, agent, traces, issues)
        elif root:
            issues[agent + "_missing"] += 1
    rows = {key: trace.summary() for key, trace in traces.items()}
    if steps:
        for key, trace in traces.items():
            rows[key]["steps"] = list(trace.intervals())
    counts = correlate(db, rows)
    return dict(provenance="OBSERVED", sqlite_rows=counts, diagnostics=dict(issues),
                sessions=list(rows.values()), task_model=backtest([]),
                inferred=["turns", "steps.inferred_turn", "uncached", "child"],
                unavailable=["verified_task_link", "version_per_turn", "quality", "quota",
                             "success", "request_latency", "retries", "task_efficiency"])
