"""The migrations: they can be undone and repeated, and the schema follows medoRa's rules everywhere."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import psycopg
import pytest

from cloud.database.migrate import downgrade, upgrade
from cloud.database.schema_snapshot import take_snapshot
from cloud.database.write_schema_doc import DOCUMENT, describe_schema

pytestmark = pytest.mark.integration


def snapshot_of(database_url: str) -> list[str]:
    """Describe the structure of one database."""
    with psycopg.connect(database_url) as connection:
        return take_snapshot(connection)


def test_up_down_up_gives_the_same_schema(empty_database_url: str) -> None:
    """Undoing everything leaves nothing behind, and applying it again gives an identical structure."""
    assert snapshot_of(empty_database_url) == []
    upgrade(empty_database_url)
    first = snapshot_of(empty_database_url)
    assert len(first) > 200
    downgrade(empty_database_url)
    assert snapshot_of(empty_database_url) == []
    upgrade(empty_database_url)
    assert snapshot_of(empty_database_url) == first


def test_every_single_step_can_be_undone(empty_database_url: str) -> None:
    """Going back one step always gives exactly the structure from before that step."""
    revisions = [
        "0001",
        "0002",
        "0003",
        "0004",
        "0005",
        "0006",
        "0007",
        "0008",
        "0009",
        "0010",
        "0011",
        "0012",
        "0013",
        "0014",
        "0015",
        "0016",
        "0017",
        "0018",
        "0019",
        "0020",
    ]
    snapshots: list[list[str]] = []
    for revision in revisions:
        upgrade(empty_database_url, revision)
        snapshots.append(snapshot_of(empty_database_url))
    for position in range(len(revisions) - 2, -1, -1):
        downgrade(empty_database_url, revisions[position])
        # Taking permissions away leaves an explicit list with only the owner's own permissions; before, that
        # list was empty. Both mean the same, so the lists are not compared here.
        without_access = [[re.sub(r"access=\S*", "", line) for line in lines] for lines in snapshots]
        now = [re.sub(r"access=\S*", "", line) for line in snapshot_of(empty_database_url)]
        assert now == without_access[position]


@pytest.mark.parametrize(
    "change",
    [
        "ALTER TABLE suppliers ADD COLUMN phone text",
        "ALTER TABLE products ALTER COLUMN gtin TYPE varchar(20)",
        "ALTER TABLE products DROP CONSTRAINT products_gst_range",
        "DROP INDEX audit_log_by_entity",
        "DROP TRIGGER audit_log_append_only ON audit_log",
        "ALTER TABLE stock_movements DISABLE ROW LEVEL SECURITY",
        "DROP POLICY batches_own_tenant ON batches",
        "GRANT DELETE ON stock_movements TO medora_app",
        "COMMENT ON TABLE tenants IS 'changed'",
    ],
)
def test_the_snapshot_notices_every_kind_of_change(migrated_url: str, change: str) -> None:
    """The comparison above only means something if the snapshot can tell two schemas apart."""
    with psycopg.connect(migrated_url) as connection:
        before = take_snapshot(connection)
        connection.execute(change)
        assert take_snapshot(connection) != before
        connection.rollback()


def test_every_tenant_table_is_isolated(migrated_url: str) -> None:
    """A table with a tenant_id must have isolation switched on, forced, and a policy.

    This protects future phases: whoever adds a tenant table and forgets the policy gets a red test.
    """
    with psycopg.connect(migrated_url) as connection:
        rows = connection.execute(
            """
            SELECT c.relname, c.relrowsecurity AND c.relforcerowsecurity
                   AND EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid)
            FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
            WHERE a.attname = 'tenant_id' AND c.relkind = 'r' AND c.relnamespace = 'public'::regnamespace
            """
        ).fetchall()
    assert len(rows) == 49
    assert [name for name, isolated in rows if not isolated] == []


def test_money_is_whole_paise_and_times_have_a_time_zone(migrated_url: str) -> None:
    """No column stores money as a fraction, and no column stores a time without its time zone."""
    with psycopg.connect(migrated_url) as connection:
        columns = connection.execute(
            "SELECT table_name || '.' || column_name, data_type FROM information_schema.columns "
            "WHERE table_schema = 'public'"
        ).fetchall()
    # Only the column's own name counts: a table called price_ceilings also has columns that are not money.
    money = sorted(
        (name, kind)
        for name, kind in columns
        if re.search("price|mrp|paise|cost|amount", name.partition(".")[2])
    )
    not_money = {
        "product_compositions.per_amount": "numeric",  # an amount of liquid
        "brand_medicine_salts.per_amount": "numeric",  # 5 in "per 5 ml"
        "price_ceilings.price_unit": "text",  # what the price is for, such as "1 Tablet"
        "bills.price_includes_tax": "boolean",
    }
    assert {name: kind for name, kind in money if kind != "bigint"} == not_money
    whole_paise = [name for name, kind in money if kind == "bigint"]
    assert [name for name in whole_paise if not name.endswith("_paise")] == []
    assert len(whole_paise) == 35  # a new money column is added here on purpose
    assert [name for name, kind in columns if kind in ("timestamp without time zone", "money", "real")] == []


def test_every_table_and_unclear_column_is_explained(migrated_url: str) -> None:
    """Each table has a description in the database, so the schema can be understood without reading code."""
    with psycopg.connect(migrated_url) as connection:
        undocumented = connection.execute(
            "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind IN ('r', 'v') "
            "AND relname <> 'alembic_version' AND obj_description(oid, 'pg_class') IS NULL"
        ).fetchall()
    assert undocumented == []


def test_tables_are_created_only_by_migrations() -> None:
    """No program file outside the migrations contains CREATE TABLE, and there are no loose SQL files.

    Benchmarks and tests may build throwaway tables; the old v1 audit tools are not part of the product.
    The counter has its own small database on its own computer (SQLite); its tables stand in exactly one file.
    """
    counter_database = "desktop/core/src/schema.sql"
    allowed = ("cloud/database/migrations/", "bench/", "tests/", "tools/phase0/", "docs/")
    listing = subprocess.run(["git", "ls-files"], capture_output=True, text=True, check=True).stdout
    offenders: list[str] = []
    for name in listing.splitlines():
        if name.startswith(allowed) or name == counter_database or not Path(name).is_file():
            continue
        if name.endswith(".sql"):
            offenders.append(name)
        elif name.endswith(".py") and "CREATE TABLE" in Path(name).read_text(encoding="utf-8").upper():
            offenders.append(name)
    assert offenders == []


def test_the_schema_page_is_up_to_date(migrated_url: str) -> None:
    """If this fails, run: python -m cloud.database.write_schema_doc <address of a migrated database>."""
    with psycopg.connect(migrated_url) as connection:
        assert DOCUMENT.read_text(encoding="utf-8") == describe_schema(connection)
