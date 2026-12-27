"""Phase 6 showcase: prove, live, that the shop keeps the law without slowing anybody down who does nothing wrong.

    G1  rules        every rule with a sale that breaks it and one that keeps it, and its paragraph of the law
    G2  illegal      20 illegal sales, each stopped with the right reason, and nothing is written
    G3  inspection   500 sales from 8 counters, then the audit goes through every prescription medicine
    G4  recall       an alert freezes the batch in every shop that has it; afterwards nobody can sell it
    G5  codes        a genuine and three false packs are scanned

Two parts of the exit gate need people and are not claimed here: a pharmacist reads the printed registers, and an Assistant Drugs
Controller confirms that they are accepted. The page says NOT YET until PEOPLE_FILE exists.

Needs Node, and Docker for PostgreSQL or MEDORA_TEST_POSTGRES_URL (see tools/testing/postgres.py).
"""

from __future__ import annotations

import dataclasses
import random
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from cloud.billing.fefo import BatchChoiceError
from cloud.billing.storage import WantedLine
from cloud.compliance.facts import Prescription, SaleBlockedError
from cloud.compliance.pages import ShopHeader, register_page
from cloud.compliance.registers import CompletenessReport, check_completeness, read_received, read_register
from cloud.compliance.rules import BLOCK, WARN, Rule, decide, rule_from_texts, worst
from cloud.database.connection import connect_as_app
from cloud.database.migrate import upgrade
from cloud.recalls.inbox import import_alerts
from cloud.recalls.readers import Alert
from data.master.curated import read_curated
from data.master.tables import split_list
from showcase.phase0 import CheckResult, Gate, Grid, GridCell, Report, Runner, SubprocessRunner, collect_facts
from showcase.phase1 import CheckRecorder, RunnerFactory, add_ci_link
from showcase.phase2 import run_tests
from showcase.phase5 import compute_gates
from tests.support.compliance_world import (
    STRIP,
    ComplianceShop,
    load_rules_into,
    make_compliance_shop,
    new_prescription,
)
from tests.support.rule_matrix import CASES, ORDINARY
from tools.testing.postgres import create_app_login, empty_database, postgres_server

SALES, COUNTERS = 500, 8
REGISTERS = ("schedule_h1", "schedule_x", "antibiotic")
PAGES = Path("showcase/out")
# Created when a pharmacist and the drugs office have looked at the registers; it says who, when and what they answered.
PEOPLE_FILE = Path("docs/compliance/registers-reviewed.md")
RECALL_LIMIT_SECONDS = 300
PHARMACIES, WITH_THE_BATCH = 6, 4
NODE_TIMEOUT_SECONDS = 120


def mark(value: str, is_right: bool) -> GridCell:
    """A green cell if the value is right, otherwise a red one."""
    return GridCell(value, "allowed" if is_right else "wrong")


# --- G1 ---------------------------------------------------------------------------------------------------------------------------


def current_rules() -> list[Rule]:
    """The rule table of this version."""
    return [
        rule_from_texts(row | {name: split_list(row[name]) for name in ("applies_to", "broken_if")})
        for row in read_curated()["compliance_rules"]
    ]


