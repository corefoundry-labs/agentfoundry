from pathlib import Path

from agentfoundry import adaptive_metrics, cli, runtime, telemetry


def test_summary_separates_routing_and_observation(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    db = tmp_path / "metrics.sqlite"
    session = "a" * 64
    with telemetry.database(db) as conn:
        conn.executescript(telemetry.SCHEMA)
        project_id = telemetry.project_id(project, telemetry.metric_salt(conn))
        start = 1785758400000
        conn.execute(runtime.TURNS)
        conn.executemany("INSERT INTO runtime_turns VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
            ("claude", session, "turn-1", project_id, "ENGINEERING", '["ponytail","caveman"]',
             "L2", " Context recommendation (focused): 2 paths, 1 changed; actual context not observed.",
             1, start, 123),
            ("claude", session, "turn-2", project_id, "ENGINEERING", '["ponytail"]',
             "L3", None, 1, start, None),
        ])
        conn.execute("CREATE TABLE runtime_checkpoints (agent TEXT, session TEXT, data TEXT)")
        conn.execute("INSERT INTO runtime_checkpoints VALUES (?,?,?)", ("claude", session, '{"observed":["ponytail"]}'))
        conn.execute("INSERT INTO runs (agent,run_id,model,input_tokens) VALUES (?,?,?,?)",
                     ("claude", session, "claude-sonnet", 20))
        conn.execute("INSERT INTO run_projects VALUES (?,?,?)", ("claude", session, project_id))
        conn.execute("INSERT INTO run_times VALUES (?,?,?,?,NULL)", ("claude", session, start, start))
        for turn, action, tier in (("turn-1", "delegate", "ADVANCED"), ("turn-2", "direct", "STANDARD")):
            adaptive_metrics.record(conn, "claude", session, turn, project_id, dict(
                mode="NATIVE", action=action, tier=tier, model="opus", effort=None, role=None,
                reason="fixture", verification="L3"))
        conn.execute(adaptive_metrics.OBSERVATIONS)
        conn.execute("INSERT INTO amr_observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", (
            "claude", session, "child", None, project_id, "builder", "NATIVE", None, start,
            "claude-haiku", None, None, "finished_responding"))

    args = ["telemetry", "summary", "--db", str(db), "--agent", "claude",
            "--project", str(project), "--model", "claude-sonnet", "--by", "session"]
    result = cli.run(cli.parser().parse_args(args))
    assert result["runs"][0]["input_tokens"] == 20 and len(result["runtime_turns"]) == 2
    data = result["insights"]["clients"]["claude"]
    assert data["auto"]["skills_recommended_by_turn"] == {"ponytail": 2, "caveman": 1}
    assert data["auto"]["skills_observed_by_session"] == {"ponytail": 1}
    assert data["auto"]["verification_results"] is None
    assert data["auto"]["duration_ms"] == 123 and data["auto"]["timed_turns"] == 1
    assert data["amr"]["decisions"] == {"delegate": 1, "direct": 1}
    assert data["amr"]["advanced_recommendations"] == 1
    assert data["amr"]["children_invoked"] == 0 and data["amr"]["children_stopped"] == 1
    assert data["amr"]["models_recommended"] == {"opus": 2}
    assert data["amr"]["child_models_observed"] == {"claude-haiku": 1}
    assert data["amr"]["child_tokens"] is None
    assert data["usage"]["models_observed"] == {"claude-sonnet": 1}
    assert data["context"] == dict(recommendations={"focused": 1}, paths=2, changed_paths=1, actual_context=None)
    assert data["projects"] == [dict(project_id=project_id, auto_turns=2, amr_recommendations=2,
                                     child_records=1, observed_sessions=1)]
    assert len(data["weeks"]) == 1 and data["weeks"][0]["observed_sessions"] == 1
    cli.show_summary(result)
    assert "Skills observed (sessions): ponytail 1" in capsys.readouterr().out


def test_status_and_empty_summary_only_report_configuration(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    status = cli.run(cli.parser().parse_args(["status", "--global"]))
    assert status["features"]["codex"]["auto"]["execution"] == "unverified"
    assert status["features"]["codex"]["amr"]["effective_mode"] == "OFF"
    assert not status["features"]["codex"]["skill_composition"]["enabled"]
    assert status["features"]["codex"]["context_router"]["actual_context"] is None
    result = cli.run(cli.parser().parse_args(["telemetry", "summary"]))
    assert result["runs"] == [] and "runtime" not in result
    assert result["insights"]["clients"]["codex"]["auto"]["skills_observed_by_session"] is None
    assert not (tmp_path / ".agentfoundry").exists()
