"""Everything that waits for a yes or no of the owner, and requests of the owner to the counter.

    support   medoRa's staff want to look into the shop           POST /access-requests/{id}/decision
    count     somebody has counted the shelf and found differences  POST /stock-counts/{id}/decision
    order     an order is written but not sent                      POST /orders/{id}/steps

The inbox only collects. Each decision goes through the route that already checks it. TO ADD A KIND, for example the drafts of agents in Phase 16: add a query here
and its card in owner/app/screens/Inbox.tsx.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from cloud.audit.log import append_entry
from cloud.database.connection import Connection
from cloud.owner.risk import money_at_risk
from cloud.owner.team import person_of
from cloud.reports.sales import BATCH_COST
from cloud.sync.tasks import add_task

SELL_FIRST, PRINT_PAPERS = "sell_first", "print_papers"

SUPPORT = """
SELECT request_id AS id, requested_at AS since, requester_name AS who, reason, minutes FROM access_requests
WHERE shop_id = %(shop)s AND decision IS NULL ORDER BY requested_at
"""
# may_decide: nobody approves the own count (cloud/stock/counts.py).
COUNTS = f"""
WITH {BATCH_COST}
SELECT count_id AS id, submitted_at AS since, actor AS who, counted_by <> %(person)s AS may_decide,
       count(*) FILTER (WHERE counted_units <> expected_units)::integer AS differences,
       coalesce(sum(round((counted_units - expected_units) * batch_cost.paise::numeric / batch_cost.units)), 0)::bigint AS paise
FROM stock_counts JOIN stock_count_lines USING (tenant_id, count_id) JOIN batch_cost USING (tenant_id, batch_id)
WHERE shop_id = %(shop)s AND state = 'submitted' GROUP BY count_id, submitted_at, actor, counted_by ORDER BY submitted_at
"""
ORDERS = """
SELECT order_id AS id, created_at AS since, purchase_orders.actor AS who, number, suppliers.name AS supplier, expected_on,
       (SELECT count(*) FROM purchase_order_lines lines WHERE lines.order_id = purchase_orders.order_id)::integer AS lines,
       (SELECT coalesce(sum(round(pack_price_paise * units::numeric / units_per_pack)), 0) FROM purchase_order_lines lines
        JOIN products USING (product_id) WHERE lines.order_id = purchase_orders.order_id)::bigint AS paise
FROM purchase_orders JOIN suppliers USING (tenant_id, supplier_id) WHERE shop_id = %(shop)s AND state = 'draft' ORDER BY created_at
"""


def waiting(connection: Connection, shop_id: UUID, person_id: UUID) -> list[dict[str, Any]]:
    """What waits for the owner, the longest wait first inside each kind. People outside come first, because they are waiting now."""
    values = {"shop": shop_id, "person": person_id}
    found: list[dict[str, Any]] = []
    with connection.cursor(row_factory=dict_row) as cursor:
        for kind, query in (("support", SUPPORT), ("count", COUNTS), ("order", ORDERS)):
            # Of "Rahul (3f2c...)", only the name is for people.
            found += [
                {"kind": kind} | row | {"who": person_of(row["who"])[1]}
                for row in cursor.execute(query, values)
            ]
    return found


class AskError(Exception):
    """The counter cannot be asked for this."""


def ask_to_sell_first(connection: Connection, tenant_id: UUID, shop_id: UUID, batch_id: UUID, actor: str, today: date) -> None:  # fmt: skip
    """Put "sell this first" on the list of the counter. A second request for the same batch changes nothing.

    Raises:
        AskError: If the batch is not among those that expire soon.
    """
    batches = money_at_risk(connection, shop_id, today)["batches"]
    batch = next((one for one in batches if one["batch_id"] == batch_id and one["days_left"] >= 0), None)
    if batch is None:
        raise AskError("this batch does not expire soon, or is gone")
    known = connection.execute(
        "SELECT 1 FROM pharmacist_tasks WHERE shop_id = %s AND batch_id = %s AND kind = %s AND solved_at IS NULL",
        (shop_id, batch_id, SELL_FIRST),
    ).fetchone()
    if known:
        return
    row = connection.execute("SELECT product_id FROM batches WHERE batch_id = %s", (batch_id,)).fetchone()
    assert row is not None  # It was found a moment ago.
    detail = f"The owner asks: sell {batch['product']} first, batch {batch['batch_number']}. It expires on {batch['expires_on']:%d %B %Y}"
    add_task(connection, tenant_id, shop_id, SELL_FIRST, detail, product_id=row[0], batch_id=batch_id, units=batch["units"])  # fmt: skip
    append_entry(connection, actor, "counter.asked", "batch", str(batch_id), {"to": SELL_FIRST, "units": batch["units"]})  # fmt: skip


def ask_to_print(connection: Connection, tenant_id: UUID, shop_id: UUID, actor: str) -> None:
    """Put "print the papers for the inspector" on the list of the counter. Twice is the same as once."""
    known = connection.execute(
        "SELECT 1 FROM pharmacist_tasks WHERE shop_id = %s AND kind = %s AND solved_at IS NULL",
        (shop_id, PRINT_PAPERS),
    ).fetchone()
    if known:
        return
    add_task(
        connection, tenant_id, shop_id, PRINT_PAPERS, "The owner asks: print the papers for the inspector now"
    )
    append_entry(connection, actor, "counter.asked", "shop", str(shop_id), {"to": PRINT_PAPERS})
