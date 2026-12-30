"""The monthly report "What medoRa did for you". Every rupee names the bill or credit note that it comes from.

    expiry      money that suppliers gave back for expiring goods, and goods that the counter sold after the owner's "sell first"
    stockouts   profit on sales that would have been missed without an order in time (avoided.py)
    days        days on which every prescription sale was complete
    refills     sales to customers who came back in their rhythm (refills.py)

WHAT IS ADDED UP: only expiry and stockouts. Refills are sales and not profit, and nobody can say that these customers came because of medoRa, as long as medoRa
does not remind them (Phase 18). They stand beside the sum as an estimate.

The report is shown only if value_check.py finds the same numbers in the ledger.
"""

from __future__ import annotations

import dataclasses
from collections import defaultdict
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from cloud.compliance.registers import check_lines
from cloud.database.connection import Connection
from cloud.owner.avoided import Sold, units_saved
from cloud.owner.goals import last_day
from cloud.owner.numbers import NUMBERS
from cloud.owner.refills import returned_in_time
from cloud.reports.sales import BATCH_COST

RULES: dict[str, int] = NUMBERS["value"]
CREDIT, SOLD_FIRST, STOCKOUT, REFILL = "credit", "sold_first", "stockout", "refill"


@dataclasses.dataclass(frozen=True)
class Proof:
    """One amount of the report and where it comes from.

    Attributes:
        kind: credit, sold_first, stockout or refill.
        document: Number of the bill, or of the supplier's credit note.
        source_id: ID of the bill or the credit note.
        line: Line of the bill; 0 for a credit note.
        title: The medicine, or the supplier.
        batch_id: The batch; None for a credit note.
        units: Units that are counted; 0 for a credit note.
        paise: The amount.
        reason_id: The task "sell first" that explains a sold_first; otherwise None.
    """

    kind: str
    document: str
    source_id: UUID
    line: int
    title: str
    batch_id: UUID | None
    units: int
    paise: int
    reason_id: int | None = None


CREDITS = """
SELECT credit_id, note_number, suppliers.name, amount_paise FROM supplier_credits JOIN suppliers USING (tenant_id, supplier_id)
WHERE shop_id = %(shop)s AND claim_id IS NOT NULL AND credited_on BETWEEN %(first)s AND %(last)s ORDER BY credited_on, note_number
"""
# Lines of bills without what came back, whenever it came back. cost_paise: real cost of one unit is paise / units (see BATCH_COST).
LINES = f"""
WITH {BATCH_COST}, back AS (
    SELECT note.tenant_id, note.original_bill_id AS bill_id, returned_line AS line_number, -sum(units) AS units
    FROM bill_lines JOIN bills note USING (tenant_id, bill_id) WHERE note.original_bill_id IS NOT NULL GROUP BY 1, 2, 3
)
SELECT bill_id, bills.number, line_number, product_id, batch_id, (billed_at AT TIME ZONE 'Asia/Kolkata')::date, (line.units - coalesce(back.units, 0))::integer,
       products.name, line.units, taxable_paise, line.total_paise, batch_cost.paise, batch_cost.units, billed_at, customer_id
FROM bills JOIN bill_lines line USING (tenant_id, bill_id) JOIN batch_cost USING (tenant_id, batch_id) JOIN products USING (product_id)
LEFT JOIN back USING (tenant_id, bill_id, line_number)
WHERE bills.shop_id = %(shop)s AND bills.kind = 'sale' AND billed_at >= %(since)s::date::timestamp AT TIME ZONE 'Asia/Kolkata'
  AND billed_at < (%(last)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata' AND line.units > coalesce(back.units, 0)
ORDER BY billed_at, bills.number, line_number
"""
# Deliveries that answered an order, with the stock on the evening before.
DELIVERIES = """
SELECT DISTINCT purchases.received_on, lines.product_id,
       (SELECT coalesce(sum(quantity), 0) FROM stock_movements moved WHERE moved.shop_id = purchases.shop_id AND moved.product_id = lines.product_id
        AND moved.occurred_at < purchases.received_on::timestamp AT TIME ZONE 'Asia/Kolkata')::integer
FROM purchases JOIN purchase_lines lines USING (tenant_id, purchase_id)
WHERE purchases.shop_id = %(shop)s AND order_id IS NOT NULL AND received_on BETWEEN %(since)s AND %(last)s ORDER BY received_on
"""
# Only requests whose sales are all in `lines`. An older one could count units that were sold before. Nothing is lost: goods on this list expire within 8 weeks.
SELL_FIRST = """
SELECT task_id, batch_id, created_at, units FROM pharmacist_tasks
WHERE shop_id = %(shop)s AND kind = 'sell_first' AND created_at >= %(since)s::date::timestamp AT TIME ZONE 'Asia/Kolkata'
  AND created_at < (%(last)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata' ORDER BY task_id
"""
OPEN_DAYS = """
SELECT count(DISTINCT (billed_at AT TIME ZONE 'Asia/Kolkata')::date) FROM bills WHERE shop_id = %(shop)s AND kind = 'sale'
AND billed_at >= %(first)s::date::timestamp AT TIME ZONE 'Asia/Kolkata' AND billed_at < (%(last)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata'
"""
# All purchases of customers with a name, one row per day and product.
VISITS = """
SELECT customer_id, product_id, (billed_at AT TIME ZONE 'Asia/Kolkata')::date AS day FROM bills JOIN bill_lines USING (tenant_id, bill_id)
WHERE bills.shop_id = %(shop)s AND bills.kind = 'sale' AND customer_id IS NOT NULL
  AND billed_at < (%(last)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata' GROUP BY 1, 2, 3 ORDER BY 1, 2, 3
"""


