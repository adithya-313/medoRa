"""Find our product for the way in which somebody else writes it.

    1. learned    a person has matched exactly this text of this supplier before
    2. code       the barcode number is known and belongs to one product
    3. name       the name fits one product clearly better than all others (cloud/catalogue/matching.py, measured in ADR-007)
    4. person     none of these: the line waits in the review queue with the best suggestions

A wrong match would put a medicine under the name of another one. So everything that is not clear goes to a person.
"""

from __future__ import annotations

import dataclasses
from uuid import UUID

from cloud.catalogue.gtin import normalise_gtin
from cloud.catalogue.matching import ProductMatcher
from cloud.database.connection import Connection

MOST_SUGGESTIONS = 5


@dataclasses.dataclass(frozen=True)
class Found:
    """What was found. product_id None: a person has to choose; `suggestions` holds (ID, name), the best one first."""

    product_id: UUID | None
    matched_by: str | None
    suggestions: tuple[tuple[UUID, str], ...] = ()


def supplier_text(name: str) -> str:
    """Small letters and single spaces, so that "DOLO  650" and "Dolo 650" are the same."""
    return " ".join(name.lower().split())


class ProductFinder:
    """Finds products for the lines of one file. Reads the catalogue once, which takes a moment for a large one."""

    def __init__(self, connection: Connection, supplier_id: UUID | None) -> None:
        """Read the active products of this pharmacy, and what was learned about this supplier."""
        rows = connection.execute(
            "SELECT product_id, name, gtin FROM products WHERE is_active ORDER BY name, product_id"
        ).fetchall()
        self.names: dict[UUID, str] = {row[0]: row[1] for row in rows}
        self.by_code: dict[str, list[UUID]] = {}
        self.by_name: dict[str, list[UUID]] = {}
        for product_id, name, gtin in rows:
            self.by_name.setdefault(supplier_text(name), []).append(product_id)
            if gtin is not None:
                self.by_code.setdefault(gtin, []).append(product_id)
        self.matcher = ProductMatcher([(row[0], row[1]) for row in rows])
        self.learned: dict[str, UUID] = {}
        if supplier_id is not None:
            self.learned = dict(
                connection.execute(
                    "SELECT supplier_text, product_id FROM supplier_products WHERE supplier_id = %s",
                    (supplier_id,),
                ).fetchall()
            )

    def find(self, name: str, barcode: str | None = None) -> Found:
        """Find one product."""
        text = supplier_text(name)
        if text in self.learned:
            return Found(self.learned[text], "learned")
        if barcode:
            try:
                fitting = self.by_code.get(normalise_gtin(barcode), [])
            except ValueError:
                fitting = []  # Many programs write an own article number into this column.
            if len(fitting) == 1:
                return Found(fitting[0], "code")
        same = self.by_name.get(text, [])
        if len(same) == 1:
            return Found(same[0], "name")
        result = self.matcher.search(name, MOST_SUGGESTIONS)
        suggestions = tuple((UUID(str(one.product)), one.name) for one in result.candidates)
        if result.is_sure and suggestions:
            return Found(suggestions[0][0], "name", suggestions)
        return Found(None, None, suggestions)


def learn(
    connection: Connection, tenant_id: UUID, supplier_id: UUID, name: str, product_id: UUID, actor: str
) -> None:
    """Remember a person's choice, so that the next invoice of this supplier needs no question."""
    connection.execute(
        "INSERT INTO supplier_products (tenant_id, supplier_id, supplier_text, product_id, actor) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (tenant_id, supplier_id, supplier_text) DO UPDATE SET product_id = EXCLUDED.product_id, actor = EXCLUDED.actor",
        (tenant_id, supplier_id, supplier_text(name), product_id, actor),
    )
