"""Write ADR-009 from the measured results, so that no number in it is typed by hand.

python -m bench.adr009.write_adr
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bench.adr009.run_benchmark import RESULTS_PATH
from bench.write_database_adrs import table

DOCUMENT = Path("docs/adr/ADR-009-rules-engine.md")
RULES = {
    "H1": "H1_right",
    "H2": "H2_explains_itself",
    "H3": "H3_updates_without_release",
    "H4": "H4_same_at_the_counter",
    "H5": "H5_wrong_rules_refused",
}
BUDGET_MS = 5.0
# M2: packages and megabytes on disk, looked at on 27 December 2026 (Linux). table is part of medoRa itself.
INSTALLED = {"table": (0, 0), "zen": (1, 26), "opa": (1, 46)}


def failed_rules(result: dict[str, Any]) -> list[str]:
    """Short names of the hard rules a candidate breaks."""
    return [name for name, key in RULES.items() if not result[key]]


def choose(document: dict[str, Any]) -> tuple[str, bool]:
    """Apply the decision rule of the criteria.

    Returns:
        The winner, and whether the laptop has confirmed it.

    Raises:
        ValueError: If nothing passes. Then the owner has to decide, not this script.
    """
    results, speeds = document["candidates"], document.get("p95_ms", {})
    passing = [name for name in INSTALLED if not failed_rules(results[name])]
    if not passing:
        raise ValueError("no candidate passes the hard rules of ADR-009; stop and report")
    if any(name not in speeds for name in passing):
        return passing[0], False
    fast_enough = [name for name in passing if speeds[name] < BUDGET_MS]
    if not fast_enough:
        raise ValueError("no candidate is fast enough for ADR-009; stop and report")
    return min(fast_enough, key=lambda name: INSTALLED[name][1]), True


def text(document: dict[str, Any]) -> str:
    """Build the document.

    Raises:
        ValueError: If the winner is not our own table, because the explanation below would then be wrong.
    """
    results, speeds = document["candidates"], document.get("p95_ms", {})
    winner, is_measured = choose(document)
    if winner != "table":
        raise ValueError("the text below explains our own table; rewrite it for another winner")
    rows = [
        [
            name,
            f"{results[name]['carts'] - results[name]['wrong_carts']} of {results[name]['carts']}",
            ", ".join(failed_rules(results[name])) or "-",
            str(speeds.get(name, "not measured")),
            f"{INSTALLED[name][0]} / {INSTALLED[name][1]} MB",
        ]
        for name in INSTALLED
    ]
    header = ["candidate", "bills answered right", "fails", "p95 for 20 lines (ms)", "to install"]
    machine = ", ".join(f"{name}: {value}" for name, value in document.get("environment", {}).items())
    speed = (
        f"Measured on the owner's laptop ({machine}). The budget is {BUDGET_MS:g} ms."
        if is_measured
        else "**The speed is not measured yet**, because it only counts from the owner's laptop. Until then the first candidate that "
        "passes all hard rules is used. Command: `uv run python -m bench.adr009.run_benchmark --machine laptop`."
    )
    return f"""# ADR-009: how the legal rules are evaluated

Status: accepted{"" if is_measured else ", speed still to be confirmed on the laptop"}.
Rules: [ADR-009-criteria.md](ADR-009-criteria.md), committed before the first run.
This file is written by `bench/adr009/write_adr.py` from `bench/adr009/results/`. Do not edit it by hand.

## Decision

**{winner}**: our own evaluator, `cloud/compliance/rules.py`, and the same in TypeScript for the counter. The rules are rows of the table
`compliance_rules`.

## Results

{table(header, rows)}

{speed} Candidates that already failed a hard rule are not timed: the decision rule does not look at their speed.

## Why

- All three can express our rules and answer every generated bill like the hand-written reference, with reason and paragraph.
- **zen fails H5.** A rule that names an unknown fact, for example because of a typing mistake, is loaded without complaint and then
  never applies. For a legal rule that is the worst case: it looks as if the sale were allowed.
- **opa fails H5** in the same way, and **H4**: it is a second program that would have to run next to medoRa on every counter.
- Both could be made safe with a checker in front of them. That checker would be about as long as our whole evaluator.
- Our own table needs nothing installed. The price: we have to keep two versions, Python and TypeScript, equal. A test compares them
  with 1,500 generated sales (`tests/fixtures/compliance_cases.json`).

## Limits

- The language of the table is small on purpose: comparisons joined by "and". "Or" needs a second rule, calculations need a new fact.
- H4 of zen was judged from its Node version reading one small table, not from a run on a counter computer.
- The reference (`bench/adr009/reference.py`) covers the rules of 27 December 2026. Later rules are covered by the rule matrix in
  `tests/support/rule_matrix.py`.
"""


def main() -> None:
    """Read the results and write the document."""
    document = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    DOCUMENT.write_text(text(document), encoding="utf-8", newline="\n")
    print(f"Wrote {DOCUMENT}")


if __name__ == "__main__":
    main()
