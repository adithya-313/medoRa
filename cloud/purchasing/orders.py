"""Purchase orders: draft, sent, part received, received, closed.

    draft ----> sent ----> part_received ----> received ----> closed
      |           |              |
      +-----------+--------------+-----------> closed (nothing more is expected; the reason is kept)

STEPS holds every step that exists. The same list stands in the database (migration 0018), so nothing can go around it.

An order is overdue when its day has passed and goods are still missing. Overdue orders are not stored anywhere: they are found by looking,
so a reminder can be neither doubled nor forgotten.

Read next: invoices.py, which moves an order on when goods arrive.
"""

from __future__ import annotations

import dataclasses
from datetime import date
from typing import Any
from uuid import UUID, uuid4

from psycopg.rows import dict_row

from cloud.audit.log import append_entry
from cloud.database.connection import Connection

DRAFT, SENT, PART_RECEIVED, RECEIVED, CLOSED = "draft", "sent", "part_received", "received", "closed"
STEPS: dict[str, tuple[str, ...]] = {
    DRAFT: (SENT, CLOSED),
    SENT: (PART_RECEIVED, RECEIVED, CLOSED),
    PART_RECEIVED: (RECEIVED, CLOSED),
    RECEIVED: (CLOSED,),
    CLOSED: (),
}
# How an order can reach the supplier. Marg ERP and Pharmarack offer no public interface that we could confirm; when we get access, they
# become further entries with a program behind them. Until then the order goes out on paper or as a file that both can read in.
CHANNELS = ("printed", "file")


class PurchaseError(Exception):
    """A purchase, order, claim or import cannot be done like this. `code` is a short word that never changes."""

    def __init__(self, code: str, message: str) -> None:
        """Keep the word for the program and the text for the person."""
        super().__init__(message)
        self.code = code


@dataclasses.dataclass(frozen=True)
class OrderLine:
    """One product of an order. `units` are tablets, not strips. The price is per pack and without GST; None: not agreed."""

    product_id: UUID
    units: int
    pack_price_paise: int | None = None


def may_step(state: str, wanted: str) -> bool:
    """True if this step exists. Example: may_step("sent", "draft") -> False."""
    return wanted in STEPS[state]


def create_order(
    connection: Connection,
    tenant_id: UUID,
    shop_id: UUID,
    supplier_id: UUID,
    lines: list[OrderLine],
    expected_on: date | None,
    actor: str,
) -> UUID:
    """Write a draft. Returns its ID. The database gives it the shop's next number."""
    if not lines or len({line.product_id for line in lines}) != len(lines):
        raise PurchaseError("lines", "an order needs at least one product, and every product only once")
    order_id = uuid4()
    connection.execute(
        "INSERT INTO purchase_orders (tenant_id, order_id, shop_id, supplier_id, number, expected_on, actor) "
        "VALUES (%s, %s, %s, %s, 0, %s, %s)",
        (tenant_id, order_id, shop_id, supplier_id, expected_on, actor),
    )
    for number, line in enumerate(lines, start=1):
        connection.execute(
            "INSERT INTO purchase_order_lines (tenant_id, order_id, line_number, product_id, units, pack_price_paise) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (tenant_id, order_id, number, line.product_id, line.units, line.pack_price_paise),
        )
    append_entry(connection, actor, "order.created", "purchase_order", str(order_id), {"lines": len(lines)})
    return order_id


def lock_order(connection: Connection, order_id: UUID) -> dict[str, Any]:
    """Read an order and keep it for us until the end of the transaction."""
    with connection.cursor(row_factory=dict_row) as cursor:
        row = cursor.execute(
            "SELECT order_id, shop_id, supplier_id, state, expected_on FROM purchase_orders WHERE order_id = %s FOR UPDATE",
            (order_id,),
        ).fetchone()
    if row is None:
        raise PurchaseError("no_order", "there is no such order")
    return row


def step_to(
    connection: Connection,
    order_id: UUID,
    wanted: str,
    actor: str,
    *,
    expected_on: date | None = None,
    through: str | None = None,
    reason: str | None = None,
) -> None:
    """Take one step.

    Args:
        connection: Inside a tenant_transaction.
        order_id: The order.
        wanted: The new state.
        actor: Who does it.
        expected_on: For sending: the agreed day, unless the draft has one.
        through: For sending: one of CHANNELS.
        reason: For closing an order of which goods are still missing.

    Raises:
        PurchaseError: wrong_step if there is no such step, no_day without an agreed day, no_reason without a reason.
    """
    order = lock_order(connection, order_id)
    if not may_step(order["state"], wanted):
        raise PurchaseError("wrong_step", f"an order that is {order['state']} cannot become {wanted}")
    day = expected_on or order["expected_on"]
    if wanted == SENT and (day is None or through not in CHANNELS):
        raise PurchaseError("no_day", "sending needs the agreed day and a way: " + " or ".join(CHANNELS))
    is_missing_goods = order["state"] in (SENT, PART_RECEIVED)
    if wanted == CLOSED and is_missing_goods and not (reason or "").strip():
        raise PurchaseError("no_reason", "say why nothing more is expected")
    connection.execute(
        "UPDATE purchase_orders SET state = %(state)s, expected_on = %(day)s, "
        "sent_at = CASE WHEN %(state)s = 'sent' THEN now() ELSE sent_at END, "
        "sent_through = coalesce(%(through)s, sent_through), "
        "closed_at = CASE WHEN %(state)s = 'closed' THEN now() END, close_reason = %(reason)s WHERE order_id = %(order)s",
        {"state": wanted, "day": day, "through": through, "reason": reason, "order": order_id},
    )
    details = {"from": order["state"], "to": wanted, "reason": reason}
    append_entry(connection, actor, "order.step", "purchase_order", str(order_id), details)


