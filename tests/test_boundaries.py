"""Exercise Windows junctions, drift, mutation guards and CLI entry points."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentfoundry.guardian import Guardian
from agentfoundry.registry import Registry

ROOT = Path(__file__).resolve().parents[1]
ID = "engineering-quality-gate"


def invoke(*args, success=True):
    output = subprocess.run(
        [sys.executable, "-m", "agentfoundry", *map(str, args)],
        cwd=ROOT, capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False,
    )
    assert (output.returncode == 0) == success, output.stderr or output.stdout
    return json.loads(output.stdout) if success else output.stderr


def test_confirmed_cli_cycle(tmp_path):
    scope = ("--agent", "codex", "--project", tmp_path)
    target = tmp_path / ".agents" / "skills" / ID
    assert invoke("doctor")["catalog_entries"] == 30
    assert invoke("skills", "list", "--status", "approved")
    assert not invoke("skills", "inspect", ID, *scope)["installations"]
    assert not invoke("skills", "install", ID, *scope, "--dry-run")["applied"]
    assert "Use --apply --yes" in invoke("skills", "install", ID, *scope, "--apply", success=False)
    assert not target.exists()
    assert invoke("skills", "install", ID, *scope, "--apply", "--yes")["applied"]
    assert invoke("inventory", *scope)["installations"][0]["protected"] is False
    assert not invoke("skills", "audit", *scope)["issues"]
    result = invoke("skills", "uninstall", ID, *scope, "--apply", "--yes")
    assert not target.exists()
    assert invoke("skills", "restore", result["result"]["transaction"], *scope, "--apply", "--yes")["applied"]
    assert target.is_dir()
    assert invoke("skills", "sync", *scope, "--profile", "ENGINEERING", "--apply", "--yes")["applied"]
    assert invoke("route", "audit", "--agent", "codex")["verification"] == "L4"


def test_tampered_managed_skill_is_preserved(tmp_path):
    guardian = Guardian(Registry(ROOT), tmp_path, "claude")
    guardian.install(ID, apply=True)
    file = guardian.skills / ID / "SKILL.md"
    file.write_text("local edit")
    with pytest.raises(ValueError, match="local changes"):
        guardian.uninstall(ID, apply=True)
    assert file.read_text() == "local edit"


def test_junction_or_symlink_cannot_escape_project(tmp_path):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    link = workspace / ".claude"
    if os.name == "nt":
        script = "New-Item -ItemType Junction -Path '%s' -Target '%s' | Out-Null" % (
            str(link).replace("'", "''"), str(outside).replace("'", "''"),
        )
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], check=True)
    else:
        link.symlink_to(outside, target_is_directory=True)
    guardian = Guardian(Registry(ROOT), workspace, "claude")
    with pytest.raises(ValueError, match="Reparse point or symlink"):
        guardian.install(ID, apply=True)
    assert not list(outside.iterdir())


def test_sync_validates_every_candidate_before_install(tmp_path):
    guardian = Guardian(Registry(ROOT), tmp_path, "codex")
    with pytest.raises(ValueError, match="requires review"):
        guardian.sync([ID, "playwright-interactive"], apply=True)
    assert not guardian.skills.exists()


def test_failed_receipt_publication_has_no_installed_skill(tmp_path, monkeypatch):
    from agentfoundry import guardian as module

    actual = module.move_exclusive

    def fail_receipt(source, target):
        if target.parent.name == "receipts":
            raise PermissionError("fixture")
        actual(source, target)

    monkeypatch.setattr(module, "move_exclusive", fail_receipt)
    guardian = Guardian(Registry(ROOT), tmp_path, "codex")
    with pytest.raises(PermissionError, match="fixture"):
        guardian.install(ID, apply=True)
    assert not (guardian.skills / ID).exists()
    assert not list(guardian.receipts.iterdir())


def test_harness_and_telemetry_cli(tmp_path):
    db = tmp_path / "metrics.sqlite"
    logs = ROOT / "tests" / "fixtures" / "telemetry"
    for agent in ("codex", "claude"):
        assert invoke("telemetry", "collect", "--agent", agent, "--logs", logs / agent, "--db", db)["runs_processed"] == 1
    assert len(invoke("telemetry", "summary", "--db", db, "--json")["runs"]) == 2
    for variant, value in (("with-skills", 200), ("without-skills", 300)):
        invoke("benchmark", "record", "--case", "example", "--variant", variant, "--tokens", value, "--db", db)
    assert invoke("benchmark", "compare", "--db", db)["delta"]["tokens"] == -100
    assert invoke("benchmark", "compare", "--file", ROOT / "tests" / "fixtures" / "benchmark.json")["cases"] == 1
