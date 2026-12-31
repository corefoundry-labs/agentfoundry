"""Bounded repository hints for the existing AUTO route; no context is observed."""
import re
import subprocess
import threading
from pathlib import Path

from . import knowledge
from .auto import _names, _signal
from .filesystem import read_regular, safe_path
from .runtime_rtk import local_git

PATH = re.compile(r"[\w./-]{1,120}", re.ASCII)
WORD = re.compile(r"[A-Za-z][A-Za-z0-9_]{2,63}")
SOURCE = {".py", ".js", ".ts", ".jsx", ".tsx", ".rs", ".go", ".java", ".cs", ".rb", ".swift", ".cpp", ".c", ".h"}
TEXT = SOURCE | {".md", ".toml", ".json", ".yaml", ".yml", ".css", ".html"}
WORK_DIRS = ("src", "tests", "app", "apps", "packages", "lib", "services", "docs")
PRIVATE = {"secret", "secrets", "credentials", "token", "tokens", "password", "passwords"}
NOISE = set("fix bug the this that and for from with review code diff implement test tests please repo repository entire project file across corrige revisa para este esta todo codigo prueba".split())
MAX_GIT_BYTES = 32768
MAX_SOURCE_BYTES = 24576


def _local(root: Path, name: str) -> Path | None:
    if not PATH.fullmatch(name):
        return None
    parts = name.split("/")
    if any(not part or part.startswith(".") or set(re.split(r"[^a-z0-9]+", part.lower())) & PRIVATE
           for part in parts):
        return None
    try:
        path = safe_path(root.joinpath(*parts))
        info = path.lstat()
        supported = path.suffix in TEXT or path.name in knowledge.MANIFESTS or path.suffix == ".rst"
        if path.is_dir() or (supported and path.is_file() and info.st_nlink == 1):
            return path
    except (OSError, ValueError):
        pass
    return None


def _git_names(args: list[str], env: dict[str, str]) -> list[str]:
    try:
        with subprocess.Popen(args, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              stdin=subprocess.DEVNULL) as process:
            output = []
            reader = threading.Thread(target=lambda: output.append(process.stdout.read(MAX_GIT_BYTES + 1)))
            reader.start()
            reader.join(0.35)
            if reader.is_alive():
                process.kill()
                reader.join()
                return []
            if not output or len(output[0]) > MAX_GIT_BYTES:
                process.kill()
                return []
            try:
                code = process.wait(timeout=0.15)
            except subprocess.TimeoutExpired:
                process.kill()
                return []
            if code:
                return []
        return output[0].decode("utf-8", errors="replace").split("\0")[:-1]
    except (OSError, subprocess.SubprocessError):
        return []


def _changes(root: Path) -> set[str]:
    try:
        safe_path(root / ".git")
        git, env = local_git(root)
    except (OSError, ValueError):
        return set()
    # Diff the index without content conversion; use only stat information for the worktree.
    env = {key: value for key, value in env.items() if not key.upper().startswith("GIT_")}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    base = [git, "-c", "core.fsmonitor=false", "-C", str(root), f"--work-tree={root}"]
    staged = _git_names([*base, "diff", "--cached", "--name-only", "-z", "--no-renames",
                         "--no-ext-diff", "--no-textconv", "--ignore-submodules=all"], env)
    unstaged = _git_names([*base, "ls-files", "--modified", "-z"], env)
    return set(staged) | set(unstaged)


