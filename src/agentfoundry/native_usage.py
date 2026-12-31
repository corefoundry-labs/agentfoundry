"""Bounded native append reader. Persist only counters, classifications and keyed IDs."""
import json
import os
import re
import sqlite3
import stat
from pathlib import Path

from . import telemetry as tm
from .tasks import initialize

LIMIT = 4 * 1024 * 1024
CHECKS = {"pytest": "test", "unittest": "test", "build": "build", "compileall": "build",
          "ruff": "verification", "mypy": "verification", "tsc": "verification"}


def classify(command):
    if not isinstance(command, str) or re.search(r"[;&|<>$()\x60\r\n]", command):
        return None
    if any(x in command for x in ("--help", "--version", "--collect-only", "--show-config", "--listFilesOnly")):
        return None
    match = re.match(r"^(?:python(?:3)? -m )?(\w+)(?:\s|$)", command.strip())
    if not match or re.search(r"(?:^| )(-h|--help|-V|--version|--collect-only|--co|--showconfig)(?: |$)", command, re.I):
        return None
    if match[1] in ("unittest","compileall","build") and " -m " not in command:
        return None
    if match[1] == "ruff" and not command.strip().startswith("ruff check"):
        return None
    return CHECKS.get(match[1])


def tool(f, key, command=None, result=None, skill=None):
    entry = f["calls"].setdefault(key, {})
    if command:
        check = classify(command)
        if check:
            entry["check"] = check
        if isinstance(command, str):
            path = re.fullmatch(r'(?:cat|Get-Content) ["\']?[^;\r\n]*[/\\]([\w-]+)[/\\]SKILL.md["\']?', command)
            if path:
                skill = path[1]
    if isinstance(skill, str):
        from .registry import Registry
        entry_info = Registry().entries.get(skill)
        if entry_info and entry_info.status == "approved":
            entry["skill"] = skill
    if result is not None:
        entry["result"] = result if entry.get("result", result) == result else "conflict"


def observe(agent, item, state, get, digest, owner):
    p = tm.mapping(item.get("payload"))
    kind, sub = item.get("type"), p.get("type")
    if agent == "codex":
        if kind == "session_meta":
            state["active"] = digest(p.get("id"), "session") == state["sid"] and (
                "subagent" not in tm.mapping(p.get("source")))
            return
        if not state.get("active"):
            return
        tid = digest(p.get("turn_id"))
        if kind == "event_msg" and sub == "task_started" and tid:
            if state.get("turn") and state["turn"] != tid and not state.get("ended"):
                get(state["turn"])["flags"]["interrupted"] = True
                get(tid)["flags"]["overlap"] = True
            state.update(turn=tid, ended=False)
        turn = state.get("turn")
        if not turn:
            if sub == "token_count":
                state["prev"] = tm.tokens(tm.mapping(tm.mapping(p.get("info")).get("total_token_usage")), tm.CODEX_KEYS)
                state["invalid"] = True
            return
        f = get(turn)
        if tid and tid != turn:
            f["flags"]["mismatch"] = True
            if sub == "token_count":
                state["invalid"] = True
            return
        if kind == "turn_context":
            model = p.get("model")
            if isinstance(model, str) and re.fullmatch(tm.CODEX_MODEL, model):
                f["models"][model] = True
            effort = p.get("effort")
            if effort in ("minimal", "low", "medium", "high", "xhigh"):
                f["effort"][effort] = True
        if kind == "event_msg":
            if sub in ("task_complete", "turn_complete", "turn_aborted"):
                state["ended"] = f["end"] = True
                if sub == "turn_aborted":
                    f["flags"]["aborted"] = True
            if sub == "retry" and (rid := digest(p.get("retry_id"), "retry")):
                f["retry"][rid] = True
            if sub == "token_count":
                total = tm.tokens(tm.mapping(tm.mapping(p.get("info")).get("total_token_usage")), tm.CODEX_KEYS)
                prev = state.get("prev", {})
                if not total or total == prev:
                    return
                if any(v < prev.get(k, 0) for k, v in total.items()):
                    f["flags"]["regression"] = True
                    return
                if not {"input_tokens","output_tokens"} <= total.keys():
                    f["flags"]["partial"] = True
                    return
                delta = {k: v-prev.get(k, 0) for k, v in total.items() if not prev or k in prev}
                state["prev"] = total
                f["rows"][str(len(f["rows"]))] = delta
        if kind == "response_item" and (cid := digest(p.get("call_id") or p.get("id"), "tool")):
            if sub in ("function_call", "custom_tool_call", "web_search_call", "mcp_call"):
                if owner(cid, turn) != turn:
                    f["flags"]["shared_tool"] = True
                    return
                command = None
                if p.get("name") in ("exec_command", "shell_command"):
                    try:
                        args = tm.mapping(json.loads(p.get("arguments", "{}")))
                        command = args.get("cmd") or args.get("command")
                    except (ValueError, TypeError):
                        pass
                tool(f, cid, command)
            elif sub in ("function_call_output", "custom_tool_call_output") and cid in f["calls"]:
                output = p.get("output")
                if isinstance(output, str):
                    match = re.match(r"^(?:Chunk ID: [\w-]+\n)?(?:Wall time: [\d.]+ seconds\n)?"
                                     r"(?:Process exited with code |Exit code: )(-?\d+)(?:\n|$)", output)
                    if match:
                        tool(f, cid, result="pass" if match[1] == "0" else "fail")
        return

    if digest(item.get("sessionId"), "session") != state["sid"] or item.get("isSidechain"):
        return
    msg = tm.mapping(item.get("message"))
    content = msg.get("content")
    parts = [tm.mapping(x) for x in content] if isinstance(content, list) else []
    if kind == "user" and not item.get("isMeta") and (
            isinstance(content, str) or any(x.get("type") == "text" for x in parts)):
        upcoming = digest(item.get("promptId") or item.get("uuid"))
        if upcoming and state.get("turn") and upcoming != state["turn"]:
            get(state["turn"])["end"] = True
        state["turn"] = upcoming
    if not state.get("turn"):
        return
    f = get(state["turn"])
    if kind == "assistant":
        mid = digest(msg.get("id"), "message")
        usage = tm.tokens(tm.mapping(msg.get("usage")), tm.CLAUDE_KEYS)
        if mid and usage:
            original = owner(mid, state["turn"])
            if original != state["turn"]:
                f["flags"]["shared_message"] = True
                f = get(original)
                f["flags"]["shared_message"] = True
            old = f["rows"].setdefault(mid, {})
            old.update({k: max(v, old.get(k, 0)) for k, v in usage.items()})
        else:
            f["flags"]["partial_message"] = True
        model = msg.get("model")
        if isinstance(model, str) and re.fullmatch(tm.CLAUDE_MODEL, model):
            f["models"][model] = True
    for part in parts:
        if kind == "assistant" and part.get("type") in ("tool_use", "server_tool_use"):
            if cid := digest(part.get("id"), "tool"):
                if owner(cid, state["turn"]) != state["turn"]:
                    f["flags"]["shared_tool"] = True
                    continue
                args = tm.mapping(part.get("input"))
                if part.get("name") == "Skill":
                    f["calls"].setdefault(cid, {})["invoked"] = True
                tool(f, cid, args.get("command") if part.get("name") == "Bash" else None,
                     skill=args.get("skill") if part.get("name") == "Skill" else None)
        if kind == "user" and part.get("type") == "tool_result":
            cid = digest(part.get("tool_use_id"), "tool")
            if cid in f["calls"] and type(part.get("is_error")) is bool:
                tool(f, cid, result="fail" if part["is_error"] else "pass")


