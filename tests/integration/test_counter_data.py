"""The file with which a counter sells without internet."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime
from typing import Any

import pytest

from cloud.counter.data_file import counter_data
from cloud.database.connection import connect_as_app
from cloud.database.migrate import upgrade
from tests.support.compliance_world import ComplianceShop, load_rules_into, make_compliance_shop
from tools.counter.write_counter_cases import FILE, NOW, make_file
from tools.testing.postgres import create_app_login, empty_database

pytestmark = pytest.mark.integration


def test_the_shared_sales_are_up_to_date(postgres_url: str) -> None:
    """If this fails after a change of a rule: python -m tools.counter.write_counter_cases, then look at the difference in git."""
    with empty_database(postgres_url) as admin_url:
        upgrade(admin_url)
        assert FILE.read_text(encoding="utf-8") == make_file(admin_url, create_app_login(admin_url))


@pytest.fixture
def shop(migrated_url: str, app_url: str) -> ComplianceShop:
    """A new pharmacy with the real laws."""
    load_rules_into(migrated_url)
    return make_compliance_shop(migrated_url, app_url)


def read(shop: ComplianceShop, now: datetime = NOW) -> dict[str, Any]:
    """The file as the counter reads it."""
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        data = counter_data(connection, shop.shop_id, now)
    parsed: dict[str, Any] = json.loads(json.dumps(data, default=str))
    return parsed


def test_only_what_the_shop_has_on_its_shelves(shop: ComplianceShop) -> None:
    """Another pharmacy's batch, a sold-out batch and purchase prices are not in the file."""
    product = shop.add_medicine({"Paracetamol": "500 mg"}, f"Calpol {uuid.uuid4()}")
    shop.stock(product, 10, batch_number="SOLDOUT1")
    shop.sell(product)
    shop.stock(product, 20, batch_number="GOOD1")
    other = make_compliance_shop(shop.billing.admin_url, shop.billing.app_url)
    other.stock(product, 30, batch_number="FOREIGN1")
    data = read(shop)
    text = json.dumps(data)
    assert ("GOOD1" in text, "SOLDOUT1" in text, "FOREIGN1" in text) == (True, False, False)
    assert "purchase" not in text


def test_a_law_that_begins_later_is_already_in_the_file(shop: ComplianceShop) -> None:
    """Pregabalin became Schedule H1 on 16 November 2026. The day counts as it is in India."""
    product = shop.add_medicine({"Pregabalin": "75 mg"}, f"Lyrica {uuid.uuid4()}")
    shop.stock(product)

    def classes(now: datetime) -> list[tuple[str, str]]:
        states = next(item for item in read(shop, now)["products"] if item["product_id"] == str(product))[
            "legal"
        ]
        return [(state["from_day"], state["prescription_class"]) for state in states]

    early = classes(datetime(2026, 11, 14, 18, 30, tzinfo=UTC))
    assert early[0][0] == "2026-11-15"
    assert early[0][1] != "schedule_h1"
    assert ("2026-11-16", "schedule_h1") in early
    assert classes(datetime(2026, 11, 15, 18, 30, tzinfo=UTC)) == [("2026-11-16", "schedule_h1")]


def test_an_unknown_shop_is_an_error(shop: ComplianceShop) -> None:
    with (
        connect_as_app(shop.billing.app_url) as connection,
        shop.work(connection),
        pytest.raises(LookupError),
    ):
        counter_data(connection, uuid.uuid4(), datetime.combine(date(2026, 12, 28), datetime.min.time(), UTC))
