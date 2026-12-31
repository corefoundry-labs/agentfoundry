"""Join native usage to enrolled turns only. Never allocate by elapsed time."""
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from . import telemetry as tm
from .trajectories import Trace, collect


class LedgerTrace(Trace):
    def __init__(self, agent):
        super().__init__(agent)
        self.tools = {}
        self.models = defaultdict(set)
        self.effort = defaultdict(set)
        self.retries = defaultdict(set)
        self.ends = set()
        self.started = set()

    def add(self, item):
        p = tm.mapping(item.get("payload"))
        kind = item.get("type")
        sub = p.get("type")
        turn = tm.stable_id(p.get("turn_id"))
        if self.agent == "codex":
            if kind == "event_msg" and sub == "task_started":
                if not turn or turn in self.started or self.active_turn:
                    self.flags.add("ambiguous_boundary")
                self.started.add(turn)
                self.active_turn = turn
            if kind == "turn_context" and turn and turn != self.active_turn:
                self.flags.add("context_mismatch")
            if kind == "event_msg" and sub == "token_count":
                total = tm.mapping(tm.mapping(p.get("info")).get("total_token_usage"))
                if total and (not self.active_turn or (turn and turn != self.active_turn)):
                    self.flags.add("outside_turn")
                if total and any(tm.number(total.get(k)) is None for k in ("input_tokens", "output_tokens")):
                    self.flags.add("partial_usage")
            if kind == "event_msg" and sub in ("task_complete", "turn_complete", "turn_aborted"):
                if turn and turn == self.active_turn:
                    self.ends.add(turn)
                    self.active_turn = None
                elif turn not in self.ends:
                    self.flags.add("ambiguous_boundary")
            if kind == "event_msg" and sub == "retry" and (rid := tm.stable_id(p.get("retry_id"))):
                self.retries[self.active_turn].add(rid)
        super().add(item)
        calls = []
        if self.agent == "codex" and kind == "response_item" and sub in (
                "function_call", "custom_tool_call", "web_search_call", "mcp_call"):
            calls.append(tm.stable_id(p.get("call_id")) or tm.stable_id(p.get("id")))
        if self.agent == "claude":
            if kind == "user" and not item.get("isMeta"):
                msg = tm.mapping(item.get("message"))
                content = msg.get("content")
                if isinstance(content, str) or (isinstance(content, list) and
                        any(tm.mapping(x).get("type") == "text" for x in content)):
                    self.active_turn = tm.stable_id(item.get("promptId")) or tm.stable_id(item.get("uuid"))
            if kind == "assistant":
                msg = tm.mapping(item.get("message"))
                mid = tm.stable_id(msg.get("id"))
                if isinstance(msg.get("content"), list):
                    calls.extend(tm.stable_id(tm.mapping(part).get("id")) for part in msg["content"]
                                 if tm.mapping(part).get("type") in ("tool_use", "server_tool_use"))
                if self.message_turns.get(mid) != self.active_turn:
                    self.flags.add("shared_message")
                if item.get("isSidechain"):
                    self.flags.add("sidechain")
        for call in calls:
            if not call or self.tools.setdefault(call, self.active_turn) != self.active_turn:
                self.flags.add("ambiguous_tool")
        if kind in ("turn_context", "assistant"):
            model = p.get("model") if kind == "turn_context" else tm.mapping(item.get("message")).get("model")
            if isinstance(model, str) and model in self.run.models:
                self.models[self.active_turn].add(model)
            if isinstance(p.get("effort"), str) and p["effort"] in self.efforts:
                self.effort[self.active_turn].add(p["effort"])

    def split(self, salt, session):
        grouped = defaultdict(list)
        if self.agent == "codex":
            for point, interval in zip(self.points, self.intervals()):
                grouped[point[2]].append(interval["usage"])
        else:
            for mid, detail in self.run.details.items():
                grouped[self.message_turns[mid]].append(detail)
        if self.child or self.flags - {"missing_time"} or None in grouped:
            return {}
        if self.agent == "codex" and self.started - grouped.keys():
            return {}
        calls = Counter(self.tools.values())
        result = {}
        for turn, rows in grouped.items():
            if not turn or not turn.isascii():
                continue
            values = {k: sum(x[k] for x in rows) if all(k in x for x in rows) else None
                      for k in tm.TOKEN_FIELDS}
            raw, read, write = [values[k] for k in tm.TOKEN_FIELDS[:3]]
            if self.agent == "claude":
                values["uncached"] = raw
                values["input_tokens"] = None if None in (raw, read, write) else raw + read + write
            else:
                values["uncached"] = None if None in (raw, read, write) else raw - read - write
                if values["uncached"] is not None and values["uncached"] < 0:
                    continue
            values.update(tool_calls=calls.get(turn), usage_updates=len(rows),
                          retries=len(self.retries[turn]) or None)
            alias = tm.observation_id(salt, session, turn)
            result[alias] = dict(
                resources=values, models=sorted(self.models[turn]), effort=sorted(self.effort[turn]),
                intervals=rows, flags=sorted(self.flags),
                tools=sorted(tm.observation_id(salt, session, "tool:" + call)
                             for call, owner in self.tools.items() if owner == turn and call.isascii()),
                boundary=turn in self.ends if self.agent == "codex" else None)
        return result


