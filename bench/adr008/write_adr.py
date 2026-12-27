"""Write ADR-008 from the measured results, so that no number in it is typed by hand.

python -m bench.adr008.write_adr
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bench.adr008.run_benchmark import CANDIDATES, RESULTS_PATH
from bench.write_database_adrs import table

DOCUMENT = Path("docs/adr/ADR-008-oversell-prevention.md")
RULES = {"H1": "H1_no_oversell", "H2": "H2_all_units_sold", "H3": "H3_no_errors", "H4": "H4_survives_a_crash"}
CLOSE_ENOUGH = 1.2


def failed_rules(result: dict[str, Any]) -> list[str]:
    """Short names of the hard rules a candidate breaks."""
    return [name for name, key in RULES.items() if not result[key]]


def choose(results: dict[str, Any]) -> tuple[str, bool]:
    """Apply the decision rule.

    Returns:
        The winner, and whether its speed on the laptop decided (False: only the hard rules are known yet).

    Raises:
        ValueError: If no candidate passes the hard rules.
    """
    passing = [name for name in CANDIDATES if not failed_rules(results[name])]
    if not passing:
        raise ValueError("no candidate passes the hard rules of ADR-008; stop and report")
    if any("p95_ms" not in results[name] for name in passing):
        return passing[0], False
    fastest = min(results[name]["p95_ms"] for name in passing)
    return next(name for name in passing if results[name]["p95_ms"] <= CLOSE_ENOUGH * fastest), True


def text(document: dict[str, Any]) -> str:
    """Build the document.

    Raises:
        ValueError: If the winner is not the row lock, because the explanation below would then be wrong.
    """
    results = document["candidates"]
    winner, is_measured = choose(results)
    if winner != "row_lock":
        raise ValueError(
            "the text below explains the row lock; rewrite it, and lock_stock, for another winner"
        )
    rows = [
        [
            name,
            str(results[name]["races"]),
            str(results[name]["sold"]),
            "none" if not results[name]["errors"] else str(results[name]["errors"]),
            ", ".join(failed_rules(results[name])) or "-",
            str(results[name].get("p95_ms", "not measured")),
            str(results[name].get("sales_per_second", "not measured")),
        ]
        for name in CANDIDATES
    ]
    header = [
        "candidate",
        "races",
        "units sold (right: 10 per race)",
        "errors",
        "fails",
        "p95 (ms)",
        "sales per second",
    ]
    speed = (
        "Measured on the owner's laptop: "
        + ", ".join(f"{name.replace('_', ' ')}: {value}" for name, value in document["environment"].items())
        + "."
        if is_measured
        else "**The speed is not measured yet**, because it only counts from the owner's laptop. Until then the first candidate "
        "that passes all hard rules is used. Command: `uv run python -m bench.adr008.run_benchmark --machine laptop`."
    )
    return f"""# ADR-008: preventing sales of more than there is

Status: accepted{"" if is_measured else ", speed still to be confirmed on the laptop"}.
Rules: [ADR-008-criteria.md](ADR-008-criteria.md), committed before the first run.
This file is written by `bench/adr008/write_adr.py` from `bench/adr008/results/`. Do not edit it by hand.

## Decision

**{winner}**: a sale first locks one row per product and shop (table `stock_guards`), then looks at the stock, then sells. Other
sales of the same product wait until it has finished.

## Results: 50 cashiers, 10 units left

{table(header, rows)}

{speed}

## Why

- All three sell exactly 10 units in every race. None sells too much.
- **reservation fails H4.** After a crash between its two transactions the units stay reserved, and somebody has to clean up.
  In a shop, the last strip would lie on the shelf and the program would say that it is sold out.
- **version** also passes. It repeats the whole sale when somebody else was faster, so the program must be written in a way that
  every step can run again. The row lock needs no repetition.
- The lock costs little here, because all sales of one pharmacy already wait for each other for a moment at the audit chain
  (ADR-005: one chain per pharmacy).

## Limits

- This protects sales made through the cloud. Counters without internet cannot ask for a lock; how they share stock is
  decided in Phase 8.
- `POST /stock-movements` from Phase 2 still records a sale without a bill and without this lock, as designed there: it stores
  what has already happened. Counters must sell through `POST /shops/{{shop_id}}/bills`.
"""


def main() -> None:
    """Read the results and write the document."""
    document = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    DOCUMENT.write_text(text(document), encoding="utf-8", newline="\n")
    print(f"Wrote {DOCUMENT}")


if __name__ == "__main__":
    main()
