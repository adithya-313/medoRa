"""Phase 8 showcase: three counters sell while internet, shop network and power fail, and afterwards everybody has the same books.

    G1  nothing_lost   every bill that a customer got is in the cloud once, with its number and amount
    G2  same_books     the hash over all stock and all money is the same on every counter and in the cloud
    G3  shop_goes_on   bills were made in every minute, also while lines were cut and after a power cut
    G4  delay          95 of 100 waiting bills are in the cloud within ten seconds after the internet came back

The run is live and another one every time; only the plan of the failures comes from a seed. Counters are the real core and the real sync
worker of the app, the cloud is the real API (tools/chaos).

The delay of the exit gate must be measured on real Windows computers. The page says NOT YET until WINDOWS_FILE exists.

Needs Node, the program `drive` (desktop/core/src/bin/drive.rs), and Docker or MEDORA_TEST_POSTGRES_URL.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from showcase.phase0 import CheckResult, Gate, Grid, GridCell, Report, Runner, SubprocessRunner, collect_facts
from showcase.phase1 import CheckRecorder, RunnerFactory, add_ci_link
from showcase.phase5 import compute_gates
from tools.chaos.run import DELAY_TARGET_MS, Result, find_program, run_chaos

OPERATIONS, DELAY_BILLS = 3_000, 100
MOST_ROWS = 45
# Created when the owner has measured on the shop's computers; it says when, where and what came out.
WINDOWS_FILE = Path("docs/sync/measured-on-windows.md")
# What each rule of the judge means for somebody who does not read code (tools/chaos/judge.py).
RULES = {
    "bills_lost": "Bills that a customer got and the cloud does not have",
    "bills_doubled": "Bills that are there twice, or that nobody got",
    "numbers_without_gaps": "Counters with a gap in their bill numbers",
    "nothing_parked": "Events that the cloud could not use",
    "stock_is_right": "Batches whose stock is not opening + deliveries - sales",
    "ledgers_equal": "Counters whose books differ from the cloud",
    "last_change_wins": "Customers who do not have the name typed last",
    "shortages_reported": "Batches below zero without a task for the pharmacist",
}


def count_problems(record: CheckRecorder, result: Result, rules: list[str]) -> Grid:
    """One row per rule with the number of problems."""
    rows = []
    for verdict in result.verdicts:
        if verdict.rule in rules:
            record.problems += [f"{verdict.rule}: {problem}" for problem in verdict.problems[:5]]
            cell = GridCell(str(len(verdict.problems)), "allowed" if verdict.is_good else "wrong")
            rows.append((RULES[verdict.rule], [cell]))
    return Grid(["found"], rows)


def check_nothing_lost(result: Result) -> CheckResult:
    """Compare the customers' bills with the cloud."""
    record = CheckRecorder(
        "nothing_lost",
        "No bill is lost, none is there twice",
        "Whatever happened on the way, every bill that a customer took home stands in the cloud exactly once.",
        "The judge did not take part in the run. It compares the numbers and amounts printed for the customers with the cloud's database.",
    )
    record.grid = count_problems(
        record, result, ["bills_lost", "bills_doubled", "numbers_without_gaps", "nothing_parked"]
    )
    counts = result.journal["counts"]
    record.numbers["Bills"] = f"{len(result.journal['sold']):,}"
    record.numbers["Lines cut / power cuts"] = f"{counts.get('lines cut', 0)} / {counts.get('power cuts', 0)}"
    lines = result.journal["lines"].values()
    for kind, name in (
        ("lost", "Messages lost"),
        ("halfLost", "Answers lost"),
        ("doubled", "Messages doubled"),
        ("late", "Messages seconds too late"),
    ):
        record.numbers[name] = str(sum(line[kind] for line in lines))
    return record.finish()


def check_same_books(result: Result) -> CheckResult:
    """Show the ledger hashes side by side."""
    record = CheckRecorder(
        "same_books",
        "Every copy shows the same",
        "After the lines were healed, every counter and the cloud agree on every tablet and every rupee.",
        "A ledger hash is a short fingerprint of all stock and all bills of a counter. One tablet or one paisa more would change it "
        "completely. Stock is counted a second time from opening stock, deliveries and printed bills.",
    )
    record.grid = count_problems(
        record, result, ["ledgers_equal", "stock_is_right", "last_change_wins", "shortages_reported"]
    )
    for counter in result.journal["ledgers"]:
        own, cloud = result.hashes[f"counter {counter}"][:12], result.hashes[f"cloud for {counter}"][:12]
        record.numbers[f"Counter {counter} / cloud"] = f"{own} / {cloud}"
    record.numbers["Everything arrived after"] = f"{result.journal['healed_ms'] / 1000:.0f} s"
    return record.finish()


