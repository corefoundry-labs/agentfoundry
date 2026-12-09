"""An explicit adapter for the already approved Windows RTK binary."""
import hashlib
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .filesystem import read_regular, safe_path
from .guardian import present
from .runtime_config import _put

DIGEST = "32f472f466b792232e763e420d3f8d07e82256ce4cf5aef7d832bc07be3a06ec"
COMMANDS = {"status": ("status",), "diff": ("diff", "--exit-code", "--no-ext-diff", "--no-textconv"),
            "check": ("diff", "--check", "--no-ext-diff", "--no-textconv")}


def binary(home: Path) -> Path:
    return home / ".agentfoundry" / "bin" / "rtk.exe"


def install(home: Path, source: Path, *, apply: bool) -> None:
    if os.name != "nt":
        raise ValueError("The approved RTK runtime pin is for Windows")
    data = read_regular(source)
    if hashlib.sha256(data).hexdigest() != DIGEST:
        raise ValueError("Unexpected RTK executable digest")
    target = safe_path(binary(home), allow_missing=True)
    if present(target):
        if read_regular(target) != data:
            raise ValueError("An existing RTK executable differs")
    elif apply:
        _put(target, None, data)


def local_git(cwd: Path) -> tuple[str, dict[str, str]]:
    safe_path(cwd)
    if os.name == "nt" and any(present(cwd / ("git" + suffix)) for suffix in (".exe", ".cmd", ".bat", ".com")):
        raise ValueError("Refusing a Git launcher in the working directory")
    trusted_paths = [path for path in os.get_exec_path() if Path(path).is_absolute() and Path(path) != cwd]
    git = shutil.which("git", path=os.pathsep.join(trusted_paths)) if trusted_paths else None
    if not git or not Path(git).is_absolute():
        raise ValueError("An installed Git executable is required")
    safe_path(Path(git))
    # Runs within the caller's permissions. Disable Git hooks that may be read by these commands.
    env = os.environ.copy()
    env.update(RTK_TELEMETRY_DISABLED="1", GIT_OPTIONAL_LOCKS="0", GIT_CONFIG_COUNT="1",
               GIT_CONFIG_KEY_0="core.fsmonitor", GIT_CONFIG_VALUE_0="false",
               GIT_PAGER="", NoDefaultCurrentDirectoryInExePath="1")
    env.pop("GIT_CONFIG_PARAMETERS", None)
    # RTK resolves Git via PATH. Put the same vetted Git first and omit relative entries.
    env["PATH"] = os.pathsep.join([str(Path(git).parent), *trusted_paths])
    return git, env


def run(home: Path, command: str, *, raw: bool) -> int:
    executable = binary(home)
    git, env = local_git(Path.cwd())
    if raw:
        return subprocess.run([git, *COMMANDS[command]], env=env, check=False).returncode
    if hashlib.sha256(read_regular(executable)).hexdigest() != DIGEST:
        raise ValueError("The local RTK executable differs from the approved pin")
    args = [str(executable), "git", *COMMANDS[command]]
    # The Windows pin otherwise falls back to cwd/rtk/history.db in some hosts.
    with TemporaryDirectory(prefix="agentfoundry-rtk-") as temp:
        env.update(RTK_DB_PATH=str(Path(temp) / "history.db"), RTK_SUPPRESS_HOOK_WARNING="1")
        return subprocess.run(args, env=env, check=False).returncode