@dataclasses.dataclass(frozen=True)
class SoldLine:
    """A line of a bill with the amounts that the report needs."""

    sold: Sold
    title: str
    all_units: int
    taxable_paise: int
    total_paise: int
    cost_paise: int
    cost_units: int
    billed_at: Any
    customer_id: UUID | None

    def cost_of(self, units: int) -> int:
        """What these units have cost the shop, rounded to paise."""
        return divide(units * self.cost_paise, self.cost_units)

    def profit_of(self, units: int) -> int:
        """Income without GST minus cost."""
        return divide(units * self.taxable_paise, self.all_units) - self.cost_of(units)


def divide(top: int, bottom: int) -> int:
    """Divide and round to the nearest whole number, halves up. Whole numbers only, so no paisa gets lost in fractions."""
    return (2 * top + bottom) // (2 * bottom)


def read_lines(connection: Connection, shop_id: UUID, since: date, last: date) -> list[SoldLine]:
    """All sold lines between two days, in the order of time."""
    rows = connection.execute(LINES, {"shop": shop_id, "since": since, "last": last}).fetchall()
    return [
        SoldLine(Sold(bill, number, line, product, batch, day, units), *rest)
        for bill, number, line, product, batch, day, units, *rest in rows
    ]


def credit_proofs(connection: Connection, values: dict[str, Any]) -> list[Proof]:
    """Credit notes of suppliers that pay an expiry claim."""
    return [
        Proof(CREDIT, number, credit_id, 0, supplier, None, 0, amount)
        for credit_id, number, supplier, amount in connection.execute(CREDITS, values)
    ]


def sold_first_proofs(connection: Connection, values: dict[str, Any], lines: list[SoldLine]) -> list[Proof]:
    """Goods that would have expired, and that the counter sold after the owner had asked for it. At most as many units as were there when he asked."""
    proofs: dict[tuple[UUID, int], Proof] = {}
    for task_id, batch_id, asked_at, units in connection.execute(SELL_FIRST, values).fetchall():
        left = units or 0
        for line in lines:
            sold = line.sold
            key = (sold.bill_id, sold.line)
            if left <= 0 or sold.batch_id != batch_id or line.billed_at < asked_at or key in proofs:
                continue
            counted = min(left, sold.units)
            left -= counted
            # Sales of earlier months use up the units as well, but are counted in their own month.
            proofs[key] = Proof(SOLD_FIRST, sold.bill_number, sold.bill_id, sold.line, line.title, batch_id, counted, line.cost_of(counted), task_id)  # fmt: skip
    month = {(line.sold.bill_id, line.sold.line) for line in lines if line.sold.day >= values["first"]}
    return [proof for key, proof in proofs.items() if key in month]


