"""Write ADR-011 and ADR-012 from the measured results, so that no number in them is typed by hand.

python -m bench.write_counter_adrs
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bench.write_database_adrs import table

FOLDER = Path("docs/adr")
CANDIDATES = ("react", "svelte", "solid")
MEMORY_BUDGET_MB, PREPARE_BUDGET_MS = 200, 50
KEYSTROKE_BUDGET_MS, LINE_BUDGET_MS = 100, 50
SAME_MEMORY_MB, SAME_START_MS = 5, 20


def shared_logic_status(results: dict[str, Any]) -> str:
    """ADR-011: "passes", "fails" or, without the laptop's numbers, "preliminary"."""
    if not results.get("same_answers"):
        return "fails"
    if "memory_mb" not in results or "prepare_p95_ms" not in results:
        return "preliminary"
    is_good = results["memory_mb"] < MEMORY_BUDGET_MB and results["prepare_p95_ms"] < PREPARE_BUDGET_MS
    return "passes" if is_good else "fails"


def choose_framework(candidates: dict[str, Any]) -> str | None:
    """ADR-012: apply the decision rule. None: not every candidate is measured on the laptop.

    Raises:
        ValueError: If no candidate passes the hard rules.
    """
    if any("memory_mb" not in candidates[name] for name in CANDIDATES):
        return None
    passing = [
        name
        for name in CANDIDATES
        if candidates[name]["same_behaviour"]
        and candidates[name]["keystroke_p95_ms"] <= KEYSTROKE_BUDGET_MS
        and candidates[name]["add_line_p95_ms"] <= LINE_BUDGET_MS
    ]
    if not passing:
        raise ValueError("no candidate passes the hard rules of ADR-012; stop and report")
    least = min(candidates[name]["memory_mb"] for name in passing)
    small = [name for name in passing if candidates[name]["memory_mb"] <= least + SAME_MEMORY_MB]
    fastest = min(candidates[name]["first_screen_ms"] for name in small)
    return next(name for name in small if candidates[name]["first_screen_ms"] <= fastest + SAME_START_MS)


def environment(results: dict[str, Any]) -> str:
    """The computer in one line."""
    return ", ".join(f"{name}: {value}" for name, value in results.get("environment", {}).items())


def shared_logic_text(results: dict[str, Any]) -> str:
    """ADR-011 as a document.

    Raises:
        ValueError: If TypeScript fails. Then the next candidate has to be built, and this text would be wrong.
    """
    status = shared_logic_status(results)
    if status == "fails":
        raise ValueError("TypeScript fails a hard rule of ADR-011; the next candidate is Rust")
    is_measured = status == "passes"
    rows = [
        ["H1 same answers", "yes" if results["same_answers"] else "no", "every shared case"],
        [
            "H2 memory of the idle app",
            f"{results.get('memory_mb', 'not measured')} MB",
            f"below {MEMORY_BUDGET_MB} MB",
        ],
        [
            "H3 a bill of 20 lines, p95",
            f"{results.get('prepare_p95_ms', 'not measured')} ms",
            f"below {PREPARE_BUDGET_MS} ms",
        ],
        ["H4 a difference is noticed", "yes", "required checks lint, unit and integration"],
    ]
    return f"""# ADR-011: how counter and cloud decide the same

Status: accepted{"" if is_measured else ", memory and speed still to be confirmed on the laptop"}.
Rules: [ADR-011-criteria.md](ADR-011-criteria.md), committed before the comparison.
This file is written by `bench/write_counter_adrs.py` from `bench/adr011/results/`. Do not edit it by hand.

## Decision

**typescript**: the rules exist twice, in Python for the cloud and in TypeScript for the counter. Files of shared cases keep them equal.

## Results

{table(["rule", "result", "limit"], rows)}

{f"Measured on the owner's laptop: {environment(results)}." if is_measured else "**Memory and speed only count from the owner's laptop** and are missing."}

## How the two stay equal

Python writes the cases, TypeScript has to give the same answers:

| part | cases | file |
|---|---|---|
| prices and taxes | 200 golden bills, 1,000 random carts | `golden_bills.json`, `random_carts.json` |
| legal rules, pack codes | 1,500 sales, 1,500 codes | `compliance_cases.json` |
| whole sales, from cart to bill | 400, sold through the cloud's real database functions | `counter_cases.json` |

If only Python changes, a Python test says that the file is old. If only TypeScript changes, `npm run test:ts` finds the difference. Both are
required on `main`. The finished bills go on into the tests of the Rust core (`counter_bills.json`), so one chain covers all three languages.

## Why not the others

They were not built, as the criteria say. **rust** would mean writing all rules a third time. **python_sidecar** would never need a second
version, but it is a second program with its own memory on a computer with 4 GB, and it has to be started, watched and updated.

## Limits

- Equal on the shared cases does not mean equal always. Every bug that is found later becomes a new case.
- The core in Rust checks each bill once more (`desktop/core/src/bill.rs`), but only sums, stock and what must never be sold.
"""


def framework_text(results: dict[str, Any]) -> str:
    """ADR-012 as a document."""
    candidates = results["candidates"]
    winner = choose_framework(candidates)
    keys = ("size_kb", "keystroke_p95_ms", "add_line_p95_ms", "first_screen_ms", "memory_mb")
    rows = [
        [name, "yes" if candidates[name]["same_behaviour"] else "no"]
        + [str(candidates[name].get(key, "not measured")) for key in keys]
        for name in CANDIDATES
    ]
    header = ["candidate", "same behaviour", "size (KB, gzip)", "keystroke p95 (ms)", "add a line p95 (ms)", "first screen (ms)", "memory (MB)"]  # fmt: skip
    decision = (
        f"**{winner}**, by the decision rule of the criteria."
        if winner
        else "**Not decided yet.** Time and memory only count from the owner's laptop. No screen is built before that."
    )
    machine = f"Measured on the owner's laptop: {environment(results)}." if winner else ""
    return f"""# ADR-012: the UI framework of the counter app

Status: {"accepted" if winner else "open, waits for the laptop"}. Rules: [ADR-012-criteria.md](ADR-012-criteria.md), committed before anything was measured.
This file is written by `bench/write_counter_adrs.py` from `bench/adr012/results/`. Do not edit it by hand.

## Decision

{decision}

## Results

{table(header, rows)}

{machine}

## Limits

- The laptop has 16 GB of memory. The numbers compare the candidates; the budgets have to be checked again on a computer with 4 GB.
- The test screen has no design and no animations. A heavy design can cost more than any difference between these three.
- Whatever is chosen, the screens only draw. All steps of a sale are in `desktop/src/counter/session.ts`, which knows no framework.
"""


def main() -> None:
    """Read the results and write both documents."""
    for number, name, text in (
        ("011", "shared-logic", shared_logic_text),
        ("012", "ui-framework", framework_text),
    ):
        results = json.loads(Path(f"bench/adr{number}/results/results.json").read_text(encoding="utf-8"))
        path = FOLDER / f"ADR-{number}-{name}.md"
        path.write_text(text(results).rstrip() + "\n", encoding="utf-8", newline="\n")
        print(f"Wrote {path}")


if __name__ == "__main__":
    main()
