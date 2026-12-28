"""What a pharmacy knows about its suppliers: the deliveries behind the score, prices compared, and the speed of refunds.

Everything here is about the own pharmacy. The only look beyond it is `network`, which goes through a function of the database that returns nothing
about a supplier with fewer than five pharmacies, and never a name, a day or a product (migration 0018).
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from cloud.database.connection import Connection
from cloud.purchasing.scores import (
    Delivery,
    average_rates,
    level,
    lost_margin_paise,
    recent_failures,
    score_supplier,
    success_percent,
)

HISTORY = timedelta(days=2 * 365)
PRICE_HISTORY = timedelta(days=180)
DAYS_PER_MONTH = 30.44

# One row per order that was sent. Goods that came without an order have no agreed day, so they say nothing about lateness.
DELIVERIES = """
SELECT orders.supplier_id, (sent_at AT TIME ZONE 'Asia/Kolkata')::date AS sent_on, expected_on,
       (SELECT min(received_on) FROM purchases WHERE purchases.order_id = orders.order_id) AS delivered_on,
       (SELECT sum(units) FROM purchase_order_lines lines WHERE lines.order_id = orders.order_id)::integer AS ordered_units,
       came.units::integer AS received_units, came.days_left, coalesce(came.has_mismatch, false) AS has_mismatch
FROM purchase_orders orders
LEFT JOIN LATERAL (
    -- Of every product at most as much as was ordered: ten strips too many of one do not replace a missing other.
    SELECT sum(least(got.units, lines.units)) AS units, min(got.days_left) AS days_left, bool_or(got.has_mismatch) AS has_mismatch
    FROM purchase_order_lines lines JOIN LATERAL (
        SELECT sum(greatest(received_units - free_packs * units_per_pack, 0)) AS units, min(expires_on - received_on) AS days_left,
               bool_or(mismatch IS NOT NULL) AS has_mismatch
        FROM purchase_lines JOIN purchases USING (tenant_id, purchase_id) JOIN batches USING (tenant_id, batch_id)
        WHERE purchases.order_id = orders.order_id AND purchase_lines.product_id = lines.product_id
    ) AS got ON true WHERE lines.order_id = orders.order_id
) AS came ON true
WHERE sent_at IS NOT NULL AND expected_on >= %(since)s AND state <> 'draft'
"""
# Price per pack compared with what other suppliers of this pharmacy asked for the same product. 1.05 means: 5% dearer.
PRICES = """
WITH prices AS (
    SELECT supplier_id, product_id, percentile_cont(0.5) WITHIN GROUP (
        ORDER BY (purchase_lines.taxable_paise::numeric / ((packs + free_packs) * units_per_pack))) AS price
    FROM purchase_lines JOIN purchases USING (tenant_id, purchase_id) WHERE received_on >= %(since)s AND packs > 0
    GROUP BY supplier_id, product_id
)
SELECT own.supplier_id, avg(own.price / others.price)::float AS ratio, count(*)::integer AS products
FROM prices own JOIN LATERAL (
    SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY price) AS price FROM prices
    WHERE prices.product_id = own.product_id AND prices.supplier_id <> own.supplier_id
) AS others ON others.price > 0 GROUP BY own.supplier_id
"""
CREDITS = """
SELECT expiry_claims.supplier_id, avg(credited_on - (sent_at AT TIME ZONE 'Asia/Kolkata')::date)::float AS days, count(*)::integer AS credits
FROM supplier_credits JOIN expiry_claims USING (tenant_id, claim_id) WHERE sent_at IS NOT NULL GROUP BY expiry_claims.supplier_id
"""

# Goods that were ordered and did not come although their day is over, with the last known price and MRP of the product.
MISSING = """
SELECT orders.supplier_id, lines.units, coalesce(got.units, 0)::integer, products.units_per_pack, newest.mrp_paise,
       coalesce(lines.pack_price_paise, newest.purchase_price_paise)
FROM purchase_orders orders JOIN purchase_order_lines lines USING (tenant_id, order_id) JOIN products USING (product_id)
JOIN LATERAL (SELECT mrp_paise, purchase_price_paise FROM batches WHERE batches.product_id = lines.product_id
              ORDER BY created_at DESC LIMIT 1) AS newest ON true
