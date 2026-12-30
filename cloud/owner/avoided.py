"""Sales that would have been missed without an order in time. Only arithmetic, no database.

WHAT WE CLAIM, and nothing more: an order came while there was still old stock. Without it, the shelf would have been empty one day, somebody would have
noticed, ordered, and waited for `wait_days`. What was sold in those days beyond the old stock is what the order has saved.

    2 strips are left when 10 new ones arrive on the 1st. Sold: 1st 1 strip, 3rd 1, 4th 1, 6th 2, 9th 3.
    The old stock ends on the 3rd. On the 4th the shelf would be empty. The wait lasts from the 4th to the 7th.
    Saved: 1 strip on the 4th and 2 on the 6th. The 3 strips of the 9th would have been sold anyway.

If the shelf was empty already when the goods came, nothing was avoided. A sale is never counted twice, also not if two deliveries came shortly after each other.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import date, timedelta
from uuid import UUID


@dataclasses.dataclass(frozen=True)
class Sold:
    """One line of a bill, without what came back later."""

    bill_id: UUID
    bill_number: str
    line: int
    product_id: UUID
    batch_id: UUID
    day: date
    units: int


def units_saved(old_stock: int, delivered_on: date, sales: Sequence[Sold], wait_days: int) -> dict[tuple[UUID, int], int]:  # fmt: skip
    """For one delivery: how many units of which line would have been missed.

    Args:
        old_stock: Units on the shelf when the delivery came.
        delivered_on: Its day.
        sales: The sales of this product from that day on, in the order of time.
        wait_days: How long the shelf would have been empty.

    Returns:
        (bill, line) -> units.
    """
    if old_stock <= 0:
        return {}
    left, empty_since, saved = old_stock, None, {}
    for sold in sales:
        if sold.day < delivered_on:
            continue
        from_old_stock = min(left, sold.units)
        left -= from_old_stock
        beyond = sold.units - from_old_stock
        if beyond == 0:
            continue
        # The first customer who would have gone home without the medicine.
        empty_since = empty_since or sold.day
        if sold.day >= empty_since + timedelta(days=wait_days):
            break
        saved[(sold.bill_id, sold.line)] = beyond
    return saved
