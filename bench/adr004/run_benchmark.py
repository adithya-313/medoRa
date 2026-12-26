"""ADR-004 benchmark: three ways to read current stock from the ledger.

The rules are in docs/adr/ADR-004-criteria.md. The work is split into steps, because the laptop's shell stops
any command after three minutes. Each step continues where the last one ended:

    python -m bench.adr004.run_benchmark prepare  <database address> "<machine>"
    python -m bench.adr004.run_benchmark load     <database address> <rows to add>     (repeat until full)
    python -m bench.adr004.run_benchmark unindex  <database address>                   (optional, for big loads)
    python -m bench.adr004.run_benchmark reindex  <database address>                   (repeat until complete)
    python -m bench.adr004.run_benchmark measure  <database address> <candidate>       (for each candidate)

Loading into a table without indexes and building them afterwards is much faster and needs less disk space.
`measure` refuses to start until every index of the real schema is back.
    python -m bench.adr004.run_benchmark decide

The database must be empty; `prepare` creates the real medoRa tables with the project's own migrations.
"""

from __future__ import annotations

import json
import random
import sys
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import psycopg

from bench.postgres_tools import (
    Connection,
    describe_environment,
    run_writers,
    time_repeated,
    update_json,
)
from cloud.database.migrate import upgrade

RESULTS_PATH = Path("bench/adr004/results/results.json")
SCHEMA_REVISION = "0004"  # The ledger with tenant isolation, before any read model was chosen.

PRODUCTS = 2_000
BATCHES_PER_SHOP = 4_000
TENANTS = 46  # Tenant 1 is the big shop with 10% of all rows; the others share the rest.
WRITERS = 8
WRITE_SECONDS = 10.0
SEED = 20261225
SNAPSHOT_SHARE = 0.99

# Fewest moving parts first: the order in which the decision rule prefers them.
CANDIDATES = ["derived", "materialised", "snapshot"]
LIMITS = {"one_product_p95_ms": 10.0, "whole_list_p95_ms": 200.0, "writes_per_second": 500.0}
DECIDING_ROWS = "10000000"

# IDs are built from numbers, so every step can work them out again without storing them.
ID_FUNCTION = """
CREATE FUNCTION bench_id(kind int, a bigint, b bigint) RETURNS uuid LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT (lpad(to_hex(kind), 8, '0') || lpad(to_hex(a), 12, '0') || lpad(to_hex(b), 12, '0'))::uuid $$
"""
TENANT, SHOP, PRODUCT, SUPPLIER, BATCH = 1, 2, 3, 4, 5

READ_POLICY = (
    "ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;"
    "CREATE POLICY {table}_own ON {table} USING (tenant_id = (SELECT current_tenant_id()));"
    "GRANT SELECT ON {table} TO medora_app;"
)

