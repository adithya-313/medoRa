"""Reads the numbers of the Shop Health Score out of bills and ledger, for any day.

"For any day" is possible because nothing is ever overwritten: the stock of 30 November is the sum of all movements until that evening. So the trend is calculated again
and never stored, and an old score cannot be polished afterwards.

Read next: health.py, which turns the numbers into points.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from cloud.compliance.facts import INDIA
from cloud.compliance.registers import check_lines
from cloud.database.connection import Connection
from cloud.owner.health import RULES, HealthFacts

from cloud.owner.risk import SPEED_DAYS, WEEKS, advice, SELLS_IN_TIME  # isort: skip
from cloud.recalls.inbox import return_deadline
from cloud.reports.sales import BATCH_COST, margin_report

# The first moment after a day in Kerala.
END = "((%(day)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata')"
DAYS_WITH_SALES = f"""
SELECT count(DISTINCT (billed_at AT TIME ZONE 'Asia/Kolkata')::date) FROM bills
WHERE shop_id = %(shop)s AND kind = 'sale' AND billed_at >= {END} - make_interval(days => %(days)s) AND billed_at < {END}
"""
# Stock of every batch on the evening of the day, with its expiry and value.
STOCK = f"""
WITH {BATCH_COST}, stock AS (
    SELECT tenant_id, batch_id, product_id, sum(quantity) AS remaining,
           -coalesce(sum(quantity) FILTER (WHERE movement_type = 'expired'), 0) AS thrown_away
    FROM stock_movements WHERE shop_id = %(shop)s AND occurred_at < {END} GROUP BY tenant_id, batch_id, product_id
)
SELECT stock.product_id, expires_on, remaining::integer AS units, thrown_away::integer,
       round(remaining * batch_cost.paise::numeric / batch_cost.units)::bigint AS value_paise,
       round(thrown_away * batch_cost.paise::numeric / batch_cost.units)::bigint AS thrown_paise
FROM stock JOIN batches USING (tenant_id, batch_id) JOIN batch_cost USING (tenant_id, batch_id)
WHERE remaining > 0 OR thrown_away > 0 ORDER BY expires_on NULLS LAST
"""
SPEED = f"""
SELECT product_id, -sum(quantity)::float / %(days)s FROM stock_movements
WHERE shop_id = %(shop)s AND (movement_type = 'sold' OR (movement_type = 'returned' AND quantity > 0))
  AND occurred_at >= {END} - make_interval(days => %(days)s) AND occurred_at < {END} GROUP BY product_id
"""
# For every regular product and every day: was there stock in the evening? A product counts from the day of its first movement.
IN_STOCK = f"""
WITH regular AS (
    SELECT product_id FROM stock_movements WHERE shop_id = %(shop)s AND movement_type = 'sold'
      AND occurred_at >= {END} - make_interval(days => %(days)s) AND occurred_at < {END}
    GROUP BY product_id HAVING count(DISTINCT (occurred_at AT TIME ZONE 'Asia/Kolkata')::date) >= %(least)s
), moves AS (
    SELECT product_id, (occurred_at AT TIME ZONE 'Asia/Kolkata')::date AS day, sum(quantity) AS units
    FROM stock_movements JOIN regular USING (product_id) WHERE shop_id = %(shop)s AND occurred_at < {END} GROUP BY 1, 2
), evenings AS (
    SELECT product_id, wanted.day, (SELECT sum(units) FROM moves WHERE moves.product_id = regular.product_id AND moves.day <= wanted.day) AS units
    FROM regular CROSS JOIN (SELECT (%(day)s::date - n) AS day FROM generate_series(0, %(days)s - 1) AS n) AS wanted
)
SELECT count(units), count(units) FILTER (WHERE units > 0), count(units) FILTER (WHERE units <= 0 AND day = %(day)s::date) FROM evenings
"""
FROZEN_HOLDS = f"""
SELECT hold.created_at, alert.recall_class FROM batch_holds hold JOIN safety_alerts alert USING (alert_id)
WHERE hold.created_at < {END}
  AND coalesce((SELECT decision FROM hold_decisions made WHERE made.tenant_id = hold.tenant_id AND made.hold_id = hold.hold_id AND decided_at < {END}
                ORDER BY decision_id DESC LIMIT 1), hold.state) = 'frozen'
  AND (SELECT coalesce(sum(quantity), 0) FROM stock_movements moved WHERE moved.tenant_id = hold.tenant_id AND moved.batch_id = hold.batch_id
       AND moved.shop_id = %(shop)s AND occurred_at < {END}) > 0
"""


def end_of(day: date) -> datetime:
    """The first moment after a day in Kerala."""
    return datetime.combine(day + timedelta(days=1), time(0), INDIA)


def waste_numbers(connection: Connection, shop_id: UUID, day: date) -> dict[str, int]:
    """What was lost, what probably will be, and what lies on the shelf."""
    values = {"shop": shop_id, "day": day, "days": SPEED_DAYS}
    speed: dict[UUID, float] = dict(connection.execute(SPEED, values).fetchall())
    lost = risk = shelf = 0
    with connection.cursor(row_factory=dict_row) as cursor:
        batches = cursor.execute(STOCK, values).fetchall()
    for batch in batches:
        until = batch["expires_on"]
        days_left = None if until is None else (until - day).days
        if days_left is not None and days_left < 0:
            # Too long ago: that loss was counted in an earlier score.
            if days_left >= -RULES["waste_days"]:
                lost += batch["thrown_paise"] + max(0, batch["value_paise"])
            continue
        shelf += max(0, batch["value_paise"])
        is_soon = days_left is not None and days_left < 7 * WEEKS
        per_day = speed.get(batch["product_id"], 0.0)
        if is_soon and advice(batch["units"], per_day, days_left or 0) != SELLS_IN_TIME:
            risk += max(0, batch["value_paise"])
    return {"lost_paise": lost, "risk_paise": risk, "shelf_paise": shelf}


def health_facts(connection: Connection, shop_id: UUID, day: date) -> HealthFacts:
    """Collect everything as it was on the evening of a day (today: as it is now)."""
    days = RULES["days"]
    first = day - timedelta(days=days - 1)
    values: dict[str, Any] = {
        "shop": shop_id,
        "day": day,
        "days": days,
        "least": RULES["regular_product_days"],
    }
    selling = connection.execute(DAYS_WITH_SALES, values).fetchone()
    wanted = connection.execute(IN_STOCK, values).fetchone()
    assert selling is not None and wanted is not None  # Counting always gives one row.
    lines = check_lines(connection, shop_id, first, day)
    holds = connection.execute(FROZEN_HOLDS, values).fetchall()
    late = sum(return_deadline(since, recall_class) < end_of(day) for since, recall_class in holds)
    margin = margin_report(connection, shop_id, first, day)
    longer = margin_report(connection, shop_id, day - timedelta(days=RULES["waste_days"] - 1), day)
    return HealthFacts(
        days_with_sales=selling[0],
        prescription_sales=len(lines),
        incomplete_sales=sum(bool(line.problems) for line in lines),
        late_recalls=late,
        **waste_numbers(connection, shop_id, day),
        waste_sales_paise=longer["taxable_paise"],
        wanted_days=wanted[0],
        stocked_days=wanted[1],
        empty_now=wanted[2],
        sales_paise=margin["taxable_paise"],
        margin_paise=margin["margin_paise"],
    )
