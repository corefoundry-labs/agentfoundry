"""Release invariants: one version, and no executable taken from the current directory."""
import os
import threading
import tomllib
from pathlib import Path

from agentfoundry import __version__, native as clients, native_usage
from agentfoundry.filesystem import find_executable
from test_eff006 import lab
from test_eff006_1 import native as session

ROOT = Path(__file__).resolve().parents[1]


def test_versions_agree():
    assert tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"] == __version__


def test_current_directory_executable_is_ignored(tmp_path, monkeypatch):
    for name in ("codex.exe", "codex.cmd", "codex"):
        (tmp_path / name).write_bytes(b"not a program")
        (tmp_path / name).chmod(0o755)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("NoDefaultCurrentDirectoryInExePath", raising=False)
    monkeypatch.delenv("AGENTFOUNDRY_CODEX_EXECUTABLE", raising=False)
    monkeypatch.setenv("PATH", ".")
    assert find_executable("codex") is None
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert find_executable("codex") is None
    # An absolute PATH entry is an explicit user choice and still resolves.
    monkeypatch.setenv("PATH", str(tmp_path))
    assert Path(find_executable("codex")).parent == tmp_path
    monkeypatch.setenv("PATH", "")
    assert clients.resolve_executable("codex")[1] != "PATH"


def test_unterminated_oversized_line_does_not_hang(lab, monkeypatch):
    monkeypatch.setattr(native_usage, "LIMIT", 1024)
    _, send, path = session(lab)
    path.write_bytes(b"x" * 1500)

    def two_passes():
        send("a")
        send("a", kind="Stop")
        send("a", kind="Stop")

    worker = threading.Thread(target=two_passes, daemon=True)
    worker.start()
    worker.join(20)
    assert not worker.is_alive()


def test_client_probe_cannot_run_project_programs(tmp_path, monkeypatch):
    seen = {}

    def capture(args, **kwargs):
        seen.update(kwargs)
        raise OSError("stop before launch")

    # A regular file: a virtualenv python is a symlink on Linux, which safe_path refuses.
    executable = tmp_path / "codex.exe"
    executable.write_bytes(b"never launched")
    monkeypatch.setenv("AGENTFOUNDRY_CODEX_EXECUTABLE", str(executable))
    monkeypatch.setenv("PATH", os.pathsep.join([".", "bin", str(tmp_path)]))
    monkeypatch.setattr(clients.subprocess, "Popen", capture)
    assert clients.probe(tmp_path, "codex", set())["state"] == "blocked"
    env = {name.lower(): value for name, value in seen["env"].items()}
    assert env["path"] == str(tmp_path) and env["nodefaultcurrentdirectoryinexepath"] == "1"
