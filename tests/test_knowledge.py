import os
import sqlite3

from agentfoundry import insights, runtime


def test_knowledge_cache_shared_by_clients_but_not_projects(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(runtime.runtime_config, "project_enabled", lambda *_: True)
    filename = "docs/adr/0001-ingest.md"
    repos = [tmp_path / "first", tmp_path / "second"]
    for repo in repos:
        (repo / ".git").mkdir(parents=True)
        source = repo / filename
        source.parent.mkdir(parents=True)
        source.write_text("# Ingest architecture\nStatus: accepted\nPRIVATE_EXAMPLE\n", encoding="utf-8")
    prompt = "Review the code architecture decisions for ingest"

    def submit(agent, repo, turn):
        field = "turn_id" if agent == "codex" else "prompt_id"
        return runtime.event(agent, {"hook_event_name": "UserPromptSubmit", "cwd": str(repo),
                                     "prompt": prompt, "session_id": f"session-{turn}", field: turn},
                             home)["hookSpecificOutput"]["additionalContext"]

    first = submit("codex", repos[0], "first")
    assert f"{filename} (documented)" in first and "0 cache hits" in first
    second = submit("claude", repos[0], "second")
    assert "1 cache hits" in second
    assert "0 cache hits" in submit("claude", repos[1], "third")

    source = repos[0] / filename
    original = source.stat()
    source.write_text(source.read_text(encoding="utf-8").replace("accepted", "obsolete"), encoding="utf-8")
    os.utime(source, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert source.stat().st_size == original.st_size
    stale = submit("claude", repos[0], "fourth")
    assert "1 obsolete excluded" in stale and filename not in stale
    source.unlink()
    assert filename not in submit("codex", repos[0], "fifth")

    db = home / ".agentfoundry" / "metrics.sqlite"
    with sqlite3.connect(db) as conn:
        persisted = str(conn.execute("SELECT * FROM runtime_knowledge_cache").fetchall())
        persisted += str(conn.execute("SELECT context FROM runtime_turns").fetchall())
    for private in (filename, prompt, "PRIVATE_EXAMPLE", str(repos[0])):
        assert private not in persisted
    result = insights.report(db)["clients"]["claude"]["knowledge"]
    assert result == dict(references_suggested=2, metadata_cache_hits=1,
                          obsolete_excluded=1, verified_reuse=None)


def test_knowledge_prefers_relevant_sources_and_leaves_light_and_media_alone(tmp_path):
    (tmp_path / ".git").mkdir()
    (tmp_path / "README.md").write_text("# Deployment\nRun the build and test suite.\n", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("# Instructions\nFollow local conventions.", encoding="utf-8")
    (tmp_path / "CLAUDE.md").write_text("@AGENTS.md\n", encoding="utf-8")
    (tmp_path / "ARCHITECTURE.md").write_text("# Overview\n", encoding="utf-8")

    def explain(prompt):
        return runtime.explain(prompt, tmp_path, "codex", tmp_path)

    assert explain("How do I run the tests?")["context_plan"]["knowledge"]["sources"] == [
        dict(path="README.md", evidence="documented", verification="not_verified")]
    assert explain("Explain the architecture")["context_plan"]["knowledge"]["sources"] == [
        dict(path="ARCHITECTURE.md", evidence="inferred", verification="not_verified")]
    assert explain("Explain repository instructions")["context_plan"]["knowledge"]["sources"] == [
        dict(path="AGENTS.md", evidence="documented", verification="not_verified")]
    assert "context_plan" not in explain("Fix a typo in README")
    assert "context_plan" not in explain("Edita el audio del documental")
    assert not (tmp_path / ".agentfoundry").exists()