# Each candidate offers the same view, bench_stock, so exactly the same queries can be timed for all three.
INSTALL = {
    "derived": """
        CREATE VIEW bench_stock WITH (security_invoker = true) AS
        SELECT tenant_id, shop_id, product_id, batch_id, sum(quantity)::bigint AS quantity
        FROM stock_movements GROUP BY tenant_id, shop_id, product_id, batch_id;
        GRANT SELECT ON bench_stock TO medora_app;
    """,
    "materialised": """
        CREATE TABLE bench_balances (
            tenant_id uuid, shop_id uuid, product_id uuid, batch_id uuid, quantity bigint NOT NULL,
            PRIMARY KEY (tenant_id, shop_id, product_id, batch_id)
        );
        CREATE FUNCTION bench_add_to_balance() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER AS $$
        BEGIN
            INSERT INTO bench_balances AS balance
            SELECT tenant_id, shop_id, product_id, batch_id, sum(quantity) FROM new_rows
            GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4
            ON CONFLICT (tenant_id, shop_id, product_id, batch_id)
            DO UPDATE SET quantity = balance.quantity + EXCLUDED.quantity;
            RETURN NULL;
        END $$;
        CREATE TRIGGER bench_balance AFTER INSERT ON stock_movements REFERENCING NEW TABLE AS new_rows
        FOR EACH STATEMENT EXECUTE FUNCTION bench_add_to_balance();
        CREATE VIEW bench_stock WITH (security_invoker = true) AS SELECT * FROM bench_balances;
        GRANT SELECT ON bench_stock TO medora_app;
    """
    + READ_POLICY.format(table="bench_balances"),
    "snapshot": """
        CREATE TABLE bench_snapshots (
            tenant_id uuid, shop_id uuid, product_id uuid, batch_id uuid, quantity bigint NOT NULL,
            PRIMARY KEY (tenant_id, shop_id, product_id, batch_id)
        );
        CREATE TABLE bench_points (tenant_id uuid PRIMARY KEY, up_to_movement_id bigint NOT NULL);
        CREATE INDEX bench_tail ON stock_movements (tenant_id, movement_id)
            INCLUDE (shop_id, product_id, batch_id, quantity);
        CREATE VIEW bench_stock WITH (security_invoker = true) AS
        SELECT tenant_id, shop_id, product_id, batch_id, sum(quantity)::bigint AS quantity FROM (
            SELECT tenant_id, shop_id, product_id, batch_id, quantity FROM bench_snapshots
            UNION ALL
            SELECT m.tenant_id, m.shop_id, m.product_id, m.batch_id, m.quantity
            FROM stock_movements m JOIN bench_points p USING (tenant_id)
            WHERE m.movement_id > p.up_to_movement_id
        ) AS parts GROUP BY tenant_id, shop_id, product_id, batch_id;
        GRANT SELECT ON bench_stock TO medora_app;
    """
    + READ_POLICY.format(table="bench_snapshots")
    + READ_POLICY.format(table="bench_points"),
}
REMOVE = """
    DROP VIEW IF EXISTS bench_stock;
    DROP TRIGGER IF EXISTS bench_balance ON stock_movements;
    DROP FUNCTION IF EXISTS bench_add_to_balance();
    DROP TABLE IF EXISTS bench_balances, bench_snapshots, bench_points;
    DROP INDEX IF EXISTS bench_tail;
"""


# The ledger's indexes and the constraint that needs one, exactly as migration 0003 defines them.
LEDGER_INDEXES = {
    "stock_movements_pkey": "ALTER TABLE stock_movements ADD CONSTRAINT stock_movements_pkey "
    "PRIMARY KEY (tenant_id, movement_id)",
    "stock_movements_idempotency_unique": "ALTER TABLE stock_movements "
    "ADD CONSTRAINT stock_movements_idempotency_unique UNIQUE (tenant_id, idempotency_key)",
    "stock_movements_by_batch": "CREATE INDEX stock_movements_by_batch ON stock_movements "
    "(tenant_id, shop_id, product_id, batch_id) INCLUDE (quantity)",
    "stock_movements_by_transfer": "CREATE INDEX stock_movements_by_transfer ON stock_movements "
    "(tenant_id, transfer_id) WHERE transfer_id IS NOT NULL",
    "stock_movements_corrects_fkey": "ALTER TABLE stock_movements ADD CONSTRAINT stock_movements_corrects_fkey "
    "FOREIGN KEY (tenant_id, corrects_movement_id) REFERENCES stock_movements (tenant_id, movement_id)",
}


def bench_id(kind: int, first: int, second: int) -> uuid.UUID:
    """Python twin of the bench_id SQL function."""
    return uuid.UUID(f"{kind:08x}{first:012x}{second:012x}")


def prepare(database_url: str, machine: str) -> None:
    """Create the real tables and fill in everything except the movements."""
    upgrade(database_url, SCHEMA_REVISION)
    with psycopg.connect(database_url) as connection:
        connection.execute(ID_FUNCTION)
        numbers = {"tenants": TENANTS, "products": PRODUCTS, "batches": BATCHES_PER_SHOP}
        for statement in (
            "INSERT INTO categories (category_id, name) VALUES (bench_id(9, 0, 0), 'Benchmark')",
            "INSERT INTO tenants SELECT bench_id(1, t, 0), 'Tenant ' || t FROM generate_series(1, %(tenants)s) t",
            "INSERT INTO shops SELECT bench_id(1, t, 0), bench_id(2, t, 0), 'Shop ' || t "
            "FROM generate_series(1, %(tenants)s) t",
            "INSERT INTO suppliers SELECT bench_id(1, t, 0), bench_id(4, t, 0), 'Supplier' "
            "FROM generate_series(1, %(tenants)s) t",
            "INSERT INTO products (product_id, name, product_type, category_id, hsn_code, gst_rate_basis_points, "
            "regulatory_class, storage_class, base_unit, units_per_pack) "
            "SELECT bench_id(3, p, 0), 'Product ' || p, 'otc', bench_id(9, 0, 0), '3004', 500, 'none', 'room', "
            "'tablet', 10 FROM generate_series(0, %(products)s - 1) p",
            "INSERT INTO batches (tenant_id, batch_id, product_id, batch_number, supplier_id, "
            "purchase_price_paise, mrp_paise) "
            "SELECT bench_id(1, t, 0), bench_id(5, t, b), bench_id(3, b %% %(products)s, 0), 'B' || b, "
            "bench_id(4, t, 0), 1000, 1500 "
            "FROM generate_series(1, %(tenants)s) t, generate_series(0, %(batches)s - 1) b",
        ):
            connection.execute(statement, numbers)
        update_json(RESULTS_PATH, ["environment"], describe_environment(connection, machine))


