"""Query the native skill catalogs without starting a model turn."""
import json
import os
import platform
import re
import subprocess
import tempfile
import threading
from time import monotonic
from pathlib import Path
from queue import Empty, Queue

from .adapters import skills_dir
from .filesystem import find_executable, read_regular, safe_path

BOOT_ENV = {
    "path", "pathext", "systemroot", "windir", "comspec", "temp", "tmp", "appdata", "localappdata",
    "userprofile", "homedrive", "homepath", "programfiles", "programfiles(x86)", "programdata",
    "systemdrive", "home",
}
# "hooks" is accepted only because the probe's flag settings force disableAllHooks, which is
# verified at runtime: any hook_* event from the child blocks the probe.
USER_SETTINGS_ALLOWLIST = {"model", "theme", "autoUpdatesChannel", "enabledPlugins", "hooks"}
EXTENSIONS = {"codex": "openai.chatgpt", "claude": "anthropic.claude-code"}


def resolve_executable(agent: str) -> tuple[str | None, str | None]:
    if agent not in EXTENSIONS:
        raise ValueError(f"Unsupported agent: {agent}")
    key = f"AGENTFOUNDRY_{agent.upper()}_EXECUTABLE"
    if override := os.environ.get(key):
        path = Path(override)
        try:
            if not path.is_absolute() or not safe_path(path).is_file():
                raise ValueError("not a file")
        except (OSError, ValueError) as exc:
            raise ValueError(f"{key} must name an existing absolute executable path") from exc
        if platform.system() == "Windows" and path.suffix.lower() != ".exe":
            raise ValueError(f"{key} must name a native .exe on Windows")
        return str(path), "explicit"
    if executable := find_executable(agent):
        return executable, "PATH"
    if agent == "claude":
        path = Path.home() / ".local" / "bin" / ("claude.exe" if platform.system() == "Windows" else "claude")
        try:
            if safe_path(path).is_file():
                return str(path), "native-install"
        except (OSError, ValueError):
            pass
    if platform.system() != "Windows":
        return None, None
    machine = platform.machine().lower()
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    if arch is None:
        return None, None
    identifier = EXTENSIONS[agent]
    publisher, name = identifier.split(".")
    candidates = []
    for edition in (".vscode", ".vscode-insiders"):
        root = Path.home() / edition / "extensions"
        try:
            safe_path(root)
            index = root / "extensions.json"
            if index.is_file():
                entries = json.loads(read_regular(index))
                folders = [root / entry.get("relativeLocation", "") for entry in entries
                           if entry.get("identifier", {}).get("id", "").lower() == identifier]
            else:
                folders = list(root.glob(identifier + "-*"))
            obsolete_file = root / ".obsolete"
            obsolete = json.loads(read_regular(obsolete_file)) if obsolete_file.is_file() else {}
        except (OSError, ValueError, TypeError, AttributeError):
            continue
        for folder in folders:
            if folder.parent != root or folder.name in obsolete:
                continue
            pattern = re.fullmatch(re.escape(identifier) + r"-(\d+(?:\.\d+){2})(?:-win32-" + arch + r")?", folder.name)
            if pattern is None:
                continue
            try:
                manifest = json.loads(read_regular(folder / "package.json"))
                if (str(manifest.get("publisher", "")).lower(), manifest.get("name"), manifest.get("version")) != (
                    publisher, name, pattern[1],
                ):
                    continue
                relative = (Path("bin") / f"windows-{'x86_64' if arch == 'x64' else 'aarch64'}" / "codex.exe"
                            if agent == "codex" else Path("resources/native-binary/claude.exe"))
                executable = safe_path(folder / relative)
                if executable.is_file():
                    candidates.append((tuple(map(int, pattern[1].split("."))), str(executable)))
            except (OSError, ValueError, TypeError, AttributeError):
                continue
    return (max(candidates)[1], "vscode") if candidates else (None, None)


class Client:
    def __init__(self, child: subprocess.Popen):
        self.child = child
        self.events = Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self) -> None:
        for line in self.child.stdout:
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                self.events.put(value)
        self.events.put(None)

    def request(self, messages: list[dict], matches) -> dict:
        for message in messages:
            self.child.stdin.write(json.dumps(message) + "\n")
        self.child.stdin.flush()
        deadline = monotonic() + 15
        while True:
            try:
                item = self.events.get(timeout=max(0, deadline - monotonic()))
            except Empty as exc:
                raise ValueError("Native client response timed out") from exc
            if item is None:
                raise ValueError("Native client closed the discovery connection")
            if matches(item):
                return item
            if monotonic() >= deadline:
                raise ValueError("Native client response timed out")


def _codex(client: Client, root: Path, expected: set[str], inherited: dict[str, Path]) -> list[str]:
    initialized = client.request([{"id": 1, "method": "initialize", "params": {
        "clientInfo": {"name": "agentfoundry", "version": "1.0.0"},
        "capabilities": {"experimentalApi": True},
    }}], lambda event: event.get("id") == 1)
    if "result" not in initialized:
        raise ValueError("Codex App Server rejected initialize")
    listed = client.request([{"method": "initialized"}, {"id": 2, "method": "skills/list",
                            "params": {"cwds": [str(root)], "forceReload": True}}],
                            lambda event: event.get("id") == 2)
    if "result" not in listed:
        raise ValueError("Codex App Server rejected skills/list")
    targets = {skills_dir(root, "codex") / name / "SKILL.md": name for name in expected}
    targets.update({path / "SKILL.md": name for name, path in inherited.items() if name in expected})
    return sorted({
        targets[path] for entry in listed["result"]["data"] for item in entry["skills"]
        if item.get("enabled") and (path := Path(item["path"])) in targets
    })