def stockout_proofs(connection: Connection, values: dict[str, Any], lines: list[SoldLine]) -> list[Proof]:
    """Sales that an order in time has made possible."""
    by_product: dict[UUID, list[Sold]] = defaultdict(list)
    for line in lines:
        by_product[line.sold.product_id].append(line.sold)
    saved: dict[tuple[UUID, int], int] = {}
    for day, product_id, old_stock in connection.execute(DELIVERIES, values).fetchall():
        for key, units in units_saved(old_stock, day, by_product[product_id], RULES["wait_days"]).items():
            # Two deliveries may explain the same sale. It is counted once, with the larger part.
            saved[key] = max(units, saved.get(key, 0))
    proofs = []
    for line in lines:
        sold = line.sold
        units = saved.get((sold.bill_id, sold.line), 0)
        profit = line.profit_of(units) if units else 0
        # A sale with a loss is no help for the shop, so nothing is claimed for it.
        if profit > 0 and sold.day >= values["first"]:
            proofs.append(
                Proof(STOCKOUT, sold.bill_number, sold.bill_id, sold.line, line.title, sold.batch_id, units, profit)
            )  # fmt: skip
    return proofs


def refill_proofs(connection: Connection, values: dict[str, Any], lines: list[SoldLine]) -> list[Proof]:
    """Sales to customers who came back in their rhythm."""
    visits: dict[tuple[UUID, UUID], list[date]] = defaultdict(list)
    for customer_id, product_id, day in connection.execute(VISITS, values):
        visits[(customer_id, product_id)].append(day)
    came_back = {
        (*who, day)
        for who, days in visits.items()
        for place, day in enumerate(days)
        if day >= values["first"] and returned_in_time(days, place)
    }
    return [
        Proof(REFILL, line.sold.bill_number, line.sold.bill_id, line.sold.line, line.title, line.sold.batch_id, line.sold.units, divide(line.total_paise * line.sold.units, line.all_units))
        for line in lines
        if (line.customer_id, line.sold.product_id, line.sold.day) in came_back
    ]  # fmt: skip


def complete_days(connection: Connection, shop_id: UUID, first: date, last: date) -> tuple[int, int]:
    """(days on which everything was complete, days on which something was sold)."""
    row = connection.execute(OPEN_DAYS, {"shop": shop_id, "first": first, "last": last}).fetchone()
    opened = row[0] if row else 0
    bad = {line.day for line in check_lines(connection, shop_id, first, last) if line.problems}
    return opened - len(bad), opened


def value_report(connection: Connection, shop_id: UUID, month: date, today: date) -> dict[str, Any]:
    """The report of one month; for the running month until today.

    Args:
        connection: With a frozen view, because many questions have to agree.
        shop_id: The shop.
        month: The first day of the month.
        today: The day in India.
    """
    last = min(last_day(month), today)
    since = month - timedelta(days=RULES["history_days"])
    values: dict[str, Any] = {"shop": shop_id, "first": month, "last": last, "since": since}
    lines = read_lines(connection, shop_id, since, last)
    first_sold = sold_first_proofs(connection, values, lines)
    taken = {(proof.source_id, proof.line) for proof in first_sold}
    # One sale has one reason: what was sold first is not counted as an avoided stockout again.
    stockouts = [proof for proof in stockout_proofs(connection, values, lines) if (proof.source_id, proof.line) not in taken]  # fmt: skip
    refills = refill_proofs(connection, values, lines)
    expiry = credit_proofs(connection, values) + first_sold
    good, opened = complete_days(connection, shop_id, month, last)
    amounts = {"expiry_paise": sum(proof.paise for proof in expiry), "stockout_paise": sum(proof.paise for proof in stockouts)}  # fmt: skip
    return {
        "month": month,
        "until": last,
        "is_running": last < last_day(month),
        **amounts,
        "total_paise": sum(amounts.values()),
        "stockout_medicines": len({proof.title for proof in stockouts}),
        "complete_days": good,
        "open_days": opened,
        "refill_paise": sum(proof.paise for proof in refills),
        "refills": len(refills),
        "proofs": [*expiry, *stockouts, *refills],
    }
