"""Authoritative catalog and integrity checks."""
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .adapters import AGENTS
from .filesystem import Snapshot, read_regular, snapshot, validate_id

HEX = re.compile(r"[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
PUBLIC_REPO = re.compile(r"https://github\.com/[\w.-]+/[\w.-]+")
STATUSES = {"approved", "candidate", "pending"}
ACTIVATIONS = {"on-demand", "manual", "blocked"}
REVIEWED_AUTO_SOURCES = {
    "ponytail": "https://github.com/DietrichGebert/ponytail",
    "caveman": "https://github.com/JuliusBrussee/caveman",
    "systematic-debugging": "https://github.com/obra/superpowers",
    "incremental-implementation": "https://github.com/addyosmani/agent-skills",
    "security-and-hardening": "https://github.com/addyosmani/agent-skills",
}
TRAIL_OF_BITS = "https://github.com/trailofbits/skills"
TRAIL_OF_BITS_SKILLS = {
    "property-based-testing", "differential-review", "variant-analysis",
    "sharp-edges", "insecure-defaults",
}
REVIEWED_AUTO_SOURCES.update(dict.fromkeys(TRAIL_OF_BITS_SKILLS, TRAIL_OF_BITS))
BUNDLED_DATA = Path(__file__).resolve().parent / "data"
FIELDS = {
    "id", "name", "origin", "repository", "revision", "sha256", "license",
    "compatibility", "dependencies", "status", "activation", "rollback", "evidence",
}


@dataclass(frozen=True)
class Entry:
    id: str
    name: str
    origin: str
    repository: str | None
    revision: str | None
    sha256: str | None
    license: str | None
    compatibility: list[str]
    dependencies: list[str]
    status: str
    activation: str
    rollback: str
    evidence: str


def default_root() -> Path:
    module = Path(__file__).resolve()
    checkout = module.parents[2]
    if (checkout / "skills.lock.json").is_file():
        return checkout
    return BUNDLED_DATA


def unique_object(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


class Registry:
    def __init__(self, root: Path | None = None):
        self.root = root if root is not None else default_root()
        self.bundled = self.root == BUNDLED_DATA
        lock = json.loads(
            read_regular(self.root / "skills.lock.json", allow_shared=self.bundled),
            object_pairs_hook=unique_object,
        )
        if not isinstance(lock, dict) or set(lock) != {"schema", "skills"}:
            raise ValueError("Invalid registry manifest")
        if type(lock["schema"]) is not int or lock["schema"] != 1 or not isinstance(lock["skills"], list):
            raise ValueError("Unsupported registry schema")
        self.entries: dict[str, Entry] = {}
        for item in lock["skills"]:
            if not isinstance(item, dict) or set(item) != FIELDS:
                raise ValueError("Invalid manifest entry fields")
            entry = Entry(**item)
            self._validate(entry)
            if entry.id in self.entries:
                raise ValueError(f"Duplicate skill identifier: {entry.id}")
            self.entries[entry.id] = entry
        self._validate_graph()

    def _validate(self, entry: Entry) -> None:
        for field in ("id", "name", "origin", "status", "activation", "rollback", "evidence"):
            value = getattr(entry, field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"Invalid registry field: {field}")
        validate_id(entry.id)
        if entry.status not in STATUSES or entry.activation not in ACTIVATIONS:
            raise ValueError(f"Invalid policy: {entry.id}")
        for field in ("repository", "revision", "sha256", "license"):
            value = getattr(entry, field)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ValueError(f"Invalid registry field: {field}")
        if entry.sha256 and not HEX.fullmatch(entry.sha256):
            raise ValueError(f"Invalid SHA-256: {entry.id}")
        if (
            not isinstance(entry.compatibility, list)
            or any(not isinstance(agent, str) or agent not in AGENTS for agent in entry.compatibility)
            or len(set(entry.compatibility)) != len(entry.compatibility)
            or not isinstance(entry.dependencies, list)
            or not all(isinstance(dep, str) for dep in entry.dependencies)
            or len(set(entry.dependencies)) != len(entry.dependencies)
        ):
            raise ValueError(f"Invalid compatibility or dependencies: {entry.id}")
        if entry.status == "approved":
            first_party = (entry.origin == "agentfoundry" and entry.repository == "."
                           and entry.revision == "sha256:" + (entry.sha256 or "") and entry.license)
            reviewed_license = entry.license in {"MIT", "Apache-2.0"} or (
                entry.license == "CC-BY-SA-4.0" and entry.repository == TRAIL_OF_BITS
                and entry.id in TRAIL_OF_BITS_SKILLS
            )
            reviewed = (entry.origin == "upstream-reviewed" and PUBLIC_REPO.fullmatch(entry.repository or "")
                        and COMMIT.fullmatch(entry.revision or "") and reviewed_license
                        and (entry.activation == "manual" or (entry.activation == "on-demand"
                             and REVIEWED_AUTO_SOURCES.get(entry.id) == entry.repository)))
            if not ((first_party or reviewed) and entry.sha256 and entry.compatibility
                    and entry.activation != "blocked"):
                raise ValueError(f"Approved capability lacks immutable review evidence: {entry.id}")
        if entry.status != "approved" and entry.activation != "blocked":
            raise ValueError(f"Unapproved capability must stay blocked: {entry.id}")

    def _validate_graph(self) -> None:
        checked = set()

        def visit(identifier: str, pending: set[str]) -> None:
            if identifier in checked:
                return
            if identifier in pending or identifier not in self.entries:
                raise ValueError(f"Cycle or missing dependency: {identifier}")
            entry = self.entries[identifier]
            for dependency in entry.dependencies:
                visit(dependency, pending | {identifier})
                if entry.status == "approved":
                    other = self.entries[dependency]
                    if other.status != "approved" or set(entry.compatibility) - set(other.compatibility):
                        raise ValueError(f"Incompatible approved dependency: {identifier}/{dependency}")
            checked.add(identifier)

        for identifier in self.entries:
            visit(identifier, set())

    def get(self, identifier: str) -> Entry:
        validate_id(identifier)
        if identifier not in self.entries:
            raise ValueError(f"Unknown skill: {identifier}")
        return self.entries[identifier]

    def upstream(self, identifier: str) -> dict | None:
        self.get(identifier)
        path = self.root / "catalog" / "upstream.json"
        if not path.is_file():
            return None
        records = json.loads(read_regular(path, allow_shared=self.bundled), object_pairs_hook=unique_object)
        if not isinstance(records, dict):
            raise ValueError("Invalid upstream review catalog")
        return records.get(identifier)

    def checked_source(self, identifier: str) -> Snapshot:
        entry = self.get(identifier)
        if entry.status != "approved":
            raise ValueError(f"Capability requires review before installation: {identifier}")
        tree = snapshot(self.root / "skills" / identifier, allow_shared=self.bundled)
        doc = tree.files.get("SKILL.md", b"").decode("utf-8")
        front = doc.splitlines()
        if (
            len(front) < 5 or front[0] != "---" or "---" not in front[1:]
            or not re.fullmatch(rf"name:\s*{identifier}", front[1])
            or not re.fullmatch(r"description:\s*\S.+", front[2])
        ):
            raise ValueError(f"Invalid SKILL.md front matter: {identifier}")
        if tree.executable or tree.digest != entry.sha256:
            raise ValueError(f"Executable content or invalid skill digest: {identifier}")
        if entry.origin == "upstream-reviewed":
            license_text = tree.files.get("UPSTREAM-LICENSE", tree.files.get("LICENSE.txt", b""))
            marker = {
                "MIT": b"Permission is hereby granted, free of charge",
                "Apache-2.0": b"Apache License",
                "CC-BY-SA-4.0": b"Attribution-ShareAlike 4.0 International",
            }[entry.license]
            if marker not in license_text:
                raise ValueError(f"Missing reviewed license text: {identifier}")
        return tree

    def audit(self) -> list[dict]:
        issues = []
        for entry in self.entries.values():
            if entry.status == "approved":
                try:
                    self.checked_source(entry.id)
                except (OSError, ValueError) as exc:
                    issues.append({"id": entry.id, "issue": str(exc)})
        return issues

    def detected(self, agent: str) -> list[dict]:
        path = self.root / "catalog" / "installations.json"
        if not path.is_file():
            return []
        catalog = json.loads(read_regular(path, allow_shared=self.bundled), object_pairs_hook=unique_object)
        if not isinstance(catalog, list):
            raise ValueError("Invalid installation locator catalog")
        rows = []
        for item in catalog:
            if (
                not isinstance(item, dict) or set(item) != {"id", "agent", "relative", "kind"}
                or not all(isinstance(value, str) and value for value in item.values())
                or item["agent"] not in AGENTS or item["kind"] not in {"skill", "mcp-manifest"}
            ):
                raise ValueError("Invalid installation locator entry")
            if item["agent"] != agent:
                continue
            entry = self.get(item["id"])
            relative = Path(item["relative"])
            if (
                relative.drive or relative.is_absolute() or ".." in relative.parts
                or not relative.parts or relative.parts[0] not in {".agents", ".codex", ".claude"}
            ):
                raise ValueError("Invalid candidate locator")
            source = Path.home() / relative
            try:
                if item["kind"] == "skill":
                    tree = snapshot(source)
                    digest, executable = tree.digest, list(tree.executable)
                else:
                    digest = hashlib.sha256(read_regular(source)).hexdigest()
                    executable = ["MCP launcher declared"]
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                rows.append({"id": entry.id, "path": str(source), "kind": "unsafe", "protected": True})
                continue
            rows.append({
                "id": entry.id, "path": str(source), "kind": item["kind"], "protected": True,
                "sha256": digest, "matches_catalog": digest == entry.sha256,
                "executable": executable,
            })
        return rows
