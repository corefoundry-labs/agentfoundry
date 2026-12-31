import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

from agentfoundry import runtime
from test_eff006 import lab, codex, log, receipt


def native(lab, agent="codex", sid="s"):
    cmd, _, db, logs = lab
    home = db.parents[1]
    path = home/(".codex/sessions" if agent == "codex" else ".claude/projects")/(sid+".jsonl")
    path.parent.mkdir(parents=True, exist_ok=True)

    def send(turn, prompt="EFF-61 implement", kind="UserPromptSubmit", **kw):
        return runtime.event(agent, dict(cwd=str(logs.parent/"project"), session_id=sid, prompt=prompt,
                             transcript_path=str(path), hook_event_name=kind,
                             **{runtime.TURN_FIELDS[agent]:turn}, **kw), home)
    return cmd, send, path


def test_first_late_retry_and_export(lab):
    cmd, send, path = native(lab)
    send("a")
    assert cmd("show","EFF-61")["state"] == "in_progress"
    rows = list(codex("s",("a",10)))
    log(path, rows[:-1])
    send("a",kind="Stop")
    before = cmd("show","EFF-61")
    assert before["resources"]["input_tokens"] == 10
    assert "partial_trace" in before["limitations"]
    with path.open("a") as f:
        f.write(json.dumps(rows[-1])+"\n")
    send("b")
    send("b")
    with path.open("a") as f:
        for row in list(codex("s",("b",40)))[1:]:
            f.write(json.dumps(row)+"\n")
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: send("b",kind="Stop"), range(2)))
    a = cmd("show","EFF-61")
    assert len(a["turns"]) == 2 and a["resources"]["input_tokens"] == 40
    assert a["resources"]["tool_calls"] == a["resources"]["retries"] == 2
    assert a["turns"][0]["usage"]["effort"] == ["high"]
    assert a["turns"][0]["usage"]["models"] == ["gpt-5"]
    assert a["turns"][0]["version"]
    assert a["state"] == "in_progress"
    receipt(cmd,lab[-1],"EFF-61")
    cmd("accept","EFF-61","--yes","--close")
    assert cmd("export","--backtest")[0]["tokens"] == 48


def test_attribution_and_correction(lab):
    cmd, send, path = native(lab)
    send("1","private phrase")
    send("2","continue")
    send("3","EFF-61 work")
    send("4","EFF-62 work")
    send("5",agent_id="child")
    log(path,codex("s",("1",10),("2",30),("3",60),("4",100)))
    send("4",kind="Stop")
    _, other, _ = native(lab,sid="other")
    other("6")
    assert len(cmd("show","EFF-61")["turns"]) == 2
    assert len(cmd("list")) == 4
    turn = next(t for a in cmd("export") for t in a["turns"] if t["attribution"] == "ambiguous")
    cmd("assign","EFF-62","--agent","codex","--session",turn["session"],"--turn",turn["turn"])
    assert cmd("show","EFF-62")["resources"]["input_tokens"] == 60
    assert b"private phrase" not in lab[2].read_bytes()


def test_claude_native_checks(lab):
    cmd, send, path = native(lab,"claude")
    send("p")
    rows = [dict(type="user",promptId="p",message=dict(content="private")),
            dict(type="assistant",message=dict(id="m",model="claude-sonnet-4",usage=dict(
                input_tokens=5, cache_read_input_tokens=1,cache_creation_input_tokens=2,output_tokens=4),
                content=[dict(type="tool_use",id="c",name="Bash",input=dict(command="pytest -q"))])),
            dict(type="user",message=dict(content=[dict(type="tool_result",tool_use_id="c",is_error=True)]))]
    log(path,[dict(r,sessionId="s") for r in [*rows,rows[1],dict(rows[1],isSidechain=True)]])
    send("p",kind="Stop")
    a = cmd("show","EFF-61")
    assert a["resources"]["input_tokens"] == 8 and a["resources"]["output_tokens"] == 4
    assert a["turns"][0]["usage"]["checks"][0]["result"] == "fail"
    receipt(cmd,lab[-1],"EFF-61")
    cmd("accept","EFF-61","--yes","--close")
    assert "unresolved_native_check" in cmd("show","EFF-61")["limitations"]
    assert cmd("export","--backtest") == []


