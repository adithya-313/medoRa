"""The counter's database has the names of the cloud's database, so that its bills can be sent without translating (Phase 8)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import psycopg
import pytest

pytestmark = pytest.mark.integration
SCHEMA = Path("desktop/core/src/schema.sql")
# Tables that only the counter has.
# "events" and "counters" say how far this counter is known elsewhere; in the cloud these are sync_events and counters.last_sequence.
OWN_TABLES = {"settings", "secrets", "legal_states", "events", "counters"}
# Columns that only the counter has, each for a reason that stands in schema.sql or data_file.py.
OWN_COLUMNS = {
    ("products", "manufacturer"),  # the name instead of an ID: the counter has no table of manufacturers
    ("products", "salts"),
    ("batches", "manufacturer"),
    ("batches", "recall"),
    ("batches", "recall_detail"),
    ("batches", "needs_pack_code"),
    ("batches", "cloud_units"),
    ("stock_movements", "counter_id"),  # which event brought the movement
    ("stock_movements", "sequence"),
    ("prescriptions", "sealed"),  # patients' data is encrypted at the counter
    ("prescriptions", "prescription_fingerprint"),
    ("prescriptions", "patient_fingerprint"),
}


def counter_columns() -> set[tuple[str, str]]:
    """Table and column of everything in schema.sql, except for the search, which SQLite manages itself."""
    with sqlite3.connect(":memory:") as database:
        database.executescript(SCHEMA.read_text(encoding="utf-8"))
        tables = [row[0] for row in database.execute("SELECT name FROM sqlite_schema WHERE type = 'table'")]
        return {
            (table, row[1])
            for table in tables
            if not table.startswith("product_search")
            for row in database.execute(f"PRAGMA table_info({table})")
        }


def test_the_counter_uses_the_names_of_the_cloud(migrated_url: str) -> None:
    with psycopg.connect(migrated_url) as connection:
        cloud = {
            (row[0], row[1])
            for row in connection.execute(
                "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = 'public'"
            )
        }
    counter = {entry for entry in counter_columns() if entry[0] not in OWN_TABLES}
    assert len(counter) > 60
    assert counter - cloud == OWN_COLUMNS
