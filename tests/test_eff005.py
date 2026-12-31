import json
import sqlite3

import pytest

from agentfoundry import cli, telemetry
from agentfoundry.efficiency import analyze, contexts, simulate
from agentfoundry.trajectories import history


S = dict(base={"prompt": 10, "skills": 2}, requests=5, observation=3, output=1)


def test_sums():
    assert contexts([1, 3, 6], [2, 8], lambda j, t: j/2) == [1, 3, 10]
    for n in range(1, 16):
        for w in range(n+1):
            m = min(w, n-1)
            expected = 12*n + 4*(n*m - m*(m+1)/2)
            assert simulate(dict(S, requests=n, window=w))["input"] == expected
    assert simulate(dict(S, retention=.5))["input_per_path"] == [12, 14, 15, 15.5, 15.75]
    assert simulate(dict(S, compact_every=2, compact_ratio=.5))["input_per_path"] == [12,16,16,20,18]


def test_units():
    spec = dict(S, retries=1, delegations=1, cache_read=.5, cache_write=.25,
                rates=dict(uncached=4, read=1, write=2, output=6),
                fixed_ms=2, prefill_ms=1, decode_ms=3, states=["rework"]*5)
    r = analyze("simulate", [S, spec])["simulations"][1]
    assert r["serial_ms"] == 225 and r["cost"] == 690/1e6
    assert not r["fixed_path"] and r["state_tokens"] == {"rework":315}
    assert simulate(S)["cost"] is None


@pytest.mark.parametrize("bad", [dict(requests=True), dict(window=-1), dict(cache_read=.9, cache_write=.2),
                                  dict(output=[1]), dict(retention=float("nan")), dict(compact_every=1)])
def test_invalid(bad):
    with pytest.raises(ValueError):
        simulate(dict(S, **bad))


def test_frontier():
    def policy(x, eligible=True):
        return dict(eligible=eligible, tasks=[dict(task=i, tokens=x, ms=1, success=bool(i), quality=i)
                                             for i in range(2)])
    report = analyze("evaluate", [policy(5), policy(6), policy(1, False)])
    assert report["pareto"] == [0]
    assert report["policies"][0]["efficiency"]["tokens"] == .1
    with pytest.raises(ValueError):
        analyze("evaluate", [policy(1), dict(policy(2), tasks=policy(2)["tasks"][::-1])])


def test_holdout():
    rows = [dict(task=i, project=i//30, start=i, end=i, tokens=i) for i in range(40)]
    assert analyze("backtest", rows)["mae"] == 20
    assert analyze("backtest", rows)["coverage"] == 0
    rows[0]["project"] = 1
    assert analyze("backtest", rows)["prediction"] is None


def test_history(tmp_path, capsys):
    db = tmp_path/"metrics.sqlite"
    with sqlite3.connect(db) as c:
        c.executescript(telemetry.SCHEMA+"CREATE TABLE runtime_turns(agent,session);")
        alias = telemetry.observation_id(telemetry.metric_salt(c), "codex", "private")
        c.execute("insert into runtime_turns values('codex',?)", (alias,))
    c.close()
    original = db.read_bytes()
    events = [dict(type="session_meta", payload=dict(id="private",source={"subagent":{}})),
              dict(type="event_msg", payload=dict(type="task_started", turn_id="hidden"))]
    for x in [5,5,8,7]:
        info = dict(total_token_usage=dict(input_tokens=x), last_token_usage=dict(input_tokens=100))
        events.append(dict(type="event_msg",payload=dict(type="token_count",info=info)))
    (tmp_path/"test.jsonl").write_text("\n".join(map(json.dumps,events))+"\n{")
    assert cli.main(["efficiency","history","--steps","--db",str(db),"--codex",str(tmp_path)]) == 0
    result = capsys.readouterr().out
    assert "private" not in result and "hidden" not in result and original == db.read_bytes()
    row = json.loads(result)["sessions"][0]
    assert row["child"] and row["runtime_turns"] == 1 and "counter_regression" in row["flags"]
    assert row["output"] is None and [s["usage"]["input_tokens"] for s in row["steps"]] == [5,3]


def test_claude(tmp_path):
    events = [dict(sessionId="private", type="assistant", message=dict(id=k, usage=dict(
        input_tokens=2, cache_read_input_tokens=4,cache_creation_input_tokens=1,output_tokens=x)))
        for k,x in [("a",2),("a",4),("b",1)]]
    (tmp_path/"log.jsonl").write_text("\n".join(map(json.dumps, events)))
    row = history(tmp_path/"missing",claude=tmp_path,steps=True)["sessions"][0]
    assert row["input"] == 14 and row["output"] == 5 and len(row["steps"]) == 2
    assert row["calls"] is None and row["turns"] is None


def test_cli(monkeypatch, capsys):
    import io
    import sys
    for source, status in [("{}", 1), (json.dumps([S]), 0), ("[", 1)]:
        monkeypatch.setattr(sys, "stdin", io.StringIO(source))
        assert cli.main(["efficiency", "simulate"]) == status
        captured = capsys.readouterr()
        if not status:
            assert json.loads(captured.out)["simulations"][0]["input"] == 100
