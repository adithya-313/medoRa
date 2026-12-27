"""Races of 50 cashiers for the last 10 units, without a single unit sold too much (ADR-008).

The exit gate asks for 1,000 races, which take about five minutes. The Phase 5 showcase runs them every night; every pull request
runs 100 of them here.
"""

from __future__ import annotations

import pytest

from tests.support.billing_races import CASHIERS, UNITS, products_not_at_zero, run_races
from tests.support.billing_world import make_billing_shop

pytestmark = pytest.mark.integration

RACES = 100


def test_races_without_oversell(migrated_url: str, app_url: str) -> None:
    """In every race exactly 10 sales and 40 refusals; afterwards every ledger is at zero and no number is missing."""
    shop = make_billing_shop(migrated_url, app_url)
    races = run_races(shop, shop.add_many_products(RACES, UNITS))
    assert races == [{"sold": UNITS, "not_enough": CASHIERS - UNITS}] * RACES
    assert products_not_at_zero(shop) == 0
    assert (
        shop.ask("SELECT max(serial) FROM bills WHERE tenant_id = %s", (shop.pharmacy.tenant_id,))
        == RACES * UNITS
    )
