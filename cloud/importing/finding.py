"""Find our product for the way in which somebody else writes it.

    1. learned    a person has matched exactly this text of this supplier before
    2. code       the barcode number is known and belongs to one product
    3. name       the search is sure (cloud/catalogue/matching.py, measured in ADR-007), and brand, strengths and additions are the same
    4. person     none of these: the line waits in the review queue with the best suggestions

A wrong match would put a medicine under the name of another one. So everything that is not clear goes to a person.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from uuid import UUID

from cloud.catalogue.gtin import normalise_gtin
from cloud.catalogue.matching import ProductMatcher, differs_by_one_letter
from cloud.catalogue.names import parse_name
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


def is_same_medicine(name: str, other: str) -> bool:
    """True if two names say the same brand, the same strengths and the same additions such as "Forte".

    The search is allowed to be sure although a word differs, because somebody at the counter sees its answer. Here nobody looks, and the goods
    would be booked under the wrong name. "DOLO 650 TAB 15S" and "Dolo 650 Tablet" are the same; "Dolo Forte" and "Dolo 650" are not.
    """
    one, two = parse_name(name), parse_name(other)
    if one.words != two.words or one.modifiers != two.modifiers or len(one.strengths) != len(two.strengths):
        return False
    return all(any(amount.means_the_same(known) for known in two.strengths) for amount in one.strengths)


def looks_alike(name: str, other: str) -> bool:
    """True if two names could mean the same brand: their first words are equal or differ by one letter.

    "Crocin 650" and "Crocin Advance" look alike, "Dolo 650" and "Dollo 650" too, "Dolo 650" and "Crocin 650" do not.
    """
    first, second = supplier_text(name).split(" ")[0], supplier_text(other).split(" ")[0]
    return first == second or differs_by_one_letter(first, second)


class ProductFinder:
    """Finds products for the lines of one file. Takes a moment to build for a large catalogue, so build it once per file."""

    def __init__(self, products: Sequence[tuple[UUID, str, str | None]], learned: Mapping[str, UUID]) -> None:
        """Prepare the search.

        Args:
            products: ID, name and barcode number of every product.
            learned: What persons have said before: text of the supplier (supplier_text) -> product.
        """
        self.by_code: dict[str, list[UUID]] = {}
        self.by_name: dict[str, list[UUID]] = {}
        for product_id, name, gtin in products:
            self.by_name.setdefault(supplier_text(name), []).append(product_id)
            if gtin is not None:
                self.by_code.setdefault(gtin, []).append(product_id)
        self.matcher = ProductMatcher([(product_id, name) for product_id, name, _ in products])
        self.learned = learned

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
        if result.is_sure and suggestions and is_same_medicine(name, suggestions[0][1]):
            return Found(suggestions[0][0], "name", suggestions)
        return Found(None, None, suggestions)


def finder_for(connection: Connection, supplier_id: UUID | None) -> ProductFinder:
    """Read the active products of this pharmacy, and what was learned about this supplier."""
    products = connection.execute(
        "SELECT product_id, name, gtin FROM products WHERE is_active ORDER BY name, product_id"
    ).fetchall()
    learned = connection.execute(
        "SELECT supplier_text, product_id FROM supplier_products WHERE supplier_id = %s", (supplier_id,)
    ).fetchall()
    return ProductFinder([(row[0], row[1], row[2]) for row in products], dict(learned))


def learn(
    connection: Connection, tenant_id: UUID, supplier_id: UUID, name: str, product_id: UUID, actor: str
) -> None:
    """Remember a person's choice, so that the next invoice of this supplier needs no question."""
    connection.execute(
        "INSERT INTO supplier_products (tenant_id, supplier_id, supplier_text, product_id, actor) VALUES (%s, %s, %s, %s, %s) "
        "ON CONFLICT (tenant_id, supplier_id, supplier_text) DO UPDATE SET product_id = EXCLUDED.product_id, actor = EXCLUDED.actor",
        (tenant_id, supplier_id, supplier_text(name), product_id, actor),
    )
