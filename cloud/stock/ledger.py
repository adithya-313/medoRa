"""Add movements to the stock ledger and read the current stock.

Stock works like a bank statement: it is never edited, only added to. Three consequences:
- Every movement also gets an entry in the audit log, saved in the same transaction.
- A mistake is corrected with a new "adjusted" movement that names the row it corrects.
- A till that was offline may send a movement again because it never got the answer. The idempotency key makes
  that harmless: the second copy is recognised and not stored.

Stock may become negative. If a sale was made before its delivery was typed in, that is what really happened,
and refusing the sale would make the ledger wrong. A negative number is a sign that something is missing.

Every function expects to be called inside tenant_transaction.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import datetime
from uuid import UUID, uuid5

from cloud.audit.log import NewEntry, append_entries
from cloud.database.connection import Connection
from cloud.database.rows import insert_rows

MOVEMENT_COLUMNS = (
    "shop_id, product_id, batch_id, movement_type, quantity, actor, occurred_at, idempotency_key, "
    "reference, reason, transfer_id, corrects_movement_id"
)


@dataclasses.dataclass(frozen=True)
class NewMovement:
    """One change of stock to be recorded.

    Attributes:
        shop_id: Store whose stock changes.
        product_id: The product.
        batch_id: The delivery batch of that product.
        movement_type: received, sold, returned, expired, adjusted or transferred.
        quantity: In base units, such as tablets. Positive: stock came in. Negative: stock went out.
        actor: Who did it.
        occurred_at: When it really happened, with time zone.
        idempotency_key: Unique ID chosen by the sender. The same key means the same movement.
        reference: Bill or invoice number, if there is one.
        reason: Why. Required for adjusted.
        transfer_id: Links the two halves of a transfer; empty for everything else.
        corrects_movement_id: The earlier movement this one corrects; only for adjusted.
    """

    shop_id: UUID
    product_id: UUID
    batch_id: UUID
    movement_type: str
    quantity: int
    actor: str
    occurred_at: datetime
    idempotency_key: UUID
    reference: str | None = None
    reason: str | None = None
    transfer_id: UUID | None = None
    corrects_movement_id: int | None = None


@dataclasses.dataclass(frozen=True)
class RecordedMovement:
    """The answer after recording a movement.

    Attributes:
        movement_id: Its number in the ledger.
        already_recorded: True if this exact movement had been stored before and nothing was added now.
    """

    movement_id: int
    already_recorded: bool


@dataclasses.dataclass(frozen=True)
class StockLevel:
    """How much of one batch is in one shop, in base units."""

    product_id: UUID
    batch_id: UUID
    quantity: int


class IdempotencyConflictError(Exception):
    """A key that was used before arrived with different content. Storing or ignoring it would both be wrong."""


def find_by_key(connection: Connection, idempotency_key: UUID) -> tuple[int, NewMovement]:
    """Load the movement that was stored earlier under this key, together with its number.

    Raises:
        IdempotencyConflictError: If the key exists, but belongs to a shop this person may not see.
    """
    row = connection.execute(
        f"SELECT movement_id, {MOVEMENT_COLUMNS} FROM stock_movements WHERE idempotency_key = %s",
        (idempotency_key,),
    ).fetchone()
    if row is None:
        raise IdempotencyConflictError(f"key {idempotency_key} belongs to another movement")
    return row[0], NewMovement(*row[1:])


def record_movement(connection: Connection, tenant_id: UUID, movement: NewMovement) -> RecordedMovement:
    """Add one movement to the ledger and to the audit log.

    The database checks the rest: that shop, batch and product belong together and to this tenant, that the
    quantity goes in the right direction, and that an adjustment has a reason.

    Args:
        connection: Connection inside tenant_transaction for the same tenant.
        tenant_id: Whose stock changes.
        movement: What happened.

    Returns:
        The movement's number, and whether it had been recorded before.

    Raises:
        ValueError: If occurred_at has no time zone. Guessing one could move a sale to another day.
        IdempotencyConflictError: If the key was already used for a different movement.
        psycopg.errors.IntegrityError: If the database refuses the movement.
    """
    return record_movements(connection, tenant_id, [movement])[0]


def record_movements(
    connection: Connection, tenant_id: UUID, movements: Sequence[NewMovement]
) -> list[RecordedMovement]:
    """Add several movements, for example all lines of one bill. Every one is recorded exactly as by record_movement.

    All movements go into the ledger with one statement, and then all entries into the audit log with another one. The first audit entry
    locks the end of the pharmacy's chain until the transaction ends, and everybody else in this pharmacy who changes stock waits for it.
    So it comes as late as possible.

    Example: a bill with 3 lines needs 2 trips to the database instead of 6.

    Args:
        connection: Connection inside tenant_transaction for the same tenant.
        tenant_id: Whose stock changes.
        movements: What happened, in the order in which it should stand in the audit log.

    Returns:
        One answer per movement, in the same order.

    Raises:
        The same as record_movement. Nothing of the transaction may be kept then.
    """
    if any(movement.occurred_at.tzinfo is None for movement in movements):
        raise ValueError("occurred_at needs a time zone")
    rows = insert_rows(
        connection,
        "stock_movements",
        ["tenant_id", *MOVEMENT_COLUMNS.split(", ")],
        # The dataclass attributes and MOVEMENT_COLUMNS are in the same order.
        [(tenant_id, *dataclasses.astuple(movement)) for movement in movements],
        "ON CONFLICT (tenant_id, idempotency_key) DO NOTHING RETURNING idempotency_key, movement_id",
    )
    # Only new movements come back. A key that is missing here was in the ledger before.
    new_ids = {key: int(movement_id) for key, movement_id in rows}
    recorded, entries = [], []
    for movement in movements:
        # pop() takes the number out, so that the same movement twice in one call is new only the first time.
        movement_id = new_ids.pop(movement.idempotency_key, None)
        if movement_id is None:
            recorded.append(recognise(connection, movement))
        else:
            recorded.append(RecordedMovement(movement_id, already_recorded=False))
            entries.append(audit_entry_of(movement, movement_id))
    if entries:
        append_entries(connection, entries)
    return recorded


def recognise(connection: Connection, movement: NewMovement) -> RecordedMovement:
    """Answer for a movement whose key is in the ledger already.

    Raises:
        IdempotencyConflictError: If the key was used for a different movement.
    """
    movement_id, stored = find_by_key(connection, movement.idempotency_key)
    # The actor may differ: a till sends an unanswered movement again after a colleague has signed in. The entry keeps
    # the name of the person who recorded it first.
    if stored != dataclasses.replace(movement, actor=stored.actor):
        raise IdempotencyConflictError(f"key {movement.idempotency_key} belongs to another movement")
    return RecordedMovement(movement_id, already_recorded=True)


def audit_entry_of(movement: NewMovement, movement_id: int) -> NewEntry:
    """The audit entry that belongs to a new movement."""
    return NewEntry(
        actor=movement.actor,
        action=f"stock.{movement.movement_type}",
        entity_type="stock_movement",
        entity_id=str(movement_id),
        details={
            "shop_id": str(movement.shop_id),
            "product_id": str(movement.product_id),
            "batch_id": str(movement.batch_id),
            "quantity": movement.quantity,
            "reference": movement.reference,
            "reason": movement.reason,
            "corrects_movement_id": movement.corrects_movement_id,
        },
    )


def record_transfer(
    connection: Connection, tenant_id: UUID, outgoing: NewMovement, to_shop_id: UUID
) -> tuple[RecordedMovement, RecordedMovement]:
    """Move stock from one shop of a tenant to another.

    A transfer is two movements that belong together: minus in the first shop, plus in the second. When the
    transaction ends, the database checks that they add up to zero.

    Args:
        connection: Connection inside tenant_transaction for the same tenant.
        tenant_id: Owner of both shops.
        outgoing: The half that leaves: type "transferred" with a negative quantity and no transfer_id yet.
        to_shop_id: The shop that receives the stock.

    Returns:
        The two recorded movements: outgoing, then incoming.

    Raises:
        ValueError: If outgoing is not a transfer that leaves a shop, or both shops are the same.
    """
    if outgoing.movement_type != "transferred" or outgoing.quantity >= 0 or outgoing.transfer_id is not None:
        raise ValueError("outgoing must be 'transferred' with a negative quantity and without a transfer_id")
    if outgoing.shop_id == to_shop_id:
        raise ValueError("a transfer needs two different shops")
    # Everything is derived from the one key the till sent, so sending the transfer again finds both halves.
    transfer_id = outgoing.idempotency_key
    leaving = dataclasses.replace(outgoing, transfer_id=transfer_id)
    arriving = dataclasses.replace(
        outgoing,
        shop_id=to_shop_id,
        quantity=-outgoing.quantity,
        transfer_id=transfer_id,
        idempotency_key=uuid5(transfer_id, "arriving"),
    )
    return record_movement(connection, tenant_id, leaving), record_movement(connection, tenant_id, arriving)


def current_stock(connection: Connection, shop_id: UUID, product_id: UUID | None = None) -> list[StockLevel]:
    """Read how much is in stock in one shop, per batch.

    Batches whose movements add up to exactly zero are left out: they are sold out. Negative ones are shown,
    because somebody needs to look into them.

    Args:
        connection: Connection inside tenant_transaction.
        shop_id: The shop.
        product_id: Only this product, or None for everything.
    """
    rows = connection.execute(
        """
        SELECT product_id, batch_id, quantity FROM current_stock
        WHERE shop_id = %(shop)s AND (%(product)s::uuid IS NULL OR product_id = %(product)s)
          AND quantity <> 0
        ORDER BY product_id, batch_id
        """,
        {"shop": shop_id, "product": product_id},
    ).fetchall()
    return [StockLevel(*row) for row in rows]
