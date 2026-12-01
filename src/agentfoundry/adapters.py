"""Discovery paths are distinct for each client and scope."""
from pathlib import Path

AGENTS = ("codex", "claude")


def find_project(start: Path) -> Path | None:
    home = Path.home()
    for candidate in (start, *start.parents):
        if candidate == home:
            break
        if (candidate / ".git").exists() or (candidate / ".agentfoundry" / "project.json").is_file() or any(
            (candidate / directory / ".agentfoundry" / "project").is_dir()
            for directory in (".agents", ".claude")
        ):
            return candidate
    return None


def skills_dir(root: Path, agent: str) -> Path:
    match agent:
        case "codex":
            return root / ".agents" / "skills"
        case "claude":
            return root / ".claude" / "skills"
        case _:
            raise ValueError(f"Unsupported agent: {agent}")


def log_dir(home: Path, agent: str) -> Path:
    match agent:
        case "codex":
            return home / ".codex" / "sessions"
        case "claude":
            return home / ".claude" / "projects"
        case _:
            raise ValueError(f"Unsupported agent: {agent}")


def discovery_dirs(root: Path, agent: str, scope: str) -> tuple[Path, ...]:
    primary = skills_dir(root, agent)
    if scope == "global" and agent == "codex":
        return primary, root / ".codex" / "skills", root / ".codex" / "skills" / ".system"
    return (primary,)