LEFT JOIN LATERAL (
    SELECT sum(greatest(received_units - free_packs * units_per_pack, 0)) AS units
    FROM purchase_lines JOIN purchases USING (tenant_id, purchase_id)
    WHERE purchases.order_id = orders.order_id AND purchase_lines.product_id = lines.product_id
) AS got ON true
WHERE sent_at IS NOT NULL AND expected_on >= %(since)s AND (expected_on < %(today)s OR state = 'closed')
"""


def deliveries_by_supplier(connection: Connection, since: date) -> dict[UUID, list[Delivery]]:
    """The orders of this pharmacy, grouped by supplier."""
    found: dict[UUID, list[Delivery]] = defaultdict(list)
    with connection.cursor(row_factory=dict_row) as cursor:
        for row in cursor.execute(DELIVERIES, {"since": since}):
            months = None if row["days_left"] is None else row["days_left"] / DAYS_PER_MONTH
            found[row["supplier_id"]].append(
                Delivery(
                    row["sent_on"],
                    row["expected_on"],
                    row["delivered_on"],
                    row["ordered_units"],
                    row["received_units"] or 0,
                    months,
                    row["has_mismatch"],
                )
            )
    return dict(found)


def scoreboard(connection: Connection, today: date) -> list[dict[str, Any]]:
    """Every supplier with score, reason, lead times, price, refunds and the view of all pharmacies. The best one first, unknown ones last."""
    by_supplier = deliveries_by_supplier(connection, today - HISTORY)
    average = average_rates(by_supplier, today)
    prices = {row[0]: row[1:] for row in connection.execute(PRICES, {"since": today - PRICE_HISTORY})}
    credits = {row[0]: row[1:] for row in connection.execute(CREDITS)}
    suppliers = connection.execute("SELECT supplier_id, name, gstin FROM suppliers ORDER BY name").fetchall()
    gstins = [row[2] for row in suppliers if row[2]]
    network = {
        row[0]: {"pharmacies": row[1], "orders": row[2], "late_share": float(row[3]), "days_late": float(row[4]), "fill_rate": float(row[5])}
        for row in connection.execute("SELECT * FROM network_supplier_rates(%s, %s)", (gstins, today - HISTORY))
    }  # fmt: skip
    lost: dict[UUID, int] = defaultdict(int)
    for supplier_id, *amounts in connection.execute(MISSING, {"since": today - HISTORY, "today": today}):
        lost[supplier_id] += lost_margin_paise(*amounts)
    board = []
    for supplier_id, name, gstin in suppliers:
        deliveries = by_supplier.get(supplier_id, [])
        score = score_supplier(deliveries, today, average)
        ratio, compared = prices.get(supplier_id, (None, 0))
        days, _ = credits.get(supplier_id, (None, 0))
        board.append(
            {
                "supplier_id": supplier_id, "supplier": name, "score": score.score, "level": level(score.score), "basis": score.basis, "orders": score.orders,
                "reason": score.reason, "recent_failures": recent_failures(deliveries, today), "success_percent": success_percent(deliveries, today),
                "lost_margin_paise": lost[supplier_id], "rates": {part: round(rate, 3) for part, rate in score.rates.items()},
                "lead_time_days": score.lead_time_days, "price_ratio": None if ratio is None else round(ratio, 3),
                "products_compared": compared, "credit_days": None if days is None else round(days), "network": network.get(gstin),
            }
        )  # fmt: skip
    return sorted(board, key=lambda row: (row["score"] is None, -(row["score"] or 0), row["supplier"]))


SALES_PER_DAY = """
SELECT product_id, -sum(quantity)::float / %(days)s AS per_day FROM stock_movements
WHERE shop_id = %(shop)s AND (movement_type = 'sold' OR (movement_type = 'returned' AND quantity > 0)) AND occurred_at >= %(since)s
GROUP BY product_id HAVING sum(quantity) < 0
"""
ON_THE_WAY = """
SELECT product_id, sum(units)::integer FROM purchase_order_lines JOIN purchase_orders USING (tenant_id, order_id)
WHERE shop_id = %s AND state IN ('sent', 'part_received') GROUP BY product_id
"""
LAST_SUPPLIER = """
SELECT DISTINCT ON (product_id) product_id, supplier_id, suppliers.name FROM purchase_lines
JOIN purchases USING (tenant_id, purchase_id) JOIN suppliers USING (tenant_id, supplier_id)
WHERE shop_id = %s ORDER BY product_id, received_on DESC, purchase_id
"""
DAYS_OF_SALES, USUAL_LEAD_DAYS, COVER_DAYS = 30, 4, 14


def reorder_list(connection: Connection, shop_id: UUID, today: date) -> list[dict[str, Any]]:
    """What should be ordered now, and from whom.

    A product is on the list when stock and goods on the way do not last until a new order can have arrived. "Can have arrived" uses the supplier's
    P90, so 9 of 10 orders come in time. The amount covers this time and 14 more days, in whole packs.

    This is the simple version: the average of the last 30 days, without seasons. A forecast can later replace `per_day`.
    """
    values = {"shop": shop_id, "days": DAYS_OF_SALES, "since": today - timedelta(days=DAYS_OF_SALES)}
    per_day = dict(connection.execute(SALES_PER_DAY, values).fetchall())
    on_the_way = dict(connection.execute(ON_THE_WAY, (shop_id,)).fetchall())
    suppliers = {row[0]: row[1:] for row in connection.execute(LAST_SUPPLIER, (shop_id,))}
    deliveries = deliveries_by_supplier(connection, today - HISTORY)
    leads = {
        supplier: score_supplier(orders, today).lead_time_days for supplier, orders in deliveries.items()
    }
    rows = connection.execute(
        "SELECT product_id, products.name, units_per_pack, base_unit, coalesce(sum(quantity) FILTER "
        "(WHERE expires_on IS NULL OR expires_on >= %s), 0)::integer FROM current_stock JOIN products USING (product_id) "
        "JOIN batches USING (tenant_id, batch_id, product_id) WHERE shop_id = %s "
        "GROUP BY product_id, products.name, units_per_pack, base_unit",
        (today, shop_id),
    ).fetchall()
    found = []
    for product_id, name, pack, base_unit, units in rows:
        daily = per_day.get(product_id, 0.0)
        supplier_id, supplier = suppliers.get(product_id, (None, None))
        lead = (leads.get(supplier_id) or (USUAL_LEAD_DAYS, USUAL_LEAD_DAYS))[1]
        available = max(units, 0) + on_the_way.get(product_id, 0)
        if daily <= 0 or available >= daily * lead:
            continue
        wanted = daily * (lead + COVER_DAYS) - available
        packs = -(-int(wanted + 0.999) // pack)
        found.append(
            {
                "product_id": product_id, "product": name, "units_in_stock": units, "units_on_the_way": on_the_way.get(product_id, 0),
                "units_per_day": round(daily, 1), "days_left": round(available / daily, 1), "lead_days": lead, "units": packs * pack,
                "packs": packs, "units_per_pack": pack, "base_unit": base_unit, "supplier_id": supplier_id, "supplier": supplier,
            }
        )  # fmt: skip
    return sorted(found, key=lambda row: (row["days_left"], row["product"]))
