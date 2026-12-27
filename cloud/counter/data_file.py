"""Everything a counter needs to sell without internet, as one file.

What is in it: the shop, its products with batches and stock, and the legal rules. The counter's own program (desktop/src/counter) decides with
these facts exactly as cloud/compliance and cloud/billing decide with the database.

THE LAW CHANGES WHILE THE COUNTER IS OFFLINE. So the file does not only hold today's answer. For every day on which a known law begins or ends,
the database is asked again, and the counter gets the answers with their first day:

    Strong tonic   from 2026-12-28: no prescription      from 2027-01-09: Schedule H1

cloud/sync/changes.py sends the file, and later only what has changed in it.
Read next: desktop/src/counter/facts.ts, which uses the file.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from cloud.billing.storage import INDIA
from cloud.database.connection import Connection

FORMAT = 1
# Tables whose rows are in force for some time.
DATED_TABLES = ("schedule_rules", "banned_combinations", "compliance_rules")


def rows_as_dicts(connection: Connection, query: str, values: dict[str, Any]) -> list[dict[str, Any]]:
    """Run a query and name the values of every row after their columns."""
    cursor = connection.execute(query, values)
    names = [column.name for column in cursor.description or []]
    return [dict(zip(names, row, strict=True)) for row in cursor.fetchall()]


def days_of_change(connection: Connection, today: date) -> list[date]:
    """Today, and every later day on which a law that we know begins or ends. Example: 28 December 2026, 9 January 2027, 1 July 2027."""
    parts = [
        f"SELECT {column} AS day FROM {table} WHERE {column} > %(today)s"
        for table in DATED_TABLES
        for column in ("starts_on", "ends_on")
    ]
    rows = connection.execute(f"{' UNION '.join(parts)} ORDER BY day", {"today": today}).fetchall()
    return [today, *(row[0] for row in rows)]


# All products of which the shop has, or once had, a batch on the shelf.
PRODUCTS = """
SELECT product_id, products.name, products.gtin, hsn_code, gst_rate_basis_points, base_unit, units_per_pack, is_discreet,
       manufacturers.name AS manufacturer,
       (SELECT string_agg(salts.name, ' + ' ORDER BY salts.name) FROM product_compositions JOIN salts USING (salt_id)
        WHERE product_compositions.product_id = products.product_id) AS salts
FROM products LEFT JOIN manufacturers USING (manufacturer_id)
WHERE is_active AND product_id IN (SELECT product_id FROM stock_movements WHERE shop_id = %(shop)s)
  AND (%(batches)s::uuid[] IS NULL OR product_id IN (SELECT product_id FROM batches WHERE batch_id = ANY(%(batches)s)))
ORDER BY products.name, product_id
"""
# What the law says about one product on one day: the same functions as in cloud/compliance/facts.py.
LEGAL_STATE = """
SELECT product_id, prescription_class(product_id, %(day)s) AS prescription_class,
       is_systemic_antibiotic(product_id) AS is_antibiotic,
       (SELECT string_agg(coalesce(detail, ''), '; ' ORDER BY detail) FROM product_flags(product_id, %(day)s) WHERE flag = 'banned') AS banned,
       (SELECT string_agg(coalesce(detail, ''), '; ' ORDER BY detail) FROM product_flags(product_id, %(day)s) WHERE flag = 'check_ban')
           AS check_ban,
       (SELECT string_agg(detail, '; ' ORDER BY detail) FROM product_flags(product_id, %(day)s) WHERE flag = 'price_ceiling')
           AS price_ceilings,
       EXISTS (SELECT 1 FROM product_flags(product_id, %(day)s) WHERE flag = 'check_alcohol') AS alcohol_unknown,
       EXISTS (SELECT 1 FROM active_schedule_rules(product_id, %(day)s) WHERE flag = 'qr_code') AS needs_pack_code