def scan(args):
    if args.logs and not args.agent:
        raise ValueError("--logs requires --agent")
    traces, issues = {}, Counter()
    for agent, default in (("codex", ".codex/sessions"), ("claude", ".claude/projects")):
        if not args.agent or agent == args.agent:
            root = args.logs.absolute() if args.logs else Path.home()/default
            if root.is_dir():
                collect(root, agent, traces, issues, LedgerTrace)
            elif args.agent:
                issues["missing_root"] += 1
    if not traces and not issues:
        issues["no_sessions"] += 1
    return traces, issues


def sync(c, salt, scanned):
    traces, issues = scanned
    if issues:
        return dict(updated=0, diagnostics=dict(issues), preserved=True)
    updated = rejected = 0
    for (agent, sid), trace in traces.items():
        session = tm.observation_id(salt, agent, sid)
        data = trace.split(salt, session)
        for row in c.execute("SELECT turn,usage FROM event_v1 WHERE agent=? AND session=? "
                             "AND kind='UserPromptSubmit' AND task IS NOT NULL", (agent, session)):
            turn = row["turn"]
            value = data.get(turn)
            if value is None:
                rejected += 1
                continue
            if row["usage"]:
                previous = json.loads(row["usage"])
                if "checks" in previous:
                    # A full replay must never erase native checks or overwrite a newer checkpoint.
                    continue
            encoded = json.dumps(value, sort_keys=True) if value else None
            if encoded != row["usage"]:
                c.execute("UPDATE event_v1 SET usage=? WHERE agent=? AND session=? AND turn=? "
                          "AND kind='UserPromptSubmit'", (encoded, agent, session, turn))
                updated += 1
    return dict(updated=updated, rejected=rejected, sessions=len(traces))


def summarize(c, task, tables, tails):
    key = task["id"]
    task["history"] = [dict(r) for r in c.execute("SELECT state,at FROM state_v1 WHERE task=? ORDER BY seq", (key,))]
    evidence = task["evidence"] = [dict(r) for r in c.execute(
        "SELECT kind,source,result,digest,at FROM evidence_v1 WHERE task=? ORDER BY at,rowid", (key,))]
    turns = task["turns"] = []
    gaps = set()
    for event in c.execute("SELECT * FROM event_v1 WHERE task=? AND kind='UserPromptSubmit' "
                           "ORDER BY at,agent,session,turn", (key,)):
        a, s, t = ids = tuple(event)[:3]
        runtime = c.execute("SELECT profile,recommended,verification,context,duration_ms FROM runtime_turns "
                            "WHERE agent=? AND session=? AND turn=?", ids).fetchone()
        usage = json.loads(event["usage"]) if event["usage"] else None
        basis = "legacy"
        if "attribution_v2" in tables:
            link = c.execute("SELECT basis FROM attribution_v2 WHERE agent=? AND session=? AND turn=?", ids).fetchone()
            if link:
                basis = link[0]
        if basis in ("ambiguous", "conflict"):
            gaps.add("ambiguous_identity")
        pending, overlay = tails.get((a,s), (False, {}))
        if t in overlay:
            usage = overlay[t]
        if pending:
            gaps.add("incomplete_stream")
        stopped = runtime and runtime["duration_ms"] is not None
        boundary = usage and usage["boundary"] is True
        if a == "claude" and stopped and not boundary:
            boundary = c.execute("SELECT 1 FROM event_v1 WHERE agent=? AND session=? "
                                 "AND kind='SessionEnd' AND at>=?", (a,s,event["at"])).fetchone()
        complete = bool(stopped and boundary and not pending and usage and not usage["flags"]
                        and all(usage["resources"][k] is not None for k in ("input_tokens","output_tokens")))
        if complete and usage.get("checks") and any(x["result"] in ("pending", "conflict") for x in usage["checks"]):
            gaps.add("unresolved_native_check")
        if not complete:
            gaps.add("resources_pending")
        if usage and "checks" in usage and not usage["intervals"]:
            gaps.add("missing_counters")
        if usage:
            checks = usage.get("checks", [])
            if task["state"] == "completed" and any(x["result"] != "pass" for x in checks):
                gaps.add("unresolved_native_check")
        route = None
        if "amr_recommendations" in tables:
            route = c.execute("SELECT model,effort,action,mode FROM amr_recommendations "
                              "WHERE agent=? AND session=? AND turn=?", ids).fetchone()
        children = None
        if "amr_observations" in tables:
            children = [dict(r) for r in c.execute(
                "SELECT child,invoked_ms,stopped_ms,model_observed,total_tokens FROM amr_observations "
                "WHERE agent=? AND session=? AND turn=? ORDER BY child", ids)]
            if c.execute("SELECT 1 FROM amr_observations WHERE agent=? AND session=? AND turn IS NULL",
                         (a, s)).fetchone():
                gaps.add("unassigned_child")
        if children:
            gaps.add("child_overlap_unknown")
        if route and route["action"] == "delegate" and not children:
            gaps.add("delegation_unconfirmed")
        if not usage:
            gaps.add("unmatched_usage")
        elif usage["flags"] or usage["boundary"] is False:
            gaps.add("partial_trace")
        if not runtime or runtime["duration_ms"] is None:
            gaps.add("missing_stop")
        routing = dict(runtime) if runtime else None
        if routing:
            routing["recommended"] = json.loads(routing["recommended"])
            hits = re.search(r"(\d+) cache hits", routing["context"] or "")
            routing["metadata_cache_hits"] = int(hits[1]) if hits else None
        turns.append(dict(agent=a, session=s, turn=t, at=event["at"], version=event["version"],
                          config=event["config"], mechanism="AUTO", usage=usage,
                          resource_status="final" if complete else "partial" if usage else "unknown",
                          late_projection=t in overlay, attribution=basis, routing=routing,
                          recommendation=dict(route) if route else None, children=children))
    if not turns:
        gaps.add("no_turns")
    if task["end"] is None:
        gaps.add("open")
    if task["state"] == "completed" and not any(x["kind"] == "acceptance" for x in evidence):
        gaps.add("unaccepted")
    verified = [x for x in evidence if x["source"] == "verified" and x["kind"] == "criterion"]
    if not verified or verified[-1]["result"] != ("pass" if task["state"] == "completed" else "fail"):
        gaps.add("missing_verified_criterion")
    if task["state"] == "completed":
        last = {x["kind"]: x["result"] for x in evidence if x["source"] in ("tool", "verified")}
        if any(v != "pass" for k, v in last.items() if k in ("build", "test", "security")):
            gaps.add("unresolved_check")
    if task["end"] is not None and (task["end"] < task["start"] or
            any(t["at"] > task["end"] or (t["routing"] and t["routing"]["duration_ms"] is not None
                and t["at"] + t["routing"]["duration_ms"] > task["end"]) for t in turns)):
        gaps.add("invalid_timeline")
    resources = {}
    for name in (*tm.TOKEN_FIELDS, "uncached", "tool_calls", "usage_updates", "retries"):
        values = [r["usage"]["resources"][name] if r["usage"] else None for r in turns]
        resources[name] = sum(values) if values and None not in values else None
    if resources["input_tokens"] is None or resources["output_tokens"] is None:
        gaps.add("incomplete_tokens")
    task.update(resources=resources, limitations=sorted(gaps), eligible=not gaps,
                duration_ms=task["end"]-task["start"] if task["end"] is not None else None,
                matched=sum(bool(t["usage"] and t["usage"]["intervals"]) for t in turns))
    return task