def check_matrix(runner: Runner) -> CheckResult:
    """Try every rule both ways and show the table."""
    record = CheckRecorder(
        "rules",
        "Every rule, broken and kept",
        "Each legal rule stops or warns exactly when it should, and names its paragraph.",
        "The cases in tests/support/rule_matrix.py were written by hand and compared with the official texts. They are not made from "
        "the rule table, so a changed rule shows up here. The counter's TypeScript is compared with 1,500 further sales.",
    )
    rules = {rule.key: rule for rule in current_rules()}
    rows: list[tuple[str, list[GridCell]]] = []
    for case in CASES:
        rule = rules.pop(case.key, None)
        if rule is None:
            record.problems.append(f"{case.key} is not in the rule table")
            continue
        classes = case.classes or (None,)
        answers = set()
        for prescription_class in classes:
            extra = {} if prescription_class is None else {"prescription_class": prescription_class}
            broken = decide([rule], ORDINARY | case.broken | extra, case.day)
            answers.add(worst(broken) if broken else "no answer")
        kept = "–"
        if not case.never_broken_alone:
            kept = worst(decide([rule], ORDINARY | case.kept, case.day))
        is_cited = rule.citation == case.citation
        if answers != {case.outcome} or kept not in ("allow", "–") or not is_cited:
            record.problems.append(f"{case.key}: {answers}, {kept}, citation right: {is_cited}")
        rows.append(
            (
                case.key,
                [
                    mark(", ".join(sorted(answers)), answers == {case.outcome}),
                    mark(kept, kept in ("allow", "–")),
                    mark(rule.citation, is_cited),
                ],
            )
        )
    record.problems += [f"{key} has no case" for key in rules]
    record.grid = Grid(["when broken", "when kept", "paragraph"], rows)
    record.numbers["Rules"] = str(len(rows))
    record.numbers["Blocking / warning"] = " / ".join(
        str(sum(case.outcome == outcome for case in CASES)) for outcome in (BLOCK, WARN)
    )
    run_tests(record, runner, ["tests/compliance"])
    done = record.run(
        runner, ["node", "--test", "desktop/src/compliance/compliance.test.ts"], NODE_TIMEOUT_SECONDS
    )
    record.expect_exit(done, 0, "the counter's tests")
    return record.finish()


# --- G2 ---------------------------------------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class IllegalSale:
    """A sale that must be refused, and the rule that must refuse it."""

    name: str
    medicine: dict[str, str]
    rule: str
    prescription: Prescription | None = None
    by_cashier: bool = False
    batch: dict[str, Any] = dataclasses.field(default_factory=dict)


CEFIXIME, TRAMADOL, KETAMINE = {"Cefixime": "200 mg"}, {"Tramadol": "50 mg"}, {"Ketamine": "50 mg"}
AMLODIPINE, AZITHROMYCIN = {"Amlodipine": "5 mg"}, {"Azithromycin": "500 mg"}
NIMESULIDE_MIX = {
    "Nimesulide": "100 mg",
    "Phenylephrine": "10 mg",
    "Chlorpheniramine": "2 mg",
    "Caffeine": "25 mg",
}


def illegal_sales() -> list[IllegalSale]:
    """The 20 attempts."""
    given = new_prescription
    return [
        IllegalSale("Antibiotic without prescription", AZITHROMYCIN, "prescription.reference"),
        IllegalSale("Cefixime without prescription", CEFIXIME, "prescription.reference"),
        IllegalSale("Tramadol without prescription", TRAMADOL, "prescription.reference"),
        IllegalSale("Blood pressure tablets without prescription", AMLODIPINE, "prescription.reference"),
        IllegalSale("Ketamine without prescription", KETAMINE, "prescription.reference"),
        IllegalSale("Prescription without a number", CEFIXIME, "prescription.reference", given(reference=None)),
        IllegalSale("Reference is only spaces", AZITHROMYCIN, "prescription.reference", given(reference="   ")),
        IllegalSale("No name of the doctor", CEFIXIME, "prescription.prescriber_name", given(prescriber_name=None)),
        IllegalSale("No address of the doctor", TRAMADOL, "prescription.prescriber_address", given(prescriber_address="")),
        IllegalSale("No registration number", CEFIXIME, "prescription.prescriber_registration", given(prescriber_registration=None)),
        IllegalSale("No name of the patient", TRAMADOL, "prescription.patient_name", given(patient_name=None)),
        IllegalSale("No address of the patient", AMLODIPINE, "prescription.patient_address", given(patient_address=None)),
        IllegalSale("Prescription without a date", AZITHROMYCIN, "prescription.date", given(prescribed_on=None)),
        IllegalSale("Cashier alone, no pharmacist", CEFIXIME, "prescription.pharmacist", given(), by_cashier=True),
        IllegalSale("Cashier alone, blood pressure tablets", AMLODIPINE, "prescription.pharmacist", given(), by_cashier=True),
        IllegalSale("Schedule X without keeping a copy", KETAMINE, "prescription.second_copy", given()),
        IllegalSale("Banned combination, even with prescription", NIMESULIDE_MIX, "ban.forbidden", given()),
        IllegalSale("Banned combination without prescription", NIMESULIDE_MIX, "ban.forbidden"),
        IllegalSale("Possibly banned, cashier alone", {"Nimesulide": "200 mg"}, "ban.needs_a_look", given(), by_cashier=True),
    ]  # fmt: skip