def snapshot(agent, f):
    rows = list(f["rows"].values())
    values = {k: sum(r[k] for r in rows) if rows and all(k in r for r in rows) else None
              for k in tm.TOKEN_FIELDS}
    raw, read, write = (values[k] for k in tm.TOKEN_FIELDS[:3])
    if agent == "claude":
        values["uncached"] = raw
        values["input_tokens"] = None if None in (raw, read, write) else raw + read + write
    else:
        values["uncached"] = None if None in (raw, read, write) else raw-read-write
        if (values["uncached"] or 0) < 0:
            f["flags"]["invalid_cache"] = True
            values["uncached"] = None
    calls = f["calls"]
    values.update(tool_calls=len(calls) or None, usage_updates=len(rows), retries=len(f["retry"]) or None)
    checks = [dict(kind=v["check"], source="tool", result=v.get("result", "pending"), call=k)
              for k,v in calls.items() if "check" in v]
    loaded = sorted({v["skill"] for v in calls.values() if v.get("result") == "pass" and "skill" in v})
    invoked = sorted({v["skill"] for v in calls.values() if v.get("invoked") and "skill" in v})
    return dict(resources=values, models=sorted(f["models"]), effort=sorted(f["effort"]),
                intervals=rows, flags=sorted(f["flags"]), tools=sorted(calls), checks=checks,
                skills_loaded=loaded or None, skill_invocations=invoked or None, skills_executed=None,
                boundary=f.get("end", False) if agent == "codex" else f.get("end"))


def ingest(c, agent, session, salt, resolve):
    c.execute("SAVEPOINT usage_capture")
    try:
        path = resolve()
        if path:
            initialize(c)
            append(c, agent, session, salt, path)
    except (ValueError, TypeError, KeyError, OSError, RecursionError, sqlite3.Error):
        c.execute("ROLLBACK TO usage_capture")
    finally:
        c.execute("RELEASE usage_capture")


