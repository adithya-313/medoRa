"""Phase 4 showcase: prove, live, that every fact has a source and that messy names find their product.

    G1  provenance   the official lists are downloaded and loaded; no row may be without a document
    G2  names        messy entries are searched live; the measured accuracy must reach the limit set before
    G3  bans         a combination banned in June 2026 goes from the file to the flag, and laws start on their day
    G4  snapshots    the same input gives the same fingerprint, and the difference report names what changed

It needs internet for the official lists. If a site cannot be reached, the page says so and goes on with the hand-checked
facts. Needs Docker for PostgreSQL, or MEDORA_TEST_POSTGRES_URL (see tools/testing/postgres.py).
"""

from __future__ import annotations

import copy
import json
import tempfile
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx
import psycopg

from bench.adr007.name_benchmark import RESULTS_PATH, made_up_products, read_entries
from bench.adr007.write_adr import failed_limits
from cloud.catalogue.matching import ProductMatcher
from cloud.database.connection import Connection
from cloud.database.migrate import upgrade
from data.master.__main__ import NATIONAL_LIST, PRICE_LIST, build, download
from data.master.difference import report as describe_differences
from data.master.loader import load_tables
from data.master.snapshot import write_snapshot
from data.master.tables import SHAPES, Tables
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
from tests.support.master_world import add_medicine, class_on, flags_on
from tools.testing.postgres import empty_database, fetch_value, postgres_server

# From docs/phase0/data-provenance: v1's only list of Indian products, and how many of its rows had a usable source.
V1_PRODUCT_ROWS = 253_973
V1_ROWS_WITH_SOURCE = 0
BAN_TESTS = [
    f"tests/integration/test_master_data.py::{name}"
    for name in (
        "test_a_banned_combination_of_june_2026_is_flagged",
        "test_each_ban_flags_its_own_combination",
        "test_the_january_2027_alcohol_rule",
        "test_a_sale_needs_a_pharmacist_from_the_first_minute_of_the_rule_in_india",
    )
]
MESSY_EXAMPLES = [
    ("PAN-40", "Pan 40 Tablet"),
    ("pan40 tab 15's", "Pan 40 Tablet"),
    ("augmentine 625 tab", "Augmentin 625 Duo Tablet"),
    ("augmentin", None),
    ("telmah 40", "Telma H 40 Tablet"),
    ("glycomet", None),
    ("thyronorm 50 mcg 120s", "Thyronorm 50 Tablet"),
    ("CALPOL SUSP 250", "Calpol 250 Suspension"),
    ("volini tube 30gm", "Volini Gel 30 g"),
    ("volini gel", None),
    ("wisper ultra xl", "Whisper Ultra Clean XL 15 Pads"),
    ("detol 125ml", "Dettol Antiseptic Liquid 125 ml"),
    ("accu check active strips 50", "Accu-Chek Active Strips 50"),
]


def official_tables() -> tuple[Tables, str]:
    """Build a snapshot with the official lists, or without them if a site cannot be reached.

    Returns:
        The tables, and one sentence about the download.
    """
    try:
        with tempfile.TemporaryDirectory() as folder:
            prices = download(PRICE_LIST, Path(folder))
            national_list = download(NATIONAL_LIST, Path(folder))
            return build(prices, national_list, None), "downloaded for this page"
    except httpx.HTTPError as error:
        return build(
            None, None, None
        ), f"NOT REACHABLE now ({type(error).__name__}); only hand-checked facts below"


def check_provenance(
    connection: Connection, tables: Tables, download_note: str, runner: Runner
) -> CheckResult:
    """Load the snapshot and look for rows without a source, in the database."""
    record = CheckRecorder(
        "provenance",
        "Where every fact comes from",
        "Every row in the catalogue leads to a document with address, edition and dates, and to its licence.",
        "The table counts the rows per source in the database. v1 is shown for comparison: its list had 253,973 products, "
        "but Phase 0 found no usable source for any of them. The government's list of medicine brands is loaded from "
        "the owner's file and not here, because its licence allows sharing only within India and this page is public.",
    )
    clock = time.monotonic()
    load_tables(connection, tables, "showcase")
    fact_tables = [table for table, shape in SHAPES.items() if shape.has_document]
    counts: Counter[str] = Counter()
    orphans = 0
    for table in fact_tables:
        rows = connection.execute(
            f"SELECT source.title, count(*) FROM {table} fact "
            "LEFT JOIN source_documents document ON document.document_key = fact.document_key "
            "LEFT JOIN catalogue_sources source ON source.source_key = document.source_key GROUP BY 1"
        ).fetchall()
        for title, number in rows:
            if title is None:
                orphans += number
            else:
                counts[title] += number
    total = sum(counts.values())
    grid_rows = [
        (title, [GridCell(f"{number:,}", "allowed"), GridCell("█" * max(1, round(40 * number / total)))])
        for title, number in counts.most_common()
    ]
    grid_rows.append(
        ("v1: products in its list", [GridCell(f"{V1_PRODUCT_ROWS:,}"), GridCell("no usable source")])
    )
    grid_rows.append(("v1: rows with a source", [GridCell(str(V1_ROWS_WITH_SOURCE), "denied"), GridCell("")]))
    grid_rows.append(
        ("medoRa: medicine brands", [GridCell("not on this page"), GridCell("read from the owner's file")])
    )
    record.grid = Grid(["rows", "share"], grid_rows)
    if orphans:
        record.problems.append(f"{orphans} rows without a source")
    record.numbers["Rows without a source"] = str(orphans)
    record.numbers["Rows with a source"] = f"{total:,}"
    record.numbers["Official lists"] = download_note
    for table in (
        "price_ceilings",
        "essential_medicines",
        "salts",
        "schedule_rules",
        "banned_combinations",
        "gst_rates",
    ):
        record.numbers[table.replace("_", " ")] = (
            f"{fetch_value(connection, f'SELECT count(*) FROM {table}'):,}"
        )
    record.seconds = time.monotonic() - clock
    run_tests(record, runner, ["tests/integration/test_master_data.py"])
    return record.finish()


