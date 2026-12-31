"""Filesystem primitives for importing data without executing it."""
import ctypes
import errno
import hashlib
import os
import shutil
import re
import stat
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

IDENTIFIER = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,62}[a-z0-9])?")
DEVICE = re.compile(r"CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[0-9¹²³]|LPT[0-9¹²³]", re.I)
EXECUTABLE = {
    ".exe", ".dll", ".com", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".js",
    ".cjs", ".mjs", ".ts", ".py", ".pyw", ".sh", ".bash", ".zsh", ".rb",
    ".pl", ".jar", ".msi", ".scr", ".so", ".dylib", ".wasm", ".lua", ".hta",
    ".lnk", ".url", ".reg", ".wsh", ".pyd", ".pyc", ".fish", ".app",
}
CONTROL = {
    "hooks", "scripts", ".mcp.json", "mcp.json", ".lsp.json", ".claude-plugin",
    "package.json", "requirements.txt", "pyproject.toml", "uv.lock",
    "package-lock.json", "dockerfile", "makefile", "manifest.json",
}
PRIVATE_FILES = {"auth.json", "credentials.json", ".credentials.json", "keys.json", ".netrc", "id_rsa", "id_ed25519"}
MAX_BYTES = 16 * 1024 * 1024


def validate_id(value: str) -> str:
    if not IDENTIFIER.fullmatch(value) or DEVICE.fullmatch(value):
        raise ValueError(f"Invalid skill identifier: {value!r}")
    return value


def linklike(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def safe_path(path: Path, *, allow_missing: bool = False) -> Path:
    if not path.is_absolute() or ".." in path.parts or path.drive.startswith("\\\\"):
        raise ValueError(f"Expected an absolute local path: {path}")
    for part in (*reversed(path.parents), path):
        if part.name and unsafe_name(part.name):
            raise ValueError(f"Unsafe path segment: {part.name!r}")
        try:
            info = part.lstat()
        except FileNotFoundError:
            if allow_missing:
                continue
            raise
        if linklike(info):
            raise ValueError(f"Reparse point or symlink refused: {part}")
        if part != path and not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Non-directory ancestor: {part}")
    return path


def unsafe_name(name: str) -> bool:
    return bool(
        name.rstrip(" .") != name
        or DEVICE.fullmatch(name.split(".")[0].rstrip())
        or re.search(r'[<>:"/\\|?*\x00-\x1f]', name)
    )


def read_regular(path: Path, *, allow_shared: bool = False, max_bytes: int = MAX_BYTES) -> bytes:
    safe_path(path)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or (not allow_shared and info.st_nlink != 1) or info.st_size > max_bytes:
        raise ValueError(f"Non-regular, shared or oversized file: {path}")
    with path.open("rb") as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(info, opened):
            raise ValueError(f"File changed during inspection: {path}")
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Oversized file: {path}")
    return data


@dataclass(frozen=True)
class Snapshot:
    digest: str
    files: dict[str, bytes]
    executable: tuple[str, ...]


def snapshot(path: Path, *, allow_shared: bool = False) -> Snapshot:
    if not safe_path(path).is_dir():
        raise ValueError(f"Expected a skill directory: {path}")
    files, executable, seen = {}, [], set()
    total = 0

    def walk(folder: Path) -> None:
        nonlocal total
        for child in sorted(folder.iterdir()):
            relative = child.relative_to(path).as_posix()
            if unsafe_name(child.name) or relative.casefold() in seen:
                raise ValueError(f"Unsafe or case-colliding entry: {relative}")
            seen.add(relative.casefold())
            info = child.lstat()
            if linklike(info):
                raise ValueError(f"Reparse point or symlink refused: {child}")
            if len(seen) > 2048 or len(child.relative_to(path).parts) > 24:
                raise ValueError("Skill tree exceeds inspection limits")
            is_control = child.name.casefold() in CONTROL
            if stat.S_ISDIR(info.st_mode):
                if is_control:
                    executable.append(relative)
                walk(child)
                continue
            name = child.name.casefold()
            if (
                name in PRIVATE_FILES or name == ".env" or name.startswith(".env.")
                or child.suffix.casefold() in {".key", ".pem", ".p12", ".pfx"}
            ):
                raise ValueError(f"Potential credential artifact refused: {relative}")
            data = read_regular(child, allow_shared=allow_shared)
            total += len(data)
            if total > MAX_BYTES:
                raise ValueError("Skill tree exceeds byte limit")
            files[relative] = data
            if (
                is_control or child.suffix.casefold() in EXECUTABLE
                or data.startswith((b"#!", b"MZ", b"\x7fELF", b"\0asm"))
                or (os.name != "nt" and bool(info.st_mode & 0o111))
            ):
                executable.append(relative)

    walk(path)
    digest = hashlib.sha256()
    for name, data in sorted(files.items()):
        key = name.encode("utf-8")
        digest.update(struct.pack(">QQ", len(key), len(data)))
        digest.update(key)
        digest.update(data)
    return Snapshot(digest.hexdigest(), files, tuple(sorted(executable)))


def move_exclusive(source: Path, target: Path) -> None:
    safe_path(source)
    safe_path(target, allow_missing=True)
    if os.name == "nt":
        source.rename(target)  # Windows rename fails when the destination exists.
    elif sys.platform == "linux":
        libc = ctypes.CDLL(None, use_errno=True)
        try:
            rename = libc.renameat2
        except AttributeError as exc:
            raise OSError("Atomic no-replace rename is unavailable") from exc
        rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
        if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1):
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code), target)
    else:
        raise OSError(errno.ENOSYS, "Mutation requires Windows or Linux", target)


def find_executable(name: str) -> str | None:
    """Search absolute PATH entries only. Windows shutil.which(name) also tries the current directory."""
    for folder in os.environ.get("PATH", os.defpath).split(os.pathsep):
        if os.path.isabs(folder) and (found := shutil.which(os.path.join(folder, name))):
            return found
    return None
