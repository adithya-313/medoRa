"""Phase 9 showcase: a file becomes stock, suppliers get a fair score, and money for expired goods comes back.

    G1  steps      every step of an order, allowed or not, in the program and in the database
    G2  files      names of suppliers find their medicine; 50 e-invoices are booked line by line; a round trip changes nothing
    G3  invoice    one e-invoice on its way into the stock, live
    G4  suppliers  v1's flaws are gone, and the new score predicts better than v1 (ADR-014, simulated deliveries)
    G5  claim      goods that expire go back, and two credit notes pay for them, live
    G6  reports    sales, margin and GST agree with bills, payments and invoices to the paisa

All suppliers, invoices and names of files are invented. The page says so where the exit gate asks for real ones.

Needs Docker for PostgreSQL or MEDORA_TEST_POSTGRES_URL.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from bench.adr014.write_adr import RESULTS as SCORE_RESULTS
from cloud.database.migrate import upgrade
from cloud.importing.jobs import Choice, finish_job, read_job, resolve_row
from cloud.purchasing.claims import (
    add_credit,
    create_claim,
    match_credit,
    near_expiry,
    read_claim,
    send_claim,
)
from cloud.purchasing.scores import Delivery, score_supplier
from showcase.phase0 import CheckResult, Gate, Grid, GridCell, Report, Runner, SubprocessRunner, collect_facts
from showcase.phase1 import CheckRecorder, RunnerFactory, add_ci_link
from showcase.phase2 import run_tests
from showcase.phase5 import compute_gates
from tests.support.billing_world import make_billing_shop
from tests.support.purchase_world import TODAY, Buyer, as_file, e_invoice
from tests.support.store_data import add_product
from tools.importing.match_rate import LEAST_ALONE_PERCENT, MOST_WRONG_PERCENT, MatchRate, measure
from tools.testing.postgres import create_app_login, empty_database, postgres_server

BUYING_TESTS, FILE_TESTS = "tests/integration/test_purchasing.py", "tests/integration/test_importing.py"
REPORT_TESTS, SCORE_TESTS = "tests/integration/test_reports.py", "tests/cloud/test_supplier_scores.py"


def rupees(paise: int) -> str:
    """84000 -> "₹840.00"."""
    return f"₹{paise / 100:,.2f}"


def check_steps(runner: Runner) -> CheckResult:
    """Run the tests of all steps."""
    record = CheckRecorder(
        "steps",
        "An order cannot jump",
        "Of the 25 pairs of states only the allowed steps are possible, in the program and directly in the database.",
        "Every pair is tried with a real order. Where the step is forbidden, a second attempt goes around the program and writes the new state "
        "into the table; the database refuses it as well. The same is done for the claims.",
    )
    run_tests(
        record,
        runner,
        [
            f"{BUYING_TESTS}::test_every_step_of_an_order",
            f"{BUYING_TESTS}::test_every_step_of_a_claim_in_the_database",
        ],
    )
    return record.finish()


def check_files(runner: Runner, rate: MatchRate) -> CheckResult:
    """Show how names are matched, and run the tests of files."""
    record = CheckRecorder(
        "files",
        "Files from outside",
        f"At least {LEAST_ALONE_PERCENT:.0f}% of the lines find their medicine alone, at most {MOST_WRONG_PERCENT}% find a wrong one, and nobody is asked twice.",
        "1,000 names written by hand, as they stand in lists of shops and suppliers, are searched among more than 2,000 medicines. The targets were "
        "written down before the first measurement. Then 50 e-invoices are booked and compared line by line, and products and stock are exported, "
        "imported into an empty pharmacy, and exported again.",
    )
    record.grid = Grid(
        ["our medicine"],
        [
            (text, [GridCell(name or "asks a person", "denied" if name is None else "allowed")])
            for text, name in rate.examples
        ],
    )
    record.numbers["Found alone"] = f"{rate.alone} of {rate.lines}"
    record.numbers["Wrong without a question"] = str(len(rate.wrong))
    record.numbers["Found alone in the next file"] = f"{rate.alone_next_time} of {rate.lines}"
    if not rate.is_good:
        record.problems.append("a target of docs/purchasing/README.md is missed")
    record.problems += [f"{text} became {name}" for text, name in rate.wrong[:5]]
    run_tests(record, runner, [FILE_TESTS])
    record.numbers["Real invoices / real Marg export"] = "NOT YET / NOT YET"
    return record.finish()


def product(buyer: Buyer, name: str) -> UUID:
    """A medicine of this pharmacy."""
    with psycopg.connect(buyer.shop.admin_url) as admin:
        return add_product(admin, name, buyer.tenant_id)


def check_invoice(buyer: Buyer) -> CheckResult:
    """One e-invoice becomes stock."""
    record = CheckRecorder(
        "invoice",
        "An e-invoice becomes stock",
        "The lines come from the file. A person says only what the file cannot know, and then books it once.",
        "The file has the government's form INV-01. The shop's stock is read before and after, and the total is compared with the file.",
    )
    known = {name: product(buyer, name) for name in ("Amberex 650", "Basaltol 40", "Cobaltin 500")}
    items = [
        {"name": "AMBEREX 650 TAB", "packs": 20, "free": 2, "price": 2_420, "batch": "A1"},
        {"name": "Basaltol 40", "packs": 10, "price": 8_000, "discount": 1_000, "rate": 12, "batch": "B7"},
        {"name": "CBLTN SPECIAL", "packs": 5, "price": 11_050, "batch": "C3"},
    ]
    document = e_invoice("SD/2026/77", items)
    job = buyer.upload("e_invoice", as_file(document), "SD-77.json")
    rows = buyer.do(read_job, job)["rows"]
    alone = sum(row["product_id"] is not None for row in rows)
    for row, wanted in zip(rows, known.values(), strict=True):
        choice = Choice(row["product_id"] or wanted, corrections={"mrp_paise": 15_000})
        buyer.do(resolve_row, buyer.tenant_id, job, row["row_number"], choice, "showcase")
    done = buyer.do(finish_job, buyer.tenant_id, job, "showcase", received_on=TODAY)
    grid = []
    for row, item, (name, product_id) in zip(rows, items, known.items(), strict=True):
        wanted_units = 10 * (int(str(item["packs"])) + int(str(item.get("free", 0))))
        stock = buyer.shop.stock_of(product_id)
        grid.append(
            (
                f"{item['name']}, {item['packs']} + {item.get('free', 0)} packs",
                [GridCell("alone" if row["product_id"] else "asked", "allowed" if row["product_id"] else "denied"), GridCell(name), GridCell(f"{stock} tablets", "allowed" if stock == wanted_units else "wrong")],
            )
        )  # fmt: skip
        if stock != wanted_units:
            record.problems.append(f"{name}: {stock} instead of {wanted_units}")
    record.grid = Grid(["found", "our medicine", "stock afterwards"], grid)
    total = buyer.shop.ask("SELECT total_paise FROM purchases WHERE purchase_id = %s", (done.purchase_id,))
    if total != round(document["ValDtls"]["TotInvVal"] * 100):
        record.problems.append("the booked total is not the one of the file")
    record.numbers["Lines found alone"] = f"{alone} of {len(rows)}"
    record.numbers["Booked, the same as in the file"] = rupees(total)
    return record.finish()


def example_suppliers() -> dict[str, tuple[int, int, int]]:
    """Name -> orders, of them bad, days late. Bad ones are spread evenly over a year."""
    return {
        "Large and reliable": (200, 7, 2),
        "Small and always late": (4, 4, 12),
        "Was bad, is good now": (40, 10, 9),
        "Two orders, both fine": (2, 0, 0),
        "Never used": (0, 0, 0),
    }


def history(name: str, orders: int, bad: int, days: int) -> list[Delivery]:
    """Deliveries of one invented supplier."""
    found = []
    for number in range(orders):
        # "Was bad" has its bad orders first, a year ago.
        is_bad = (
            number < bad
            if name.startswith("Was bad")
            else number % max(1, orders // max(1, bad)) == 0 and number // max(1, orders // max(1, bad)) < bad
        )
        expected = TODAY - timedelta(days=360 - (350 * number) // max(1, orders - 1 or 1))
        found.append(
            Delivery(
                expected - timedelta(days=2),
                expected,
                expected + timedelta(days=days if is_bad else 0),
                100,
                100,
                20.0,
            )
        )
    return found


def check_suppliers(runner: Runner) -> CheckResult:
    """The leaderboard of v1 and ours, and what predicts better."""
    record = CheckRecorder(
        "suppliers",
        "A fair number for suppliers",
        "v1's eight flaws are gone, and the new score sorts suppliers better than v1.",
        "The tests that proved v1's flaws in Phase 0 run unchanged against the new score. The prediction was measured on simulated deliveries of "
        "60 suppliers in 24 months (ADR-014), because no shop uses medoRa yet.",
    )
    rows = []
    for name, (orders, bad, days) in example_suppliers().items():
        score = score_supplier(history(name, orders, bad, days), TODAY)
        ours = "unknown" if score.score is None else f"{score.score} ({score.basis})"
        rows.append(
            (
                f"{name}: {bad} of {orders} late",
                [GridCell(str(max(0, 100 - 15 * bad))), GridCell(ours), GridCell(score.reason)],
            )
        )
    record.grid = Grid(["v1", "now", "reason"], rows)
    candidates: dict[str, dict[str, float]] = json.loads(SCORE_RESULTS.read_text(encoding="utf-8"))[
        "candidates"
    ]
    for name, title in (("v1", "AUC of v1"), ("bayes", "AUC now"), ("boosted", "AUC of a learned model")):
        record.numbers[title] = f"{candidates[name]['auc']:.3f}"
    record.numbers["Measured with real orders"] = "NOT YET"
    if candidates["bayes"]["auc"] < candidates["v1"]["auc"] + 0.02:
        record.problems.append("the new score is not better than v1")
    run_tests(record, runner, [SCORE_TESTS])
    return record.finish()


def check_claim(buyer: Buyer) -> CheckResult:
    """From the shelf to the credit note."""
    record = CheckRecorder(
        "claim",
        "Money for goods that expire",
        "The goods leave the stock when they are handed over, and the claim stays open until the last rupee is back.",
        "The numbers are read from the database after every step.",
    )
    medicine = buyer.product()
    buyer.buy(buyer.line(medicine, expires_on=TODAY + timedelta(days=40)))
    rows: list[tuple[str, list[GridCell]]] = []

    def note(step: str, claim_id: UUID | None, today: date) -> dict[str, Any]:
        """Write down stock and claim after a step."""
        claim: dict[str, Any] = {} if claim_id is None else buyer.do(read_claim, claim_id, today)
        cells = [
            f"{buyer.shop.stock_of(medicine)}",
            claim.get("state", "–"),
            rupees(claim.get("missing_paise", 0)),
            claim.get("age_group") or "–",
        ]
        rows.append((step, [GridCell(cell) for cell in cells]))
        return claim

    (soon,) = [row for row in buyer.do(near_expiry, buyer.shop_id, TODAY) if row["product_id"] == medicine]
    note("Expires in 40 days", None, TODAY)
    claim_id = buyer.do(create_claim, buyer.tenant_id, buyer.shop_id, [soon["batch_id"]], TODAY, "showcase")
    note("Return note written", claim_id, TODAY)
    asked = buyer.do(send_claim, buyer.tenant_id, claim_id, "showcase")
    note("Handed over", claim_id, TODAY)
    later = TODAY + timedelta(days=45)
    note("45 days later", claim_id, later)
    credit, _ = buyer.do(
        add_credit, buyer.tenant_id, buyer.shop_id, buyer.supplier_id, "CN-1", later, 50_000, "showcase"
    )
    buyer.do(match_credit, credit, claim_id, "showcase")
    note("First credit note", claim_id, later)
    buyer.do(
        add_credit,
        buyer.tenant_id,
        buyer.shop_id,
        buyer.supplier_id,
        "CN-2",
        later,
        asked - 50_000,
        "showcase",
    )
    end = note("Second credit note, found alone", claim_id, later)
    record.grid = Grid(["tablets", "claim", "missing", "waiting"], rows)
    record.numbers["Asked for, with GST"] = rupees(asked)
    if (end["state"], end["missing_paise"], buyer.shop.stock_of(medicine)) != ("credited", 0, 0):
        record.problems.append(f"the claim ended as {end['state']} with {end['missing_paise']} paise missing")
    return record.finish()


def check_reports(runner: Runner) -> CheckResult:
    """Run the tests of the reports."""
    record = CheckRecorder(
        "reports",
        "Reports agree to the paisa",
        "Sales, margin, GSTR-1 and GSTR-3B say the same as bills, payments and invoices.",
        "A month with 60 random sales, discounts, four tax rates, bills for businesses, returns, and sales one minute before and after midnight. "
        "Every report is compared with tables that it is not made from.",
    )
    run_tests(record, runner, [REPORT_TESTS])
    record.numbers["Checked by an accountant"] = "NOT YET"
    return record.finish()


# Which check decides each gate; the claims are the exit-gate sentences of the plan.
GATES = [
    ("G1", "steps", "State-machine tests for every purchase order transition"),
    ("G2", "files", "50 invented invoices line by line; import round trip gives identical stock and masters"),
    ("G3", "invoice", "An e-invoice turned into stock"),
    ("G4", "suppliers", "v1's scorecard flaw tests pass, and the score beats v1's AUC"),
    ("G5", "claim", "An expiry claim from note to credit"),
    ("G6", "reports", "Reports reconcile with the ledger to the paisa"),
]


def compute_phase9_gates(checks: list[CheckResult]) -> list[Gate]:
    """Turn the check results into gates."""
    return compute_gates(GATES, checks)


def run_phase9(repo_root: Path, make_runner: RunnerFactory = SubprocessRunner) -> Report:
    """Run every Phase 9 check live and return the report. It passes only if all gates pass.

    Side effects:
        Starts PostgreSQL in Docker and removes it at the end.
    """
    clock = time.monotonic()
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    runner: Runner = make_runner(repo_root)
    facts = collect_facts(runner, started)
    checks = [
        check_steps(runner),
        check_files(runner, measure()),
        check_suppliers(runner),
        check_reports(runner),
    ]
    with postgres_server() as server_url, empty_database(server_url) as admin_url:
        upgrade(admin_url)
        app_url = create_app_login(admin_url)
        checks.append(check_invoice(Buyer(make_billing_shop(admin_url, app_url))))
        checks.append(check_claim(Buyer(make_billing_shop(admin_url, app_url))))
    add_ci_link(checks)
    gates = compute_phase9_gates(checks)
    return Report(
        facts, checks, gates, all(gate.passed for gate in gates), started, time.monotonic() - clock, phase=9
    )
