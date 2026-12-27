"""The recall inbox of a pharmacy: what is frozen, who decided what, and what was done with the stock.

    store_alerts()         the import program adds alerts; the database freezes matching batches of all pharmacies in the same step
    open_recalls()         what a shop has to look at
    decide()               a person says "it is this medicine" (frozen) or "it is another one" (released)
    return_to_supplier()   the stock leaves the shop, with a stock movement
    note_step()            supplier or Drugs Inspector was informed

Why these steps: the CDSCO guidelines on recall (version of 18 July 2024, section 9) ask the shop to stop selling, to tell its supplier and
its area Drugs Inspector how much it has, and to keep the notice, the stock at that time and the return for inspection.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from cloud.audit.log import append_entry
from cloud.database.connection import Connection
from cloud.recalls.readers import Alert
from cloud.stock.ledger import NewMovement, record_movement

RELEASED, FROZEN = "released", "frozen"
RETURNED = "returned_to_supplier"
# Time to bring the stock back, by class of recall (CDSCO guidelines on recall, section 8). TO CHANGE THIS: a new version of the guidelines.
RETURN_WITHIN = {1: timedelta(hours=72), 2: timedelta(days=10), 3: timedelta(days=30)}


class RecallError(Exception):
    """The step is not possible. `code` is for programs."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclasses.dataclass(frozen=True)
class ImportResult:
    """How many alerts were new, how many were known already, and how many batches in all pharmacies were matched."""

    new_alerts: int
    known_alerts: int
    frozen_batches: int
    possible_batches: int


def store_alerts(
    connection: Connection, alerts: Sequence[Alert], owner_tenant_id: UUID | None = None
) -> list[UUID]:
    """Store alerts that are not known yet. The matching happens inside the database, before this function returns.

    Args:
        connection: For public alerts the import program's own connection; for a letter to one pharmacy its transaction.
        alerts: What was read.
        owner_tenant_id: None for a public alert, or the pharmacy that got the letter.

    Returns:
        The IDs of the new alerts. Alerts that were stored before are left out.
    """
    new_ids: list[UUID] = []
    for alert in alerts:
        alert_id = uuid4()
        values = {
            "alert_id": alert_id,
            "owner_tenant_id": owner_tenant_id,
            "alert_key": alert.alert_key,
            **dataclasses.asdict(alert),
        }
        stored = connection.execute(
            f"INSERT INTO safety_alerts ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))}) ON CONFLICT DO NOTHING",
            tuple(values.values()),
        )
        if stored.rowcount:
            new_ids.append(alert_id)
    return new_ids


def import_alerts(connection: Connection, alerts: Sequence[Alert]) -> ImportResult:
    """Store public alerts and count what they hit. Only for the import program, which sees all pharmacies."""
    new_ids = store_alerts(connection, alerts)
    hits = dict(
        connection.execute(
            "SELECT state, count(DISTINCT (tenant_id, batch_id)) FROM batch_holds WHERE alert_id = ANY (%s) GROUP BY state",
            (new_ids,),
        ).fetchall()
    )
    return ImportResult(
        len(new_ids), len(alerts) - len(new_ids), hits.get(FROZEN, 0), hits.get("possible", 0)
    )


# One row per batch and alert, with the decision that counts now and the stock of the shop.
HOLDS = """
    SELECT hold.hold_id, hold.batch_id, batches.product_id, products.name AS product, batches.batch_number,
           batches.expires_on, suppliers.name AS supplier,
           coalesce(latest.decision, hold.state) AS state, latest.reason AS decision_reason, latest.actor AS decided_by,
           hold.created_at AS held_since, alert.source, alert.kind, alert.recall_class, alert.product_name AS alert_product,
           alert.batch_number AS alert_batch, alert.manufacturer AS alert_manufacturer, alert.expires_on AS alert_expires_on,
           alert.reason, alert.reference, alert.source_url, alert.published_on,
           coalesce((SELECT sum(quantity) FROM current_stock stock
                     WHERE stock.tenant_id = hold.tenant_id AND stock.batch_id = hold.batch_id
                       AND stock.shop_id = %(shop)s), 0)::integer AS units_in_stock
    FROM batch_holds hold
    JOIN safety_alerts alert USING (alert_id)
    JOIN batches USING (tenant_id, batch_id)
    JOIN products ON products.product_id = batches.product_id
    JOIN suppliers ON suppliers.tenant_id = batches.tenant_id AND suppliers.supplier_id = batches.supplier_id
    LEFT JOIN LATERAL (
        SELECT decision, reason, actor FROM hold_decisions
        WHERE hold_decisions.tenant_id = hold.tenant_id AND hold_decisions.hold_id = hold.hold_id
        ORDER BY decision_id DESC LIMIT 1
    ) latest ON true
"""


def rows_of(connection: Connection, query: str, values: dict[str, Any]) -> list[dict[str, Any]]:
    """Run a query and give every row as {column: value}."""
    cursor = connection.execute(query, values)
    names = [column.name for column in cursor.description or ()]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def return_deadline(held_since: datetime, recall_class: int | None) -> datetime:
    """Until when the stock has to be back at the supplier. If nobody has said how dangerous it is, the shortest time counts."""
    return held_since + RETURN_WITHIN[recall_class or 1]


def open_recalls(connection: Connection, shop_id: UUID) -> list[dict[str, Any]]:
    """Everything this shop still has to do: batches that are held and not released, and of which it still has stock.

    Frozen batches come first, then the oldest.
    """
    rows = rows_of(
        connection, f"SELECT * FROM ({HOLDS}) held WHERE state <> 'released' AND units_in_stock > 0 "
        "ORDER BY state = 'frozen' DESC, held_since, hold_id",
        {"shop": shop_id},
    )  # fmt: skip
    return [row | {"return_until": return_deadline(row["held_since"], row["recall_class"])} for row in rows]