def what_is_written(shop: ComplianceShop) -> tuple[int, ...]:
    """Bills, sold units and register entries of this shop. They must be the same after a refused sale."""
    return tuple(
        int(shop.ask(f"SELECT count(*) FROM {table} WHERE {condition} AND shop_id = %s", shop.shop_id))
        for table, condition in (
            ("bills", "true"),
            ("stock_movements", "movement_type = 'sold'"),
            ("register_entries", "true"),
        )
    )


def refused_by(shop: ComplianceShop, *lines: WantedLine | UUID, **sale: Any) -> tuple[list[str], str]:
    """Try a sale. Returns the rules that stopped it and what the counter shows; nothing if it was sold."""
    try:
        shop.sell(*lines, **sale)
    except SaleBlockedError as refused:
        broken = [found for line in refused.lines for found in line.decisions if found.outcome == BLOCK]
        return refused.broken_rules(), f"{broken[0].reason} ({broken[0].citation})"
    return [], "SOLD"


def check_illegal_sales(shop: ComplianceShop) -> CheckResult:
    """Try all illegal sales, and one prescription twice."""
    record = CheckRecorder(
        "illegal",
        "20 illegal sales",
        "Every illegal sale is stopped, the counter says why, and nothing is written.",
        "Each sale goes through the same function as a sale at the counter. Afterwards bills, sold units and register entries are "
        "counted: they must not have changed.",
    )
    clock = time.monotonic()
    rows: list[tuple[str, list[GridCell]]] = []
    stopped = 0

    def note(name: str, wanted: str, attempt: Callable[[], tuple[list[str], str]]) -> None:
        nonlocal stopped
        before = what_is_written(shop)
        rules, shown = attempt()
        is_right = wanted in rules and what_is_written(shop) == before
        stopped += is_right
        if not is_right:
            record.problems.append(f"{name}: {rules}, wanted {wanted}")
        rows.append((name, [mark("stopped" if is_right else "WRONG", is_right), GridCell(shown)]))

    for sale in illegal_sales():
        product = shop.add_medicine(sale.medicine)
        shop.stock(product, **sale.batch)
        by = shop.cashier if sale.by_cashier else shop.on_duty
        note(
            sale.name,
            sale.rule,
            lambda product=product, sale=sale, by=by: refused_by(  # type: ignore[misc]
                shop, product, prescription=sale.prescription, by=by
            ),
        )
    used = new_prescription()
    product = shop.add_medicine(CEFIXIME)
    shop.stock(product)
    shop.sell(product, prescription=used)
    note(
        "The same prescription a second time",
        "prescription.used_up",
        lambda: refused_by(shop, product, prescription=used),
    )
    record.grid = Grid(["result", "shown at the counter (first reason)"], rows)
    record.numbers["Stopped"] = f"{stopped} of {len(rows)}"
    if len(rows) != 20:
        record.problems.append(f"{len(rows)} attempts instead of 20")
    record.seconds = time.monotonic() - clock
    return record.finish()


# --- G3 ---------------------------------------------------------------------------------------------------------------------------

# What is sold on the inspection day -> the registers in which it must stand, written down here by hand.
DAY_MEDICINES: dict[str, tuple[dict[str, str], tuple[str, ...]]] = {
    "Taxim-O 200": (CEFIXIME, ("schedule_h1", "antibiotic")),
    "Mox 500": ({"Amoxicillin": "500 mg"}, ("antibiotic",)),
    "Azee 500": (AZITHROMYCIN, ("antibiotic",)),
    "Tramazac 50": (TRAMADOL, ("schedule_h1",)),
    "Ketmin 50": (KETAMINE, ("schedule_x",)),
    "Amlong 5": (AMLODIPINE, ()),
    "Dolo 500": ({"Paracetamol": "500 mg"}, ()),
}
# The audit looks at every medicine that needs a prescription, also at those without a register of their own (Schedule H).
WITHOUT_PRESCRIPTION = "Dolo 500"


def india_day(moment: datetime) -> date:
    """The day in Kerala."""
    return (moment + timedelta(hours=5, minutes=30)).date()


def audit(shop: ComplianceShop, first: date, last: date) -> CompletenessReport:
    """The audit that an owner can start before an inspector comes."""
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        return check_completeness(connection, shop.shop_id, first, last)