FROM unnest(%(products)s::uuid[]) AS product_id
"""
# needs_pack_code: for a batch with a known day of manufacture that day decides, whatever today is. NULL: ask the product's legal state.
BATCHES = """
SELECT batches.batch_id, batches.product_id, batch_number, batches.gtin, manufacturers.name AS manufacturer, manufactured_on, expires_on,
       mrp_paise, quantity AS units, recall.state AS recall, recall.alert AS recall_detail,
       CASE WHEN manufactured_on IS NOT NULL THEN
           EXISTS (SELECT 1 FROM active_schedule_rules(batches.product_id, manufactured_on) WHERE flag = 'qr_code') END AS needs_pack_code
FROM current_stock JOIN batches USING (tenant_id, batch_id, product_id)
LEFT JOIN manufacturers USING (manufacturer_id)
LEFT JOIN LATERAL batch_recall(batches.batch_id) AS recall ON true
WHERE shop_id = %(shop)s AND product_id = ANY(%(products)s)
  AND (quantity > 0 OR %(batches)s::uuid[] IS NOT NULL OR (%(with_empty)s AND (quantity <> 0 OR expires_on IS NULL OR expires_on >= %(today)s)))
  AND (%(batches)s::uuid[] IS NULL OR batches.batch_id = ANY(%(batches)s))
ORDER BY batch_number, batches.batch_id
"""
SHOP = """
SELECT shop_id, name, coalesce(legal_name, name) AS legal_name, drug_licence_number, gstin, bill_prefix, address, place, pin_code
FROM shops WHERE shop_id = %(shop)s
"""
RULES = """
SELECT rule_key, outcome, applies_to, broken_if, reason, remedy, citation, starts_on, ends_on FROM compliance_rules
WHERE ends_on IS NULL OR ends_on > %(today)s ORDER BY rule_key, starts_on
"""


def legal_states(
    connection: Connection, products: list[UUID], days: list[date]
) -> dict[UUID, list[dict[str, Any]]]:
    """For every product the states of the law, each with its first day. A day on which nothing changes for a product is left out."""
    found: dict[UUID, list[dict[str, Any]]] = {product_id: [] for product_id in products}
    for day in days:
        for state in rows_as_dicts(connection, LEGAL_STATE, {"day": day, "products": products}):
            states = found[state.pop("product_id")]
            if not states or {**states[-1], "from_day": day} != {**state, "from_day": day}:
                states.append({"from_day": day, **state})
    return found


def counter_data(
    connection: Connection,
    shop_id: UUID,
    now: datetime,
    only_batches: list[UUID] | None = None,
    with_empty_batches: bool = False,
) -> dict[str, Any]:
    """Collect everything.

    Args:
        connection: Inside a tenant_transaction, best with one frozen view of the database.
        shop_id: The shop in which the counter stands.
        now: Moment with time zone. Its day in India is the first day of the legal states.
        only_batches: Only these batches with their products, for a counter that has the rest already. They come also with zero units,
            because the counter may still believe in more. The rules are always complete.
        with_empty_batches: Also batches that are sold out but still good. A pack can be in the seller's hand although the stock says zero.

    Returns:
        A dictionary for json.dumps(..., default=str).

    Raises:
        LookupError: If this person sees no such shop.
    """
    today = now.astimezone(INDIA).date()
    shops = rows_as_dicts(connection, SHOP, {"shop": shop_id})
    if not shops:
        raise LookupError(f"no shop {shop_id}")
    products = rows_as_dicts(connection, PRODUCTS, {"shop": shop_id, "batches": only_batches})
    product_ids = [product["product_id"] for product in products]
    wanted = {
        "shop": shop_id,
        "products": product_ids,
        "batches": only_batches,
        "with_empty": with_empty_batches,
        "today": today,
    }
    states = legal_states(connection, product_ids, days_of_change(connection, today))
    return {
        "format": FORMAT,
        "made_at": now.isoformat(),
        "shop": shops[0],
        "rules": rows_as_dicts(connection, RULES, {"today": today}),
        "products": [product | {"legal": states[product["product_id"]]} for product in products],
        "batches": [
            batch | {"recall": batch["recall"] or "none"}
            for batch in rows_as_dicts(connection, BATCHES, wanted)
        ],
    }
