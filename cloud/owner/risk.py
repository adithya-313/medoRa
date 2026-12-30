"""Money at risk: what expires in the next 8 weeks, and what can be done about each batch.

The value is the one that an expiry claim would ask for (cloud/purchasing/claims.py), so the number on the phone and the one on the return note are the same.

ADVICE for a batch, from the speed of the last 30 days:

    sells in time    at this speed it is gone before the day               nothing to do
    sell first       more than half of it will be sold                     ask the counter to sell it first
    return           half of it or more would be left                      write a return note for the supplier
    expired          its last day is over                                  it must leave the shelf; perhaps the supplier still takes it
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from uuid import UUID

from cloud.database.connection import Connection
from cloud.owner.numbers import NUMBERS
from cloud.purchasing.claims import near_expiry
from cloud.purchasing.facts import SALES_PER_DAY

WEEKS: int = NUMBERS["risk"]["weeks"]
SPEED_DAYS: int = NUMBERS["risk"]["speed_days"]
SELLS_IN_TIME, SELL_FIRST, RETURN, EXPIRED = "sells_in_time", "sell_first", "return", "expired"


def advice(units: int, per_day: float, days_left: int) -> str:
    """What to do with a batch. Example: 100 left, 2 a day, 40 days -> 80 will be sold, 20 are left over -> sell first."""
    if days_left < 0:
        return EXPIRED
    # The last day counts as well: it may still be sold on it.
    left_over = units - per_day * (days_left + 1)
    if left_over <= 0:
        return SELLS_IN_TIME
    return SELL_FIRST if left_over < units / 2 else RETURN


def money_at_risk(connection: Connection, shop_id: UUID, today: date) -> dict[str, Any]:
    """Batches that expire within 8 weeks and those that have expired already, with their value and advice.

    Returns:
        risk_paise: what expires in the next 8 weeks. expired_paise: what is over already, not part of it.
        weeks: 8 amounts; the first one is the next 7 days. batches: every batch, the first to expire first.
    """
    since = today - timedelta(days=SPEED_DAYS)
    values = {"shop": shop_id, "days": SPEED_DAYS, "since": since}
    per_day = dict(connection.execute(SALES_PER_DAY, values).fetchall())
    # Several batches of one product share its sales. The first to expire is sold first, so each batch only gets the speed that is left.
    weeks = [0] * WEEKS
    batches, expired = [], 0
    for row in near_expiry(connection, shop_id, today, 7 * WEEKS - 1):
        speed = per_day.get(row["product_id"], 0.0)
        what = advice(row["units"], speed, row["days_left"])
        if what == EXPIRED:
            expired += row["value_paise"]
        else:
            weeks[row["days_left"] // 7] += row["value_paise"]
            # The next batch of this product is sold only after this one.
            per_day[row["product_id"]] = max(0.0, speed - row["units"] / (row["days_left"] + 1))
        fields = ("batch_id", "product", "batch_number", "expires_on", "days_left", "units", "units_per_pack", "base_unit", "supplier", "value_paise")  # fmt: skip
        batches.append({field: row[field] for field in fields} | {"advice": what})
    return {"risk_paise": sum(weeks), "expired_paise": expired, "weeks": weeks, "batches": batches}