def load(database_url: str, rows: int) -> None:
    """Add movements directly in the database, as fast as possible.

    Link checks are switched off for this step only (session_replication_role): the harness builds the IDs
    itself, and checking ten million rows would take far longer than the benchmark.
    """
    with psycopg.connect(database_url) as connection:
        connection.execute("SET session_replication_role = replica")
        existing = connection.execute("SELECT count(*) FROM stock_movements").fetchone()
        assert existing is not None
        # Every step gets its own repeatable random numbers; the same seed would add the same rows again.
        connection.execute("SELECT setseed(%s)", (random.Random(f"{SEED}:{existing[0]}").random(),))
        connection.execute(
            """
            INSERT INTO stock_movements (tenant_id, shop_id, product_id, batch_id, movement_type, quantity,
                                         actor, idempotency_key, occurred_at)
            SELECT bench_id(1, t, 0), bench_id(2, t, 0), bench_id(3, b %% %(products)s, 0), bench_id(5, t, b),
                   CASE WHEN r < 0.1 THEN 'received' ELSE 'sold' END,
                   CASE WHEN r < 0.1 THEN 100 ELSE -(1 + floor(r * 10))::int END,
                   'bench', gen_random_uuid(), now()
            FROM (
                SELECT CASE WHEN n %% 10 = 0 THEN 1 ELSE 2 + (n / 10) %% (%(tenants)s - 1) END AS t,
                       floor(random() * %(batches)s)::int AS b, random() AS r
                FROM generate_series(1, %(rows)s) n OFFSET 0
            ) AS made_up
            """,
            {"rows": rows, "products": PRODUCTS, "tenants": TENANTS, "batches": BATCHES_PER_SHOP},
        )
    with psycopg.connect(database_url, autocommit=True) as connection:
        total = connection.execute("SELECT count(*) FROM stock_movements").fetchone()
        print("rows:", total)


def missing_indexes(connection: Connection) -> list[str]:
    """Return the names from LEDGER_INDEXES that do not exist at the moment."""
    rows = connection.execute(
        "SELECT indexname FROM pg_indexes WHERE tablename = 'stock_movements' "
        "UNION SELECT conname FROM pg_constraint WHERE conrelid = 'stock_movements'::regclass"
    ).fetchall()
    existing = {row[0] for row in rows}
    return [name for name in LEDGER_INDEXES if name not in existing]


def drop_indexes(database_url: str) -> None:
    """Remove the ledger's indexes before a big load."""
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "ALTER TABLE stock_movements DROP CONSTRAINT stock_movements_corrects_fkey, "
            "DROP CONSTRAINT stock_movements_pkey, DROP CONSTRAINT stock_movements_idempotency_unique"
        )
        connection.execute("DROP INDEX stock_movements_by_batch, stock_movements_by_transfer")


def build_next_index(database_url: str) -> None:
    """Build one missing index and say how many are left, so that one step stays short."""
    with psycopg.connect(database_url, autocommit=True) as connection:
        missing = missing_indexes(connection)
        if missing:
            connection.execute(LEDGER_INDEXES[missing[0]])
        else:
            connection.execute("VACUUM (ANALYZE) stock_movements")
        print("built:", missing[:1], "left:", missing[1:])


