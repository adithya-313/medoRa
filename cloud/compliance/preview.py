"""What will change for this shop on a later day? For example on 9 January 2027, when strong alcoholic syrups become Schedule H1.

Nothing is simulated with special code: the same database functions and the same rule table are simply asked about another day. So the
preview cannot disagree with what happens on that day, as long as the law does not change again.
"""

from __future__ import annotations

import dataclasses
from datetime import date
from typing import Any
from uuid import UUID

from cloud.compliance.facts import load_rules
from cloud.database.connection import Connection

# Flags that say something about selling. The others ("essential") are only information.
SELLING_FLAGS = ("banned", "check_ban", "check_alcohol", "qr_code")


@dataclasses.dataclass(frozen=True)
class ProductChange:
    """A product in the shop's stock for which something changes."""

    product_id: UUID
    name: str
    units_in_stock: int
    class_before: str
    class_after: str
    new_flags: tuple[str, ...]
    ended_flags: tuple[str, ...]


def product_states(connection: Connection, shop_id: UUID, day: date) -> dict[UUID, tuple[Any, ...]]:
    """Name, stock, prescription class and flags of everything in stock, as the law sees it on a day."""
    rows = connection.execute(
        """
        SELECT stocked.product_id, products.name, stocked.units, prescription_class(stocked.product_id, %(day)s),
               array(SELECT DISTINCT flag FROM product_flags(stocked.product_id, %(day)s)
                     WHERE flag = ANY (%(flags)s) ORDER BY flag)
        FROM (SELECT product_id, sum(quantity)::integer AS units FROM current_stock
              WHERE shop_id = %(shop)s GROUP BY product_id HAVING sum(quantity) > 0) stocked
        JOIN products USING (product_id)
        """,
        {"day": day, "shop": shop_id, "flags": list(SELLING_FLAGS)},
    ).fetchall()
    return {row[0]: row[1:] for row in rows}


def preview(connection: Connection, shop_id: UUID, today: date, later: date) -> dict[str, Any]:
    """Compare two days.

    Returns:
        "products": what changes for the medicines in stock, sorted by name; "rules": rules of the sale that begin or end in between.
    """
    before, after = product_states(connection, shop_id, today), product_states(connection, shop_id, later)
    changes: list[ProductChange] = []
    for product_id, (name, units, old_class, old_flags) in before.items():
        # Stock can change between the two questions. A product that is only in one of them is left out.
        if product_id not in after:
            continue
        _, _, new_class, new_flags = after[product_id]
        started = tuple(flag for flag in new_flags if flag not in old_flags)
        ended = tuple(flag for flag in old_flags if flag not in new_flags)
        if old_class != new_class or started or ended:
            changes.append(ProductChange(product_id, name, units, old_class, new_class, started, ended))
    old_rules = {rule.key: rule for rule in load_rules(connection, today)}
    new_rules = {rule.key: rule for rule in load_rules(connection, later)}
    return {
        "products": sorted(changes, key=lambda change: change.name),
        "rules": {
            "begin": [rule for key, rule in sorted(new_rules.items()) if key not in old_rules],
            "end": [rule for key, rule in sorted(old_rules.items()) if key not in new_rules],
        },
    }
