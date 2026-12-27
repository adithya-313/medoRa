"""Finding customers and bills by what people remember."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from cloud.billing.customers import CustomerDetails, add_customer
from cloud.billing.finding import HITS, find_bills, find_customers
from cloud.billing.reading import read_bill
from cloud.billing.returns import return_goods
from cloud.billing.storage import NewReturn, WantedLine
from cloud.database.connection import connect_as_app
from tests.support.billing_world import SALE_TIME
from tests.support.compliance_world import ComplianceShop, load_rules_into, make_compliance_shop

pytestmark = pytest.mark.integration


@pytest.fixture
def shop(migrated_url: str, app_url: str) -> ComplianceShop:
    """A new pharmacy, so that the hits of one test are not those of another."""
    load_rules_into(migrated_url)
    return make_compliance_shop(migrated_url, app_url)


def add(shop: ComplianceShop, name: str, phone: str | None = None) -> uuid.UUID:
    """Add a customer."""
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        return add_customer(connection, shop.tenant_id, CustomerDetails(name=name, phone=phone), "test")


def names(shop: ComplianceShop, typed: str) -> list[str]:
    """Names of the customers that are found."""
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        return [customer["name"] for customer in find_customers(connection, typed)]


def bills(shop: ComplianceShop, typed: str) -> list[dict[str, Any]]:
    """The bills that are found."""
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        return find_bills(connection, shop.shop_id, typed)


def test_customers_by_name_and_phone(shop: ComplianceShop) -> None:
    add(shop, "Joseph P", "9000000003")
    add(shop, "Mini Joseph", "9000000014")
    add(shop, "50% Traders")
    add(shop, "അനു തോമസ്")
    assert names(shop, "jos") == ["Joseph P", "Mini Joseph"]
    assert names(shop, " JOSEPH p ") == ["Joseph P"]
    assert names(shop, "0014") == ["Mini Joseph"]
    assert names(shop, "അനു") == ["അനു തോമസ്"]
    assert names(shop, "50%") == ["50% Traders"]
    # Too little, or a sign that means "anything" to the database: nothing.
    for typed in ("jo", "003", "%%%", "___", ""):
        assert names(shop, typed) == [], typed


def test_nobody_can_page_through_all_customers(shop: ComplianceShop) -> None:
    for number in range(HITS + 2):
        add(shop, f"Anu {number}")
    assert len(names(shop, "anu")) == HITS


def test_another_pharmacy_finds_nothing(shop: ComplianceShop) -> None:
    add(shop, "Joseph P", "9000000003")
    product = shop.add_medicine({"Paracetamol": "500 mg"})
    shop.stock(product)
    number = shop.sell(product).number
    other = make_compliance_shop(shop.billing.admin_url, shop.billing.app_url)
    assert names(other, "joseph") == []
    assert bills(other, number) == []


def test_bills_by_number_and_customer(shop: ComplianceShop) -> None:
    joseph = add(shop, "Joseph P", "9000000003")
    product = shop.add_medicine({"Paracetamol": "500 mg"})
    shop.stock(product, 100)
    first = shop.sell(product, customer_id=joseph)
    second = shop.sell(product)
    third = shop.sell(product, customer_id=joseph)
    assert [bill["number"] for bill in bills(shop, "2")] == [second.number]
    assert [bill["number"] for bill in bills(shop, "0002")] == [second.number]
    assert [bill["number"] for bill in bills(shop, second.number.lower())] == [second.number]
    found = bills(shop, "0003")
    assert [bill["number"] for bill in found] == [
        third.number,
        first.number,
    ]  # bill 3, and the phone number ...0003
    assert {bill["customer_name"] for bill in found} == {"Joseph P"}
    assert bills(shop, "99") == bills(shop, "nobody") == bills(shop, " ") == []


def test_a_bill_says_how_much_came_back_already(shop: ComplianceShop) -> None:
    """The screen for returns must not offer the same strip twice."""
    product = shop.add_medicine({"Paracetamol": "500 mg"})
    shop.stock(product, 100)
    bill = shop.sell(WantedLine(product, 20))
    with connect_as_app(shop.billing.app_url) as connection:
        for _ in range(2):
            back = NewReturn(
                bill.bill_id, {1: 5}, "bought too many", "cash", True, uuid.uuid4(), SALE_TIME, "test"
            )
            with shop.work(connection):
                return_goods(connection, shop.tenant_id, back)
        with shop.work(connection):
            stored = read_bill(connection, bill.bill_id)
    assert stored is not None
    assert [(line["units"], line["returned_units"]) for line in stored["lines"]] == [(20, 10)]
