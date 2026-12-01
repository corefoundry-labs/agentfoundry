import importlib.util
import json
from pathlib import Path

from agentfoundry.guardian import Guardian
from agentfoundry.registry import Registry

ROOT = Path(__file__).resolve().parents[1]
SKILL = "engineering-quality-gate"


def test_rollout_reverts_failed_probe_and_rollback_restores_pilot(tmp_path, monkeypatch):
    home, pilot = tmp_path / "home", tmp_path / "pilot"
    home.mkdir()
    pilot.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    spec = importlib.util.spec_from_file_location("promote_global", ROOT / "tools" / "promote-global.py")
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    monkeypatch.setattr(tool, "ROOT", pilot)
    monkeypatch.setattr(tool, "probe", lambda _root, agent, names, **_options: {
        "state": "verified" if agent == "codex" else "partial",
        "discovered": sorted(names) if agent == "codex" else [],
    })
    registry = Registry(ROOT)
    targets = {agent: Guardian(registry, pilot, agent) for agent in ("codex", "claude")}
    installs = {agent: Guardian(registry, home, agent, "global") for agent in targets}
    for target in targets.values():
        target.install(SKILL, apply=True)
    monkeypatch.setattr(tool, "promotion_plan", lambda _registry: {
        agent: [{"id": SKILL, "action": "install"}] for agent in targets
    })
    log = tmp_path / "rollout.jsonl"
    with log.open("x", encoding="utf-8") as stream:
        tool.rollout(registry, stream)
    assert (installs["codex"].skills / SKILL).is_dir()
    assert not (targets["codex"].skills / SKILL).exists()
    assert not (installs["claude"].skills / SKILL).exists()
    assert (targets["claude"].skills / SKILL).is_dir()
    records = [json.loads(line) for line in log.read_text().splitlines()]
    with log.open("a", encoding="utf-8") as stream:
        tool.rollback(registry, records, stream)
    assert not (installs["codex"].skills / SKILL).exists()
    assert (targets["codex"].skills / SKILL).is_dir()
    assert any("restored-project" in line for line in log.read_text().splitlines())
