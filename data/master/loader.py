"""Load a snapshot into the database.

Everything happens in one transaction: either the whole snapshot is in force, or the old one stays. Rules, bans, prices and
tax rates are replaced completely, because the snapshot is the full truth about them. Salts, documents, sources and
categories are only added or updated, because products point at them; a salt that is missing in a new snapshot stays.

The snapshot uses names, the database uses IDs. The translation happens here and nowhere else.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from cloud.database.connection import Connection
from data.master.quality import check_quality
from data.master.snapshot import read_snapshot
from data.master.tables import Row, Tables, split_list

# Replaced completely, in this order, so that no row is removed while another one still points at it.
REPLACED_TABLES = (
    "category_templates",
    "gst_rates",
    "salt_spellings",
    "salt_classes",
    "schedule_rules",
    "banned_combinations",  # its salts follow by themselves (ON DELETE CASCADE), like those of the next two
    "essential_medicines",
    "price_ceilings",
    "jan_aushadhi_products",
    "brand_medicines",
    "compliance_rules",
    "pack_code_fields",
)
# Any number that nothing else uses. It makes two loads wait for each other instead of mixing their rows.
LOAD_LOCK = 4_010_2026


def value(cell: str) -> str | None:
    """An empty cell means "not known", which the database stores as NULL. PostgreSQL converts all other texts itself."""
    return cell or None


def insert(connection: Connection, table: str, rows: Iterable[dict[str, Any]], update_key: str = "") -> None:
    """Insert rows; the names of the columns are the keys of the first row.

    Args:
        connection: Open connection.
        table: Name of the table. Only names written in this file get here, never text from outside.
        rows: The rows, all with the same columns.
        update_key: If given: a row with the same value in this column is updated instead of refused.
    """
    all_rows = list(rows)
    if not all_rows:
        return
    columns = list(all_rows[0])
    statement = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join(f'%({column})s' for column in columns)})"
    if update_key:
        changes = ", ".join(f"{column} = EXCLUDED.{column}" for column in columns if column != update_key)
        statement += f" ON CONFLICT ({update_key}) DO UPDATE SET {changes}"
    with connection.cursor() as cursor:
        cursor.executemany(statement, all_rows)


def as_columns(rows: list[Row], *columns: str) -> list[dict[str, Any]]:
    """Take some columns of snapshot rows, with empty cells as NULL."""
    return [{column: value(row[column]) for column in columns} for row in rows]


def load_sources(connection: Connection, tables: Tables) -> None:
    """Add or update the licence register and the documents."""
    insert(
        connection, "catalogue_sources", as_columns(tables["sources"], *tables["sources"][0]), "source_key"
    )
    insert(
        connection,
        "source_documents",
        as_columns(tables["documents"], *tables["documents"][0]),
        "document_key",
    )


def load_salts(connection: Connection, tables: Tables) -> Callable[[str], UUID | None]:
    """Add or update the salts.

    Returns:
        A function that gives the ID of a salt name, or None for an empty name.
    """
    insert(connection, "salts", as_columns(tables["salts"], "name", "document_key"), "name")
    ids: dict[str, UUID] = dict(connection.execute("SELECT name, salt_id FROM salts").fetchall())

    def salt_id(name: str) -> UUID | None:
        return ids[name] if name else None

    insert(
        connection,
        "salt_spellings",
        [{"spelling": row["spelling"], "salt_id": salt_id(row["salt"])} for row in tables["salt_spellings"]],
    )
    insert(
        connection,
        "salt_classes",
        [
            {
                "salt_id": salt_id(row["salt"]),
                "drug_class": row["drug_class"],
                "document_key": row["document_key"],
            }
            for row in tables["salt_classes"]
        ],
    )
    return salt_id


def load_rules(connection: Connection, tables: Tables, salt_id: Callable[[str], UUID | None]) -> None:
    """Load schedule rules, bans and the fields of the pack code."""
    rule_columns = (
        "rule_key",
        "flag",
        "drug_class",
        "more_than_alcohol_percent",
        "more_than_pack_ml",
        "not_for_topical",
        "starts_on",
        "ends_on",
        "document_key",
    )
    rules = as_columns(tables["schedule_rules"], *rule_columns)
    for stored, row in zip(rules, tables["schedule_rules"], strict=True):
        stored["salt_id"] = salt_id(row["salt"])
    insert(connection, "schedule_rules", rules)
    bans = tables["banned_combinations"]
    ban_columns = (
        "notification",
        "printed_name",
        "covers",
        "above_strength",
        "only_form",
        "condition",
        "starts_on",
        "ends_on",
        "document_key",
    )
    insert(connection, "banned_combinations", as_columns(bans, *ban_columns))
    ban_salts: list[dict[str, Any]] = []
    for row in bans:
        names = split_list(row["salts"])
        # Without strengths, every salt gets an empty one. "50 mg" is taken apart into number and unit.
        strengths = split_list(row["strengths"]) or [""] * len(names)
        for name, strength in zip(names, strengths, strict=True):
            number, _, unit = strength.partition(" ")
            ban_salts.append(
                {
                    "notification": row["notification"],
                    "salt_id": salt_id(name),
                    "strength": value(number),
                    "strength_unit": value(unit),
                }
            )
    insert(connection, "banned_combination_salts", ban_salts)
    insert(
        connection,
        "compliance_rules",
        [
            {name: value(text) for name, text in row.items()}
            | {name: split_list(row[name]) for name in ("applies_to", "broken_if")}
            for row in tables["compliance_rules"]
        ],
    )
    insert(
        connection,
        "pack_code_fields",
        as_columns(tables["pack_code_fields"], "position", "field_name", "document_key"),
    )


def load_official_lists(
    connection: Connection, tables: Tables, salt_id: Callable[[str], UUID | None]
) -> None:
    """Load the national list, the price ceilings and the Jan Aushadhi products."""
    medicines = tables["essential_medicines"]
    insert(
        connection,
        "essential_medicines",
        as_columns(medicines, "nlem_code", "name", "care_levels", "dosage_forms", "document_key"),
    )
    insert(
        connection,
        "essential_medicine_salts",
        [
            {"nlem_code": row["nlem_code"], "salt_id": salt_id(name)}
            for row in medicines
            for name in split_list(row["salts"])
        ],
    )
    ceilings = tables["price_ceilings"]
    ceiling_columns = (
        "ceiling_key",
        "medicine",
        "strength_text",
        "price_unit",
        "price_paise",
        "dosage_form",
        "document_key",
    )
    insert(connection, "price_ceilings", as_columns(ceilings, *ceiling_columns))
    ceiling_salts: list[dict[str, Any]] = []
    for row in ceilings:
        for part in split_list(row["strengths"]):
            name, strength, unit = part.rsplit(" ", 2)  # "Clavulanic acid 125 mg"
            ceiling_salts.append(
                {
                    "ceiling_key": row["ceiling_key"],
                    "salt_id": salt_id(name),
                    "strength": strength,
                    "strength_unit": unit,
                }
            )
    insert(connection, "price_ceiling_salts", ceiling_salts)
    shop_columns = ("drug_code", "generic_name", "unit_size", "mrp_paise", "group_name", "document_key")
    insert(connection, "jan_aushadhi_products", as_columns(tables["jan_aushadhi_products"], *shop_columns))


def load_brands(connection: Connection, tables: Tables, salt_id: Callable[[str], UUID | None]) -> None:
    """Load the medicine brands and their ingredients.

    There are almost 100,000 of them. COPY sends all rows in one stream, which is much faster than one INSERT per row.
    """
    columns = (
        "brand_code",
        "name",
        "trade_name",
        "supplier",
        "generic_name",
        "printed_form",
        "dosage_form",
        "document_key",
    )
    with connection.cursor() as cursor:
        with cursor.copy(f"COPY brand_medicines ({', '.join(columns)}) FROM STDIN") as copy:
            for row in tables["brand_medicines"]:
                copy.write_row([value(row[column]) for column in columns])
        with cursor.copy(
            "COPY brand_medicine_salts (brand_code, salt_id, strength, strength_unit, per_amount, per_unit) FROM STDIN"
        ) as copy:
            for row in tables["brand_medicines"]:
                for part in split_list(row["composition"]):
                    name, strength, unit = part.rsplit(" ", 2)  # "Cefixime 100 mg/5ml"
                    unit, _, per = unit.partition("/")
                    # "5ml" is taken apart where the digits end.
                    per_unit = per.lstrip("0123456789.")
                    per_amount = per.removesuffix(per_unit)
                    copy.write_row(
                        [row["brand_code"], salt_id(name), strength, unit, value(per_amount), value(per_unit)]
                    )


def category_id(connection: Connection, name: str, parent: UUID | None) -> UUID:
    """Find a category, or add it if it does not exist yet."""
    found = connection.execute(
        "SELECT category_id FROM categories WHERE name = %s AND parent_id IS NOT DISTINCT FROM %s",
        (name, parent),
    ).fetchone()
    if found is None:
        found = connection.execute(
            "INSERT INTO categories (name, parent_id) VALUES (%s, %s) RETURNING category_id", (name, parent)
        ).fetchone()
        assert found is not None
    new_id: UUID = found[0]
    return new_id


def load_store_wide(connection: Connection, tables: Tables) -> None:
    """Load GST rates and category templates; missing categories are created."""
    rate_columns = ("rate_key", "hsn_code", "rate_basis_points", "entry", "covers", "document_key")
    insert(connection, "gst_rates", as_columns(tables["gst_rates"], *rate_columns))
    template_columns = (
        "product_type",
        "rate_key",
        "licence_kind",
        "device_class",
        "is_discreet",
        "document_key",
    )
    templates = as_columns(tables["category_templates"], *template_columns)
    for stored, row in zip(templates, tables["category_templates"], strict=True):
        parent = category_id(connection, row["parent"], None)
        stored["category_id"] = category_id(connection, row["name"], parent)
    insert(connection, "category_templates", templates)


def load_tables(connection: Connection, tables: Tables, snapshot_sha256: str) -> None:
    """Check the data and put it into force.

    Args:
        connection: Administrator connection. The API's login may only read these tables.
        tables: All tables of a snapshot.
        snapshot_sha256: Fingerprint of the snapshot; it is written down together with the time.

    Raises:
        QualityError: If the data breaks a rule. Nothing is changed then.
    """
    check_quality(tables)
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (LOAD_LOCK,))
        load_sources(connection, tables)
        for table in REPLACED_TABLES:
            connection.execute(f"DELETE FROM {table}")
        salt_id = load_salts(connection, tables)
        load_rules(connection, tables, salt_id)
        load_official_lists(connection, tables, salt_id)
        load_brands(connection, tables, salt_id)
        load_store_wide(connection, tables)
        connection.execute(
            "INSERT INTO catalogue_snapshots (snapshot_sha256, row_counts, loaded_at) VALUES (%s, %s, clock_timestamp())",
            (snapshot_sha256, Jsonb({table: len(rows) for table, rows in tables.items()})),
        )


def load_snapshot(database_url: str, folder: Path) -> str:
    """Load the snapshot in a folder; returns its fingerprint."""
    tables, manifest = read_snapshot(folder)
    with psycopg.connect(database_url) as connection:
        load_tables(connection, tables, manifest.sha256)
    return manifest.sha256