def rebuild(connection: Connection, candidate: str) -> float:
    """Build the candidate's stored data from the ledger alone and return the seconds it took."""
    started = time.perf_counter()
    with connection.transaction():
        if candidate == "materialised":
            # The lock keeps new movements out, so none can fall between the sum and the trigger.
            connection.execute("LOCK TABLE stock_movements IN SHARE ROW EXCLUSIVE MODE")
            connection.execute("TRUNCATE bench_balances")
            connection.execute(
                "INSERT INTO bench_balances SELECT tenant_id, shop_id, product_id, batch_id, sum(quantity) "
                "FROM stock_movements GROUP BY 1, 2, 3, 4"
            )
        elif candidate == "snapshot":
            # Same lock: a movement still being written has a low number but would be missing from the snapshot.
            connection.execute("LOCK TABLE stock_movements IN SHARE ROW EXCLUSIVE MODE")
            connection.execute("TRUNCATE bench_snapshots, bench_points")
            connection.execute(
                "INSERT INTO bench_points SELECT tenant_id, "
                "percentile_disc(%s) WITHIN GROUP (ORDER BY movement_id) FROM stock_movements GROUP BY tenant_id",
                (SNAPSHOT_SHARE,),
            )
            connection.execute(
                "INSERT INTO bench_snapshots SELECT m.tenant_id, shop_id, product_id, batch_id, sum(quantity) "
                "FROM stock_movements m JOIN bench_points p USING (tenant_id) "
                "WHERE movement_id <= up_to_movement_id GROUP BY 1, 2, 3, 4"
            )
    return round(time.perf_counter() - started, 2) if candidate != "derived" else 0.0


def become_tenant(connection: Connection, tenant: int) -> None:
    """Work as the low-privilege app role for one tenant, exactly like the API does."""
    connection.execute("SET ROLE medora_app")
    connection.execute("SELECT set_config('app.tenant_id', %s, false)", (str(bench_id(TENANT, tenant, 0)),))


def measure_reads(database_url: str) -> dict[str, dict[str, float]]:
    """Time one-product reads and whole-list reads in the big shop."""
    chooser = random.Random(SEED)
    products = [bench_id(PRODUCT, chooser.randrange(PRODUCTS), 0) for _ in range(200)]
    shop = bench_id(SHOP, 1, 0)
    with psycopg.connect(database_url, autocommit=True) as connection:
        become_tenant(connection, 1)

        def read_one(number: int) -> None:
            """What happens after a barcode scan: the batches of one product and their stock."""
            connection.execute(
                "SELECT batch_id, quantity FROM bench_stock WHERE shop_id = %s AND product_id = %s",
                (shop, products[number]),
            ).fetchall()

        def read_list(number: int) -> None:
            """What happens when the stock screen opens."""
            rows = connection.execute(
                "SELECT product_id, batch_id, quantity FROM bench_stock WHERE shop_id = %s", (shop,)
            ).fetchall()
            assert len(rows) == BATCHES_PER_SHOP

        return {"one_product": time_repeated(read_one, 200), "whole_list": time_repeated(read_list, 20)}


def read_all_stock(connection: Connection, source: str) -> dict[tuple[uuid.UUID, uuid.UUID], int]:
    """Read the stock of every batch in every shop, as the administrator."""
    rows = connection.execute(
        f"SELECT shop_id, batch_id, sum(quantity)::bigint FROM {source} GROUP BY 1, 2"  # noqa: S608
    )
    return {(shop, batch): quantity for shop, batch, quantity in rows}


