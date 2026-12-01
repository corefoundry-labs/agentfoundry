"""Journal a global rollout and retire only verified, managed pilot duplicates."""
import argparse
import json
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from agentfoundry.adapters import AGENTS
from agentfoundry.filesystem import read_regular, safe_path, snapshot
from agentfoundry.guardian import Guardian, present
from agentfoundry.native import probe
from agentfoundry.project import global_matches, promotion_plan
from agentfoundry.registry import Registry

ROOT = Path(__file__).resolve().parents[1]
JOURNAL = ROOT / ".agentfoundry" / "promotion-0.3.jsonl"
PROTECTED = ("literature-review", "scientific-critical-thinking", "citation-management")


def journal(stream, row):
    stream.write(json.dumps(row) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


def rollout(catalog, stream, previously_verified=(), identifiers=None):
    plan = promotion_plan(catalog)
    if identifiers:
        plan = {agent: [row for row in rows if row["id"] in identifiers] for agent, rows in plan.items()}
    journal(stream, {"event": "plan", "agents": plan})
    for agent in AGENTS:
        if agent in previously_verified:
            continue
        global_owner = Guardian(catalog, Path.home(), agent, "global")
        workspace = Guardian(catalog, ROOT, agent)
        expected = set()
        installed = []
        retire = []
        for row in plan[agent]:
            identifier, action = row["id"], row["action"]
            if action == "blocked":
                continue
            if present(workspace.skills / identifier):
                try:
                    workspace.uninstall(identifier, apply=False)
                except (OSError, ValueError) as exc:
                    journal(stream, {"event": "blocked", "agent": agent, "id": identifier, "reason": str(exc)})
                    continue
                retire.append(identifier)
            if action == "install":
                planned = global_owner.install(identifier, apply=False)
                if planned["action"] == "install":
                    digest = catalog.get(identifier).sha256
                    journal(stream, {"event": "install-intent", "agent": agent, "id": identifier, "sha256": digest})
                    applied = global_owner.install(identifier, apply=True)
                    if applied["action"] == "install":
                        row = {"event": "installed", "agent": agent, "id": identifier, "sha256": digest}
                        journal(stream, row)
                        installed.append(row)
            expected.add(identifier)

        locations = global_matches(catalog, agent)
        for name in PROTECTED if agent == "claude" else ():
            path = global_owner.skills / name
            if (path / "SKILL.md").is_file():
                expected.add(name)
                locations[name] = path
        with TemporaryDirectory(prefix="agentfoundry-global-probe-") as project:
            evidence = probe(Path(project), agent, expected, inherited=locations)
        journal(stream, {"event": "global-probe", "agent": agent, **evidence})
        if evidence["state"] != "verified":
            for row in reversed(installed):
                revert_global(global_owner, row, stream)
            continue
        for identifier in retire:
            journal(stream, {"event": "retire-intent", "agent": agent, "id": identifier})
            result = workspace.uninstall(identifier, apply=True)
            journal(stream, {"event": "retired-project", "agent": agent, "id": identifier,
                             "transaction": result["transaction"], "sha256": result["sha256"]})


def revert_global(owner, row, stream):
    location = owner.skills / row["id"]
    if present(location):
        if snapshot(location).digest != row["sha256"]:
            raise ValueError(f"Refusing rollback of modified skill {row['id']}")
        result = owner.uninstall(row["id"], apply=True)
        journal(stream, {"event": "rolled-back-global", "agent": owner.agent, **result})


def rollback(catalog, records, stream):
    for agent in AGENTS:
        workspace = Guardian(catalog, ROOT, agent)
        owner = Guardian(catalog, Path.home(), agent, "global")
        for row in reversed(records):
            if row.get("agent") != agent:
                continue
            if row["event"] == "retired-project":
                if not present(workspace.skills / row["id"]):
                    workspace.restore(row["transaction"], apply=True)
                    journal(stream, {"event": "restored-project", "agent": agent, "id": row["id"],
                                     "transaction": row["transaction"]})
                elif snapshot(workspace.skills / row["id"]).digest != row["sha256"]:
                    raise ValueError(f"Pilot path changed for {row['id']}")
        active = {}
        for row in records:
            if row.get("agent") != agent:
                continue
            if row["event"] == "installed":
                active[row["id"]] = row
            elif row["event"] == "rolled-back-global":
                active.pop(row["id"], None)
        for row in reversed(active.values()):
            revert_global(owner, row, stream)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("apply", "resume", "rollback"))
    parser.add_argument("--yes", action="store_true", required=True)
    parser.add_argument("--release", default="0.3")
    parser.add_argument("--ids", nargs="+")
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+", args.release):
        parser.error("--release must be MAJOR.MINOR")
    path = safe_path(JOURNAL.with_name(f"promotion-{args.release}.jsonl"), allow_missing=True)
    catalog = Registry(ROOT)
    if args.ids and any(catalog.get(name).status != "approved" for name in args.ids):
        parser.error("All selected skills must be approved")
    if args.action == "rollback" and args.ids:
        parser.error("Rollback uses all transactions in the selected release journal")
    issues = catalog.audit()
    if issues:
        raise ValueError(f"Review catalog integrity before rollout: {issues}")
    if args.action == "apply":
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            rollout(catalog, stream, identifiers=args.ids)
    else:
        records = [json.loads(line) for line in read_regular(path).splitlines()]
        with path.open("a", encoding="utf-8", newline="\n") as stream:
            if args.action == "resume":
                verified = {row["agent"] for row in records
                            if row["event"] == "global-probe" and row["state"] == "verified"}
                planned = next(row["agents"] for row in records if row["event"] == "plan")
                original = {item["id"] for rows in planned.values() for item in rows}
                if args.ids and set(args.ids) != original:
                    parser.error("Resume must use the original release selection")
                rollout(catalog, stream, previously_verified=verified, identifiers=original)
            else:
                rollback(catalog, records, stream)
    print(path)


if __name__ == "__main__":
    main()
