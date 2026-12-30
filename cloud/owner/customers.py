"""Which refills are due. The estimate itself is made in refills.py; here its purchases are read.

The home screen only needs the number, and gets it without names. Names need the right customer.read, which an accountant does not have.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from cloud.database.connection import Connection
from cloud.owner.refills import RULES, is_due, next_day
from cloud.owner.value import VISITS

NAMES = "SELECT customer_id, name, phone FROM customers WHERE customer_id = ANY(%s)"
PRODUCTS = "SELECT product_id, name FROM products WHERE product_id = ANY(%s)"


def due_refills(connection: Connection, shop_id: UUID, today: date) -> list[dict[str, Any]]:
    """Customers and medicines that are expected in the next 7 days, or were expected in the last 7 and did not come."""
    visits: dict[tuple[UUID, UUID], list[date]] = defaultdict(list)
    for customer_id, product_id, day in connection.execute(VISITS, {"shop": shop_id, "last": today}):
        visits[(customer_id, product_id)].append(day)
    first = today - timedelta(days=RULES["days_late"])
    last = today + timedelta(days=RULES["days_early"])
    found = []
    for (customer_id, product_id), days in visits.items():
        expected = next_day(days)
        if expected is not None and is_due(expected, first, last):
            found.append({"customer_id": customer_id, "product_id": product_id, "expected_on": expected, "last_on": days[-1]})  # fmt: skip
    return sorted(found, key=lambda row: (row["expected_on"], str(row["customer_id"])))


def by_day(refills: list[dict[str, Any]], today: date) -> list[int]:
    """How many are expected on each of the next 7 days. Those who should have come already stand under today."""
    counts = [0] * 7
    for refill in refills:
        # The 7th day from today shares the last place.
        counts[min(6, max(0, (refill["expected_on"] - today).days))] += 1
    return counts


def with_names(connection: Connection, refills: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add customer, phone and medicine."""
    people = {
        row[0]: {"customer": row[1], "phone": row[2]}
        for row in connection.execute(NAMES, ([refill["customer_id"] for refill in refills],))
    }
    products = dict(connection.execute(PRODUCTS, ([refill["product_id"] for refill in refills],)).fetchall())
    return [refill | people[refill["customer_id"]] | {"product": products[refill["product_id"]]} for refill in refills]  # fmt: skip
