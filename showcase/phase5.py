"""Phase 5 showcase: prove, live, that bills are right to the paisa and that nothing is sold twice.

    G1  golden bills    200 bills in Python and TypeScript; three are shown next to the expected values
    G2  rules           random bills: sums, taxes, and a returned bill that nets to zero
    G3  the race        50 cashiers for the last 10 units, 1,000 times
    G4  one key         the same request 100 times gives one bill

One part of the exit gate needs a person and is not claimed here: a pharmacist or accountant checks 30 of the bills
(docs/billing/bills-to-check.md). The page says whether that has happened.

Needs Node, and Docker for PostgreSQL or MEDORA_TEST_POSTGRES_URL (see tools/testing/postgres.py). Takes about seven minutes.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cloud.billing.pricing import Cart, CartLine, PricedBill, price_cart
from cloud.billing.storage import WantedLine, create_bill
from cloud.database.connection import connect_as_app
from cloud.database.migrate import upgrade
from showcase.phase0 import (
    NOT_RUN,
    PASS,
    CheckResult,
    Gate,
    Grid,
    GridCell,
    Report,
    Runner,
    SubprocessRunner,
    collect_facts,
)
from showcase.phase1 import CheckRecorder, RunnerFactory, add_ci_link
from showcase.phase2 import run_tests
from tests.support.billing_races import CASHIERS, UNITS, products_not_at_zero, run_races
from tests.support.billing_world import PHARMACIST, BillingShop, make_billing_shop
from tools.billing.write_golden_bills import CHECK_SHEET, GOLDEN_FILE, money
from tools.testing.postgres import create_app_login, empty_database, postgres_server

RACES = 1_000
REPLAYS = 100
NODE_TIMEOUT_SECONDS = 120
NOT_CHECKED = "not checked yet"
# Shown on the page: loose tablets with discounts, medicine with wellness, and a business in another state.
SHOWN_BILLS = (32, 107, 145)


def read_cart(stored: dict[str, Any]) -> Cart:
    """Build the cart of a golden bill."""
    return Cart(**stored | {"lines": tuple(CartLine(**line) for line in stored["lines"])})


def compare_amounts(bill: PricedBill, expected: dict[str, Any]) -> list[tuple[str, int, int]]:
    """All amounts of a bill as (name, calculated, expected)."""
    pairs: list[tuple[str, int, int]] = []
    for position, (line, wanted) in enumerate(zip(bill.lines, expected["lines"], strict=True), start=1):
        for name in ("taxable", "cgst", "sgst", "igst", "total"):
            pairs.append((f"line {position} {name}", getattr(line, f"{name}_paise"), wanted[f"{name}_paise"]))
    pairs += [
        (name, getattr(bill, f"{name}_paise"), expected[f"{name}_paise"])
        for name in ("total", "round_off", "payable")
    ]
    return pairs


def check_golden_bills(runner: Runner) -> CheckResult:
    """Calculate all golden bills and show three."""
    record = CheckRecorder(
        "golden",
        "Golden bills",
        "Cloud and desktop calculate 200 bills exactly as worked out beforehand, to the paisa.",
        "The expected amounts were not made with medoRa's own code: tools/billing/write_golden_bills.py works them out a second "
        "time with exact fractions, the way one would on paper. That finds arithmetic mistakes, but not a tax rule that was "
        "understood wrongly. For that, a pharmacist or accountant has to check 30 bills.",
    )
    clock = time.monotonic()
    bills = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))
    wrong = 0
    rows: list[tuple[str, list[GridCell]]] = []
    for stored in bills:
        pairs = compare_amounts(price_cart(read_cart(stored["cart"])), stored["expected"])
        wrong += any(calculated != expected for _, calculated, expected in pairs)
        if stored["number"] in SHOWN_BILLS:
            rows.append((f"Bill {stored['number']}: {stored['name']}", [GridCell(""), GridCell("")]))
            for name, calculated, expected in pairs:
                kind = "allowed" if calculated == expected else "wrong"
                rows.append(
                    (name, [GridCell(f"₹{money(calculated)}", kind), GridCell(f"₹{money(expected)}")])
                )
    record.grid = Grid(["calculated now", "expected"], rows)
    if wrong or len(bills) != 200:
        record.problems.append(f"{wrong} of {len(bills)} bills differ")
    record.numbers["Bills that match"] = f"{len(bills) - wrong} of {len(bills)}"
    is_checked = NOT_CHECKED not in CHECK_SHEET.read_text(encoding="utf-8")
    record.numbers["30 bills checked by a pharmacist or accountant"] = "yes" if is_checked else "NOT YET"
    record.seconds = time.monotonic() - clock
    done = record.run(runner, ["node", "--test", "desktop/src/billing/billing.test.ts"], NODE_TIMEOUT_SECONDS)
    record.expect_exit(done, 0, "the desktop's tests")
    return record.finish()


def check_rules(runner: Runner) -> CheckResult:
    """Run the property tests."""
    record = CheckRecorder(
        "rules",
        "Rules that hold for every bill",
        "Totals are the sum of the lines, tax is never negative, and a returned bill nets to zero.",
        "The program Hypothesis invents hundreds of carts, looks for one that breaks a rule, and shrinks it to the smallest "
        "example. Returns are tried in random parts. Further tests check batches, tax numbers and the e-invoice file.",
    )
    run_tests(record, runner, ["tests/billing"])
    return record.finish()


def check_race(shop: BillingShop, runner: Runner) -> CheckResult:
    """Run all races live and count."""
    record = CheckRecorder(
        "race",
        "50 cashiers, 10 units left",
        "However many cashiers sell at once, exactly the units that exist are sold.",
        f"{CASHIERS} connections start at the same moment, each wanting one of {UNITS} units, {RACES:,} times. Every sale is a "
        "complete bill with payment, stock movement and audit entry.",
    )
    clock = time.monotonic()
    races = run_races(shop, shop.add_many_products(RACES, UNITS))
    totals: Counter[str] = sum(races, Counter())
    right = {"sold": UNITS, "not_enough": CASHIERS - UNITS}
    wrong = sum(dict(race) != right for race in races)
    not_zero = products_not_at_zero(shop)
    if wrong or not_zero:
        record.problems.append(f"{wrong} races with a wrong result, {not_zero} products not at zero")
    in_stock, attempted = RACES * UNITS, RACES * CASHIERS
    record.grid = Grid(
        ["number", ""],
        [
            ("Attempted", [GridCell(f"{attempted:,}"), GridCell("█" * 40)]),
            ("In stock", [GridCell(f"{in_stock:,}"), GridCell("█" * (40 * in_stock // attempted))]),
            ("Sold", [GridCell(f"{totals['sold']:,}", "allowed" if totals["sold"] == in_stock else "wrong"), GridCell("█" * (40 * totals["sold"] // attempted))]),
            ("Refused with a clear answer", [GridCell(f"{totals['not_enough']:,}", "denied"), GridCell("█" * (40 * totals["not_enough"] // attempted))]),
            ("Sold too much", [GridCell(str(max(totals["sold"] - in_stock, 0)), "allowed" if totals["sold"] <= in_stock else "wrong"), GridCell("")]),
        ],
    )  # fmt: skip
    record.numbers["Races"] = f"{RACES:,}"
    record.numbers["Races with an oversell"] = str(sum(race["sold"] > UNITS for race in races))
    record.numbers["Sold of in stock"] = f"{totals['sold']:,} of {in_stock:,}"
    record.seconds = time.monotonic() - clock
    run_tests(record, runner, ["tests/integration/test_billing_storage.py"])
    return record.finish()


def check_one_key(shop: BillingShop) -> CheckResult:
    """Send one request 100 times from 20 connections."""
    record = CheckRecorder(
        "key",
        "One key, one bill",
        "A counter that sends a bill again, because it never got the answer, does not sell twice.",
        f"The same request is sent {REPLAYS} times from 20 connections at once. Then bills, stock and payments are counted.",
    )
    clock = time.monotonic()
    product, _ = shop.add_batch(1_000)
    new = shop.bill(WantedLine(product, 10), payments={"cash": 10_500})

    def send(_: int) -> tuple[str, bool]:
        with connect_as_app(shop.app_url) as connection, shop.work(connection, PHARMACIST):
            bill = create_bill(connection, shop.pharmacy.tenant_id, new)
        return bill.number, bill.already_stored

    with ThreadPoolExecutor(20) as counters:
        answers = list(counters.map(send, range(REPLAYS)))
    numbers = {number for number, _ in answers}
    stored = [already for _, already in answers].count(False)
    sold = 1_000 - shop.stock_of(product)
    rows = [
        ("Requests sent", str(REPLAYS), True),
        ("Different bill numbers in the answers", str(len(numbers)), len(numbers) == 1),
        ("Bills written", str(stored), stored == 1),
        ("Units taken from stock (10 wanted)", str(sold), sold == 10),
    ]
    record.grid = Grid(
        ["result"],
        [(name, [GridCell(value, "allowed" if is_right else "wrong")]) for name, value, is_right in rows],
    )
    record.problems += [f"{name}: {value}" for name, value, is_right in rows if not is_right]
    record.numbers["Requests"] = str(REPLAYS)
    record.numbers["Bills"] = f"{stored} ({', '.join(sorted(numbers))})"
    record.seconds = time.monotonic() - clock
    return record.finish()


# Which check decides each gate; the claims are the exit-gate sentences of the plan.
GATES = [
    (
        "G1",
        "golden",
        "200 golden bills match to the paisa (the check of 30 by a person is reported separately)",
    ),
    ("G2", "rules", "Totals equal the sum of lines; tax is never negative; a returned bill nets to zero"),
    ("G3", "race", "Zero oversell across 1,000 concurrency runs"),
    ("G4", "key", "One bill per idempotency key across 100 replays"),
]


def compute_gates(wanted: list[tuple[str, str, str]], checks: list[CheckResult]) -> list[Gate]:
    """Turn check results into gates. A check that did not run is NOT RUN, which is not a pass.

    Args:
        wanted: Per gate its number, the check that decides it, and the claim.
        checks: The finished checks.
    """
    by_id = {check.check_id: check for check in checks}
    gates: list[Gate] = []
    for gate_id, check_id, claim in wanted:
        check = by_id.get(check_id)
        if check is None:
            gates.append(Gate(gate_id, claim, False, NOT_RUN, "the check did not run"))
            continue
        numbers = "; ".join(f"{name}: {value}" for name, value in check.numbers.items())
        gates.append(
            Gate(gate_id, claim, check.status == PASS, check.status, "; ".join(check.notes) or numbers)
        )
    return gates


def compute_phase5_gates(checks: list[CheckResult]) -> list[Gate]:
    """The gates of this phase."""
    return compute_gates(GATES, checks)


def run_phase5(repo_root: Path, make_runner: RunnerFactory = SubprocessRunner) -> Report:
    """Run every Phase 5 check live and return the report. It passes only if all gates pass.

    Side effects:
        Starts PostgreSQL in Docker and removes it at the end.
    """
    clock = time.monotonic()
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    runner = make_runner(repo_root)
    facts = collect_facts(runner, started)
    checks = [check_golden_bills(runner), check_rules(runner)]
    with postgres_server() as server_url, empty_database(server_url) as admin_url:
        upgrade(admin_url)
        app_url = create_app_login(admin_url)
        checks.append(check_race(make_billing_shop(admin_url, app_url), runner))
        checks.append(check_one_key(make_billing_shop(admin_url, app_url)))
    add_ci_link(checks)
    gates = compute_phase5_gates(checks)
    passed = all(gate.passed for gate in gates)
    return Report(facts, checks, gates, passed, started, time.monotonic() - clock, phase=5)