def check_shop_goes_on(result: Result) -> CheckResult:
    """Show the timeline: what failed, and how many bills waited at that moment."""
    record = CheckRecorder(
        "shop_goes_on",
        "The shop goes on",
        "Cut lines and lost power never stop the selling. The bills wait, and go out by themselves.",
        "Counter A is the shop's main computer; B and D call it. The numbers say how many bills of each counter the cloud did not have yet.",
    )
    timeline: list[dict[str, Any]] = result.journal["timeline"]
    counters = list(result.journal["ledgers"])
    # Every n-th entry, so that a long run still fits on the page. The first and the last ones always stay.
    step = max(1, len(timeline) // MOST_ROWS)
    shown = [entry for place, entry in enumerate(timeline) if place % step == 0 or place > len(timeline) - 4]
    record.grid = Grid(
        [f"{counter} waits" for counter in counters],
        [
            (
                f"{entry['at']:.1f} s: {entry['what']}",
                [GridCell(str(waiting), "denied" if waiting else "allowed") for waiting in entry["waiting"]]
                or [GridCell("", "allowed")] * len(counters),
            )
            for entry in shown
        ],
    )
    most = max((max(entry["waiting"], default=0) for entry in timeline), default=0)
    record.numbers["Most bills waiting at one counter"] = str(most)
    record.numbers["Bills per second, all counters"] = (
        f"{len(result.journal['sold']) / result.journal['seconds']:.0f}"
    )
    if most == 0:
        record.problems.append("no bill ever waited, so the run did not test anything")
    return record.finish()


def check_delay(result: Result) -> CheckResult:
    """The time after reconnecting."""
    record = CheckRecorder(
        "delay",
        "After the internet comes back",
        f"95 of 100 waiting bills are in the cloud within {DELAY_TARGET_MS // 1000} seconds.",
        "All lines are cut, every counter makes 100 bills, 20 seconds pass, and the lines come back. The target was written down before the "
        "first run (docs/sync/conflict-rules.md).",
    )
    delay = result.delay_ms
    if delay is None or delay > DELAY_TARGET_MS:
        record.problems.append(f"95 of 100 bills needed {delay} ms")
    record.numbers["95 of 100 bills after"] = f"{(delay or 0) / 1000:.1f} s on this computer"
    record.numbers["Bills measured"] = str(len(result.journal["delays_ms"]))
    record.numbers["Measured on real Windows computers"] = (
        "yes, see " + str(WINDOWS_FILE) if WINDOWS_FILE.exists() else "NOT YET"
    )
    return record.finish()


# Which check decides each gate; the claims are the exit-gate sentences of the plan.
GATES = [
    ("G1", "nothing_lost", "Zero lost and zero duplicated bills after cuts, losses, repeats and delays"),
    ("G2", "same_books", "After healing, all ledger hashes match"),
    ("G3", "shop_goes_on", "Three counters go on billing while the network is cut and restored"),
    ("G4", "delay", "Sync delay p95 after reconnecting is under the written target (on this computer)"),
]


def compute_phase8_gates(checks: list[CheckResult]) -> list[Gate]:
    """Turn the check results into gates."""
    return compute_gates(GATES, checks)


def checks_of(result: Result) -> list[CheckResult]:
    """All four checks look at the same run."""
    return [
        check_nothing_lost(result),
        check_same_books(result),
        check_shop_goes_on(result),
        check_delay(result),
    ]


def run_phase8(repo_root: Path, make_runner: RunnerFactory = SubprocessRunner) -> Report:
    """Run the chaos live and return the report. It passes only if all gates pass.

    Side effects:
        Starts PostgreSQL in Docker, three counters and a cloud, and removes them at the end.
    """
    clock = time.monotonic()
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    runner: Runner = make_runner(repo_root)
    facts = collect_facts(runner, started)
    seed = int(datetime.now(UTC).strftime("%Y%m%d"))
    checks = checks_of(run_chaos(OPERATIONS, seed, DELAY_BILLS, find_program(None)))
    add_ci_link(checks)
    gates = compute_phase8_gates(checks)
    return Report(
        facts, checks, gates, all(gate.passed for gate in gates), started, time.monotonic() - clock, phase=8
    )
