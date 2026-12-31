import json
import sqlite3
from pathlib import Path

import pytest

from agentfoundry import cli, runtime, tasks, telemetry
from agentfoundry.efficiency import analyze


@pytest.fixture
def lab(tmp_path, capsys, monkeypatch):
    home = tmp_path/"home"
    project = tmp_path/"project"
    logs = tmp_path/"logs"
    for d in (home, project, logs):
        d.mkdir()
    db = home/".agentfoundry/metrics.sqlite"
    monkeypatch.setattr(runtime, "available_skills", lambda *_: set())

    def command(*args, bad=False):
        status = cli.main(["task", *map(str,args), "--db", str(db), "--project", str(project)])
        output = capsys.readouterr()
        assert status == int(bad), output.err
        if not bad:
            return json.loads(output.out)

    def hook(turn, sid="s", agent="codex", kind="UserPromptSubmit"):
        data = dict(cwd=str(project), prompt="Implement SECRET_TEXT", session_id=sid,
                    hook_event_name=kind, **{runtime.TURN_FIELDS[agent]:turn})
        return runtime.event(agent, data, home)

    return command, hook, db, logs


def log(path, rows):
    path.write_text("".join(json.dumps(dict(timestamp="2026-12-24T00:00:00Z", **r))+"\n" for r in rows))


