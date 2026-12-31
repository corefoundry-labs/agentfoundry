import runpy
import sys
from pathlib import Path

import pytest

from agentfoundry import instructions


@pytest.mark.parametrize("agent", ["codex", "claude"])
@pytest.mark.parametrize("release", ["1.3.0", "1.5.0rc1"])
def test_owned_migration(tmp_path, monkeypatch, agent, release):
    script = Path(__file__).resolve().parents[1] / "tools" / "compact_managed_blocks.py"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    for key in ("CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(key, raising=False)

    def run(*flags):
        monkeypatch.setattr(sys, "argv", [str(script), "--agent", agent, *flags])
        runpy.run_path(str(script), run_name="__main__")

    path = Path(instructions.configure(tmp_path, agent, True, apply=True)["path"])
    receipt = tmp_path / ".agentfoundry" / f"instructions-{agent}.json"
    record = receipt.read_bytes()
    legacy = instructions._legacy_block(agent)
    before = b"personal\r\n\n\n" + legacy + b"\ntrailing"
    after = before.replace(legacy, instructions.block(agent))
    path.write_bytes(before)
    monkeypatch.setattr("importlib.metadata.version", lambda name: "1.5.0rc2")
    with pytest.raises(SystemExit) as error:
        run("--apply")
    assert error.value.code == 2 and path.read_bytes() == before
    monkeypatch.setattr("importlib.metadata.version", lambda name: release)
    for flags, initial, expected in [((), before, after), (("--rollback",), after, before)]:
        run(*flags)
        assert path.read_bytes() == initial
        for _ in range(2):
            run(*flags, "--apply")
            assert path.read_bytes() == expected and receipt.read_bytes() == record

    for edited in (before.replace(b"mandatory", b"custom"), before + legacy,
                   before.replace(b"\n\n", b"")):
        path.write_bytes(edited)
        with pytest.raises(ValueError):
            run("--apply")
        assert path.read_bytes() == edited
    path.write_bytes(before)
    receipt.unlink()
    with pytest.raises(ValueError):
        run("--apply")
    assert path.read_bytes() == before and not receipt.exists()