def recommend(prompt: str, root: Path, cwd: Path, classification: dict, *, cache=None, salt=None) -> dict | None:
    task = classification["task"]
    if task not in {"general", "code", "bug", "review", "audit", "simplify", "design"}:
        return None
    prompt = prompt[:4000].replace("\\", "/")
    if re.fullmatch(r"\s*(?:git (?:status|diff(?: --check)?)|agentfoundry rtk (?:status|diff|check))\s*[.!]?\s*",
                    prompt.casefold()):
        return None
    expanded = _signal(prompt.casefold(), r"\b(?:monorepo|cross.service|entire (?:repo(?:sitory)?|codebase)|todo el repositorio|across (?:all|multiple) modules)\b")
    limit = 8 if expanded else 4
    tokens = tuple(dict.fromkeys(WORD.findall(prompt)))[:48]
    terms = {token.lower() for token in tokens} - NOISE - set(WORK_DIRS)
    explicit = list(dict.fromkeys(name.removeprefix("./").rstrip("./") for name in PATH.findall(prompt)
                                 if not name.startswith(("/", "../")) and "/.." not in name))
    explicit.sort(key=lambda name: "/" not in name and "." not in name)
    explicit = {name for name in explicit[:32] if _local(root, name) is not None}
    reference_limit = min(3 if expanded else 2, max(0, limit - len(explicit)))
    references = knowledge.recommend(prompt, root, cwd, _local, cache=cache, salt=salt,
                                     limit=reference_limit, named=task in {"code", "bug", "review"})
    if task == "general" and not explicit and references is None:
        return None
    changed = _changes(root)

    folders = [root, cwd, *(root / name for name in WORK_DIRS)]
    folders.extend(root / name for name in sorted(explicit) if (root / name).is_dir())
    candidates = explicit | changed
    skip = {"node_modules", "vendor", "dist", "build", "target", "__pycache__"}
    nested = []
    for folder in list(dict.fromkeys(folders))[:14]:
        for child in _names(folder, 96):
            name = (folder / child).relative_to(root).as_posix()
            if child not in skip and (_local(root, name) is not None):
                candidates.add(name)
                if folder not in (root, cwd) and (folder / child).is_dir():
                    nested.append(name)
    nested.sort(key=lambda name: (not bool(terms & set(WORD.findall(name.lower()))), name))
    for name in list(dict.fromkeys(nested))[:8 if expanded else 4]:
        candidates.update(f"{name}/{item}" for item in _names(root / name, 40) if Path(item).suffix in TEXT)

    scored = {}
    for name in sorted(candidates):
        path = _local(root, name)
        if path is None:
            continue
        matches = terms & set(WORD.findall(name.lower()))
        relevant_change = name in changed and (matches or name in explicit or task in {"review", "audit"})
        score = 100 * (name in explicit) + 30 * bool(relevant_change) + 20 * len(matches)
        if any(name.startswith(parent + "/") for parent in explicit):
            score += 10
        if score:
            scored[name] = score

    def ranked():
        return sorted(scored, key=lambda name: (-scored[name], name))

    symbols = set()
    eligible = [name for name in sorted(candidates) if Path(name).suffix in SOURCE]
    shortlist = list(dict.fromkeys([*ranked(), *eligible]))[:12 if expanded else 8]
    for name in shortlist:
        path = _local(root, name)
        try:
            if path is None or path.suffix not in SOURCE:
                continue
            source = read_regular(path, max_bytes=MAX_SOURCE_BYTES).decode("utf-8")
        except (OSError, ValueError):
            continue
        declarations = re.findall(r"\b(?:def|class|function|fn|func|interface|struct)\s+(\w+)", source)
        matched = {word for word in declarations if word in tokens and word.lower() in terms}
        if matched:
            symbols.update(matched)
            scored[name] = scored.get(name, 0) + 40 + 30 * (name in changed and name not in scored)
        if name in explicit or matched:
            imports = re.findall(r"^\s*(?:from\s+\.+|import\s+)([A-Za-z_][\w.]*)", source, re.M)
            for module in imports[:12]:
                sibling = path.with_name(module.split(".")[0] + path.suffix).relative_to(root).as_posix()
                if sibling != name and _local(root, sibling) is not None:
                    scored[sibling] = max(scored.get(sibling, 0), 25)
            for module in re.findall(r"""\bfrom\s+['"]\./([\w/-]+)['"]""", source)[:12]:
                dependency = path.parent / (module + path.suffix)
                related = dependency.relative_to(root).as_posix()
                if related != name and _local(root, related) is not None:
                    scored[related] = max(scored.get(related, 0), 25)
    paths = ranked()
    if references is not None:
        obsolete = set(references.pop("obsolete_paths"))
        references["obsolete_excluded"] = len(obsolete)
        preferred = [name for name in paths if name in explicit]
        documented = [item["path"] for item in references["sources"]]
        paths = [name for name in dict.fromkeys([*preferred, *documented, *paths]) if name not in obsolete]
    paths = paths[:limit]
    if not paths and references is None:
        return None
    plan = {"scope": "expanded" if expanded else "focused", "paths": paths,
            "symbols": sorted(symbols)[:4], "changed": sum(name in changed for name in paths)}
    if references is not None:
        plan["knowledge"] = references
    return plan


def check_scope(plan: dict, level: str) -> str:
    """Order checks only. Suggested paths never bound coverage or waive a check."""
    prefix = " Use context-engineering within scope/permissions. Verify refs before reuse."
    if level in {"L3", "L4"} or plan["scope"] == "expanded":
        return prefix + " Trace affected dependencies. Expand as needed."
    if plan["changed"] > 1:
        return prefix + " Check interactions first. Expand as needed."
    return prefix + " Start focused. Expand as needed."