def codex(sid, *pairs):
    yield dict(type="session_meta",payload=dict(id=sid))
    for t, n in pairs:
        yield dict(type="event_msg",payload=dict(type="task_started",turn_id=t))
        yield dict(type="turn_context",payload=dict(turn_id=t,model="gpt-5",effort="high"))
        for _ in range(2):
            yield dict(type="response_item",payload=dict(type="function_call",call_id="call"+t))
            yield dict(type="event_msg",payload=dict(type="retry",retry_id=t))
            yield dict(type="event_msg",payload=dict(type="token_count",info=dict(
                total_token_usage=dict(input_tokens=n,cached_input_tokens=n//2,cache_write_input_tokens=0,
                                       output_tokens=n//5,reasoning_output_tokens=n//10))))
        yield dict(type="event_msg",payload=dict(type="task_complete",turn_id=t))


def enroll(cmd, key="TICKET_SECRET", sid="s", agent="codex", action="start"):
    return cmd(action,key,"--agent",agent,"--session",sid)


def receipt(cmd, logs, key, result="pass"):
    artifact = logs/"receipt.json"
    artifact.write_text(json.dumps(dict(task=cmd("show",key)["id"], kind="criterion",
                                        result=result,checks=[result=="pass"])))
    cmd("evidence",key,"--kind","criterion","--source","verified","--file",artifact,"--result",result)


def test_conservation_and_projection(lab, monkeypatch):
    cmd, hook, db, logs = lab
    key = "TICKET_SECRET"
    enroll(cmd)
    hook("1")
    hook("1")
    hook("1",kind="Stop")
    hook("1",kind="SessionEnd")
    assert cmd("show",key)["state"] == "in_progress"
    monkeypatch.setattr(tasks, "version", lambda: "fixture2")
    hook("2")
    hook("2",kind="Stop")
    enroll(cmd,"B")
    hook("2")  # replay after rebinding
    hook("3")
    hook("3",kind="Stop")
    enroll(cmd,key,"other",action="bind")
    hook("4","other")
    hook("4","other",kind="Stop")
    log(logs/"a.jsonl",codex("s",("1",10),("2",30),("3",70)))
    log(logs/"b.jsonl",codex("other",("4",50)))
    assert cmd("sync","--logs",logs,"--agent","codex")["updated"] == 4
    assert cmd("sync","--logs",logs,"--agent","codex")["updated"] == 0
    a = cmd("show",key)
    assert len(a["turns"]) == 3 and a["resources"]["input_tokens"] == 80
    assert a["resources"]["tool_calls"] == a["resources"]["retries"] == 3
    assert a["resources"]["reasoning_tokens"] == 8
    assert a["turns"][0]["version"] != a["turns"][1]["version"]
    assert a["turns"][0]["usage"]["models"] == ["gpt-5"]
    assert a["turns"][0]["usage"]["effort"] == ["high"]
    cmd("state",key,"--state","completed")
    assert cmd("export","--backtest") == []
    receipt(cmd,logs,key)
    cmd("accept",key,bad=True)
    cmd("accept",key,"--yes")
    cmd("state","B","--state","failed")
    receipt(cmd,logs,"B","fail")
    samples = cmd("export","--backtest")
    assert sorted(r["tokens"] for r in samples) == [48,96], cmd("export")
    assert analyze("backtest",samples)["tasks"] == 2
    assert cmd("export") == cmd("export")
    assert b"TICKET_SECRET" not in db.read_bytes() and b"SECRET_TEXT" not in db.read_bytes()


def test_claude(lab):
    cmd, hook, db, logs = lab
    enroll(cmd,"C",agent="claude")
    hook("p",agent="claude")
    hook("p",agent="claude",kind="Stop")
    items = [dict(type="user",sessionId="s",uuid="u",promptId="p",message=dict(content="PRIVATE"))]
    for n in [2,3,3]:
        items.append(dict(type="assistant",sessionId="s",message=dict(id="m",model="claude-sonnet-4",
                    content=[dict(type="tool_use",id="call")],usage=dict(input_tokens=1,
                    cache_read_input_tokens=4,cache_creation_input_tokens=5,output_tokens=n))))
    log(logs/"a.jsonl",items)
    cmd("sync","--agent","claude","--logs",logs)
    r = cmd("show","C")["resources"]
    assert r["input_tokens"] == 10 and r["output_tokens"] == 3 and r["tool_calls"] == 1
    assert r["uncached"] == 1 and r["reasoning_tokens"] is None
    assert "PRIVATE" not in json.dumps(cmd("export"))
    from agentfoundry.adaptive_metrics import OBSERVATIONS
    with sqlite3.connect(db) as c:
        c.execute(OBSERVATIONS)
        c.execute("INSERT INTO amr_observations SELECT agent,session,'child',turn,project,'worker',"
                  "'NATIVE',1,2,NULL,77,1,NULL FROM runtime_turns")
    result = cmd("show","C")
    assert result["resources"]["input_tokens"] == 10
    assert "child_overlap_unknown" in result["limitations"]
    assert result["turns"][0]["children"][0]["total_tokens"] == 77


def test_partial_pause_and_rollback(lab):
    cmd, hook, db, logs = lab
    hook("old")
    enroll(cmd,"X")
    cmd("state","X","--state","paused")
    hook("paused")
    cmd("state","X","--state","in_progress")
    hook("new")
    cmd("state","X","--state","abandoned")
    hook("orphan")
    assert cmd("coverage")["unbound"] == 2
    assert cmd("show","X")["resources"]["output_tokens"] is None
    assert cmd("export","--backtest") == []
    assert len(cmd("list","--state","abandoned")) == 1
    cmd("rollback",bad=True)
    cmd("rollback","--yes")
    with sqlite3.connect(db) as c:
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert c.execute("SELECT count(*) FROM runtime_turns").fetchone()[0] == 4
    enroll(cmd,"Y")
    assert len(cmd("list")) == 1


def test_corruption_and_receipts(lab):
    cmd, hook, db, logs = lab
    enroll(cmd,"X")
    hook("1")
    log(logs/"a.jsonl",codex("s",("1",20),("2",10)))
    assert cmd("sync","--logs",logs,"--agent","codex")["rejected"] == 1
    (logs/"a.jsonl").write_text("{")
    assert cmd("sync","--logs",logs,"--agent","codex")["preserved"]
    artifact = logs/"check.json"
    artifact.write_text('{"task":"other","result":"pass","checks":[true]}')
    cmd("evidence","X","--kind","test","--source","verified","--file",artifact,"--result","pass",bad=True)
    cmd("evidence","X","--kind","test","--source","tool","--file",artifact,"--result","pass")
    assert not cmd("show","X")["eligible"]
    with sqlite3.connect(db) as c:
        c.execute("DROP TABLE event_v1")
    assert hook("2")["hookSpecificOutput"]
    with sqlite3.connect(db) as c:
        assert c.execute("SELECT count(*) FROM runtime_turns").fetchone()[0] == 2


def test_cross_project_and_overlapping_turns(lab):
    cmd, hook, db, logs = lab
    enroll(cmd,"X")
    hook("1")
    hook("2")
    items = list(codex("s",("1",20),("2",30)))
    items = [item for item in items if item["payload"].get("type") != "task_complete"]
    log(logs/"a.jsonl",items)
    assert cmd("sync","--agent","codex","--logs",logs)["rejected"] == 2
    assert cmd("coverage")["matched"] == 0
    other = logs.parent/"another"
    other.mkdir()
    runtime.event("codex", dict(cwd=str(other), session_id="s", turn_id="other",
                                prompt="Review", hook_event_name="UserPromptSubmit"), db.parents[1])
    assert cmd("coverage")["unbound"] == 1
    assert len(cmd("show","X")["turns"]) == 2


def test_one_turn_quality_and_recovery(lab):
    cmd, hook, db, logs = lab
    enroll(cmd,"X")
    hook("1",kind="SessionStart")
    hook("1")
    hook("1",kind="Stop")
    log(logs/"a.jsonl",codex("s",("1",50)))
    cmd("sync","--agent","codex","--logs",logs)
    cmd("state","X","--state","awaiting_acceptance")
    receipt(cmd,logs,"X")
    for kind in ("build","security","test"):
        cmd("evidence","X","--kind",kind,"--source","tool","--file",logs/"receipt.json",
            "--result","fail" if kind == "test" else "pass")
    cmd("accept","X","--yes")
    cmd("state","X","--state","completed")
    assert cmd("export","--backtest") == []
    cmd("evidence","X","--kind","correction","--result","pass")
    cmd("evidence","X","--kind","test","--source","tool","--file",logs/"receipt.json","--result","pass")
    assert cmd("export","--backtest")[0]["tokens"] == 60
    assert cmd("coverage")["events"]["SessionStart"] == 1
    cmd("state","X","--state","in_progress",bad=True)
    with sqlite3.connect(db) as c:
        assert not c.execute("PRAGMA foreign_key_check").fetchall()


def test_failed_start_atomic(lab):
    cmd, hook, db, logs = lab
    cmd("start","X",bad=True)
    with sqlite3.connect(db) as c:
        assert not c.execute("SELECT name FROM sqlite_master WHERE name='task_v1'").fetchone()
    enroll(cmd,"X")
    assert cmd("list")[0]["state"] == "initiated"