def read_hold(connection: Connection, shop_id: UUID, hold_id: int) -> dict[str, Any]:
    """One held batch with all decisions and steps, for the printed papers.

    Raises:
        RecallError: If there is none with this number in this pharmacy.
    """
    found = rows_of(
        connection, f"SELECT * FROM ({HOLDS}) held WHERE hold_id = %(hold)s", {"shop": shop_id, "hold": hold_id}
    )  # fmt: skip
    if not found:
        raise RecallError("unknown_hold", "no such recall")
    values = {"shop": shop_id, "hold": hold_id}
    return found[0] | {
        "return_until": return_deadline(found[0]["held_since"], found[0]["recall_class"]),
        "decisions": rows_of(
            connection,
            "SELECT decision, reason, actor, decided_at FROM hold_decisions WHERE hold_id = %(hold)s ORDER BY decision_id",
            values,
        ),
        "steps": rows_of(
            connection,
            "SELECT step, units, note, actor, recorded_at FROM recall_steps WHERE hold_id = %(hold)s AND shop_id = %(shop)s "
            "ORDER BY step_id",
            values,
        ),
        "units_sold": sold_units(connection, shop_id, found[0]["batch_id"]),
    }


def sold_units(connection: Connection, shop_id: UUID, batch_id: UUID) -> int:
    """How many units of a batch this shop has sold. For a dangerous recall, patients have to be told too (class I)."""
    row = connection.execute(
        "SELECT coalesce(-sum(quantity), 0)::integer FROM stock_movements "
        "WHERE shop_id = %s AND batch_id = %s AND movement_type = 'sold'",
        (shop_id, batch_id),
    ).fetchone()
    return int(row[0]) if row else 0


def decide(
    connection: Connection, tenant_id: UUID, hold_id: int, decision: str, reason: str, actor: str
) -> None:
    """Record what a person found out about a held batch.

    Raises:
        RecallError: If there is no such hold.
    """
    known = connection.execute("SELECT 1 FROM batch_holds WHERE hold_id = %s", (hold_id,)).fetchone()
    if known is None:
        raise RecallError("unknown_hold", "no such recall")
    connection.execute(
        "INSERT INTO hold_decisions (tenant_id, hold_id, decision, reason, actor) VALUES (%s, %s, %s, %s, %s)",
        (tenant_id, hold_id, decision, reason, actor),
    )
    append_entry(connection, actor, f"recall.{decision}", "batch_hold", str(hold_id), {"reason": reason})


def add_step(
    connection: Connection,
    tenant_id: UUID,
    hold_id: int,
    shop_id: UUID,
    step: str,
    units: int,
    note: str,
    actor: str,
    movement_id: int | None = None,
) -> None:
    """Write one step into the record of a recall, with its audit entry."""
    connection.execute(
        "INSERT INTO recall_steps (tenant_id, hold_id, shop_id, step, units, movement_id, note, actor) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, hold_id, shop_id, step, units, movement_id, note, actor),
    )
    details = {"shop_id": str(shop_id), "units": units, "note": note}
    append_entry(connection, actor, f"recall.{step}", "batch_hold", str(hold_id), details)


def note_step(
    connection: Connection, tenant_id: UUID, hold_id: int, shop_id: UUID, step: str, note: str, actor: str
) -> None:
    """Record that supplier or inspector was informed. The stock at this moment is written down with it, as the guidelines ask."""
    hold = read_hold(connection, shop_id, hold_id)
    add_step(connection, tenant_id, hold_id, shop_id, step, hold["units_in_stock"], note, actor)


def return_to_supplier(
    connection: Connection,
    tenant_id: UUID,
    hold_id: int,
    shop_id: UUID,
    note: str,
    idempotency_key: UUID,
    actor: str,
) -> int:
    """Take the whole stock of a frozen batch out of the shop.

    Args:
        note: Supplier and number of the delivery note.
        idempotency_key: Chosen by the program. Sending the same request again returns nothing twice.

    Returns:
        How many units left the shop.

    Raises:
        RecallError: If the batch is not frozen, or nothing is left.
    """
    # The product is locked like for a sale, so that nothing changes between counting and booking.
    hold = read_hold(connection, shop_id, hold_id)
    connection.execute("SELECT lock_stock(%s, %s)", (shop_id, [hold["product_id"]]))
    before = connection.execute(
        "SELECT recall_steps.units FROM recall_steps JOIN stock_movements USING (tenant_id, movement_id) "
        "WHERE hold_id = %s AND stock_movements.idempotency_key = %s",
        (hold_id, idempotency_key),
    ).fetchone()
    if before is not None:
        return int(before[0])
    hold = read_hold(connection, shop_id, hold_id)
    if hold["state"] != FROZEN:
        raise RecallError("not_frozen", "only a frozen batch is returned because of a recall")
    units: int = hold["units_in_stock"]
    if units <= 0:
        raise RecallError("nothing_left", "this shop has no units of the batch")
    movement = NewMovement(
        shop_id=shop_id,
        product_id=hold["product_id"],
        batch_id=hold["batch_id"],
        movement_type="returned",
        quantity=-units,
        actor=actor,
        occurred_at=datetime.now(UTC),
        idempotency_key=idempotency_key,
        reference=f"recall {hold_id}",
        reason=note,
    )
    recorded = record_movement(connection, tenant_id, movement)
    add_step(connection, tenant_id, hold_id, shop_id, RETURNED, units, note, actor, recorded.movement_id)
    return units