def tail_view(c, salt, db):
    """Read only appended bytes on demand. Leave both the DB and the transcript untouched."""
    from .runtime_config import client_dir
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='cursor_v2'").fetchone():
        return {}
    views = {}
    for agent, folders in (("codex", ("sessions", "archived_sessions")), ("claude", ("projects",))):
        cursors = {row[1]: row for row in c.execute(
            "SELECT session,identity,offset,data FROM cursor_v2 WHERE agent=?", (agent,))}
        missing = {r[0] for r in c.execute(
            "SELECT DISTINCT e.session FROM event_v1 e LEFT JOIN cursor_v2 c USING(agent,session) "
            "WHERE e.agent=? AND e.kind='UserPromptSubmit' AND e.usage IS NULL AND c.session IS NULL", (agent,))}
        if not cursors and not missing:
            continue
        for row in cursors.values():
            views[agent,row[0]] = (True, {})
        for folder in folders:
            try:
                root = client_dir(db.parent.parent, agent)/folder
                if not root.is_dir():
                    continue
                for path in tm._files(root, agent):
                    if not cursors and not missing:
                        break
                    info = path.lstat()
                    identity = tm.observation_id(salt, agent, f"file:{info.st_dev}:{info.st_ino}")
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        continue
                    if identity in cursors:
                        session, _, offset, data = cursors.pop(identity)
                    else:
                        # Native rollout filenames end in a UUID. The reader checks session metadata too.
                        uid = re.search(r"(?:^|-)([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})$", path.stem)
                        if not uid:
                            continue
                        session = tm.observation_id(salt, agent, uid[1])
                        if session not in missing:
                            continue
                        missing.remove(session)
                        offset, data = 0, "{}"
                    if info.st_size < offset:
                        continue
                    state = json.loads(data)
                    overlay = {}
                    if info.st_size > offset:
                        tm.safe_path(path)
                        state = append(c, agent, session, salt, path, overlay)
                    if state:
                        views[agent,session] = (bool(state.get("invalid") or state.get("pending")), overlay)
            except (OSError, ValueError, TypeError, KeyError, RecursionError, sqlite3.Error):
                continue
    return views


def append(c, agent, session, salt, path, preview=None):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return
    ids = (agent, session)
    identity = tm.observation_id(salt, agent, f"file:{info.st_dev}:{info.st_ino}")
    saved = c.execute("SELECT identity,offset,data FROM cursor_v2 WHERE agent=? AND session=?", ids).fetchone()
    offset, state = 0, dict(sid=session)
    if saved:
        if saved[0] != identity or saved[1] > info.st_size:
            if preview is not None:
                return
            c.execute("UPDATE cursor_v2 SET identity='changed' WHERE agent=? AND session=?", ids)
            return
        offset, state = saved[1], json.loads(saved[2])
    changed = {}

    def digest(value, category=""):
        if tm.stable_id(value):
            if category == "session":
                return tm.observation_id(salt, agent, value)
            return tm.observation_id(salt, session, category + ":" + value if category else value)

    owners = {}
    def owner(key, turn):
        if preview is not None:
            row = c.execute("SELECT turn FROM owners_v2 WHERE agent=? AND session=? AND item=?", (*ids,key)).fetchone()
            return row[0] if row else owners.setdefault(key, turn)
        c.execute("INSERT OR IGNORE INTO owners_v2 VALUES(?,?,?,?)", (*ids,key,turn))
        return c.execute("SELECT turn FROM owners_v2 WHERE agent=? AND session=? AND item=?", (*ids,key)).fetchone()[0]

    def get(turn):
        if turn not in changed:
            row = c.execute("SELECT data FROM facts_v2 WHERE agent=? AND session=? AND turn=?", (*ids,turn)).fetchone()
            changed[turn] = json.loads(row[0]) if row else dict(rows={}, calls={}, retry={}, models={}, effort={}, flags={})
        return changed[turn]

    with path.open("rb") as stream:
        if not os.path.samestat(info, os.fstat(stream.fileno())):
            return
        stream.seek(offset)
        while stream.tell()-offset < LIMIT:
            start = stream.tell()
            line = stream.readline(LIMIT+1)
            if not line:
                break
            if len(line) > LIMIT or state.get("dropping"):
                state["invalid"] = True
                state["dropping"] = not line.endswith(b"\n")
                continue
            if not line.endswith(b"\n"):
                stream.seek(start)
                break
            try:
                item = tm.mapping(json.loads(line))
            except (ValueError, RecursionError):
                state["invalid"] = True
                continue
            observe(agent, item, state, get, digest, owner)
        pos = stream.tell()
    state["pending"] = pos != path.stat().st_size
    for turn, f in changed.items():
        keys = (*ids, turn)
        row = c.execute("SELECT usage FROM event_v1 WHERE agent=? AND session=? AND turn=? "
                        "AND kind='UserPromptSubmit'", keys).fetchone()
        value = snapshot(agent, f)
        if preview is not None:
            if row and row[0] and "checks" not in json.loads(row[0]) and not value["intervals"]:
                state["pending"] = True
                continue
            preview[turn] = value
            continue
        if row and (not row[0] or "checks" in json.loads(row[0]) or value["resources"]["input_tokens"] is not None):
            c.execute("UPDATE event_v1 SET usage=? WHERE agent=? AND session=? AND turn=? "
                      "AND kind='UserPromptSubmit'", (json.dumps(value), *keys))
        c.execute("INSERT OR REPLACE INTO facts_v2 VALUES(?,?,?,?)", (*keys,json.dumps(f)))
    if preview is not None:
        return state
    c.execute("INSERT OR REPLACE INTO cursor_v2 VALUES(?,?,?,?,?)", (*ids,identity,pos,json.dumps(state)))
