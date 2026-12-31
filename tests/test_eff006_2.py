import json
import os
import sqlite3
from pathlib import Path

import pytest

from agentfoundry import native_usage, telemetry
from test_eff006 import lab, codex, log, receipt
from test_eff006_1 import native


@pytest.mark.parametrize("marker", ["", ".git", "pyproject.toml"])
def test_project_boundary(lab, marker, monkeypatch):
    cmd, send, path = native(lab)
    root = lab[-1].parent
    project = root/"project"
    (root/".git").mkdir()
    monkeypatch.setenv("TEMP", str(root))
    monkeypatch.setenv("USERPROFILE", str(root))
    if marker:
        (project/marker).touch()
    sub = project/"src"
    sub.mkdir()
    send("a")
    monkeypatch.setenv("USERPROFILE",str(root/"home"))
    monkeypatch.chdir(project)
    key = cmd("list")[0]["id"]
    assert key == cmd("show","EFF-61")["id"] == cmd("export")[0]["id"]
    with sqlite3.connect(lab[2]) as c:
        salt = c.execute("SELECT key FROM metric_secret").fetchone()[0]
        expected = telemetry.observation_id(salt,telemetry.project_id(project,salt,resolve=False),"task:EFF-61")
        assert key == expected
        for folder in [Path("."), Path("src/.."), sub, sub.absolute()]:
            if os.name == "nt":
                folder = Path(str(folder).swapcase())
            assert telemetry.project_id(folder,salt,conn=c) == cmd("list")[0]["project"]
    send("b")
    assert len(cmd("list")) == 1
    assert len(cmd("show","EFF-61")["turns"]) == 2


def test_late_read_after_close(lab):
    cmd, send, path = native(lab)
    send("a")
    rows = list(codex("s",("a",40)))
    log(path,rows[:3])
    send("a",kind="Stop")
    send("a",kind="SessionEnd")
    receipt(cmd,lab[-1],"EFF-61")
    cmd("accept","EFF-61","--yes","--close")
    assert cmd("export","--backtest") == []
    before = lab[2].read_bytes()
    with path.open("a") as stream:
        for r in rows[3:]:
            stream.write(json.dumps(r)+"\n")
    for _ in range(2):
        task = cmd("show","EFF-61")
        assert task["turns"][0]["resource_status"] == "final"
        assert task["turns"][0]["late_projection"]
        assert task["resources"]["input_tokens"] == 40
        assert cmd("export","--backtest")[0]["tokens"] == 48
    assert before == lab[2].read_bytes()
    path.rename(path.with_suffix(".gone"))
    assert cmd("export","--backtest") == []


def test_claude_partial_and_interrupted_tail(lab):
    cmd,send,path = native(lab,"claude")
    send("a")
    log(path,[dict(type="user",sessionId="s",promptId="a",message=dict(content="private")),
              dict(type="assistant",sessionId="s",message=dict(id="m",usage=dict(input_tokens=3,
                  output_tokens=2,cache_read_input_tokens=4,cache_creation_input_tokens=0)))])
    send("a",kind="Stop")
    assert cmd("show","EFF-61")["turns"][0]["resource_status"] == "partial"
    send("a",kind="SessionEnd")
    record = dict(type="assistant",sessionId="s",message=dict(id="m",usage=dict(input_tokens=3,
                  output_tokens=9,cache_read_input_tokens=4,cache_creation_input_tokens=0)))
    with path.open("a") as f:
        f.write(json.dumps(record))
    assert cmd("show","EFF-61")["turns"][0]["resource_status"] == "partial"
    with path.open("a") as f:
        f.write("\n")
    task = cmd("show","EFF-61")
    assert task["turns"][0]["resource_status"] == "final"
    assert task["resources"]["output_tokens"] == 9
    assert task["resources"]["input_tokens"] == 7


def test_no_false_pass():
    for cmd in ("pytest --help","pytest --collect-only","ruff format .","python -m pytest; echo ok"):
        assert native_usage.classify(cmd) is None
    f = dict(rows={},calls={},retry={},models={},effort={},flags={})
    native_usage.tool(f,"c","pytest",result="fail")
    native_usage.tool(f,"c",result="pass")
    native_usage.tool(f,"s","cat /skills/engineering-quality-gate/SKILL.md",result="pass")
    value = native_usage.snapshot("codex",f)
    assert value["checks"][0]["result"] == "conflict"
    assert value["skills_executed"] is None and value["skill_invocations"] is None



def test_legacy_key_under_profile_marker(lab, monkeypatch):
    cmd,send,path = native(lab)
    root = lab[-1].parent
    (root/".git").mkdir()
    monkeypatch.setenv("TEMP",str(root))
    monkeypatch.setenv("USERPROFILE",str(root/"home"))
    send("a")
    with sqlite3.connect(lab[2]) as c:
        salt = c.execute("SELECT key FROM metric_secret").fetchone()[0]
        old = telemetry.project_id(root,salt,resolve=False)
        key = telemetry.observation_id(salt,old,"task:LEGACY-1")
        c.execute("INSERT INTO task_v1 VALUES(?,?, 'initiated',1,NULL)",(key,old))
    assert cmd("show","LEGACY-1")["id"] == key
    cmd("start","LEGACY-1","--agent","codex","--session","s",bad=True)
    assert len(cmd("list")) == len(cmd("export")) == 2


def test_transcript_created_only_after_shutdown(lab):
    sid = "f012abca-aaaa-bbbb-cccc-123456789abc"
    cmd,send,path = native(lab,sid=sid)
    send("a")
    send("a",kind="Stop")
    send("a",kind="SessionEnd")
    assert cmd("show","EFF-61")["turns"][0]["resource_status"] == "unknown"
    log(path,codex("different",("a",42)))
    assert cmd("show","EFF-61")["resources"]["input_tokens"] is None
    log(path,codex(sid,("a",42)))
    t = cmd("show","EFF-61")["turns"][0]
    assert t["late_projection"] and t["resource_status"] == "final"
    assert t["usage"]["resources"]["input_tokens"] == 42
