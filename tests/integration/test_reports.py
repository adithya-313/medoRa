"""Reports agree with bills, payments, invoices and stock to the paisa, whatever was sold and returned."""

from __future__ import annotations

import random
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg
import pytest

from cloud.billing.customers import CustomerDetails, add_customer
from cloud.billing.returns import return_goods
from cloud.billing.storage import BillingError, NewReturn, WantedLine, create_bill
from cloud.reports.gst import as_csv, gstr1, gstr3b
from cloud.reports.sales import margin_report, sales_report, shelf_kind, shelf_report
from tests.support.billing_world import make_billing_shop
from tests.support.purchase_world import TODAY, Buyer

pytestmark = pytest.mark.integration
FIRST, LAST = date(2026, 12, 1), date(2026, 12, 31)
BUSINESS = "27AAPFU0939F1ZV"


@pytest.fixture
def buyer(migrated_url: str, app_url: str) -> Buyer:
    """A new pharmacy with a tax number."""
    one = Buyer(make_billing_shop(migrated_url, app_url))
    one.shop.ask(
        "UPDATE shops SET gstin = '32AAPFU0939F1Z4', name = 'Report' WHERE shop_id = %s RETURNING 1",
        (one.shop_id,),
    )
    return one


def sell(buyer: Buyer, *lines: WantedLine, when: datetime, **changes: Any) -> uuid.UUID:
    """Sell for cash, whatever it costs: the first attempt pays too little and learns the right amount."""
    try:
        buyer.do(
            create_bill,
            buyer.tenant_id,
            buyer.shop.bill(*lines, payments={"cash": 1}, billed_at=when, **changes),
        )
    except BillingError as error:
        payments = {"cash": error.details["payable_paise"]}
    bill: uuid.UUID = buyer.do(
        create_bill, buyer.tenant_id, buyer.shop.bill(*lines, payments=payments, billed_at=when, **changes)
    ).bill_id
    return bill


def give_back(buyer: Buyer, bill_id: uuid.UUID, units: dict[int, int], when: datetime) -> None:
    """A credit note."""
    new = NewReturn(bill_id, units, "changed mind", "cash", True, uuid.uuid4(), when, "test")
    buyer.do(return_goods, buyer.tenant_id, new)


def sums(buyer: Buyer, query: str, *values: object) -> tuple[Any, ...]:
    """One row, read as administrator."""
    with psycopg.connect(buyer.shop.admin_url) as admin:
        row = admin.execute(query, values).fetchone()
    assert row is not None
    return tuple(row)


