"""Sales, margins and what does not sell.

All numbers come from the bills and the stock ledger themselves, never from a second table that could differ. Returns are bills with negative
amounts, so sums subtract them by themselves. The days are days in India.

THE REAL COST of a tablet: everything that was paid for a batch without GST, divided by all tablets of it, also the free ones. "10 + 1" strips for
₹800 cost ₹72.73 per strip and not ₹80. GST is no cost, because the shop gets it back from the tax office.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from cloud.database.connection import Connection

IN_PERIOD = "bills.shop_id = %(shop)s AND (billed_at AT TIME ZONE 'Asia/Kolkata')::date BETWEEN %(first)s AND %(last)s"
BY_DAY = f"""
SELECT (billed_at AT TIME ZONE 'Asia/Kolkata')::date AS day, count(*) FILTER (WHERE kind = 'sale')::integer AS bills,
       count(*) FILTER (WHERE kind = 'return')::integer AS returns, sum(payable_paise)::bigint AS payable_paise,
       sum(round_off_paise)::bigint AS round_off_paise
FROM bills WHERE {IN_PERIOD} GROUP BY day ORDER BY day
"""
BY_WAY = f"""
SELECT method, sum(amount_paise)::bigint AS amount_paise FROM bill_payments JOIN bills USING (tenant_id, bill_id)
WHERE {IN_PERIOD} GROUP BY method ORDER BY method
"""
SUMS = f"""
SELECT coalesce(sum(gross_paise), 0)::bigint AS gross_paise, coalesce(sum(discount_paise), 0)::bigint AS discount_paise,
       coalesce(sum(taxable_paise), 0)::bigint AS taxable_paise,
       coalesce(sum(cgst_paise + sgst_paise + igst_paise), 0)::bigint AS tax_paise, coalesce(sum(bill_lines.total_paise), 0)::bigint AS total_paise
FROM bill_lines JOIN bills USING (tenant_id, bill_id) WHERE {IN_PERIOD}
"""


def sales_report(connection: Connection, shop_id: UUID, first: date, last: date) -> dict[str, Any]:
    """What was sold between two days, both included.

    `is_complete` compares three ways to the same amount: lines plus rounding, bills, and payments. They come from three tables.
    """
    values = {"shop": shop_id, "first": first, "last": last}
    with connection.cursor(row_factory=dict_row) as cursor:
        days = cursor.execute(BY_DAY, values).fetchall()
        ways = cursor.execute(BY_WAY, values).fetchall()
        sums = cursor.execute(SUMS, values).fetchone() or {}
    payable = sum(day["payable_paise"] for day in days)
    rounding = sum(day["round_off_paise"] for day in days)
    paid = sum(way["amount_paise"] for way in ways)
    is_complete = payable == sums["total_paise"] + rounding == paid
    return {
        "first": first, "last": last, "days": days, "payments": ways, **sums, "round_off_paise": rounding, "payable_paise": payable,
        "bills": sum(day["bills"] for day in days), "returns": sum(day["returns"] for day in days), "is_complete": is_complete,
    }  # fmt: skip


# paise and units per batch: what all its deliveries have cost together. Without an invoice in medoRa, the batch's own purchase price counts.
BATCH_COST = """
batch_cost AS (
    SELECT batches.tenant_id, batches.batch_id, coalesce(paid.paise, purchase_price_paise) AS paise,
           coalesce(paid.units, products.units_per_pack) AS units
    FROM batches JOIN products USING (product_id) LEFT JOIN (
        SELECT tenant_id, batch_id, sum(taxable_paise)::bigint AS paise, sum((packs + free_packs) * units_per_pack)::bigint AS units
        FROM purchase_lines GROUP BY tenant_id, batch_id
    ) AS paid USING (tenant_id, batch_id)
)
"""
MARGIN = f"""
WITH {BATCH_COST}, sold AS (
    SELECT bill_lines.tenant_id, bill_lines.product_id, batch_id, sum(bill_lines.units) AS units, sum(taxable_paise) AS taxable
    FROM bill_lines JOIN bills USING (tenant_id, bill_id) WHERE {IN_PERIOD} GROUP BY bill_lines.tenant_id, bill_lines.product_id, batch_id
)
SELECT product_id, products.name AS product, sum(sold.units)::integer AS units, base_unit, sum(taxable)::bigint AS taxable_paise,
       sum(round(sold.units * batch_cost.paise::numeric / batch_cost.units))::bigint AS cost_paise
