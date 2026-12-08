"""Bounded, project-local metadata for existing technical references."""
import hashlib
import json
import re
from pathlib import Path

from . import auto, telemetry
from .filesystem import read_regular

TOPICS = {
    "instructions": r"instructions?|instrucciones|conventions?|convenciones|guidelines|ag[e]nts\.md|claude\.md",
    "architecture": r"architectur\w*|arquitectur\w*|adrs?|decisions?|decisiones?",
    "build": r"build\w*|compil\w*|packag\w*|empaquet\w*",
    "testing": r"tests?|testing|pruebas?|pytest|coverage|cobertura|vitest|jest",
    "dependencies": r"dependenc\w*|imports?|dependencias?|lockfiles?|modulos?|modules?",
    "troubleshooting": r"troubleshoot\w*|recurr\w*|known issues?|workarounds?|solucion\w*|fallos? conocidos?",
}
MANIFESTS = {name: kind for kind, names in {
    "toolchain": ("Makefile", "justfile", "tox.ini", "pytest.ini", "CMakeLists.txt"),
    "dependencies": ("package.json", "pyproject.toml", "requirements.txt", "Cargo.toml", "go.mod"),
}.items() for name in names}
FOLDERS = ("docs", "adr", "adrs", "docs/adr", "docs/adrs", "docs/architecture", "docs/decisions",
           "docs/troubleshooting")
OBSOLETE = re.compile(
    r"^\s*(?:[-*> ]*\**(?:status|estado)\**\s*:\s*\**\s*|#\s+)"
    r"(?:superseded|obsolete|obsolet[oa]|deprecated|reemplazad[oa]|retirad[oa])\b", re.M
)
MAX_BYTES = 16384
MAX_PROJECTS = 128
SCHEMA = """CREATE TABLE IF NOT EXISTS runtime_knowledge_cache (
    project TEXT PRIMARY KEY, metadata TEXT NOT NULL
)"""


def _topics(text, *, request=False):
    return {topic for topic, pattern in TOPICS.items()
            if (auto._signal(text, r"\b(?:" + pattern + r")\b") if request
                else re.search(r"\b(?:" + pattern + r")\b", text))}


def _candidates(root, cwd):
    names = {"README.md", "README.rst", "ARCHITECTURE.md", "TROUBLESHOOTING.md", *MANIFESTS}
    for folder in (cwd, *cwd.parents):
        if not folder.is_relative_to(root):
            break
        names.update((folder / name).relative_to(root).as_posix() for name in ("AGENTS.md", "CLAUDE.md"))
        if folder == root:
            break
    for folder in FOLDERS:
        names.update(f"{folder}/{name}" for name in auto._names(root / folder, 32)
                     if Path(name).suffix.lower() in {".md", ".rst"})
    return names


def _source_kind(name):
    path = Path(name)
    if path.name in {"AGENTS.md", "CLAUDE.md"}:
        return {"instructions"}
    if kind := MANIFESTS.get(path.name):
        return {"dependencies", "build", "testing"} if kind == "dependencies" else {"build", "testing"}
    words = re.sub(r"[^a-z0-9]+", " ", name.lower())
    kinds = _topics(words)
    if {"adr", "adrs", "decisions", "architecture"} & set(words.split()):
        kinds.add("architecture")
    return kinds


def recommend(prompt, root, cwd, local_path, *, cache=None, salt=None, limit=2, named=False):
    text = auto.normalize(prompt)
    wanted = _topics(text, request=True)
    if not wanted and not named:
        return None
    previous = {}
    project = None
    words = set(re.findall(r"[a-z][a-z0-9]{3,}", text))
    candidates = []
    for name in _candidates(root, cwd):
        kind = wanted & _source_kind(name)
        specific = words & set(re.findall(r"[a-z][a-z0-9]{3,}", name.lower())) - {"readme", "docs"}
        if kind or specific or (wanted and name in {"README.md", "README.rst"}):
            candidates.append((len(specific), len(kind), name, kind))
    if not candidates:
        return None
    candidates.sort(key=lambda row: (-row[0], -row[1], -row[2].count("/"), row[2]))
    if cache is not None and salt is not None:
        project = telemetry.project_id(root, salt, resolve=False)
        cache.execute(SCHEMA)
        row = cache.execute("SELECT metadata FROM runtime_knowledge_cache WHERE project=?", (project,)).fetchone()
        if row is not None and isinstance(row[0], str) and len(row[0]) <= 8192:
            try:
                previous = telemetry.mapping(json.loads(row[0]))
            except (ValueError, RecursionError):
                pass

    # Never persist filenames, source text, topic queries or command strings.
    # Hash the bounded reference bytes for correctness even when mtime is restored.
    refreshed = {}
    matches = []
    obsolete = []
    inspected = 0
    for specificity, _, name, kind in candidates:
        path = local_path(root, name)
        if path is None or not path.is_file():
            continue
        if inspected == 8:
            break
        inspected += 1
        try:
            data = read_regular(path, max_bytes=MAX_BYTES)
        except (OSError, ValueError):
            continue
        if path.name == "CLAUDE.md" and data.strip() == b"@AGENTS.md":
            authority = path.with_name("AGENTS.md").relative_to(root).as_posix()
            if local_path(root, authority) is not None:
                continue
        identity = telemetry.observation_id(salt, project, name) if project is not None else None
        digest = hashlib.sha256(b"knowledge-v1\0" + data).hexdigest()
        fingerprint = telemetry.observation_id(salt, identity, digest) if identity is not None else digest
        saved = previous.get(identity)
        hit = (isinstance(saved, list) and len(saved) == 3 and saved[0] == fingerprint
               and isinstance(saved[1], list) and all(isinstance(topic, str) and topic in TOPICS for topic in saved[1])
               and type(saved[2]) is bool)
        if hit:
            _, topics, retired = saved
        else:
            try:
                normalized = auto.normalize(data.decode("utf-8-sig"))
            except UnicodeError:
                continue
            topics = sorted(_topics(normalized))
            retired = bool(OBSOLETE.search("\n".join(normalized.splitlines()[:18])))
        if identity is not None:
            refreshed[identity] = [fingerprint, topics, retired]
        documented = wanted & set(topics)
        if not (documented or kind or specificity):
            continue
        if retired:
            obsolete.append(name)
            continue
        evidence = "documented" if documented else "inferred"
        matches.append((evidence != "documented", -specificity, -len(kind), name, hit, evidence))

    if project is not None and refreshed:
        # Bound versions per project and the number of cached projects. Other
        # prompt topics can reuse untouched metadata, but every hit rechecks bytes.
        retained = {key: value for key, value in previous.items() if key not in refreshed}
        metadata = dict(list({**retained, **refreshed}.items())[-24:])
        if metadata != previous:
            cache.execute("INSERT OR REPLACE INTO runtime_knowledge_cache VALUES (?,?)",
                          (project, json.dumps(metadata, separators=(",", ":"))))
            cache.execute("DELETE FROM runtime_knowledge_cache WHERE rowid IN "
                          "(SELECT rowid FROM runtime_knowledge_cache ORDER BY rowid DESC LIMIT -1 OFFSET ?)",
                          (MAX_PROJECTS,))
    selected = sorted(matches)[:limit]
    if not selected and not obsolete:
        return None
    return {"sources": [{"path": name, "evidence": evidence, "verification": "not_verified"}
                        for _, _, _, name, _, evidence in selected],
            "cache_hits": sum(hit for _, _, _, _, hit, _ in selected),
            "obsolete_paths": obsolete}
