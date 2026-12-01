"""Record paired local evaluations and compare the same scenarios."""
import math
import re
from pathlib import Path

from .telemetry import database

METRICS = ("tokens", "duration_ms", "tests_passed", "regressions", "human_interventions",
           "quality", "originality")
IDENTIFIER = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}")
FIELDS = ", ".join(METRICS)
SCHEMA = f"""CREATE TABLE IF NOT EXISTS benchmark (
  case_id TEXT NOT NULL, with_skills INTEGER NOT NULL CHECK(with_skills IN (0,1)),
  {', '.join(name + ' REAL' for name in METRICS)},
  PRIMARY KEY (case_id, with_skills)
);"""


def validate(item: dict) -> dict:
    if not isinstance(item, dict) or set(item) - {"case", "with_skills", *METRICS}:
        raise ValueError("Invalid benchmark fields")
    case = item.get("case")
    if not isinstance(case, str) or not IDENTIFIER.fullmatch(case) or type(item.get("with_skills")) is not bool:
        raise ValueError("Benchmark requires a case identifier and a boolean with_skills")
    for name in METRICS:
        value = item.get(name)
        if value is None:
            continue
        if name in {"quality", "originality"}:
            if type(value) not in (float, int) or not math.isfinite(value) or not 1 <= value <= 5:
                raise ValueError(f"Expected a 1–5 rating: {name}")
        elif type(value) is not int or not 0 <= value <= 10**13:
            raise ValueError(f"Expected a nonnegative count: {name}")
    if all(item.get(name) is None for name in METRICS):
        raise ValueError("At least one benchmark metric is required")
    return item


def record(path: Path, item: dict) -> dict:
    item = validate(item)
    with database(path) as conn:
        conn.execute(SCHEMA)
        conn.execute(f"INSERT INTO benchmark (case_id, with_skills, {FIELDS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (item["case"], item["with_skills"], *(item.get(name) for name in METRICS)))
    return item


def recorded(path: Path) -> list[dict]:
    with database(path, create=False) as conn:
        exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='benchmark'").fetchone()
        if not exists:
            return []
        rows = conn.execute(f"SELECT case_id, with_skills, {FIELDS} FROM benchmark ORDER BY case_id, with_skills")
        return [
            {"case": row["case_id"], "with_skills": bool(row["with_skills"]),
             **{name: row[name] if name in {"quality", "originality"} or row[name] is None
                else int(row[name]) for name in METRICS}}
            for row in rows
        ]


def compare(items: list) -> dict:
    if not isinstance(items, list):
        raise ValueError("Benchmark input must be an array")
    cases = {}
    for item in items:
        row = validate(item)
        pair = cases.setdefault(row["case"], {})
        if row["with_skills"] in pair:
            raise ValueError(f"Duplicate benchmark variant: {row['case']}")
        pair[row["with_skills"]] = row
    deltas = {name: [] for name in METRICS}
    pairs, incomplete = 0, []
    for case, pair in cases.items():
        if len(pair) != 2:
            incomplete.append(case)
            continue
        pairs += 1
        for name in METRICS:
            a, b = pair[False].get(name), pair[True].get(name)
            if a is not None and b is not None:
                deltas[name].append(b - a)
    return {
        "cases": pairs,
        "incomplete": sorted(incomplete),
        "delta": {name: sum(values) / len(values) if values else None for name, values in deltas.items()},
        "sample_sizes": {name: len(values) for name, values in deltas.items()},
    }
