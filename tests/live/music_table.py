"""Print the results of music_scenarios.py side by side: python music_table.py baseline.jsonl latest.jsonl"""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

from pydantic import BaseModel


class Row(BaseModel):
    name: str
    ok: bool
    false_claim: bool
    seconds: float
    steps: int
    needless_questions: int


def cell(rows: list[Row]) -> str:
    """How often it worked, false claims, and the average time and number of actions."""
    if not rows:
        return "-"
    n = len(rows)
    lies = sum(r.false_claim for r in rows)
    asked = sum(r.needless_questions for r in rows)
    return (f"{sum(r.ok for r in rows)}/{n}" + (f", {lies} false" if lies else "") + (f", {asked} asked" if asked else "")
            + f", {sum(r.seconds for r in rows) / n:.1f} s, {sum(r.steps for r in rows) / n:.1f} steps")


def main(files: list[Path]) -> None:
    runs = [[Row.model_validate_json(line) for line in f.read_text().splitlines()] for f in files]
    by_name: list[dict[str, list[Row]]] = []
    for rows in runs:
        found: dict[str, list[Row]] = defaultdict(list)
        for r in rows:
            found[r.name].append(r)
        by_name.append(found)
    print("| request | " + " | ".join(f.stem for f in files) + " |\n|" + "---|" * (len(files) + 1))
    for name in dict.fromkeys(r.name for rows in runs for r in rows):
        print(f"| {name} | " + " | ".join(cell(found.get(name, [])) for found in by_name) + " |")
    print("| **all** | " + " | ".join(cell(rows) for rows in runs) + " |")


if __name__ == "__main__":
    main([Path(a) for a in sys.argv[1:]])
