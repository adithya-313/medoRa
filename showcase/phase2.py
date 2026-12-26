"""Phase 2 showcase: prove, live, that the store's records can be trusted.

    G1  migrations up, down, up       must leave exactly the same database
    G2  stock from the ledger         must equal an independent calculation
    G3  damaged audit logs            must all be found, and the damaged entry must be named
    G4  one pharmacy                  must see nothing of another one, through the API and with raw SQL

It starts an empty PostgreSQL server, builds the database from nothing, and loads a simulated year of three
stores. Everything is checked on that data, and each gate also runs the tests that belong to it.

Needs Docker. Without it, set MEDORA_TEST_POSTGRES_URL (see tools/testing/postgres.py).
"""

from __future__ import annotations

import dataclasses
import random
import re
import sys
import time
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import psycopg

from cloud.audit.chain import AuditEntry
from cloud.audit.log import AuditFilter, read_page, verify_tenant_chain
from cloud.database.connection import ActingAs, Connection, connect_as_app, tenant_transaction
from cloud.database.migrate import downgrade, upgrade
from cloud.database.schema_snapshot import take_snapshot
from cloud.stock.ledger import current_stock
from data.synthetic.generator import Dataset, SyntheticConfig, generate
from data.synthetic.loader import load
from showcase.phase0 import (
    NOT_RUN,
    PASS,
    CheckResult,
    Gate,
    Report,
    Runner,
    SubprocessRunner,
    collect_facts,
)
from showcase.phase1 import CheckRecorder, RunnerFactory, add_ci_link
from tools.testing.postgres import create_app_login, empty_database, fetch_value, postgres_server
from tools.testing.tampering import TAMPERING_KINDS, tamper

TEST_TIMEOUT_SECONDS = 600
ATTACKS_PER_KIND = 25
# Since Phase 3 the database also asks for a role. The owner is the one who may see all of the tables below.
OWNER = ActingAs("owner")

# Every table that belongs to a tenant, and the column that says to whom.
TENANT_TABLES = {
    "tenants": "tenant_id",
    "shops": "tenant_id",
    "suppliers": "tenant_id",
    "batches": "tenant_id",
    "device_units": "tenant_id",
    "stock_movements": "tenant_id",
    "audit_log": "tenant_id",
    "audit_chain_heads": "tenant_id",
    "current_stock": "tenant_id",
}


@dataclasses.dataclass
class DemoDatabase:
    """The database all checks look at.

    Attributes:
        runner: Runs commands in the repository folder.
        server_url: The PostgreSQL server, for checks that need a database of their own.
        admin_url: The demo database with an administrator account.
        app_url: The same database with the low-privilege account the API uses.
        dataset: What was loaded.
    """

    runner: Runner
    server_url: str
    admin_url: str
    app_url: str
    dataset: Dataset

    def tenant_ids(self) -> list[UUID]:
        """Return the pharmacies of the demo, in a fixed order."""
        return list(dict.fromkeys(shop.tenant_id for shop in self.dataset.shops))


