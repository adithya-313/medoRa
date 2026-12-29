"""Add several rows to a table with one statement.

WHY NOT executemany() OR pipeline() OF PSYCOPG. Both send many small messages one after the other before they read an answer. Between this
program and the database there can be a forwarder, for example the one of Docker on Windows. Some forwarders keep a second small message back
until the first one is confirmed, and the other side confirms only after 40 milliseconds. On the owner's laptop, this made 100 waiting bills
take 37 seconds instead of 11 (28 December 2026). One statement is one message, and nothing is ever kept back.

Used by: cloud/billing/storage.py, cloud/stock/ledger.py, cloud/sync/sales.py.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from cloud.database.connection import Connection

# A statement of PostgreSQL has at most this many values.
MOST_VALUES = 65_535


def insert_rows(
    connection: Connection,
    table: str,
    columns: Sequence[str],
    rows: Sequence[Sequence[Any]],
    ending: str = "",
) -> list[tuple[Any, ...]]:
    """Add rows, in the given order.

    Example: insert_rows(connection, "bill_payments", ["bill_id", "amount_paise"], [[bill, 500], [bill, 250]]) sends
        INSERT INTO bill_payments (bill_id, amount_paise) VALUES (%s, %s), (%s, %s)

    Args:
        connection: Inside a transaction, so that all rows are added or none.
        table, columns, ending: Written by us in the code and never taken from a request: they become part of the statement itself.
        rows: The values. They travel separately from the statement, so they can contain anything. May be empty.
        ending: What comes after the values, such as "RETURNING bill_id".

    Returns:
        What RETURNING gave, for all rows together. Empty without RETURNING.

    Raises:
        psycopg.errors.IntegrityError: If the database refuses one of the rows.
    """
    one_row = "(" + ", ".join(["%s"] * len(columns)) + ")"
    # More rows than fit into one statement are sent as several, one after the other.
    rows_at_once = MOST_VALUES // len(columns)
    returned: list[tuple[Any, ...]] = []
    for start in range(0, len(rows), rows_at_once):
        part = rows[start : start + rows_at_once]
        cursor = connection.execute(
            f"INSERT INTO {table} ({', '.join(columns)}) VALUES {', '.join([one_row] * len(part))} {ending}",
            [value for row in part for value in row],
        )
        # `description` is None if the statement returns no rows, and then there is nothing to read.
        if cursor.description is not None:
            returned.extend(cursor.fetchall())
    return returned