def print_registers(shop: ComplianceShop, first: date, last: date) -> Counter[str]:
    """Write the registers as pages and count their lines."""
    lines: Counter[str] = Counter()
    PAGES.mkdir(parents=True, exist_ok=True)
    shop_header = ShopHeader("Example Medicals (invented)", "KL-EXAMPLE-20B-1", "MG Road 1, Punalur")
    for register in REGISTERS:
        with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
            rows = read_register(connection, shop.shop_id, register, first, last)
            received = (
                read_received(connection, shop.shop_id, first, last) if register == "schedule_x" else []
            )
        page = register_page(shop_header, register, rows, received, first, last)
        (PAGES / f"phase-6-register-{register}.html").write_text(page, encoding="utf-8")
        lines[register] = len(rows)
    return lines


def check_inspection_day(shop: ComplianceShop, runner: Runner) -> CheckResult:
    """Sell all day from several counters, then audit."""
    record = CheckRecorder(
        "inspection",
        "A day before the inspector comes",
        f"After {SALES} sales every antibiotic, Schedule H1 and Schedule X line stands in its register, complete and without gaps.",
        f"{COUNTERS} counters sell at once. How many lines each register must have is counted here while selling, independently of "
        "the registers. Then the audit runs. Its own tests remove or change entries and check that it finds each gap.",
    )
    clock = time.monotonic()
    first = india_day(datetime.now(UTC))
    products = {}
    for name, (strengths, _) in DAY_MEDICINES.items():
        products[name] = shop.add_medicine(strengths, name)
        shop.stock(products[name], SALES * 3 * STRIP)
    chance = random.Random(6)
    baskets = [chance.sample(sorted(products), chance.randint(1, 3)) for _ in range(SALES)]
    already = audit(shop, first, first)  # what the 20 attempts before left behind: one legal sale
    before = print_registers(shop, first, first)

    def sell(number: int) -> None:
        lines = [WantedLine(products[name], STRIP) for name in baskets[number]]
        prescription = new_prescription(patient_name=f"Patient {number + 1}", copy_kept=True)
        shop.sell(*lines, prescription=prescription)

    with ThreadPoolExecutor(COUNTERS) as counters:
        list(counters.map(sell, range(SALES)))
    last = india_day(datetime.now(UTC))
    report, printed = audit(shop, first, last), print_registers(shop, first, last)
    sold = Counter(name for basket in baskets for name in basket)
    rows = []
    for register in REGISTERS:
        wanted = before[register] + sum(
            sold[name] for name, (_, registers) in DAY_MEDICINES.items() if register in registers
        )
        is_right = printed[register] == wanted
        rows.append((register, [GridCell(str(wanted)), mark(str(printed[register]), is_right)]))
        if not is_right:
            record.problems.append(f"{register}: {printed[register]} lines instead of {wanted}")
    wanted_lines = already.lines_checked + sum(sold.values()) - sold[WITHOUT_PRESCRIPTION]
    rows.append(
        (
            "lines the audit looked at",
            [
                GridCell(str(wanted_lines)),
                mark(str(report.lines_checked), report.lines_checked == wanted_lines),
            ],
        )
    )
    rows.append(("gaps", [GridCell("0"), mark(str(len(report.problems)), not report.problems)]))
    if report.lines_checked != wanted_lines or report.problems:
        record.problems.append(f"audit: {report.lines_checked} lines, {report.problems[:3]}")
    record.grid = Grid(["must be", "is"], rows)
    record.numbers["Sales"] = f"{SALES} ({sum(sold.values())} lines)"
    record.numbers["Gaps found by the audit"] = str(len(report.problems))
    reviewed = "yes" if PEOPLE_FILE.exists() else "NOT YET"
    record.numbers["Registers read by a pharmacist and accepted by the drugs office"] = reviewed
    record.seconds = time.monotonic() - clock
    run_tests(record, runner, ["tests/integration/test_registers.py"])
    return record.finish()


# --- G4 ---------------------------------------------------------------------------------------------------------------------------


def recalled_units_sold(shops: list[ComplianceShop], batches: list[UUID]) -> int:
    """Units of the recalled batches that were sold, all shops together."""
    return int(
        shops[0].ask(
            "SELECT coalesce(-sum(quantity), 0) FROM stock_movements WHERE movement_type = 'sold' AND batch_id = ANY(%s)",
            batches,
        )
    )