def _no_hooks(event: dict) -> bool:
    if str(event.get("subtype", "")).startswith("hook_"):
        raise ValueError("Claude Code started a hook during discovery; probe aborted")
    return event.get("type") == "control_response"


def _claude(client: Client, expected: set[str]) -> list[str]:
    event = client.request([{"type": "control_request", "request_id": "agentfoundry-discovery",
                            "request": {"subtype": "initialize"}}],
                           _no_hooks)
    response = event.get("response", {})
    if response.get("subtype") != "success":
        raise ValueError("Claude Code rejected stream-json initialization")
    commands = response["response"]["commands"]
    return sorted({item["name"] for item in commands if item.get("name") in expected})


def probe(root: Path, agent: str, expected: set[str], *,
          inherited: dict[str, Path] | None = None) -> dict:
    surface = "codex-app-server" if agent == "codex" else "claude-stream-json"
    try:
        executable, source = resolve_executable(agent)
    except ValueError as exc:
        return {"surface": surface, "state": "blocked", "reason": str(exc)}
    if not executable:
        return {"surface": surface, "state": "blocked",
                "reason": f"{agent} not found. Set AGENTFOUNDRY_{agent.upper()}_EXECUTABLE to its absolute path."}
    env = {name: value for name, value in os.environ.items() if name.lower() in BOOT_ENV}
    # The client starts inside the project. Keep it and its shims from running programs found there.
    env = {name: os.pathsep.join(filter(os.path.isabs, value.split(os.pathsep))) if name.lower() == "path" else value
           for name, value in env.items()}
    env["NoDefaultCurrentDirectoryInExePath"] = "1"
    inherited = inherited or {}
    try:
        with tempfile.TemporaryDirectory(prefix="agentfoundry-native-") as directory:
            if agent == "codex":
                env["CODEX_HOME"] = directory
                args = [executable, "app-server", "--stdio", "--disable", "hooks", "--disable", "plugins",
                        "--disable", "remote_plugin", "-c", 'sandbox_mode="read-only"', "-c", 'approval_policy="never"']
            else:
                settings_content = {"disableAllHooks": True, "disableClaudeAiConnectors": True}
                home = Path(directory)
                setting_sources = "project"
                if inherited:
                    home = safe_path(Path.home() / ".claude")
                    setting_sources = "user,project"
                    user_settings = home / "settings.json"
                    enabled = set()
                    if user_settings.is_file():
                        user = json.loads(read_regular(user_settings))
                        if not isinstance(user, dict):
                            raise ValueError("User settings must be a JSON object")
                        rejected = sorted(str(name) for name in set(user) - USER_SETTINGS_ALLOWLIST)
                        if rejected:
                            return {"surface": surface, "state": "blocked",
                                    "reason": "User settings include fields outside the probe allowlist: "
                                              + ", ".join(rejected)}
                        enabled.update(user.get("enabledPlugins", {}))
                    manifest = home / "plugins" / "installed_plugins.json"
                    if manifest.is_file():
                        catalog = json.loads(read_regular(manifest))
                        enabled.update(catalog["plugins"])
                    settings_content["enabledPlugins"] = {name: False for name in enabled}
                env.update(CLAUDE_CONFIG_DIR=str(home), DISABLE_AUTOUPDATER="1", DISABLE_TELEMETRY="1")
                # The project rules and skills are read separately from settings sources.
                settings = Path(directory) / "probe.json"
                settings.write_text(json.dumps(settings_content), encoding="utf-8")
                args = [executable, "-p", "--input-format", "stream-json", "--output-format", "stream-json",
                        "--verbose", "--setting-sources", setting_sources, "--strict-mcp-config", "--settings",
                        str(settings), "--no-session-persistence", "--permission-mode", "plan", "--tools", "Skill"]
                # Avoid activating project-configured plugins during an inspection.
                if any((root / ".claude" / name).exists() for name in ("settings.json", "settings.local.json")):
                    return {"surface": surface, "state": "blocked",
                            "reason": "Project settings require manual inspection before starting Claude"}
            child = subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
            reader = Client(child)
            try:
                names = _codex(reader, root, expected, inherited) if agent == "codex" else _claude(reader, expected)
            finally:
                child.kill()
                child.wait(timeout=5)
                reader.reader.join(timeout=5)
                child.stdin.close()
                child.stdout.close()
    except (KeyError, OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError) as exc:
        reason = str(exc) if type(exc) is ValueError else type(exc).__name__
        return {"surface": surface, "state": "blocked", "reason": reason}
    return {"surface": surface, "state": "verified" if expected <= set(names) else "partial",
            "discovered": names, "missing": sorted(expected - set(names)), "model_turn": False,
            "executable_source": source}
