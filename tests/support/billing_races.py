"""The race of ADR-008: many cashiers sell the last units of a product at the same moment."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID

from cloud.billing.fefo import BatchChoiceError
from cloud.billing.storage import WantedLine, create_bill
from cloud.database.connection import connect_as_app
from tests.support.billing_world import PHARMACIST, BillingShop

CASHIERS = 50
UNITS = 10


def run_races(shop: BillingShop, products: Sequence[UUID]) -> list[Counter[str]]:
    """One race per product: 50 cashiers each want one unit.

    The connections stay open for all races, and a barrier lets all cashiers start together, so that they really meet.

    Returns:
        For every race, how often each outcome happened. Right is {"sold": 10, "not_enough": 40}.
    """
    start = threading.Barrier(CASHIERS)

    def cashier(_: int) -> list[str]:
        outcomes: list[str] = []
        with connect_as_app(shop.app_url) as connection:
            for product in products:
                new = shop.bill(WantedLine(product, 1), payments={"cash": 1_100})
                start.wait(timeout=60)
                try:
                    with shop.work(connection, PHARMACIST):
                        create_bill(connection, shop.pharmacy.tenant_id, new)
                    outcomes.append("sold")
                except BatchChoiceError as error:
                    outcomes.append(error.code)
        return outcomes

    with ThreadPoolExecutor(CASHIERS) as pool:
        by_cashier = list(pool.map(cashier, range(CASHIERS)))
    # zip(*rows) turns the table around: from one list per cashier to one list per race.
    return [Counter(outcomes) for outcomes in zip(*by_cashier, strict=True)]


def products_not_at_zero(shop: BillingShop) -> int:
    """How many products of the shop have stock left, or less than nothing."""
    query = (
        "SELECT count(*) FROM (SELECT product_id FROM stock_movements WHERE tenant_id = %s GROUP BY product_id "
        "HAVING sum(quantity) <> 0) AS wrong"
    )
    return int(shop.ask(query, (shop.pharmacy.tenant_id,)))