FROM sold JOIN batch_cost USING (tenant_id, batch_id) JOIN products USING (product_id)
GROUP BY product_id, products.name, base_unit ORDER BY sum(taxable) DESC, products.name
"""


def margin_report(connection: Connection, shop_id: UUID, first: date, last: date) -> dict[str, Any]:
    """Income without GST minus the real cost, per product. The sum of the income equals the taxable amount of all bills."""
    values = {"shop": shop_id, "first": first, "last": last}
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(MARGIN, values).fetchall()
        sums = cursor.execute(SUMS, values).fetchone() or {}
    products = [row | {"margin_paise": row["taxable_paise"] - row["cost_paise"]} for row in rows]
    income, cost = sum(row["taxable_paise"] for row in rows), sum(row["cost_paise"] for row in rows)
    return {
        "first": first, "last": last, "products": products, "taxable_paise": income, "cost_paise": cost, "margin_paise": income - cost,
        "is_complete": income == sums["taxable_paise"],
    }  # fmt: skip


SHELF = f"""
WITH {BATCH_COST}, moves AS (
    SELECT product_id, max(occurred_at) FILTER (WHERE movement_type = 'sold') AS last_sold_at,
           -coalesce(sum(quantity) FILTER (WHERE movement_type = 'sold' AND occurred_at >= %(since)s), 0) AS sold_units
    FROM stock_movements WHERE shop_id = %(shop)s GROUP BY product_id
)
SELECT product_id, products.name AS product, base_unit, sum(quantity)::integer AS units, min(expires_on) AS first_expiry,
       sum(round(quantity * batch_cost.paise::numeric / batch_cost.units))::bigint AS value_paise,
       (max(last_sold_at) AT TIME ZONE 'Asia/Kolkata')::date AS last_sold_on, max(sold_units)::integer AS sold_units
FROM current_stock JOIN batches USING (tenant_id, batch_id, product_id) JOIN batch_cost USING (tenant_id, batch_id)
JOIN products USING (product_id) JOIN moves USING (product_id)
WHERE shop_id = %(shop)s AND quantity > 0 GROUP BY product_id, products.name, base_unit ORDER BY value_paise DESC, products.name
"""
DEAD, SLOW, MOVING = "dead", "slow", "moving"


def shelf_kind(units: int, sold_units: int, days: int) -> str:
    """dead: nothing sold in this time. slow: the stock lasts longer than twice this time. Example for 90 days: 200 left, 60 sold -> slow."""
    if sold_units <= 0:
        return DEAD
    return SLOW if units > 2 * sold_units else MOVING


def shelf_report(connection: Connection, shop_id: UUID, today: date, days: int = 90) -> dict[str, Any]:
    """Money that lies on the shelf: dead stock and slow movers. `value_paise` is everything, also what sells well."""
    values = {"shop": shop_id, "since": today - timedelta(days=days)}
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(SHELF, values).fetchall()
    products = [row | {"kind": shelf_kind(row["units"], row["sold_units"], days)} for row in rows]
    by_kind = {
        kind: sum(row["value_paise"] for row in products if row["kind"] == kind)
        for kind in (DEAD, SLOW, MOVING)
    }
    return {
        "days": days,
        "value_paise": sum(by_kind.values()),
        "by_kind": by_kind,
        "products": [row for row in products if row["kind"] != MOVING],
    }
