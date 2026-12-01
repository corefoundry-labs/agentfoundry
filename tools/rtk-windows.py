"""Run the pinned RTK OSS release in the existing native Codex sandbox."""
import argparse
import hashlib
import os
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from agentfoundry.filesystem import safe_path
from agentfoundry.native import resolve_executable

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".agentfoundry" / "rtk" / "windows"
ARCHIVE = "dafffdafcaf7213a5ce125e5d1ffe17207ce93bbb7b69214199b0bef11dc1341"
BINARY = "32f472f466b792232e763e420d3f8d07e82256ce4cf5aef7d832bc07be3a06ec"
KEEP = {"path", "pathext", "systemroot", "windir", "comspec", "temp", "tmp", "userprofile",
        "appdata", "localappdata", "homedrive", "homepath", "programfiles", "programdata"}
COMMANDS = {
    "status": ["status"],
    "diff": ["diff", "--exit-code"],
    "check": ["diff", "--check"],
    "missing-ref": ["show", "agentfoundry-invalid-synthetic-ref"],
}


def install(archive: Path) -> int:
    with archive.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != ARCHIVE:
            raise ValueError("Unexpected RTK archive digest")
    with zipfile.ZipFile(archive) as packed:
        data = packed.read("rtk.exe")
        license_text = packed.read("LICENSE")
    if hashlib.sha256(data).hexdigest() != BINARY or b"Apache License" not in license_text:
        raise ValueError("Unexpected RTK executable or OSS license")
    safe_path(STATE, allow_missing=True).mkdir(parents=True, exist_ok=True)
    target = safe_path(STATE / "rtk.exe", allow_missing=True)
    if not target.exists():
        with target.open("xb") as stream:
            stream.write(data)
    if target.read_bytes() != data:
        raise ValueError("Existing RTK binary differs")
    license_path = safe_path(STATE / "LICENSE", allow_missing=True)
    if not license_path.exists():
        with license_path.open("xb") as stream:
            stream.write(license_text)
    print(target)
    return 0


def main() -> int:
    if os.name != "nt":
        raise ValueError("Use tools/rtk.ps1 for the WSL pilot")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("install", "version", *COMMANDS))
    parser.add_argument("--archive", type=Path)
    parser.add_argument("--raw", action="store_true", help="Run the equivalent original Git command")
    parser.add_argument("--fixture", action="store_true", help="Use the synthetic verification fixture")
    args = parser.parse_args()
    if args.command == "install":
        if not args.archive:
            parser.error("install requires --archive")
        return install(args.archive)
    binary = safe_path(STATE / "rtk.exe", allow_missing=True)
    if not binary.is_file() or hashlib.sha256(binary.read_bytes()).hexdigest() != BINARY:
        parser.error("Install the verified RTK archive first")
    codex, _ = resolve_executable("codex")
    git = shutil.which("git")
    if not codex or not git:
        parser.error("Native Codex and Git are required")
    if args.command == "version" and args.raw:
        parser.error("--raw applies to Git commands")
    cwd = safe_path(ROOT / ".agentfoundry" / "verification" / "rtk" / "fixture") if args.fixture else ROOT
    if args.command == "version":
        command = [str(binary), "--version"]
    else:
        command = [git, *COMMANDS[args.command]] if args.raw else [str(binary), "git", *COMMANDS[args.command]]
    env = {name: value for name, value in os.environ.items() if name.lower() in KEEP}
    with tempfile.TemporaryDirectory(prefix="agentfoundry-rtk-") as home:
        env.update(CODEX_HOME=home, RTK_TELEMETRY_DISABLED="1", GIT_CONFIG_NOSYSTEM="1",
                   GIT_CONFIG_GLOBAL=os.devnull, XDG_CONFIG_HOME=home, XDG_DATA_HOME=home)
        return subprocess.run([
            codex, "-c", 'windows.sandbox="unelevated"', "-c", 'sandbox_mode="read-only"',
            "-c", 'approval_policy="never"', "--disable", "hooks", "sandbox", "--", *command,
        ], cwd=cwd, env=env, check=False).returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, zipfile.BadZipFile) as exc:
        raise SystemExit(str(exc)) from exc