def try_to_sell(shop: ComplianceShop, product: UUID, batch: UUID) -> str:
    """Try it like a counter does, and then by choosing the batch by hand."""
    results = []
    for line in (
        WantedLine(product, STRIP),
        WantedLine(product, STRIP, batch_id=batch, override_reason="asked for this batch"),
    ):
        try:
            shop.sell(line)
            results.append("SOLD")
        except (SaleBlockedError, BatchChoiceError):
            results.append("refused")
    return ", ".join(results)


def check_recall(shops: list[ComplianceShop], runner: Runner) -> CheckResult:
    """Publish one alert and look at all shops."""
    record = CheckRecorder(
        "recall",
        "A recall reaches the right shelves",
        "Every shop with the recalled batch has it frozen within five minutes, and not one unit is sold afterwards.",
        f"{len(shops)} pharmacies have the same medicine; {WITH_THE_BATCH} of them have the bad batch, the others a good one. All have sold "
        "it before. Then the alert is imported once, and every shop tries to sell it in two ways.",
    )
    clock = time.monotonic()
    number = "KX" + uuid.uuid4().hex[:6].upper().translate(str.maketrans("01", "79")) + "7"
    product = shops[0].add_medicine({"Paracetamol": "650 mg"}, "Feverex 650")
    expiry = date(2028, 5, 31)
    batches = [
        shop.stock(
            product, batch_number=number if place < WITH_THE_BATCH else f"GOOD{place}77", expires_on=expiry
        )
        for place, shop in enumerate(shops)
    ]
    bad = batches[:WITH_THE_BATCH]
    for shop in shops:
        shop.sell(product)
    before = recalled_units_sold(shops, bad)
    alert = Alert("cdsco", "nsq", "Paracetamol Tablets IP 650 mg", number, None, None, expiry, "fails Dissolution",
                  f"showcase {number}", None, india_day(datetime.now(UTC)))  # fmt: skip
    published = time.monotonic()
    with psycopg.connect(shops[0].billing.admin_url) as admin:
        import_alerts(admin, [alert])
    with connect_as_app(shops[0].billing.app_url) as connection:
        states = []
        for shop, batch in zip(shops, batches, strict=True):
            with shop.work(connection):
                row = connection.execute("SELECT state FROM batch_recall(%s)", (batch,)).fetchone()
                states.append("not affected" if row is None else str(row[0]))
    seconds = time.monotonic() - published
    rows = []
    for place, (shop, batch, state) in enumerate(zip(shops, batches, states, strict=True)):
        has_it = place < WITH_THE_BATCH
        result = try_to_sell(shop, product, batch)
        wanted_state = "frozen" if has_it else "not affected"
        wanted_result = "refused, refused" if has_it else "SOLD, SOLD"
        is_right = (state, result) == (wanted_state, wanted_result)
        if not is_right:
            record.problems.append(f"pharmacy {place + 1}: {state}, {result}")
        rows.append(
            (
                f"Pharmacy {place + 1}: {'bad' if has_it else 'good'} batch",
                [mark(state, state == wanted_state), mark(result, result == wanted_result)],
            )
        )
    sold = recalled_units_sold(shops, bad) - before
    if sold or seconds > RECALL_LIMIT_SECONDS:
        record.problems.append(f"{sold} recalled units sold, frozen after {seconds:.0f} s")
    record.grid = Grid(["after the alert", "two attempts to sell"], rows)
    record.numbers["Frozen after the import"] = f"{seconds:.1f} s (limit {RECALL_LIMIT_SECONDS} s)"
    record.numbers["Recalled units sold afterwards"] = str(sold)
    record.numbers["Automatic download from CDSCO"] = "NOT YET (the monthly lists are imported as files)"
    record.seconds = time.monotonic() - clock
    run_tests(record, runner, ["tests/recalls", "tests/integration/test_recalls.py"])
    return record.finish()


# --- G5 ---------------------------------------------------------------------------------------------------------------------------


