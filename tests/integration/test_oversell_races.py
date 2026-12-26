"""Exit gate: 1,000 races of 50 cashiers for the last 10 units, without a single unit sold too much (ADR-008).

Each race has its own product. The 50 connections stay open for all races, and a barrier lets all cashiers start at the same
moment, so that they really meet.
"""

from __future__ import annotations

import threading
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest

from cloud.billing.fefo import BatchChoiceError
from cloud.billing.storage import WantedLine, create_bill
from cloud.database.connection import connect_as_app
from tests.support.billing_world import PHARMACIST, make_billing_shop

pytestmark = pytest.mark.integration

RACES = 1_000
CASHIERS = 50
UNITS = 10


def test_1000_races_without_oversell(migrated_url: str, app_url: str) -> None:
    """In every race exactly 10 sales and 40 refusals; afterwards every ledger is exactly at zero."""
    shop = make_billing_shop(migrated_url, app_url)
    products = shop.add_many_products(RACES, UNITS)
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
    races = [Counter(outcomes) for outcomes in zip(*by_cashier, strict=True)]
    assert races == [{"sold": UNITS, "not_enough": CASHIERS - UNITS}] * RACES
    left = shop.ask(
        "SELECT count(*) FROM (SELECT product_id FROM stock_movements WHERE tenant_id = %s GROUP BY product_id "
        "HAVING sum(quantity) <> 0) AS wrong",
        (shop.pharmacy.tenant_id,),
    )
    assert left == 0
    assert (
        shop.ask("SELECT max(serial) FROM bills WHERE tenant_id = %s", (shop.pharmacy.tenant_id,))
        == RACES * UNITS
    )