def test_migration_and_partial(lab):
    cmd, send, path = native(lab)
    cmd("start","old","--agent","codex","--session","other")
    with sqlite3.connect(lab[2]) as c:
        for table in ("facts_v2","cursor_v2","attribution_v2"):
            c.execute("DROP TABLE "+table)
    send("a")
    log(path,codex("s",("a",20)))
    with path.open("a") as f:
        f.write("{")
    send("a",kind="Stop")
    assert "incomplete_stream" in cmd("show","EFF-61")["limitations"]
    assert cmd("show","old")["state"] == "initiated"
    with path.open("a") as f:
        f.write("}\n")
    send("a",kind="SessionEnd")
    assert "incomplete_stream" not in cmd("show","EFF-61")["limitations"]
    assert cmd("show","EFF-61")["resources"]["input_tokens"] == 20
    cmd("rollback","--yes")
    with sqlite3.connect(lab[2]) as c:
        assert not c.execute("SELECT name FROM sqlite_master WHERE name LIKE '%_v2' AND name IN "
                             "('facts_v2','cursor_v2','attribution_v2')").fetchall()
        assert c.execute("SELECT count(*) FROM runtime_turns").fetchone()[0] == 1



def test_recommendation_is_not_execution(lab):
    from agentfoundry.adaptive_metrics import RECOMMENDATIONS
    cmd, send, path = native(lab)
    send("t")
    with sqlite3.connect(lab[2]) as c:
        c.execute(RECOMMENDATIONS)
        c.execute("INSERT OR REPLACE INTO amr_recommendations SELECT agent,session,turn,project,"
                  "'NATIVE','delegate','STANDARD','gpt-6.2-sol','medium',NULL,'fixture','L2',0 FROM runtime_turns")
    rows = list(codex("s",("t",20)))
    rows.insert(-1,dict(type="response_item",payload=dict(type="function_call",call_id="test",
                        name="exec_command",arguments=json.dumps(dict(cmd="python -m pytest -q")))))
    rows.insert(-1,dict(type="response_item",payload=dict(type="function_call_output",call_id="test",
                        output="Process exited with code 0\nPRIVATE_RESULT")))
    log(path,rows)
    send("t",kind="Stop")
    a = cmd("show","EFF-61")
    t = a["turns"][0]
    assert t["recommendation"]["model"] == "gpt-6.2-sol" and t["usage"]["models"] == ["gpt-5"]
    assert t["recommendation"]["effort"] == "medium" and t["usage"]["effort"] == ["high"]
    assert "delegation_unconfirmed" in a["limitations"]
    assert t["usage"]["checks"][0]["result"] == "pass"
    assert b"PRIVATE_RESULT" not in lab[2].read_bytes()


def test_aborted_regression_and_rotation(lab):
    cmd, send, path = native(lab)
    send("t")
    rows = list(codex("s",("t",20)))
    rows[-1]["payload"]["type"] = "turn_aborted"
    rows[-2]["payload"]["info"]["total_token_usage"]["input_tokens"] = 1
    log(path,rows)
    send("t",kind="Stop")
    result = cmd("show","EFF-61")
    assert {"regression","aborted"} <= set(result["turns"][0]["usage"]["flags"])
    path.write_text("{}\n")
    send("t",kind="SessionEnd")
    after = cmd("show","EFF-61")
    assert after["resources"]["input_tokens"] == 20
    assert "incomplete_stream" in after["limitations"]


def test_claude_duplicate_message_across_turns(lab):
    cmd, send, path = native(lab,"claude")
    rows = []
    for turn in ("one","two"):
        send(turn)
        rows.extend([dict(type="user",sessionId="s",promptId=turn,message=dict(content="private")),
                     dict(type="assistant",sessionId="s", message=dict(id="same",usage=dict(
                         input_tokens=1,output_tokens=2,cache_read_input_tokens=0,cache_creation_input_tokens=0)))])
    log(path,rows)
    send("two",kind="Stop")
    turns = cmd("show","EFF-61")["turns"]
    assert sum(t["usage"]["resources"]["input_tokens"] or 0 for t in turns) == 1
    assert all("shared_message" in t["usage"]["flags"] for t in turns)