def check_names(runner: Runner) -> CheckResult:
    """Search messy names live and compare the measured accuracy with its limits."""
    record = CheckRecorder(
        "names",
        "Messy names find their product",
        "Medicines and wellness items are found despite typing errors; unclear names lead to a question.",
        "Each line is searched now in a catalogue of about 2,600 names. The accuracy below was measured on 1,000 entries "
        "against limits that were committed before (ADR-007). The entries were written by the engineer, not collected in a "
        "shop, so real ones will be harder.",
    )
    clock = time.monotonic()
    matcher = ProductMatcher([(name, name) for name in read_entries()[1] + made_up_products()])
    rows: list[tuple[str, list[GridCell]]] = []
    for text, expected in MESSY_EXAMPLES:
        result = matcher.search(text)
        found = result.candidates[0].name
        is_right = not result.is_sure if expected is None else found == expected
        if not is_right:
            record.problems.append(f"{text!r}: {found}")
        answer = "asks: " + ", ".join(candidate.name for candidate in result.candidates[:3])
        rows.append((text, [GridCell(found if expected else answer, "allowed" if is_right else "wrong")]))
    record.grid = Grid(["answer"], rows)
    measured = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))["tfidf_final"]
    for limit in failed_limits(measured):
        record.problems.append(f"misses the limit: {limit}")
    record.numbers["First answer right"] = f"{measured['all']['top1']}% (limit 93%)"
    record.numbers["Among the first five"] = f"{measured['all']['top5']}% (limit 98%)"
    record.numbers["Sure and wrong"] = f"{measured['all']['sure_and_wrong']}% (limit 0.5%)"
    record.seconds = time.monotonic() - clock
    run_tests(record, runner, ["tests/cloud/test_product_matching.py"])
    return record.finish()


def check_bans(connection: Connection, runner: Runner) -> CheckResult:
    """Ask for the flags of four products on days before and after a rule starts."""
    record = CheckRecorder(
        "bans",
        "Bans and schedules start on their day",
        "A combination banned in June 2026 is flagged, and new laws apply from their first day without a new program.",
        "Four products are created in the database and asked about on the last day before a rule and on its first day. The "
        "rules are the lines of data/master/curated.",
    )
    clock = time.monotonic()
    banned = add_medicine(connection, "Demo ban", {"Gliclazide": "80 mg", "Chromium picolinate": "200 mcg"})
    pregabalin = add_medicine(connection, "Demo pregabalin", {"Pregabalin": "75 mg"})
    antibiotic = add_medicine(connection, "Demo antibiotic", {"Amoxicillin": "500 mg"}, dosage_form="capsule")
    tonic = add_medicine(
        connection,
        "Demo tonic",
        {},
        dosage_form="oral_liquid",
        alcohol_percent=40,
        base_unit="ml",
        units_per_pack=100,
    )
    questions = [
        ("Gliclazide + Chromium picolinate: banned?", banned, "banned", "2026-06-14", "2026-06-15"),
        ("Pregabalin: Schedule H1?", pregabalin, "schedule_h1", "2026-11-15", "2026-11-16"),
        ("Tonic with 40% alcohol, 100 ml: Schedule H1?", tonic, "schedule_h1", "2027-01-08", "2027-01-09"),
        ("Amoxicillin: code on the pack (H2)?", antibiotic, "qr_code", "2028-06-30", "2028-07-01"),
    ]
    rows: list[tuple[str, list[GridCell]]] = []
    for question, product, flag, day_before, first_day in questions:
        before, after = (
            flag in flags_on(connection, product, day_before),
            flag in flags_on(connection, product, first_day),
        )
        if before or not after:
            record.problems.append(question)
        rows.append(
            (
                question,
                [
                    GridCell(f"{day_before}: {'yes' if before else 'no'}", "wrong" if before else "denied"),
                    GridCell(f"{first_day}: {'yes' if after else 'no'}", "allowed" if after else "wrong"),
                ],
            )
        )
    record.grid = Grid(["day before", "first day"], rows)
    record.numbers["Ban found"] = str(flags_on(connection, banned, "2026-12-27").get("banned"))
    record.numbers["Schedule of the tonic on 9 January 2027"] = class_on(connection, tonic, "2027-01-09")
    record.seconds = time.monotonic() - clock
    run_tests(record, runner, BAN_TESTS)
    return record.finish()


