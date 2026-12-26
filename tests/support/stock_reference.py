"""An independent stock calculator, used to check the database's answer.

It is deliberately simple: a dictionary and an addition. It shares no code with the real implementation, so both
being wrong in the same way is very unlikely.
"""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID


def calculate_stock(movements: Iterable[tuple[UUID, UUID, int]]) -> dict[tuple[UUID, UUID], int]:
    """Add up (shop, batch, quantity) movements one by one and return the stock per shop and batch.

    Batches that end at exactly zero are left out, like in cloud.stock.ledger.current_stock.
    """
    stock: dict[tuple[UUID, UUID], int] = {}
    for shop_id, batch_id, quantity in movements:
        key = (shop_id, batch_id)
        stock[key] = stock.get(key, 0) + quantity
    return {key: quantity for key, quantity in stock.items() if quantity != 0}
