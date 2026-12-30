"""The day of a shop: sales, profit and bills, hour by hour, beside the same day of the week before.

At 3 pm, today is compared with last week until 3 pm. Compared with the whole day, every morning would look like a disaster.

The numbers come from bills and invoices, with the same definitions as the reports: sales are what was paid minus what was handed back, and profit is the
income without GST minus the real cost of the goods (cloud/reports/sales.py). A test compares both.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from cloud.compliance.facts import INDIA
from cloud.database.connection import Connection
from cloud.reports.sales import BATCH_COST

WEEK = timedelta(days=7)
BETWEEN = "bills.shop_id = %(shop)s AND billed_at >= %(start)s AND billed_at < %(end)s"
BY_HOUR = f"""
SELECT extract(hour FROM billed_at AT TIME ZONE 'Asia/Kolkata')::integer AS hour, sum(payable_paise)::bigint AS paise,
       count(*) FILTER (WHERE kind = 'sale')::integer AS bills
FROM bills WHERE {BETWEEN} GROUP BY hour
"""
BY_UPI = f"SELECT coalesce(sum(amount_paise), 0)::bigint FROM bill_payments JOIN bills USING (tenant_id, bill_id) WHERE method = 'upi' AND {BETWEEN}"
# Rounded per product and batch, exactly as in the margin report. Otherwise both could differ by some paise.
PROFIT = f"""
WITH {BATCH_COST}, sold AS (
    SELECT bill_lines.tenant_id, bill_lines.product_id, batch_id, sum(bill_lines.units) AS units, sum(taxable_paise) AS taxable
    FROM bill_lines JOIN bills USING (tenant_id, bill_id) WHERE {BETWEEN} GROUP BY bill_lines.tenant_id, bill_lines.product_id, batch_id
)
SELECT coalesce(sum(taxable) - sum(round(sold.units * batch_cost.paise::numeric / batch_cost.units)), 0)::bigint
FROM sold JOIN batch_cost USING (tenant_id, batch_id)
"""

# The same for every day of a week. A day without sales has no row.
PROFIT_BY_DAY = f"""
WITH {BATCH_COST}, sold AS (
    SELECT (billed_at AT TIME ZONE 'Asia/Kolkata')::date AS day, bill_lines.tenant_id, bill_lines.product_id, batch_id, sum(bill_lines.units) AS units,
           sum(taxable_paise) AS taxable
    FROM bill_lines JOIN bills USING (tenant_id, bill_id) WHERE {BETWEEN} GROUP BY day, bill_lines.tenant_id, bill_lines.product_id, batch_id
)
SELECT day, (sum(taxable) - sum(round(sold.units * batch_cost.paise::numeric / batch_cost.units)))::bigint
FROM sold JOIN batch_cost USING (tenant_id, batch_id) GROUP BY day
"""


def profit_of_week(connection: Connection, shop_id: UUID, now: datetime) -> list[dict[str, Any]]:
    """The profit of the last 7 days, the oldest first, today until now."""
    start = now.astimezone(INDIA).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=6)
    found = dict(connection.execute(PROFIT_BY_DAY, {"shop": shop_id, "start": start, "end": now}).fetchall())
    days = [(start + timedelta(days=number)).date() for number in range(7)]
    return [{"day": day, "profit_paise": found.get(day, 0)} for day in days]


def numbers_between(connection: Connection, shop_id: UUID, start: datetime, end: datetime) -> dict[str, Any]:
    """Sales, bills and profit between two moments. `end` is not included."""
    values = {"shop": shop_id, "start": start, "end": end}
    with connection.cursor(row_factory=dict_row) as cursor:
        hours = cursor.execute(BY_HOUR, values).fetchall()
    profit = connection.execute(PROFIT, values).fetchone()
    upi = connection.execute(BY_UPI, values).fetchone()
    assert profit is not None and upi is not None  # A sum over nothing is one row as well.
    return {
        "by_hour": {row["hour"]: row["paise"] for row in hours},
        "sold_paise": sum(row["paise"] for row in hours),
        "bills": sum(row["bills"] for row in hours),
        "profit_paise": profit[0],
        "upi_paise": upi[0],
    }


def day_numbers(connection: Connection, shop_id: UUID, now: datetime) -> dict[str, Any]:
    """Today until now, and the same day last week until the same time.

    Returns:
        day, sold_paise, profit_paise, bills, upi_paise; the same with "last_week_" in front for sales and profit; and hours: from the first to the last hour
        in which something was sold on one of both days. The hours of last week are complete, so that the evening is visible in the morning already.
        week: the profit of the last 7 days.
    """
    start = now.astimezone(INDIA).replace(hour=0, minute=0, second=0, microsecond=0)
    today = numbers_between(connection, shop_id, start, now)
    until_now = numbers_between(connection, shop_id, start - WEEK, now - WEEK)
    whole = numbers_between(connection, shop_id, start - WEEK, start - WEEK + timedelta(days=1))
    used = sorted(set(today["by_hour"]) | set(whole["by_hour"]))
    hours = [] if not used else list(range(used[0], used[-1] + 1))
    return {
        "day": start.date(),
        "sold_paise": today["sold_paise"],
        "profit_paise": today["profit_paise"],
        "bills": today["bills"],
        "upi_paise": today["upi_paise"],
        "last_week_sold_paise": until_now["sold_paise"],
        "last_week_profit_paise": until_now["profit_paise"],
        "hours": [
            {"hour": hour, "paise": today["by_hour"].get(hour, 0), "last_week_paise": whole["by_hour"].get(hour, 0)}
            for hour in hours
        ],
        "week": profit_of_week(connection, shop_id, now),
    }  # fmt: skip
