"""What the pharmacist has to clear up after selling without internet."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid5

from psycopg.rows import dict_row

from cloud.audit.log import append_entry
from cloud.billing.storage import lock_stock
from cloud.database.connection import Connection
from cloud.stock.ledger import NewMovement, record_movement

MOST_TASKS = 200


class TaskError(Exception):
    """The task cannot be solved like this."""


def add_task(
    connection: Connection,
    tenant_id: UUID,
    shop_id: UUID,
    kind: str,
    detail: str,
    *,
    bill_id: UUID | None = None,
    product_id: UUID | None = None,
    batch_id: UUID | None = None,
    units: int | None = None,
) -> None:
    """Write one task. For a batch that is oversold already, there is a task, and one count solves everything."""
    if kind == "oversold" and has_open_task(connection, shop_id, batch_id):
        return
    connection.execute(
        "INSERT INTO pharmacist_tasks (tenant_id, shop_id, kind, bill_id, product_id, batch_id, units, detail) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, shop_id, kind, bill_id, product_id, batch_id, units, detail),
    )


def has_open_task(connection: Connection, shop_id: UUID, batch_id: UUID | None) -> bool:
    """True if somebody already has to count this batch."""
    row = connection.execute(
        "SELECT 1 FROM pharmacist_tasks WHERE shop_id = %s AND batch_id = %s AND kind = 'oversold' AND solved_at IS NULL",
        (shop_id, batch_id),
    ).fetchone()
    return row is not None


# Units come from now, not from the day of the task: later sales and deliveries have changed the stock.
OPEN_TASKS = """
SELECT task_id, task.kind, detail, task.created_at, task.bill_id, bills.number AS bill_number, task.product_id, products.name AS product,
       task.batch_id, batches.batch_number,
       (SELECT coalesce(sum(quantity), 0)::integer FROM stock_movements WHERE shop_id = task.shop_id AND batch_id = task.batch_id)
           AS units_in_stock
FROM pharmacist_tasks task
LEFT JOIN bills USING (tenant_id, bill_id)
LEFT JOIN products USING (product_id)
LEFT JOIN batches ON batches.tenant_id = task.tenant_id AND batches.batch_id = task.batch_id
WHERE task.shop_id = %(shop)s AND solved_at IS NULL AND (%(task)s::bigint IS NULL OR task_id = %(task)s)
ORDER BY task.kind <> 'recalled_sold', task_id LIMIT %(most)s
"""


def open_tasks(connection: Connection, shop_id: UUID, task_id: int | None = None) -> list[dict[str, Any]]:
    """The tasks of a shop. Recalled medicine that was sold comes first, because a patient may have it at home."""
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(OPEN_TASKS, {"shop": shop_id, "task": task_id, "most": MOST_TASKS}).fetchall()


def solve_task(
    connection: Connection,
    tenant_id: UUID,
    shop_id: UUID,
    task_id: int,
    solution: str,
    actor: str,
    counted_units: int | None = None,
) -> int | None:
    """Close a task, and correct the stock if the shelf was counted.

    Example: the stock says -2 and there are 5 strips on the shelf. A row with +7 is added to the ledger; nothing is overwritten.

    Args:
        connection: Inside a tenant_transaction.
        tenant_id: The pharmacy.
        shop_id: The shop.
        task_id: The task.
        solution: What was done, in words.
        actor: Who did it.
        counted_units: For a batch: what really is on the shelf now. None: nothing was counted.

    Returns:
        The stock of the batch afterwards, or None if the task is about no batch.

    Raises:
        TaskError: If there is no such open task, or an oversold batch was not counted.
    """
    row = connection.execute(
        "SELECT kind, product_id, batch_id FROM pharmacist_tasks WHERE shop_id = %s AND task_id = %s AND solved_at IS NULL",
        (shop_id, task_id),
    ).fetchone()
    if row is None:
        raise TaskError("no such open task")
    kind, product_id, batch_id = row
    if kind == "oversold" and counted_units is None:
        raise TaskError("count the shelf first")
    left = None
    if batch_id is not None and counted_units is not None:
        # The lock of all sales, so that nobody sells between counting and writing.
        lock_stock(connection, shop_id, [product_id])
        left = stock_of(connection, shop_id, batch_id)
        if left != counted_units:
            movement = NewMovement(
                shop_id=shop_id,
                product_id=product_id,
                batch_id=batch_id,
                movement_type="adjusted",
                quantity=counted_units - left,
                actor=actor,
                occurred_at=datetime.now(UTC),
                idempotency_key=uuid5(tenant_id, f"task {task_id}"),
                reason=solution,
            )
            record_movement(connection, tenant_id, movement)
            left = counted_units
    solved = connection.execute(
        "UPDATE pharmacist_tasks SET solved_at = now(), solved_by = %s, solution = %s WHERE task_id = %s AND solved_at IS NULL",
        (actor, solution, task_id),
    )
    if solved.rowcount != 1:
        raise TaskError("somebody else has just solved this task")
    append_entry(
        connection,
        actor,
        "task.solved",
        "pharmacist_task",
        str(task_id),
        {"kind": kind, "counted_units": counted_units},
    )
    return left


def stock_of(connection: Connection, shop_id: UUID, batch_id: UUID) -> int:
    """The sum of all movements of a batch in a shop."""
    row = connection.execute(
        "SELECT coalesce(sum(quantity), 0) FROM stock_movements WHERE shop_id = %s AND batch_id = %s",
        (shop_id, batch_id),
    ).fetchone()
    return int(row[0]) if row else 0
