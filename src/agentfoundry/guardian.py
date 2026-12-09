"""Verify, install and quarantine AgentFoundry-owned skill directories."""
import json
import os
import re
import stat
import uuid
from collections import defaultdict
from contextlib import contextmanager
from pathlib import Path

from .adapters import discovery_dirs, skills_dir
from .filesystem import (
    linklike, move_exclusive, read_regular, safe_path, snapshot, validate_id,
)
from .registry import HEX, Registry, unique_object


def present(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False


def metadata(path: Path) -> dict:
    value = json.loads(read_regular(path), object_pairs_hook=unique_object)
    if not isinstance(value, dict):
        raise ValueError("Invalid installation metadata")
    return value


def store(path: Path, value: dict) -> None:
    safe_path(path, allow_missing=True)
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, indent=2)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())


class Guardian:
    def __init__(self, registry: Registry, root: Path, agent: str, scope: str = "project"):
        if scope not in {"project", "global"}:
            raise ValueError(f"Unsupported scope: {scope}")
        self.registry = registry
        self.root = safe_path(root)
        if not root.is_dir():
            raise ValueError("Scope root must be a directory")
        if scope == "global" and root != Path.home():
            raise ValueError("Global scope must use the current user's home")
        if scope == "project" and root == Path.home():
            raise ValueError("Use explicit global scope for the current user's home")
        self.agent = agent
        self.scope = scope
        self.skills = skills_dir(root, agent)
        self.state = self.skills.parent / ".agentfoundry" / scope
        self.receipts = self.state / "receipts"
        self.quarantine = self.state / "quarantine"

    @contextmanager
    def _locked(self, apply: bool):
        for path in (self.skills, self.receipts, self.quarantine):
            safe_path(path, allow_missing=True)
        if not apply:
            yield
            return
        self.state.mkdir(parents=True, exist_ok=True)
        lock = self.state / "lock"
        try:
            lock.mkdir()
        except FileExistsError as exc:
            raise ValueError("Scope is locked. Inspect the journal before clearing a stale lock.") from exc
        try:
            yield
        finally:
            lock.rmdir()

    def inventory(self) -> list[dict]:
        installed = []
        for base in discovery_dirs(self.root, self.agent, self.scope):
            try:
                safe_path(base)
            except FileNotFoundError:
                continue
            for path in sorted(base.iterdir()):
                if path.name.startswith("."):
                    continue
                info = path.lstat()
                if linklike(info):
                    installed.append({"id": path.name, "path": str(path), "kind": "link", "protected": True})
                elif stat.S_ISDIR(info.st_mode):
                    self._inventory_directory(path, installed)
        return installed

    def _inventory_directory(self, path: Path, installed: list[dict]) -> None:
        row = {"id": path.name, "path": str(path), "kind": "incomplete", "protected": True}
        installed.append(row)
        if not present(path / "SKILL.md"):
            return
        row["kind"] = "skill"
        try:
            tree = snapshot(path)
            row.update(sha256=tree.digest, executable=list(tree.executable))
            if path.parent == self.skills and not tree.executable:
                receipt = self._receipt(path.name)
                row["protected"] = receipt is None or receipt != tree.digest
        except (OSError, ValueError):
            row["kind"] = "unsafe"

    def audit(self) -> dict:
        rows = self.inventory()
        by_hash = defaultdict(list)
        by_name = defaultdict(list)
        for row in rows:
            by_name[row["id"].casefold()].append(row["path"])
            if "sha256" in row:
                by_hash[row["sha256"]].append(row["path"])
        return {
            "issues": self.registry.audit(),
            "same_id": [paths for paths in by_name.values() if len(paths) > 1],
            "same_content": [paths for paths in by_hash.values() if len(paths) > 1],
            "installations": rows,
        }

    def _receipt(self, identifier: str) -> str | None:
        path = self.receipts / (validate_id(identifier) + ".json")
        safe_path(path, allow_missing=True)
        if not present(path):
            return None
        row = metadata(path)
        digest = row.get("sha256")
        if (
            set(row) != {"id", "sha256", "agent", "scope"}
            or row.get("id") != identifier or row.get("agent") != self.agent
            or row.get("scope") != self.scope or not isinstance(digest, str)
            or not HEX.fullmatch(digest)
        ):
            raise ValueError("Invalid ownership receipt")
        return digest

    def _owned(self, identifier: str) -> str:
        path = self.skills / validate_id(identifier)
        digest = self._receipt(identifier)
        if digest is None or not present(path):
            raise ValueError(f"No managed installation: {identifier}")
        tree = snapshot(path)
        if tree.digest != digest or tree.executable:
            raise ValueError(f"Managed installation has local changes: {identifier}")
        return digest

    def install(self, identifier: str, *, apply: bool) -> dict:
        with self._locked(apply):
            plan = self._install_plan(identifier)
            if plan["action"] == "install":
                for dependency in self.registry.get(identifier).dependencies:
                    self._owned(dependency)
                if apply:
                    self._install(identifier)
            return plan

    def _install_plan(self, identifier: str) -> dict:
        entry = self.registry.get(identifier)
        if self.agent not in entry.compatibility:
            raise ValueError(f"Incompatible capability: {identifier}")
        self.registry.checked_source(identifier)
        target = self.skills / identifier
        safe_path(target, allow_missing=True)
        if present(self.skills):
            if any(path.name != identifier and path.name.casefold() == identifier for path in self.skills.iterdir()):
                raise ValueError(f"Case collision with existing installation: {identifier}")
        receipt = self._receipt(identifier)
        if receipt is not None and receipt != entry.sha256:
            raise ValueError(f"Existing ownership receipt pins another revision: {identifier}")
        action = "install"
        if present(target):
            if self._owned(identifier) != entry.sha256:
                raise ValueError(f"Existing installation pins another revision: {identifier}")
            action = "unchanged"
        return {"action": action, "id": identifier, "target": str(target)}

    def _install(self, identifier: str) -> None:
        source = self.registry.checked_source(identifier)
        self.skills.mkdir(parents=True, exist_ok=True)
        self.receipts.mkdir(parents=True, exist_ok=True)
        stage = self.state / ("stage-" + uuid.uuid4().hex)
        stage.mkdir()
        receipt = self.receipts / (identifier + ".json")
        staged_receipt = stage.with_suffix(".json")
        created_files = []
        created_dirs = {stage}
        try:
            for name, data in source.files.items():
                file = stage / name
                for parent in reversed(file.parents):
                    if parent.is_relative_to(stage) and parent not in created_dirs:
                        parent.mkdir()
                        created_dirs.add(parent)
                with file.open("xb") as stream:
                    created_files.append(file)
                    stream.write(data)
            new_receipt = not present(receipt)
            if new_receipt:
                store(staged_receipt, self._entry_record(identifier, source.digest))
            target = self.skills / identifier
            move_exclusive(stage, target)
            if new_receipt:
                try:
                    move_exclusive(staged_receipt, receipt)
                except OSError:
                    if snapshot(target).digest == source.digest:
                        move_exclusive(target, stage)
                    raise
        finally:
            if present(staged_receipt):
                safe_path(staged_receipt).unlink()
            if present(stage):
                for file in created_files:
                    safe_path(file).unlink()
                for directory in sorted(created_dirs, key=lambda path: len(path.parts), reverse=True):
                    safe_path(directory).rmdir()

    def _entry_record(self, identifier: str, digest: str) -> dict:
        return {"id": identifier, "sha256": digest, "agent": self.agent, "scope": self.scope}

    def uninstall(self, identifier: str, *, apply: bool) -> dict:
        with self._locked(apply):
            digest = self._owned(identifier)
            for entry in self.registry.entries.values():
                if identifier in entry.dependencies and present(self.skills / entry.id):
                    raise ValueError(f"Installed capability depends on {identifier}: {entry.id}")
            result = {"action": "quarantine", "id": identifier, "sha256": digest}
            if apply:
                transaction = uuid.uuid4().hex
                directory = self.quarantine / transaction
                directory.mkdir(parents=True)
                record = self._entry_record(identifier, digest)
                store(directory / "manifest.json", {**record, "transaction": transaction})
                move_exclusive(self.skills / identifier, directory / "payload")
                result["transaction"] = transaction
            return result

    def restore(self, transaction: str, *, apply: bool) -> dict:
        if not re.fullmatch(r"[0-9a-f]{32}", transaction):
            raise ValueError("Invalid quarantine transaction")
        with self._locked(apply):
            directory = self.quarantine / transaction
            record = metadata(directory / "manifest.json")
            identifier = record.get("id")
            if not isinstance(identifier, str):
                raise ValueError("Invalid quarantine record")
            digest = self._receipt(identifier)
            if digest is None or record != {**self._entry_record(identifier, digest), "transaction": transaction}:
                raise ValueError("Invalid quarantine record")
            source = directory / "payload"
            target = self.skills / identifier
            safe_path(target, allow_missing=True)
            tree = snapshot(source)
            if tree.digest != digest or tree.executable or present(target):
                raise ValueError("Quarantine integrity failed or destination is occupied")
            if present(self.skills) and any(path.name.casefold() == identifier for path in self.skills.iterdir()):
                raise ValueError("Case-colliding restore destination")
            for dependency in self.registry.get(identifier).dependencies:
                self._owned(dependency)
            if apply:
                self.skills.mkdir(parents=True, exist_ok=True)
                move_exclusive(source, target)
            return {"action": "restore", "id": identifier, "transaction": transaction}

    def sync(self, identifiers: list[str], *, apply: bool, reuse_existing: bool = False) -> list[dict]:
        ordered = {}

        def visit(identifier: str) -> None:
            if identifier not in ordered:
                for dependency in self.registry.get(identifier).dependencies:
                    visit(dependency)
                ordered[identifier] = None

        for identifier in identifiers:
            visit(identifier)
        with self._locked(apply):
            existing = defaultdict(list)
            if reuse_existing:
                for row in self.inventory():
                    existing[row["id"].casefold()].append(row)
            plan = [self._sync_item(identifier, existing[identifier]) for identifier in ordered]
            if apply:
                for item in plan:
                    if item["action"] == "install":
                        self._install(item["id"])
            return plan

    def _sync_item(self, identifier: str, existing: list[dict]) -> dict:
        if not existing:
            return self._install_plan(identifier)
        entry = self.registry.get(identifier)
        if (len(existing) != 1 or existing[0]["id"] != identifier
                or existing[0].get("sha256") != entry.sha256 or existing[0].get("executable")):
            paths = ", ".join(row["path"] for row in existing)
            raise ValueError(f"Existing skill conflicts with the reviewed {identifier}: {paths}")
        row = existing[0]
        if Path(row["path"]) == self.skills / identifier and self._receipt(identifier) is not None:
            return self._install_plan(identifier)
        if self.agent not in entry.compatibility:
            raise ValueError(f"Incompatible capability: {identifier}")
        self.registry.checked_source(identifier)
        return {"action": "retain", "id": identifier, "target": row["path"]}