def run_tests(record: CheckRecorder, runner: Runner, selection: list[str]) -> str:
    """Run some of the project's own tests and record a problem unless at least one ran and all passed.

    A test run in which nothing was selected or everything was skipped proves nothing, so it does not count.

    Returns:
        The output of pytest.
    """
    command = [sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", *selection]
    result = record.run(runner, command, TEST_TIMEOUT_SECONDS)
    passed = re.search(r"(\d+) passed", result.output)
    if record.expect_exit(result, 0, "the tests of this gate"):
        if passed is None or re.search(r"\d+ (skipped|xfailed|deselected)", result.output):
            record.problems.append("not every selected test really ran")
        else:
            record.numbers["Tests passed"] = passed.group(1)
    return result.output


def check_build_from_zero(admin_url: str) -> tuple[CheckResult, Dataset]:
    """Create all tables in an empty database and load the simulated stores."""
    record = CheckRecorder(
        "build",
        "Build the database from nothing",
        "The migrations alone create every table, and the simulated stores fit all rules of the schema.",
        "An empty database is migrated. Then a simulated year with a fixed starting number is loaded, and the rows "
        "in the database are counted and compared with what was generated.",
    )
    clock = time.monotonic()
    with psycopg.connect(admin_url) as admin:
        tables = "SELECT count(*) FROM pg_tables WHERE schemaname = 'public'"
        if fetch_value(admin, tables) != 0:
            record.problems.append("the database was not empty at the start")
    upgrade(admin_url)
    dataset = generate(SyntheticConfig())
    with psycopg.connect(admin_url, autocommit=True) as admin:
        load(admin, dataset)
        record.numbers["PostgreSQL"] = str(fetch_value(admin, "SHOW server_version"))
        stored = fetch_value(admin, "SELECT count(*) FROM stock_movements")
        types = admin.execute(
            "SELECT p.product_type, count(*) FROM stock_movements JOIN products p USING (product_id) "
            "WHERE movement_type = 'sold' GROUP BY 1 ORDER BY 1"
        ).fetchall()
        all_types = fetch_value(admin, "SELECT count(DISTINCT product_type) FROM products")
        record.numbers["Audit entries"] = str(fetch_value(admin, "SELECT count(*) FROM audit_log"))
    if stored != len(dataset.movements):
        record.problems.append(f"{len(dataset.movements)} movements generated, but {stored} stored")
    if len(types) != all_types:
        record.problems.append(f"only {len(types)} of {all_types} product types were sold")
    record.numbers["Stock movements"] = f"{stored:,}"
    record.numbers["Product types sold"] = f"{len(types)} of {all_types}"
    record.output_parts.append("Sold items by product type:")
    for product_type, count in types:
        record.output_parts.append(f"  {product_type:16} {count:>7,}")
    record.output_parts.append(f"Fingerprint of the generated data: {dataset.fingerprint()}")
    record.seconds = time.monotonic() - clock
    return record.finish(), dataset


def check_migrations(demo: DemoDatabase) -> CheckResult:
    """Apply, undo and apply all migrations again in a second database and compare the structure."""
    record = CheckRecorder(
        "migrations",
        "Migrations up, down, up",
        "Undoing all migrations and applying them again leaves an identical database structure.",
        "Tables, columns, rules, indexes, functions, triggers, access rights and comments are written down as text "
        "after the first and after the second time and compared line by line.",
    )
    with empty_database(demo.server_url) as url:
        upgrade(url)
        with psycopg.connect(url) as connection:
            first = take_snapshot(connection)
        downgrade(url)
        with psycopg.connect(url) as connection:
            leftovers = take_snapshot(connection)
        upgrade(url)
        with psycopg.connect(url) as connection:
            second = take_snapshot(connection)
    if not first:
        record.problems.append("the description of the structure is empty")
    if leftovers == first:
        record.problems.append("undoing the migrations changed nothing")
    differences = sorted(set(first) ^ set(second))
    if first != second:
        record.problems.append(f"{len(differences)} lines differ, for example {differences[:2]}")
    record.numbers["Facts compared"] = str(len(first))
    record.numbers["Differences"] = str(len(differences))
    run_tests(record, demo.runner, ["tests/integration/test_migrations.py"])
    return record.finish()


def calculate_expected_stock(dataset: Dataset) -> Counter[tuple[UUID, UUID]]:
    """Add up the generated movements in plain Python, without the database."""
    stock: Counter[tuple[UUID, UUID]] = Counter()
    for _, movement in dataset.movements:
        stock[(movement.shop_id, movement.batch_id)] += movement.quantity
    return stock


def check_stock(demo: DemoDatabase) -> CheckResult:
    """Rebuild today's stock from the ledger and compare it with a calculation outside the database."""
    record = CheckRecorder(
        "stock",
        "Stock is rebuilt from the ledger",
        "Current stock is nothing but the sum of all movements, for any sequence of movements.",
        "The database's stock list is compared with a separate addition in Python over the whole simulated year. "
        "Then a property test invents random sequences of deliveries, sales, returns, corrections and transfers.",
    )
    clock = time.monotonic()
    actual: dict[tuple[UUID, UUID], int] = {}
    with connect_as_app(demo.app_url) as app:
        for shop in demo.dataset.shops:
            with tenant_transaction(app, shop.tenant_id, acting_as=OWNER):
                for level in current_stock(app, shop.shop_id):
                    actual[(shop.shop_id, level.batch_id)] = level.quantity
    expected = {key: quantity for key, quantity in calculate_expected_stock(demo.dataset).items() if quantity}
    wrong = [key for key in expected.keys() | actual.keys() if expected.get(key) != actual.get(key)]
    record.seconds = time.monotonic() - clock
    if not expected:
        record.problems.append("there was no stock to compare")
    if wrong:
        record.problems.append(f"{len(wrong)} batches have the wrong stock, for example {wrong[0]}")
    record.numbers["Batches in stock compared"] = str(len(expected))
    record.numbers["Wrong"] = str(len(wrong))
    selection = ["tests/integration/test_stock_ledger.py", "--hypothesis-show-statistics"]
    output = run_tests(record, demo.runner, selection)
    examples = re.search(r"(\d+) passing, 0 failing", output)
    if examples is None or int(examples.group(1)) == 0:
        record.problems.append("the property test did not report its random sequences")
    else:
        record.numbers["Random sequences"] = examples.group(1)
    return record.finish()


def read_entry(connection: Connection, sequence: int) -> AuditEntry:
    """Read one audit entry of the current tenant."""
    return read_page(connection, AuditFilter(), sequence + 1, limit=1)[0]


def show_one_attack(record: CheckRecorder, admin: Connection, tenant_id: UUID, chain_length: int) -> None:
    """Edit one entry chosen by real chance, show it before and after, and show what the verifier says."""
    chooser = random.SystemRandom()
    with tenant_transaction(admin, tenant_id, frozen_view=True), admin.transaction(force_rollback=True):
        target = chooser.randint(1, chain_length)
        before = read_entry(admin, target)
        admin.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
        admin.execute(
            "UPDATE audit_log SET actor = 'somebody else' WHERE tenant_id = %s AND sequence = %s",
            (tenant_id, target),
        )
        after = read_entry(admin, target)
        report = verify_tenant_chain(admin, tenant_id)
    record.output_parts += [
        f"Random entry {target} of {chain_length}: action {before.action!r}, details {before.details}",
        f"  before: actor {before.actor!r}",
        f"  after:  actor {after.actor!r}",
        f"  verifier: intact={report.is_intact}, broken at entry {report.broken_at}: {report.problem}",
    ]
    if report.is_intact or report.broken_at != target:
        record.problems.append(f"entry {target} was edited, but the verifier said {report}")


def check_tampering(demo: DemoDatabase) -> CheckResult:
    """Damage a real audit log in every known way, many times, and require the verifier to find each one."""
    record = CheckRecorder(
        "tampering",
        "Tampering with the audit log is found",
        "Every edited, deleted or reordered audit entry is detected, and the report names the right entry.",
        "One random entry of the simulated store is edited and shown below. Then every kind of tampering is "
        "repeated at random places. Each attack is undone, and at the end the log must be intact again.",
    )
    clock = time.monotonic()
    tenant_id = demo.tenant_ids()[0]
    found = 0
    attacks = 0
    with psycopg.connect(demo.admin_url, autocommit=True) as admin:
        with tenant_transaction(admin, tenant_id, frozen_view=True):
            untouched = verify_tenant_chain(admin, tenant_id)
        if not untouched.is_intact:
            record.problems.append(f"the log was damaged before the test: {untouched.problem}")
        chain_length = untouched.entries_checked
        show_one_attack(record, admin, tenant_id, chain_length)
        for kind in TAMPERING_KINDS:
            chooser = random.Random(f"showcase {kind}")
            found_of_kind = 0
            for _ in range(ATTACKS_PER_KIND):
                with (
                    tenant_transaction(admin, tenant_id, frozen_view=True),
                    admin.transaction(force_rollback=True),
                ):
                    position = tamper(admin, tenant_id, kind, chain_length, chooser)
                    report = verify_tenant_chain(admin, tenant_id)
                attacks += 1
                if not report.is_intact and report.broken_at == position:
                    found_of_kind += 1
            found += found_of_kind
            record.output_parts.append(f"  {kind:18} {found_of_kind} of {ATTACKS_PER_KIND} found and located")
        with tenant_transaction(admin, tenant_id, frozen_view=True):
            if verify_tenant_chain(admin, tenant_id) != untouched:
                record.problems.append("the log is not intact after undoing the attacks")
    record.seconds = time.monotonic() - clock
    if found != attacks:
        record.problems.append(f"{attacks - found} of {attacks} attacks were not found or located wrongly")
    record.numbers["Attacks found"] = f"{found} of {attacks}"
    record.numbers["Entries in the log"] = str(chain_length)
    run_tests(record, demo.runner, ["tests/integration/test_audit_chain.py"])
    return record.finish()


def check_isolation(demo: DemoDatabase) -> CheckResult:
    """Look at every table as one pharmacy and count rows of the others."""
    record = CheckRecorder(
        "isolation",
        "Pharmacies cannot see each other",
        "Tenant A sees zero rows of tenant B, through the API and with raw SQL.",
        "With the API's own database account, each pharmacy reads every table without any filter. The rows are "
        "counted and compared with what an administrator sees. The API is checked by its tests.",
    )
    clock = time.monotonic()
    foreign_total = 0
    own_total = 0
    with connect_as_app(demo.app_url) as app, psycopg.connect(demo.admin_url) as admin:
        for tenant_number, tenant_id in enumerate(demo.tenant_ids(), start=1):
            for table, column in TENANT_TABLES.items():
                split = (
                    f"SELECT count(*) FILTER (WHERE {column} = %s), count(*) FILTER (WHERE {column} <> %s) "
                )
                with tenant_transaction(app, tenant_id, acting_as=OWNER):
                    row = app.execute(f"{split} FROM {table}", (tenant_id, tenant_id)).fetchone()
                real_row = admin.execute(f"{split} FROM {table}", (tenant_id, tenant_id)).fetchone()
                if row is None or real_row is None:
                    raise LookupError("a count returned no row")
                own, foreign = row
                real_own, real_foreign = real_row
                record.output_parts.append(
                    f"  tenant {tenant_number} {table:18} own {own:>7,}  foreign {foreign} (exist: {real_foreign:,})"
                )
                # If the other tenant had no rows, seeing none of them would prove nothing.
                if foreign != 0 or own != real_own or real_foreign == 0:
                    record.problems.append(f"{table}: own {own} of {real_own}, foreign {foreign}")
                own_total += own
                foreign_total += foreign
    record.seconds = time.monotonic() - clock
    record.numbers["Own rows seen"] = f"{own_total:,}"
    record.numbers["Foreign rows seen"] = str(foreign_total)
    selection = ["tests/integration/test_tenant_isolation.py", "tests/integration/test_data_api.py"]
    run_tests(record, demo.runner, selection)
    return record.finish()


# Which check decides each gate, and the exit-gate sentence from the plan.
GATES = [
    ("G0", "build", "The database is built from zero and filled with a full-store seed"),
    ("G1", "migrations", "Migrations up, down, up leave an identical schema"),
    ("G2", "stock", "Ledger-derived stock equals a reference calculator for any movement sequence"),
    ("G3", "tampering", "100% of injected audit tampering (edit, delete, reorder) is detected"),
    ("G4", "isolation", "Tenant A sees zero rows of tenant B through the API and raw SQL"),
]


def compute_phase2_gates(checks: list[CheckResult]) -> list[Gate]:
    """Turn the check results into gates. A check that did not run is NOT RUN, which is not a pass."""
    by_id = {check.check_id: check for check in checks}
    gates: list[Gate] = []
    for gate_id, check_id, claim in GATES:
        check = by_id.get(check_id)
        if check is None:
            gates.append(Gate(gate_id, claim, False, NOT_RUN, "the demo database could not be built"))
            continue
        if check.notes:
            detail = "; ".join(check.notes)
        else:
            detail = "; ".join(f"{name}: {value}" for name, value in check.numbers.items())
        gates.append(Gate(gate_id, claim, check.status == PASS, check.status, detail))
    return gates


def run_phase2(repo_root: Path, make_runner: RunnerFactory = SubprocessRunner) -> Report:
    """Run every Phase 2 check live and return the report. It passes only if all gates pass.

    Side effects:
        Starts a PostgreSQL server in Docker and removes it at the end.
    """
    clock = time.monotonic()
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    runner = make_runner(repo_root)
    facts = collect_facts(runner, started)
    with postgres_server() as server_url, empty_database(server_url) as admin_url:
        build, dataset = check_build_from_zero(admin_url)
        checks = [build]
        if build.status == PASS:
            demo = DemoDatabase(runner, server_url, admin_url, create_app_login(admin_url), dataset)
            for check in (check_migrations, check_stock, check_tampering, check_isolation):
                checks.append(check(demo))
    add_ci_link(checks)
    gates = compute_phase2_gates(checks)
    passed = all(gate.passed for gate in gates)
    return Report(facts, checks, gates, passed, started, time.monotonic() - clock, phase=2)