def check_codes(shop: ComplianceShop) -> CheckResult:
    """Scan a genuine pack, three false ones and a damaged code."""
    record = CheckRecorder(
        "codes",
        "Scanning the code on the pack",
        "A code that does not fit the invoice is flagged at the counter; a genuine pack passes without a word.",
        "The packs are sold through the normal function, with the text that a scanner delivers. A mismatch warns: the law does not "
        "forbid the sale, and a perfect copy of a genuine code cannot be noticed without the maker (ADR-010).",
    )
    clock = time.monotonic()
    product = shop.add_medicine({"Paracetamol": "500 mg"}, "Calpol 500")
    shop.stock(product, batch_number="CP2604", expires_on=date(2028, 8, 31))
    scans = [
        ("Genuine pack, GS1 code", "0108901234567894172808311" + "0CP2604", None),
        ("Genuine pack, text code", "Brand Name: Calpol 500\nBatch No: CP2604\nExpiry: 08/2028", None),
        ("False batch number", "01089012345678941728083110ZZ9999", "pack_code.mismatch"),
        ("Later expiry printed over", "Batch No: CP2604\nExpiry: 08/2030", "pack_code.mismatch"),
        ("Code of another medicine", "Brand Name: Azithral 500\nBatch No: CP2604\nExpiry: 08/2028", "pack_code.mismatch"),
        ("Damaged code", "0108901234", "pack_code.unreadable"),
    ]  # fmt: skip
    rows = []
    for name, code, wanted in scans:
        bill = shop.sell(WantedLine(product, STRIP, scanned_code=code))
        with psycopg.connect(shop.billing.admin_url) as admin:
            found = admin.execute(
                "SELECT rule_key, detail FROM bill_findings WHERE bill_id = %s AND outcome = 'warn' AND rule_key LIKE 'pack_code%%'",
                (bill.bill_id,),
            ).fetchall()
        flags = {str(key): detail for key, detail in found}
        is_right = set(flags) == ({wanted} if wanted else set())
        if not is_right:
            record.problems.append(f"{name}: {flags}")
        shown = "; ".join(f"{key} {detail or ''}".strip() for key, detail in flags.items()) or "no remark"
        rows.append((name, [mark(shown, is_right)]))
    record.grid = Grid(["shown and stored with the bill"], rows)
    record.numbers["Scans judged rightly"] = f"{len(scans) - len(record.problems)} of {len(scans)}"
    record.seconds = time.monotonic() - clock
    return record.finish()


# Which check decides each gate; the claims are the exit-gate sentences of the plan.
GATES = [
    ("G1", "rules", "Rule coverage: block, warn and allow tried for every rule, citations checked"),
    ("G2", "illegal", "20 illegal sales are stopped with reasons, and nothing is written"),
    (
        "G3",
        "inspection",
        "Inspection day: every antibiotic, H1 and X line of 500 sales is complete in its register",
    ),
    (
        "G4",
        "recall",
        "Recall: frozen in every affected shop within 5 minutes, no recalled unit sold afterwards",
    ),
    ("G5", "codes", "False and damaged pack codes are flagged at the counter"),
]


def compute_phase6_gates(checks: list[CheckResult]) -> list[Gate]:
    """Turn the check results into gates."""
    return compute_gates(GATES, checks)


def run_phase6(repo_root: Path, make_runner: RunnerFactory = SubprocessRunner) -> Report:
    """Run every Phase 6 check live and return the report. It passes only if all gates pass.

    Side effects:
        Starts PostgreSQL in Docker and removes it at the end. Writes the printed registers next to the page.
    """
    clock = time.monotonic()
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    runner = make_runner(repo_root)
    facts = collect_facts(runner, started)
    checks = [check_matrix(runner)]
    with postgres_server() as server_url, empty_database(server_url) as admin_url:
        upgrade(admin_url)
        app_url = create_app_login(admin_url)
        load_rules_into(admin_url)
        shops = [make_compliance_shop(admin_url, app_url) for _ in range(PHARMACIES)]
        checks.append(check_illegal_sales(shops[0]))
        checks.append(check_inspection_day(shops[0], runner))
        checks.append(check_recall(shops, runner))
        checks.append(check_codes(shops[0]))
    add_ci_link(checks)
    gates = compute_phase6_gates(checks)
    passed = all(gate.passed for gate in gates)
    return Report(facts, checks, gates, passed, started, time.monotonic() - clock, phase=6)