def test_a_random_month_adds_up_to_the_paisa(buyer: Buyer) -> None:
    """60 sales with odd prices, discounts, all tax rates, businesses and returns. Every report must agree with every table it is not made from."""
    chance = random.Random(17)  # noqa: S311  # Only test data.
    products = [
        buyer.product(gst_rate_basis_points=rate, hsn_code=code)
        for rate, code in ((0, "3006"), (500, "3004"), (1200, "3005"), (1800, "9018"))
    ]
    buyer.buy(
        *(
            buyer.line(
                product, 400, free_packs=chance.randint(0, 9), pack_price_paise=chance.randint(5000, 9000)
            )
            for product in products
        ),
        invoice_date=date(2026, 12, 2),
    )
    customer = buyer.do(
        add_customer,
        buyer.tenant_id,
        CustomerDetails("Clinic", gstin=BUSINESS, address="Road 1", place="Pune", pin_code=411001),
        "test",
    )
    # One minute before and after midnight in Kerala, at both ends of the month. In the order of the numbers.
    for when in (datetime(2026, 11, 30, 18, 29, tzinfo=UTC), datetime(2026, 11, 30, 18, 31, tzinfo=UTC)):
        sell(buyer, WantedLine(products[1], 10), when=when)
    for number in range(60):
        chosen = chance.sample(products, chance.randint(1, 4))
        lines = [WantedLine(product, chance.randint(1, 25), chance.choice([0, 0, 333])) for product in chosen]
        when = datetime(2026, 12, 1, tzinfo=UTC) + timedelta(minutes=chance.randint(0, 40_000))
        extra = {"customer_id": customer, "is_business_sale": True} if number % 5 == 0 else {}
        bill = sell(buyer, *lines, when=when, **extra)
        if number % 4 == 0:
            give_back(buyer, bill, {1: 1}, when + timedelta(minutes=5))
    # Another amount than in November. Otherwise a report in the wrong time zone would swap one bill for an equal one.
    for when in (datetime(2026, 12, 31, 18, 29, tzinfo=UTC), datetime(2026, 12, 31, 18, 31, tzinfo=UTC)):
        sell(buyer, WantedLine(products[1], 20), when=when)

    sales = buyer.do(sales_report, buyer.shop_id, FIRST, LAST)
    inside = "WHERE bills.tenant_id = %s AND billed_at >= '2026-12-01 00:00+05:30' AND billed_at < '2027-01-01 00:00+05:30'"
    count, payable = sums(
        buyer,
        f"SELECT count(*) FILTER (WHERE kind = 'sale'), sum(payable_paise) FROM bills {inside}",
        buyer.tenant_id,
    )
    assert (
        sales["is_complete"]
        and (sales["bills"], sales["payable_paise"], sales["returns"]) == (62, payable, 15)
        and count == 62
    )
    assert (
        sum(day["payable_paise"] for day in sales["days"])
        == sum(way["amount_paise"] for way in sales["payments"])
        == payable
    )

    form1, form3 = (buyer.do(report, buyer.shop_id, FIRST, LAST) for report in (gstr1, gstr3b))
    assert form1["is_complete"] and form3["is_complete"]
    of_lines = "sum(taxable_paise), sum(cgst_paise), sum(sgst_paise), sum(igst_paise) FROM bill_lines JOIN bills USING (tenant_id, bill_id)"
    assert tuple(form1["total"].values()) == sums(buyer, f"SELECT {of_lines} {inside}", buyer.tenant_id)
    assert {row["buyer_gstin"] for row in form1["b2b"]} == {BUSINESS} and all(
        row["igst_paise"] >= 0 and row["cgst_paise"] == 0 for row in form1["b2b"]
    )
    assert form1["credit_notes"] and all(row["taxable_paise"] < 0 for row in form1["credit_notes"])
    # The numbers of a shop begin in April and the first bill was in November, so nothing is missing inside the month.
    assert [(row["kind"], row["documents"], row["has_no_gaps"]) for row in form1["documents"]] == [
        ("sale", 62, True),
        ("return", 15, True),
    ]
    paid = sums(
        buyer,
        "SELECT count(*), sum(taxable_paise), sum(cgst_paise), sum(sgst_paise), sum(igst_paise) FROM purchases WHERE tenant_id = %s",
        buyer.tenant_id,
    )
    assert tuple(form3["input_tax_credit"].values()) == paid
    assert form3["difference"]["cgst_paise"] == form3["outward_taxable"]["cgst_paise"] - paid[2]

    margin = buyer.do(margin_report, buyer.shop_id, FIRST, LAST)
    assert margin["is_complete"] and margin["margin_paise"] == margin["taxable_paise"] - margin["cost_paise"]
    assert margin["taxable_paise"] == form1["total"]["taxable_paise"]


def test_free_strips_make_all_strips_cheaper(buyer: Buyer) -> None:
    """The example of the description: 10 + 1 strips for ₹800. 110 tablets cost 80,000 paise, so 11 tablets cost 8,000."""
    product = buyer.product()
    buyer.buy(buyer.line(product, 10, free_packs=1))
    sell(buyer, WantedLine(product, 11), when=datetime(2026, 12, 28, 6, tzinfo=UTC))
    margin = buyer.do(margin_report, buyer.shop_id, FIRST, LAST)
    (row,) = margin["products"]
    assert (row["units"], row["cost_paise"], row["taxable_paise"]) == (11, 8000, 11_000)
    shelf = buyer.do(shelf_report, buyer.shop_id, TODAY)
    assert shelf["value_paise"] == 72_000 and shelf["by_kind"]["slow"] == 72_000


def test_dead_and_slow_stock(buyer: Buyer) -> None:
    """Nothing sold for 90 days is dead; more than twice of what was sold is slow."""
    sold, dead = buyer.product(), buyer.product()
    buyer.buy(buyer.line(sold, 2), buyer.line(dead, 1))
    sell(buyer, WantedLine(sold, 10), when=datetime(2026, 12, 28, 6, tzinfo=UTC))
    shelf = buyer.do(shelf_report, buyer.shop_id, TODAY)
    assert shelf["by_kind"] == {"dead": 8000, "slow": 0, "moving": 8000}
    assert [row["product_id"] for row in shelf["products"]] == [dead]
    assert [shelf_kind(200, sold_units, 90) for sold_units in (0, 60, 100)] == ["dead", "slow", "moving"]


def test_an_empty_month_is_complete(buyer: Buyer) -> None:
    """Zero everywhere, and no error."""
    for report in (sales_report, margin_report, gstr1, gstr3b):
        assert buyer.do(report, buyer.shop_id, FIRST, LAST)["is_complete"]


def test_the_file_for_the_tax_program() -> None:
    """Rupees with two decimals; a text can never become a formula in Excel."""
    rows = [{"buyer": "=1+1", "gst_rate_basis_points": 1250, "taxable_paise": -5}]
    assert as_csv(rows) == "buyer,gst_percent,taxable\n'=1+1,12.50,-0.05\n"
    assert as_csv([]) == ""
