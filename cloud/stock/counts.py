"""Counting the shelves: count, submit, approve.

    start_count --> count_batch (again and again) --> submit_count --> decide_count: approved or rejected
                                                                             |
                                              one "adjusted" movement for every difference

FOUR EYES: whoever has counted cannot approve. Otherwise one person alone could take a strip and make it disappear from the books. In a shop where
only one person works, the owner approves from the phone.

Between counting and approving, selling goes on. So not the counted number is written into the ledger, but the difference that was found at the moment
of counting. Example: the ledger said 100, 97 were counted, later 10 are sold. The approval writes -3, and 87 are left.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

from psycopg.rows import dict_row

from cloud.audit.log import append_entry
from cloud.billing.storage import lock_stock
from cloud.database.connection import Connection
from cloud.stock.ledger import NewMovement, record_movement

OPEN, SUBMITTED, APPROVED, REJECTED = "open", "submitted", "approved", "rejected"


class CountError(Exception):
    """This cannot be done with a count. `code` is a short word that never changes."""

    def __init__(self, code: str, message: str) -> None:
        """Keep the word for the program and the text for the person."""
        super().__init__(message)
        self.code = code


def start_count(connection: Connection, tenant_id: UUID, shop_id: UUID, person_id: UUID, actor: str) -> UUID:
    """Begin a count."""
    count_id = uuid4()
    connection.execute(
        "INSERT INTO stock_counts (tenant_id, count_id, shop_id, counted_by, actor) VALUES (%s, %s, %s, %s, %s)",
        (tenant_id, count_id, shop_id, person_id, actor),
    )
    append_entry(connection, actor, "count.started", "stock_count", str(count_id), {})
    return count_id


def lock_count(connection: Connection, count_id: UUID, wanted: str) -> dict[str, Any]:
    """Read a count, keep it for us, and check its state."""
    with connection.cursor(row_factory=dict_row) as cursor:
        count = cursor.execute(
            "SELECT * FROM stock_counts WHERE count_id = %s FOR UPDATE", (count_id,)
        ).fetchone()
    if count is None:
        raise CountError("no_count", "there is no such count")
    if count["state"] != wanted:
        raise CountError("wrong_step", f"this count is {count['state']}")
    return count


def count_batch(
    connection: Connection,
    tenant_id: UUID,
    count_id: UUID,
    batch_id: UUID,
    counted_units: int,
    reason: str | None,
) -> int:
    """Write down what lies on the shelf. Counting a batch again replaces the first number.

    Returns:
        The difference to the ledger: -3 if three are missing.

    Raises:
        CountError: no_reason if there is a difference and nobody says why.
    """
    count = lock_count(connection, count_id, OPEN)
    batch = connection.execute("SELECT product_id FROM batches WHERE batch_id = %s", (batch_id,)).fetchone()
    if batch is None:
        raise CountError("no_batch", "there is no such batch")
    # Nobody sells this product while we compare.
    lock_stock(connection, count["shop_id"], [batch[0]])
    row = connection.execute(
        "SELECT coalesce(sum(quantity), 0) FROM stock_movements WHERE shop_id = %s AND batch_id = %s",
        (count["shop_id"], batch_id),
    ).fetchone()
    expected = int(row[0]) if row else 0
    if counted_units != expected and not (reason or "").strip():
        raise CountError("no_reason", f"the books say {expected}. Count once more, or say what happened")
    connection.execute(
        "INSERT INTO stock_count_lines (tenant_id, count_id, batch_id, product_id, expected_units, counted_units, reason) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (tenant_id, count_id, batch_id) DO UPDATE SET "
        "expected_units = EXCLUDED.expected_units, counted_units = EXCLUDED.counted_units, reason = EXCLUDED.reason, counted_at = now()",
        (tenant_id, count_id, batch_id, batch[0], expected, counted_units, reason),
    )
    return counted_units - expected


def submit_count(connection: Connection, count_id: UUID, actor: str) -> None:
    """The count is complete and waits for somebody else's approval."""
    lock_count(connection, count_id, OPEN)
    row = connection.execute(
        "SELECT count(*) FROM stock_count_lines WHERE count_id = %s", (count_id,)
    ).fetchone()
    if row is None or row[0] == 0:
        raise CountError("empty", "nothing was counted yet")
    connection.execute(
        "UPDATE stock_counts SET state = 'submitted', submitted_at = now() WHERE count_id = %s", (count_id,)
    )
    append_entry(connection, actor, "count.submitted", "stock_count", str(count_id), {"batches": int(row[0])})