def dataset(c, args, key=None):
    tables = {x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    tasks = [dict(r) for r in c.execute("SELECT * FROM task_v1 ORDER BY start,id")
             if (not key or key == r["id"]) and (not args.state or key or args.state == r["state"])]
    if args.action == "list":
        return tasks
    rows = [summarize(c, t, tables, getattr(args, "tails", {})) for t in tasks]
    if args.action == "coverage":
        unmatched = c.execute("SELECT count(*) FROM event_v1 WHERE task IS NULL AND kind='UserPromptSubmit'").fetchone()[0]
        if "attribution_v2" in tables:
            unmatched += c.execute("SELECT count(*) FROM attribution_v2 WHERE basis IN ('ambiguous','conflict')").fetchone()[0]
        historical = c.execute("SELECT count(*) FROM runtime_turns").fetchone()[0] if "runtime_turns" in tables else 0
        events = dict(c.execute("SELECT kind,count(*) FROM event_v1 GROUP BY kind"))
        fallback = None
        if "activation_counts" in tables:
            fallback = c.execute("SELECT sum(count) FROM activation_counts WHERE mechanism='fallback' "
                                 "AND kind='activation'").fetchone()[0]
        return dict(tasks=len(rows), eligible=sum(t["eligible"] for t in rows), unbound=unmatched, events=events,
                    global_fallback_activations=fallback,
                    runtime_rows=historical, matched=sum(t["matched"] for t in rows),
                    turns=sum(len(t["turns"]) for t in rows),
                    limitations=dict(Counter(k for t in rows for k in t["limitations"])))
    if args.action == "export" and args.backtest:
        indexes = {name: {x: i for i, x in enumerate(sorted({r[name] for r in rows}))}
                   for name in ("id", "project")}
        return [dict(task=indexes["id"][t["id"]], project=indexes["project"][t["project"]],
                     start=t["start"], end=t["end"],
                     tokens=t["resources"]["input_tokens"] + t["resources"]["output_tokens"])
                for t in rows if t["eligible"]]
    for t in rows:
        t["provenance"] = dict(OBSERVED=["hooks", "evidence_declarations", "counters", "state"],
                               INFERRED=["turn_attribution", "duration_ms", "uncached", "usage_updates"],
                               ESTIMATED=[], UNAVAILABLE=["physical_requests", "quota", "fallback", "null_fields"])
    return rows