def before_the_june_ban(tables: Tables) -> Tables:
    """The same facts without what came in June 2026, and with one older price, for showing a difference report."""
    earlier = copy.deepcopy(tables)
    earlier["banned_combinations"] = [
        row for row in earlier["banned_combinations"] if row["document_key"] != "fdc-ban-2026"
    ]
    earlier["schedule_rules"] = [
        row for row in earlier["schedule_rules"] if row["document_key"] != "h1-alcohol-2026"
    ]
    if earlier["price_ceilings"]:
        earlier["price_ceilings"][0]["price_paise"] = str(
            int(earlier["price_ceilings"][0]["price_paise"]) - 1
        )
    return earlier


def check_snapshots(tables: Tables, runner: Runner) -> CheckResult:
    """Write the same facts twice, in different order, and compare; then show a difference report."""
    record = CheckRecorder(
        "snapshots",
        "Snapshots and what changed",
        "The same input always gives the same fingerprint, and a report names every new ban, rule and price.",
        "The facts are written twice, the second time in reverse order. Below is the report between a snapshot from before "
        "the June 2026 ban (made for this page by removing those rows) and today's.",
    )
    clock = time.monotonic()
    reversed_tables = {table: list(reversed(rows)) for table, rows in tables.items()}
    with tempfile.TemporaryDirectory() as folder:
        first = write_snapshot(tables, Path(folder) / "first")
        second = write_snapshot(reversed_tables, Path(folder) / "second")
    if first != second:
        record.problems.append("two fingerprints for the same facts")
    record.numbers["First build"] = first.sha256[:16]
    record.numbers["Second build"] = second.sha256[:16]
    record.output_parts.append(describe_differences(before_the_june_ban(tables), tables))
    record.seconds = time.monotonic() - clock
    run_tests(record, runner, ["tests/data/test_master_quality.py", "tests/data/test_official_lists.py"])
    return record.finish()


# Which check decides each gate; the claims are the exit-gate sentences of the plan.
GATES = [
    ("G1", "provenance", "Zero production rows without provenance"),
    ("G2", "names", "Matcher top-1 accuracy meets the threshold set before the run"),
    ("G3", "bans", "A banned FDC from the June 2026 list is flagged end to end"),
    ("G4", "snapshots", "Same inputs give identical snapshot hashes"),
]


def compute_phase4_gates(checks: list[CheckResult]) -> list[Gate]:
    """Turn the check results into gates. A check that did not run is NOT RUN, which is not a pass."""
    by_id = {check.check_id: check for check in checks}
    gates: list[Gate] = []
    for gate_id, check_id, claim in GATES:
        check = by_id.get(check_id)
        if check is None:
            gates.append(Gate(gate_id, claim, False, NOT_RUN, "the check did not run"))
            continue
        numbers = "; ".join(f"{name}: {value}" for name, value in check.numbers.items())
        gates.append(
            Gate(gate_id, claim, check.status == PASS, check.status, "; ".join(check.notes) or numbers)
        )
    return gates


def run_phase4(repo_root: Path, make_runner: RunnerFactory = SubprocessRunner) -> Report:
    """Run every Phase 4 check live and return the report. It passes only if all gates pass.

    Side effects:
        Downloads two official lists into a temporary folder, starts PostgreSQL, and removes both at the end.
    """
    clock = time.monotonic()
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    runner = make_runner(repo_root)
    facts = collect_facts(runner, started)
    tables, download_note = official_tables()
    with postgres_server() as server_url, empty_database(server_url) as admin_url:
        upgrade(admin_url)
        with psycopg.connect(admin_url) as connection:
            checks = [
                check_provenance(connection, tables, download_note, runner),
                check_names(runner),
                check_bans(connection, runner),
                check_snapshots(tables, runner),
            ]
    add_ci_link(checks)
    gates = compute_phase4_gates(checks)
    passed = all(gate.passed for gate in gates)
    return Report(facts, checks, gates, passed, started, time.monotonic() - clock, phase=4)