def decide_count(
    connection: Connection, tenant_id: UUID, count_id: UUID, is_approved: bool, person_id: UUID, actor: str
) -> int:
    """Approve or reject. An approval writes one movement for every difference.

    Returns:
        The number of corrected batches.

    Raises:
        CountError: own_count if the same person has counted.
    """
    count = lock_count(connection, count_id, SUBMITTED)
    if count["counted_by"] == person_id:
        raise CountError("own_count", "somebody else has to approve what you have counted")
    lines = connection.execute(
        "SELECT batch_id, product_id, counted_units - expected_units, reason FROM stock_count_lines "
        "WHERE count_id = %s AND counted_units <> expected_units ORDER BY batch_id",
        (count_id,),
    ).fetchall()
    if is_approved:
        lock_stock(connection, count["shop_id"], [line[1] for line in lines])
        for batch_id, product_id, difference, reason in lines:
            movement = NewMovement(
                shop_id=count["shop_id"],
                product_id=product_id,
                batch_id=batch_id,
                movement_type="adjusted",
                quantity=difference,
                actor=actor,
                occurred_at=datetime.now(UTC),
                idempotency_key=uuid5(count_id, str(batch_id)),
                reference="Stock count",
                reason=reason,
            )
            record_movement(connection, tenant_id, movement)
    state = APPROVED if is_approved else REJECTED
    connection.execute(
        "UPDATE stock_counts SET state = %s, decided_at = now(), decided_by = %s WHERE count_id = %s",
        (state, actor, count_id),
    )
    details = {"differences": len(lines), "counted_by": count["actor"]}
    append_entry(connection, actor, f"count.{state}", "stock_count", str(count_id), details)
    return len(lines) if is_approved else 0


COUNTS = """
SELECT count_id, state, actor, counted_by, created_at, submitted_at, decided_at, decided_by,
       (SELECT count(*) FROM stock_count_lines WHERE stock_count_lines.count_id = stock_counts.count_id)::integer AS batches,
       (SELECT count(*) FROM stock_count_lines WHERE stock_count_lines.count_id = stock_counts.count_id
        AND counted_units <> expected_units)::integer AS differences
FROM stock_counts WHERE shop_id = %s ORDER BY state NOT IN ('open', 'submitted'), created_at DESC LIMIT 100
"""


def list_counts(connection: Connection, shop_id: UUID) -> list[dict[str, Any]]:
    """The counts of a shop, open ones first."""
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(COUNTS, (shop_id,)).fetchall()


COUNT_LINES = """
SELECT batch_id, products.name AS product, batch_number, expires_on, units_per_pack, base_unit, expected_units, counted_units,
       counted_units - expected_units AS difference, reason
FROM stock_count_lines JOIN products USING (product_id) JOIN batches USING (tenant_id, batch_id)
WHERE count_id = %s ORDER BY counted_units = expected_units, products.name, batch_number
"""
# What should be counted, without the number in the books, because one easily "counts" what one has just read. Everything that has stock, with the batches that nobody has counted for the longest time first.
TO_COUNT = """
SELECT batches.batch_id, products.name AS product, batch_number, expires_on, units_per_pack, base_unit,
       (SELECT max(counted_at) FROM stock_count_lines WHERE stock_count_lines.batch_id = batches.batch_id) AS last_counted_at
FROM current_stock JOIN batches USING (tenant_id, batch_id, product_id) JOIN products USING (product_id)
WHERE shop_id = %(shop)s AND (quantity <> 0) AND (%(typed)s = '' OR products.name ILIKE %(typed)s || '%%' OR batch_number ILIKE %(typed)s || '%%')
  AND NOT EXISTS (SELECT 1 FROM stock_count_lines WHERE stock_count_lines.count_id = %(count)s AND stock_count_lines.batch_id = batches.batch_id)
ORDER BY last_counted_at NULLS FIRST, products.name, batch_number LIMIT 50
"""


def read_count(connection: Connection, count_id: UUID, typed: str = "") -> dict[str, Any]:
    """A count with its lines, those with a difference first, and what could be counted next."""
    with connection.cursor(row_factory=dict_row) as cursor:
        count = cursor.execute(
            "SELECT count_id, shop_id, state, actor, counted_by, created_at FROM stock_counts WHERE count_id = %s",
            (count_id,),
        ).fetchone()
        if count is None:
            raise CountError("no_count", "there is no such count")
        lines = cursor.execute(COUNT_LINES, (count_id,)).fetchall()
        cleaned = typed.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        rest = cursor.execute(
            TO_COUNT, {"shop": count["shop_id"], "typed": cleaned, "count": count_id}
        ).fetchall()
    return count | {"lines": lines, "to_count": rest if count["state"] == OPEN else []}