# Free goods do not count: "10 + 1" fills an order of 10, not of 11.
RECEIVED_UNITS = """
SELECT product_id, sum(greatest(received_units - free_packs * units_per_pack, 0))::integer AS received
FROM purchase_lines JOIN purchases USING (tenant_id, purchase_id) WHERE order_id = %(order)s GROUP BY product_id
"""


def state_after_delivery(ordered: dict[UUID, int], received: dict[UUID, int]) -> str:
    """Complete, or is something missing? Too much of one product does not make up for another one."""
    is_complete = all(received.get(product, 0) >= units for product, units in ordered.items())
    return RECEIVED if is_complete else PART_RECEIVED


def note_delivery(connection: Connection, order_id: UUID, actor: str) -> str:
    """Move an order on after goods have arrived. Returns the new state."""
    ordered = dict(
        connection.execute(
            "SELECT product_id, units FROM purchase_order_lines WHERE order_id = %s", (order_id,)
        ).fetchall()
    )
    received = dict(connection.execute(RECEIVED_UNITS, {"order": order_id}).fetchall())
    wanted = state_after_delivery(ordered, received)
    state = str(lock_order(connection, order_id)["state"])
    if state != wanted:
        step_to(connection, order_id, wanted, actor)
    return wanted


ORDERS = """
SELECT order_id, number, state, supplier_id, suppliers.name AS supplier, expected_on, sent_at, created_at, close_reason,
       count(*)::integer AS products,
       CASE WHEN state IN ('sent', 'part_received') AND expected_on < %(today)s THEN %(today)s - expected_on ELSE 0 END AS days_overdue
FROM purchase_orders JOIN suppliers USING (tenant_id, supplier_id) JOIN purchase_order_lines USING (tenant_id, order_id)
WHERE shop_id = %(shop)s AND (%(only_open)s IS FALSE OR state NOT IN ('closed', 'received'))
GROUP BY purchase_orders.tenant_id, order_id, suppliers.name ORDER BY days_overdue DESC, number DESC LIMIT 200
"""


def list_orders(
    connection: Connection, shop_id: UUID, today: date, only_open: bool = False
) -> list[dict[str, Any]]:
    """The orders of a shop. Overdue ones come first, the longest wait at the top."""
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(ORDERS, {"shop": shop_id, "today": today, "only_open": only_open}).fetchall()


ORDER_LINES = """
SELECT line_number, lines.product_id, products.name AS product, units_per_pack, base_unit, units, pack_price_paise,
       coalesce((SELECT sum(greatest(received_units - free_packs * found.units_per_pack, 0)) FROM purchase_lines found
                 JOIN purchases USING (tenant_id, purchase_id)
                 WHERE purchases.order_id = lines.order_id AND found.product_id = lines.product_id), 0)::integer AS received_units
FROM purchase_order_lines lines JOIN products USING (product_id) WHERE lines.order_id = %s ORDER BY line_number
"""


def read_order(connection: Connection, order_id: UUID, today: date) -> dict[str, Any]:
    """One order with its lines."""
    with connection.cursor(row_factory=dict_row) as cursor:
        order = cursor.execute(
            "SELECT order_id, number, state, shop_id, supplier_id, suppliers.name AS supplier, suppliers.gstin, expected_on, sent_at, "
            "sent_through, close_reason, shops.name AS shop FROM purchase_orders JOIN suppliers USING (tenant_id, supplier_id) "
            "JOIN shops USING (tenant_id, shop_id) WHERE order_id = %s",
            (order_id,),
        ).fetchone()
        if order is None:
            raise PurchaseError("no_order", "there is no such order")
        lines = cursor.execute(ORDER_LINES, (order_id,)).fetchall()
    is_waiting = order["state"] in (SENT, PART_RECEIVED) and order["expected_on"] < today
    days_overdue = (today - order["expected_on"]).days if is_waiting else 0
    return order | {"lines": lines, "days_overdue": days_overdue, "reminder": reminder(order, days_overdue)}


def reminder(order: dict[str, Any], days_overdue: int) -> str | None:
    """A text that the shop can send to the supplier. None: there is nothing to remind of.

    Example: "Order 12 of Sunrise Medicals was promised for 20 December and is 3 days late. When will it come?"
    """
    if days_overdue <= 0:
        return None
    day = order["expected_on"]
    days = "1 day" if days_overdue == 1 else f"{days_overdue} days"
    part = "the rest of " if order["state"] == PART_RECEIVED else ""
    return f"{part.capitalize() if part else ''}{'o' if part else 'O'}rder {order['number']} of {order['shop']} was promised for {day.day} {day:%B} and is {days} late. When will it come?"


def order_file(order: dict[str, Any]) -> str:
    """The order as a table that Excel, Marg and others can read in. Amounts in packs, because suppliers sell packs."""
    rows = ["Order,Product,Pack,Packs"]
    for line in order["lines"]:
        packs = -(-line["units"] // line["units_per_pack"])  # rounded up: nobody sells half a strip
        name = line["product"].replace('"', "'")
        rows.append(f'{order["number"]},"{name}",{line["units_per_pack"]},{packs}')
    return "\n".join(rows) + "\n"