def measure_writes(database_url: str) -> tuple[float, bool]:
    """Write from 8 connections, then check the candidate's stock against a sum kept in Python.

    Returns:
        (movements per second, whether every batch matched). The expected stock is the ledger's sum before the
        writes plus what the writers say they wrote, so it does not depend on the code being tested.
    """
    with psycopg.connect(database_url) as connection:
        expected = Counter(read_all_stock(connection, "stock_movements"))
    written: list[Counter[tuple[uuid.UUID, uuid.UUID]]] = [Counter() for _ in range(WRITERS)]
    choosers = [random.Random(f"{SEED}:{number}") for number in range(WRITERS)]

    def write_one(connection: Connection, writer: int, count: int) -> None:
        """Sell a few units of a random batch in a random shop; one transaction, like one bill line."""
        chooser = choosers[writer]
        tenant = 1 if chooser.random() < 0.1 else chooser.randrange(2, TENANTS + 1)
        batch = chooser.randrange(BATCHES_PER_SHOP)
        quantity = -chooser.randint(1, 10)
        shop_id, batch_id = bench_id(SHOP, tenant, 0), bench_id(BATCH, tenant, batch)
        with connection.transaction():
            connection.execute("SET LOCAL ROLE medora_app")
            tenant_id = bench_id(TENANT, tenant, 0)
            connection.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
            connection.execute(
                "INSERT INTO stock_movements (tenant_id, shop_id, product_id, batch_id, movement_type, quantity, "
                "actor, idempotency_key, occurred_at) VALUES (%s, %s, %s, %s, 'sold', %s, 'bench', %s, now())",
                (
                    tenant_id,
                    shop_id,
                    bench_id(PRODUCT, batch % PRODUCTS, 0),
                    batch_id,
                    quantity,
                    uuid.uuid4(),
                ),
            )
        written[writer][(shop_id, batch_id)] += quantity

    per_second = run_writers(database_url, WRITERS, WRITE_SECONDS, write_one)
    for counter in written:
        for key, quantity in counter.items():
            expected[key] += quantity
    with psycopg.connect(database_url) as connection:
        actual = read_all_stock(connection, "bench_stock")
    return per_second, actual == dict(expected)


def measure(database_url: str, candidate: str) -> None:
    """Install one candidate, measure everything, store the results and remove the candidate again."""
    with psycopg.connect(database_url, autocommit=True) as connection:
        if missing_indexes(connection):
            raise RuntimeError(f"run reindex first, missing: {missing_indexes(connection)}")
        connection.execute(REMOVE)
        connection.execute(INSTALL[candidate])
        row = connection.execute("SELECT count(*) FROM stock_movements").fetchone()
        assert row is not None
        # The write test of an earlier candidate added a few thousand rows; the round number names the size.
        size = str(round(row[0], -6))
        rebuild_seconds = rebuild(connection, candidate)
        connection.execute("VACUUM (ANALYZE) stock_movements")
        connection.execute("ANALYZE")
    reads = measure_reads(database_url)
    writes_per_second, correct = measure_writes(database_url)
    result = {
        "correct_after_concurrent_writes": correct,
        "one_product": reads["one_product"],
        "whole_list": reads["whole_list"],
        "writes_per_second": writes_per_second,
        "rebuild_seconds": rebuild_seconds,
    }
    update_json(RESULTS_PATH, ["rows", size, candidate], result)
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute(REMOVE)
    print(size, candidate, json.dumps(result))


def failed_rules(result: dict[str, Any]) -> list[str]:
    """Return the names of the hard rules (H1 to H4) that one candidate's numbers break."""
    failed: list[str] = []
    if not result["correct_after_concurrent_writes"]:
        failed.append("H1")
    if result["one_product"]["p95_ms"] > LIMITS["one_product_p95_ms"]:
        failed.append("H2")
    if result["whole_list"]["p95_ms"] > LIMITS["whole_list_p95_ms"]:
        failed.append("H3")
    if result["writes_per_second"] < LIMITS["writes_per_second"]:
        failed.append("H4")
    return failed


def decide(results_at_deciding_size: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Apply the decision rule: the first candidate in CANDIDATES order that breaks no hard rule.

    Returns:
        The winner (None if all failed) and the broken rules of every candidate.
    """
    failures = {candidate: failed_rules(results_at_deciding_size[candidate]) for candidate in CANDIDATES}
    winner = next((candidate for candidate in CANDIDATES if not failures[candidate]), None)
    return {"winner": winner, "failed_rules": failures}


def main(arguments: list[str]) -> int:
    """Run one step. Returns 0, or 2 for a wrong command line."""
    match arguments:
        case ["prepare", database_url, machine]:
            prepare(database_url, machine)
        case ["load", database_url, rows]:
            load(database_url, int(rows))
        case ["unindex", database_url]:
            drop_indexes(database_url)
        case ["reindex", database_url]:
            build_next_index(database_url)
        case ["measure", database_url, candidate] if candidate in CANDIDATES:
            measure(database_url, candidate)
        case ["decide"]:
            results = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
            decision = decide(results["rows"][DECIDING_ROWS])
            update_json(RESULTS_PATH, ["decision"], decision)
            print(json.dumps(decision))
        case _:
            print(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
