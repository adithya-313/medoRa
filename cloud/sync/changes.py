"""What has changed since a counter asked the last time.

The answer has two forms:

    full      everything: at the first start, and after a change of the official lists
    not full  only the batches that were touched since then, each with its product and its stock

THE CURSOR. The answer ends with a number, and the counter begins its next question there. It is the oldest transaction that was still running
when we looked (pg_snapshot_xmin). Why not the newest that was finished?

    transaction 101 begins, writes a delivery, and is slow
    transaction 102 begins, writes a sale, and is finished
    a counter asks: it sees 102 but not 101. With "102" as the cursor, it would never hear of 101.
    The oldest running one is 101. The next question therefore finds 101, and 102 once more. Twice is harmless.

SEEN. The answer also says how many events of every counter are in it. The counter then leaves these events out when it calculates its stock.
Everything is read in one frozen view, so that stock and events belong together.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from cloud.counter.data_file import counter_data, rows_as_dicts
from cloud.database.connection import Connection
from cloud.sync.clock import clock_at


def next_cursor(connection: Connection) -> int:
    """The oldest transaction that is still running."""
    row = connection.execute("SELECT pg_snapshot_xmin(pg_current_snapshot())::text").fetchone()
    assert row is not None  # A SELECT without FROM always returns one row.
    return int(row[0])


def needs_everything(connection: Connection, cursor: int | None, newest: int) -> bool:
    """True for the first question, after a change of shared data, or if the database was restored to an earlier state."""
    if cursor is None or cursor > newest:
        return True
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM master_changes WHERE changed_xid >= %s::text::xid8)", (cursor,)
    ).fetchone()
    return bool(row and row[0])


def touched_batches(connection: Connection, shop_id: UUID, cursor: int) -> list[UUID]:
    """The batches of this shop that were touched since the cursor."""
    rows = connection.execute(
        "SELECT DISTINCT batch_id FROM sync_touches WHERE changed_xid >= %s::text::xid8 "
        "AND EXISTS (SELECT 1 FROM stock_movements WHERE shop_id = %s AND stock_movements.batch_id = sync_touches.batch_id)",
        (cursor, shop_id),
    ).fetchall()
    return [row[0] for row in rows]


OWN_SERIALS = """
SELECT financial_year, max(serial) FROM bills JOIN counters ON counters.tenant_id = bills.tenant_id AND counters.shop_id = bills.shop_id
AND counters.letter = bills.counter_letter WHERE counter_id = %s GROUP BY financial_year
"""


def changes_since(
    connection: Connection, shop_id: UUID, counter_id: UUID | None, cursor: int | None, now: datetime
) -> dict[str, Any]:
    """Collect the answer.

    Args:
        connection: Inside a tenant_transaction with a frozen view.
        shop_id: The shop.
        counter_id: Who asks. None while a counter is being set up.
        cursor: From the last answer; None for everything.
        now: The cloud's time.

    Returns:
        The data of cloud/counter/data_file.py, and in addition: cursor, is_full, gone, seen, own_serials, open_tasks, hlc and lan_key.

    Raises:
        LookupError: If this person sees no such shop.
    """
    newest = next_cursor(connection)
    is_full = needs_everything(connection, cursor, newest)
    batches = None if is_full or cursor is None else touched_batches(connection, shop_id, cursor)
    data = counter_data(connection, shop_id, now, only_batches=batches, with_empty_batches=True)
    listed = {batch["batch_id"] for batch in data["batches"]}
    counters = rows_as_dicts(
        connection,
        "SELECT counter_id, letter, last_sequence FROM counters WHERE shop_id = %(shop)s",
        {"shop": shop_id},
    )
    serials = connection.execute(OWN_SERIALS, (counter_id,)).fetchall()
    tasks = connection.execute(
        "SELECT count(*) FROM pharmacist_tasks WHERE shop_id = %s AND solved_at IS NULL", (shop_id,)
    ).fetchone()
    key = connection.execute(
        "SELECT encode(lan_key, 'hex') FROM shop_secrets WHERE shop_id = %s", (shop_id,)
    ).fetchone()
    return data | {
        "cursor": newest,
        "is_full": is_full,
        # Touched, but no longer for sale: the product was switched off.
        "gone": [batch_id for batch_id in batches or [] if batch_id not in listed],
        "hlc": clock_at(now),
        "seen": {str(counter["counter_id"]): counter["last_sequence"] for counter in counters},
        "own_serials": dict(serials),
        "open_tasks": tasks[0] if tasks else 0,
        "lan_key": key[0] if key else None,
    }
