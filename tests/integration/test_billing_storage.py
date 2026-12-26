"""Bills in the database: stock, numbers, returns, credit, repeated requests, and many counters at once."""

from __future__ import annotations

import dataclasses
import random
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from cloud.billing.customers import (
    AccountEvent,
    CustomerDetails,
    add_customer,
    record_event,
    set_credit_limit,
)
from cloud.billing.fefo import BatchChoiceError
from cloud.billing.pricing import PricingError
from cloud.billing.reading import e_invoice_for, read_bill
from cloud.billing.returns import return_goods
from cloud.billing.storage import BillingError, NewBill, NewReturn, StoredBill, WantedLine, create_bill
from cloud.database.connection import connect_as_app
from cloud.stock.ledger import IdempotencyConflictError
from tests.support.billing_world import OWNER, PHARMACIST, SALE_TIME, BillingShop, make_billing_shop

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def shop(migrated_url: str, app_url: str) -> BillingShop:
    """A pharmacy shared by the tests that bring their own products."""
    return make_billing_shop(migrated_url, app_url)


@pytest.fixture
def own_shop(migrated_url: str, app_url: str) -> BillingShop:
    """A new pharmacy for tests that count bills."""
    return make_billing_shop(migrated_url, app_url)


def sell(shop: BillingShop, new: NewBill) -> StoredBill:
    """Store a bill in its own connection and transaction, like one request."""
    with connect_as_app(shop.app_url) as connection, shop.work(connection, PHARMACIST):
        return create_bill(connection, shop.pharmacy.tenant_id, new)


def give_back(shop: BillingShop, bill_id: UUID, units: dict[int, int], **changes: Any) -> StoredBill:
    """Return goods in their own transaction."""
    new = NewReturn(
        bill_id, units, "wrong product", "cash", True, uuid.uuid4(), SALE_TIME + timedelta(days=1), "test"
    )
    with connect_as_app(shop.app_url) as connection, shop.work(connection, PHARMACIST):
        return return_goods(connection, shop.pharmacy.tenant_id, dataclasses.replace(new, **changes))


def show(shop: BillingShop, bill_id: UUID) -> dict[str, Any]:
    """Read a bill as the owner."""
    with connect_as_app(shop.app_url) as connection, shop.work(connection):
        bill = read_bill(connection, bill_id)
    assert bill is not None
    return bill


def make_customer(shop: BillingShop, limit_paise: int = 0, **details: Any) -> UUID:
    """A customer who may owe up to the limit."""
    with connect_as_app(shop.app_url) as connection, shop.work(connection):
        customer = add_customer(
            connection, shop.pharmacy.tenant_id, CustomerDetails("Meera", **details), "test"
        )
        set_credit_limit(connection, customer, limit_paise, "test")
    return customer


def owed(shop: BillingShop, customer_id: UUID) -> int:
    """What a customer owes."""
    query = "SELECT coalesce(sum(amount_paise), 0)::bigint FROM credit_entries WHERE customer_id = %s"
    return int(shop.ask(query, (customer_id,)))


# --- One sale


def test_a_sale_changes_everything_together(shop: BillingShop) -> None:
    """Bill, line, payment, stock and audit log. 15 tablets come from two batches with different prices."""
    product, first = shop.add_batch(10, date(2027, 1, 31), mrp_paise=10_500)
    _, second = shop.add_batch(50, date(2028, 1, 31), mrp_paise=11_550, product_id=product)
    # One strip at 105.00 and half a strip at 115.50: 105.00 + 57.75 = 162.75, to pay 163.
    stored = sell(shop, shop.bill(WantedLine(product, 15), payments={"cash": 10_000, "upi": 6_300}))
    bill = show(shop, stored.bill_id)
    assert [(line["batch_id"], line["units"], line["total_paise"]) for line in bill["lines"]] == [
        (first, 10, 10_500),
        (second, 5, 5_775),
    ]
    assert (bill["total_paise"], bill["round_off_paise"], bill["payable_paise"]) == (16_275, 25, 16_300)
    assert bill["payments"] == {"cash": 10_000, "upi": 6_300}
    assert shop.stock_of(product) == 45
    entry = "SELECT details::json->>'number' FROM audit_log WHERE action = 'bill.created' AND entity_id = %s"
    assert shop.ask(entry, (str(stored.bill_id),)) == stored.number
    assert shop.references(stored.number) == ["sold-10", "sold-5"]


@pytest.mark.parametrize(
    ("change", "error", "code"),
    [
        ({"payments": {"cash": 10_400}}, BillingError, "payment_mismatch"),
        ({"payments": {"cash": 10_600, "upi": -100}}, BillingError, "payment_mismatch"),
        ({"payments": {"credit": 10_500}}, BillingError, "credit_needs_customer"),
        ({"units": 21}, BatchChoiceError, "not_enough"),
        ({"product_id": uuid.uuid4()}, BillingError, "unknown_product"),
        ({"pack_price_paise": 10_501}, PricingError, "above_mrp"),
        ({"customer_id": uuid.uuid4()}, BillingError, "unknown_customer"),
        ({"is_business_sale": True}, BillingError, "buyer_gstin_missing"),
    ],
)
def test_a_wrong_sale_leaves_no_trace(
    own_shop: BillingShop, change: dict[str, Any], error: type[Exception], code: str
) -> None:
    """No bill, no number used, no stock moved."""
    product, _ = own_shop.add_batch(20)
    of_line = {
        name: value for name, value in change.items() if name in ("units", "product_id", "pack_price_paise")
    }
    of_bill = {name: value for name, value in change.items() if name not in of_line}
    wanted = dataclasses.replace(WantedLine(product, 10), **of_line)
    with pytest.raises(error) as caught:
        sell(own_shop, dataclasses.replace(own_shop.bill(wanted, payments={"cash": 10_500}), **of_bill))
    assert caught.value.code == code  # type: ignore[attr-defined]
    assert own_shop.stock_of(product) == 20
    assert (
        own_shop.ask("SELECT count(*) FROM bills WHERE tenant_id = %s", (own_shop.pharmacy.tenant_id,)) == 0
    )
    assert sell(own_shop, own_shop.bill(WantedLine(product, 10), payments={"cash": 10_500})).number.endswith(
        "000001"
    )


def test_the_same_product_on_two_lines_does_not_count_twice(shop: BillingShop) -> None:
    """Two lines of 6 from a stock of 10 are too much."""
    product, _ = shop.add_batch(10)
    line = WantedLine(product, 6)
    with pytest.raises(BatchChoiceError):
        sell(shop, shop.bill(line, line, payments={"cash": 12_600}))


def test_an_expired_batch_is_refused_twice(shop: BillingShop) -> None:
    """By the choice of batches and, if a program skipped that, by the database."""
    product, batch = shop.add_batch(10, date(2026, 12, 27))
    late_evening = datetime(2026, 12, 27, 18, 29, tzinfo=UTC)  # 23:59 in Kerala
    sell(shop, shop.bill(WantedLine(product, 1), payments={"cash": 1_100}, billed_at=late_evening))
    midnight = late_evening + timedelta(minutes=1)
    with pytest.raises(BatchChoiceError):
        sell(shop, shop.bill(WantedLine(product, 1), payments={"cash": 1_100}, billed_at=midnight))
    good, _ = shop.add_batch(10)
    stored = sell(shop, shop.bill(WantedLine(good, 1), payments={"cash": 1_100}, billed_at=midnight))
    copy = (
        "INSERT INTO bill_lines SELECT tenant_id, bill_id, kind, 2, %s, %s, units, units_per_pack, pack_price_paise, "
        "mrp_paise, gst_rate_basis_points, hsn_code, gross_paise, discount_paise, taxable_paise, cgst_paise, sgst_paise, "
        "igst_paise, total_paise FROM bill_lines WHERE bill_id = %s"
    )
    with (
        psycopg.connect(shop.admin_url) as admin,
        pytest.raises(psycopg.errors.CheckViolation, match="expired"),
    ):
        admin.execute(copy, (product, batch, stored.bill_id))


def test_only_a_pharmacist_may_choose_another_batch(shop: BillingShop) -> None:
    """The database refuses a cashier even if a route forgot to check."""
    from cloud.database.connection import ActingAs

    product, _ = shop.add_batch(10, date(2027, 1, 31))
    _, later = shop.add_batch(10, date(2028, 1, 31), product_id=product)
    new = shop.bill(
        WantedLine(product, 10, batch_id=later, override_reason="in the drawer"), payments={"cash": 10_500}
    )
    with (
        connect_as_app(shop.app_url) as connection,
        pytest.raises(psycopg.errors.InsufficientPrivilege),
        shop.work(connection, ActingAs("cashier")),
    ):
        create_bill(connection, shop.pharmacy.tenant_id, new)
    line = show(shop, sell(shop, new).bill_id)["lines"][0]
    assert (line["batch_id"], line["override_reason"]) == (later, "in the drawer")


def test_a_bill_is_never_changed(shop: BillingShop) -> None:
    """Not even an administrator can edit or delete one without switching off the protection."""
    product, _ = shop.add_batch(10)
    stored = sell(shop, shop.bill(WantedLine(product, 10), payments={"cash": 10_500}))
    for statement in (
        "UPDATE bills SET actor = 'x'",
        "DELETE FROM bill_lines",
        "UPDATE bill_payments SET method = 'upi'",
    ):
        with psycopg.connect(shop.admin_url) as admin, pytest.raises(psycopg.errors.RestrictViolation):
            admin.execute(f"{statement} WHERE bill_id = %s", (stored.bill_id,))


@pytest.mark.parametrize(
    ("statement", "rule"),
    [
        (
            "UPDATE bill_lines SET total_paise = total_paise - 100, taxable_paise = taxable_paise - 100",
            "bills_lines_add_up",
        ),
        ("UPDATE bill_payments SET amount_paise = amount_paise - 100", "bills_payments_add_up"),
        ("UPDATE bill_lines SET mrp_paise = mrp_paise - 1", "bill_lines_not_above_mrp"),
        (
            "UPDATE bill_lines SET cgst_paise = cgst_paise + 1, taxable_paise = taxable_paise - 1",
            "bill_lines_equal_halves",
        ),
        ("UPDATE bill_lines SET taxable_paise = taxable_paise + 1", "bill_lines_add_up"),
    ],
)
def test_the_database_checks_the_arithmetic_again(shop: BillingShop, statement: str, rule: str) -> None:
    """A wrong program version is imitated by changing the rows in the same transaction, with the append-only guard off."""
    product, _ = shop.add_batch(10)
    new = shop.bill(WantedLine(product, 10), payments={"cash": 10_500})
    with pytest.raises(psycopg.errors.CheckViolation) as caught, psycopg.connect(shop.admin_url) as admin:
        for table in ("bill_lines", "bill_payments"):
            admin.execute(f"ALTER TABLE {table} DISABLE TRIGGER {table}_append_only")
        with shop.work(admin):
            stored = create_bill(admin, shop.pharmacy.tenant_id, new)
            admin.execute(f"{statement} WHERE bill_id = %s", (stored.bill_id,))
    assert caught.value.diag.constraint_name == rule


# --- Numbers


def test_numbers_per_shop_and_financial_year(own_shop: BillingShop) -> None:
    """The new year begins at midnight in Kerala. Credit notes have their own numbers."""
    product, _ = own_shop.add_batch(100, None)
    before = datetime(2027, 3, 31, 18, 29, tzinfo=UTC)
    moments = [before, before, before + timedelta(minutes=1), before + timedelta(minutes=1)]
    bills = [
        sell(own_shop, own_shop.bill(WantedLine(product, 10), payments={"cash": 10_500}, billed_at=moment))
        for moment in moments
    ]
    assert [bill.number for bill in bills] == [
        "S1/2627/000001",
        "S1/2627/000002",
        "S1/2728/000001",
        "S1/2728/000002",
    ]
    note = give_back(own_shop, bills[0].bill_id, {1: 10}, billed_at=moments[2])
    assert note.number == "S1C/2728/000001"
    other = dataclasses.replace(
        own_shop.bill(WantedLine(product, 10), payments={"cash": 10_500}),
        shop_id=own_shop.pharmacy.other_shop_id,
    )
    with pytest.raises(BatchChoiceError):  # the other shop has no stock of it
        sell(own_shop, other)
    prefixes = own_shop.ask(
        "SELECT array_agg(bill_prefix ORDER BY bill_prefix) FROM shops WHERE tenant_id = %s",
        (own_shop.pharmacy.tenant_id,),
    )
    assert prefixes == ["S1", "S2"]


def test_no_number_is_lost_when_sales_fail_at_the_same_time(own_shop: BillingShop) -> None:
    """60 sales by 12 counters, a third of them broken after the number was given out: 1 to 40 without a gap."""
    product, _ = own_shop.add_batch(1_000, None)
    # The customer has no credit, so the database refuses in step 6, when the bill already has its number.
    customer = make_customer(own_shop)

    def attempt(number: int) -> bool:
        payments = {"credit": 1_100} if number % 3 == 0 else {"cash": 1_100}
        try:
            sell(own_shop, own_shop.bill(WantedLine(product, 1), payments=payments, customer_id=customer))
        except psycopg.errors.CheckViolation:
            return False
        return True

    with ThreadPoolExecutor(12) as counters:
        results = list(counters.map(attempt, range(60)))
    assert results.count(True) == 40
    serials = own_shop.ask(
        "SELECT array_agg(serial ORDER BY serial) FROM bills WHERE tenant_id = %s",
        (own_shop.pharmacy.tenant_id,),
    )
    assert serials == list(range(1, 41))


# --- The same request again


def test_one_bill_per_key_across_100_replays(own_shop: BillingShop) -> None:
    """Exit gate: the same request 100 times from 20 connections at once gives one bill, one movement, one payment."""
    product, _ = own_shop.add_batch(1_000)
    customer = make_customer(own_shop, 10_500)
    new = own_shop.bill(WantedLine(product, 10), payments={"credit": 10_500}, customer_id=customer)
    with ThreadPoolExecutor(20) as counters:
        answers = list(counters.map(lambda _: sell(own_shop, new), range(100)))
    assert len({answer.bill_id for answer in answers}) == 1
    assert [answer.already_stored for answer in answers].count(False) == 1
    assert own_shop.stock_of(product) == 990
    assert owed(own_shop, customer) == 10_500
    assert (
        own_shop.ask("SELECT count(*) FROM bills WHERE tenant_id = %s", (own_shop.pharmacy.tenant_id,)) == 1
    )


def test_a_key_that_was_used_for_something_else_is_refused(shop: BillingShop) -> None:
    """Also if the other bill has different products, so that no common lock exists."""
    product, _ = shop.add_batch(100)
    other, _ = shop.add_batch(100)
    new = shop.bill(WantedLine(product, 10), payments={"cash": 10_500})
    sell(shop, new)
    # A colleague sends the same bill later: still the same bill.
    assert sell(
        shop, dataclasses.replace(new, actor="colleague", billed_at=SALE_TIME + timedelta(hours=1))
    ).already_stored
    changes: list[dict[str, Any]] = [
        {"lines": (WantedLine(product, 20),)},
        {"lines": (WantedLine(other, 10),)},
        {"payments": {"upi": 10_500}},
    ]
    for changed in changes:
        with pytest.raises(IdempotencyConflictError):
            sell(shop, dataclasses.replace(new, **changed))
    assert (shop.stock_of(product), shop.stock_of(other)) == (90, 100)


# --- Returns


def test_a_complete_return_nets_to_zero(own_shop: BillingShop) -> None:
    """Two lines, two steps: afterwards money, tax and stock are as before, and both documents are still there."""
    first, _ = own_shop.add_batch(10, mrp_paise=2_555)
    second, _ = own_shop.add_batch(5, mrp_paise=39_900, gst_rate_basis_points=1800, units_per_pack=1)
    wanted = [WantedLine(first, 7, 1250), WantedLine(second, 2)]
    # 25.55 x 7/10 = 17.885 -> 17.88, less 12.5% (2.235 -> 2.24) = 15.64; 2 x 399.00 = 798.00; 813.64 -> 814
    sold = sell(own_shop, own_shop.bill(*wanted, payments={"cash": 81_400}))
    one = give_back(own_shop, sold.bill_id, {1: 3, 2: 1})
    two = give_back(own_shop, sold.bill_id, {1: 4, 2: 1})
    assert one.payable_paise + two.payable_paise == -81_400
    columns = ("units", "taxable_paise", "cgst_paise", "sgst_paise", "igst_paise", "total_paise")
    sums = own_shop.ask(
        f"SELECT ARRAY[{', '.join(f'sum({column})' for column in columns)}]::bigint[] FROM bill_lines WHERE tenant_id = %s",
        (own_shop.pharmacy.tenant_id,),
    )
    assert sums == [0] * 6
    assert (own_shop.stock_of(first), own_shop.stock_of(second)) == (10, 5)
    assert [note["number"] for note in show(own_shop, sold.bill_id)["credit_notes"]] == [
        one.number,
        two.number,
    ]


def test_what_cannot_come_back(shop: BillingShop) -> None:
    """More than was sold, an unknown line, a return of a return, an unknown bill."""
    product, _ = shop.add_batch(10)
    sold = sell(shop, shop.bill(WantedLine(product, 10), payments={"cash": 10_500}))
    note = give_back(shop, sold.bill_id, {1: 6})
    with pytest.raises(PricingError):
        give_back(shop, sold.bill_id, {1: 5})
    for bill_id, units in (
        (sold.bill_id, {2: 1}),
        (sold.bill_id, {}),
        (note.bill_id, {1: 1}),
        (uuid.uuid4(), {1: 1}),
    ):
        with pytest.raises(BillingError):
            give_back(shop, bill_id, units)
    assert shop.stock_of(product) == 6


def test_spoiled_goods_do_not_go_back_on_the_shelf(shop: BillingShop) -> None:
    """The customer gets the money, the ledger shows coming back and leaving, the stock stays the same."""
    product, _ = shop.add_batch(10)
    sold = sell(shop, shop.bill(WantedLine(product, 10), payments={"cash": 10_500}))
    note = give_back(shop, sold.bill_id, {1: 10}, goes_back_to_stock=False)
    assert note.payable_paise == -10_500
    assert shop.stock_of(product) == 0
    assert shop.references(note.number) == ["returned10", "adjusted-10"]


def test_the_same_goods_come_back_only_once(shop: BillingShop) -> None:
    """Ten counters take back the same ten tablets, five at a time: two succeed. A repeated request is one return."""
    product, _ = shop.add_batch(10)
    sold = sell(shop, shop.bill(WantedLine(product, 10), payments={"cash": 10_500}))

    def attempt(_: int) -> bool:
        try:
            give_back(shop, sold.bill_id, {1: 5})
        except PricingError:
            return False
        return True

    with ThreadPoolExecutor(10) as counters:
        assert list(counters.map(attempt, range(10))).count(True) == 2
    assert shop.stock_of(product) == 10

    again = sell(shop, shop.bill(WantedLine(product, 10), payments={"cash": 10_500}))
    key = uuid.uuid4()
    with ThreadPoolExecutor(10) as counters:
        notes = list(
            counters.map(lambda _: give_back(shop, again.bill_id, {1: 5}, idempotency_key=key), range(10))
        )
    assert len({note.bill_id for note in notes}) == 1
    assert shop.stock_of(product) == 5


def test_a_refund_reduces_the_debt_first(shop: BillingShop) -> None:
    """100 of 105 rupees on credit. 6 of 10 tablets back (63.00): only debt. The rest (42.00): 37 debt and 5 cash."""
    product, _ = shop.add_batch(10)
    customer = make_customer(shop, 50_000)
    sold = sell(
        shop,
        shop.bill(WantedLine(product, 10), payments={"cash": 500, "credit": 10_000}, customer_id=customer),
    )
    first = give_back(shop, sold.bill_id, {1: 6})
    assert show(shop, first.bill_id)["payments"] == {"credit": -6_300}
    second = give_back(shop, sold.bill_id, {1: 4})
    assert show(shop, second.bill_id)["payments"] == {"cash": -500, "credit": -3_700}
    assert owed(shop, customer) == 0


# --- Udhaar


def test_the_credit_limit(shop: BillingShop) -> None:
    """Exactly the limit is allowed, one paisa more is not. A payment makes room again."""
    product, _ = shop.add_batch(100)
    customer = make_customer(shop, 21_000)
    for _ in range(2):
        sell(shop, shop.bill(WantedLine(product, 10), payments={"credit": 10_500}, customer_id=customer))
    small = shop.bill(WantedLine(product, 1), payments={"credit": 1_100}, customer_id=customer)
    with pytest.raises(psycopg.errors.CheckViolation, match="credit limit"):
        sell(shop, small)
    payment = AccountEvent(customer, "payment", -1_100, uuid.uuid4(), "test", method="cash")
    for _ in range(3):  # sent three times, counted once
        with connect_as_app(shop.app_url) as connection, shop.work(connection):
            assert record_event(connection, shop.pharmacy.tenant_id, payment) == 19_900
    sell(shop, small)
    assert owed(shop, customer) == 21_000


def test_many_counters_cannot_exceed_the_limit_together(own_shop: BillingShop) -> None:
    """20 sales of 105.00 at once with a limit of 525.00: five succeed. Different products, so no stock lock helps."""
    products = [own_shop.add_batch(10)[0] for _ in range(20)]
    customer = make_customer(own_shop, 52_500)

    def attempt(product: UUID) -> bool:
        try:
            sell(
                own_shop,
                own_shop.bill(WantedLine(product, 10), payments={"credit": 10_500}, customer_id=customer),
            )
        except psycopg.errors.CheckViolation:
            return False
        return True

    with ThreadPoolExecutor(20) as counters:
        assert list(counters.map(attempt, products)).count(True) == 5
    assert owed(own_shop, customer) == 52_500


def test_the_limit_also_holds_for_a_writer_who_does_not_lock(shop: BillingShop) -> None:
    """The database's own check locks the customer itself. Two raw entries at the same time: the second one is refused."""
    product, _ = shop.add_batch(10)
    customer = make_customer(shop, 1_000)
    sold = sell(shop, shop.bill(WantedLine(product, 10), payments={"cash": 10_500}))
    both_ready = threading.Barrier(2)

    def write(_: int) -> bool:
        with connect_as_app(shop.app_url) as connection:
            try:
                with shop.work(connection):
                    both_ready.wait(timeout=30)
                    connection.execute(
                        "INSERT INTO credit_entries (tenant_id, customer_id, kind, amount_paise, bill_id, actor, "
                        "idempotency_key) VALUES (%s, %s, 'sale', 1000, %s, 'x', gen_random_uuid())",
                        (shop.pharmacy.tenant_id, customer, sold.bill_id),
                    )
                    time.sleep(0.3)  # keeps the transaction open, so that the other one must meet it
            except psycopg.errors.CheckViolation:
                return False
        return True

    with ThreadPoolExecutor(2) as writers:
        assert sorted(writers.map(write, range(2))) == [False, True]
    assert owed(shop, customer) == 1_000


def test_account_events_that_do_not_fit(shop: BillingShop) -> None:
    """A payment cannot raise the debt, a correction needs a reason, a key is used once, the customer must exist."""
    customer = make_customer(shop)
    good = AccountEvent(customer, "correction", 500, uuid.uuid4(), "test", reason="old paper book")

    def record(event: AccountEvent) -> int:
        with connect_as_app(shop.app_url) as connection, shop.work(connection):
            return record_event(connection, shop.pharmacy.tenant_id, event)

    assert record(good) == 500
    wrong: list[tuple[dict[str, Any], type[Exception]]] = [
        ({"kind": "payment", "method": "cash", "reason": None}, psycopg.errors.CheckViolation),
        ({"kind": "payment", "amount_paise": -1, "reason": None}, psycopg.errors.CheckViolation),
        ({"reason": " "}, psycopg.errors.CheckViolation),
        ({"kind": "gift"}, psycopg.errors.CheckViolation),
        ({"customer_id": uuid.uuid4()}, BillingError),
        ({"idempotency_key": good.idempotency_key, "amount_paise": 501}, IdempotencyConflictError),
    ]
    for change, error in wrong:
        with pytest.raises(error):
            record(dataclasses.replace(good, **({"idempotency_key": uuid.uuid4()} | change)))
    assert owed(shop, customer) == 500


# --- Business bills


def test_a_business_bill_and_its_e_invoice(shop: BillingShop) -> None:
    """A clinic in Karnataka buys without GST in the price: IGST, its number on the bill, and a complete file."""
    product, _ = shop.add_batch(100, hsn_code="30049099", mrp_paise=10_500)
    clinic = make_customer(
        shop, gstin="29AAGCB7383J1Z4", address="Church Street 5", place="Bengaluru", pin_code=560001
    )
    new = shop.bill(
        WantedLine(product, 20, pack_price_paise=8_000),
        payments={"upi": 16_800},
        customer_id=clinic,
        is_business_sale=True,
        price_includes_tax=False,
    )
    sold = sell(shop, new)
    line = show(shop, sold.bill_id)["lines"][0]
    assert (line["taxable_paise"], line["cgst_paise"], line["igst_paise"]) == (16_000, 0, 800)
    with connect_as_app(shop.app_url) as connection, shop.work(connection):
        with pytest.raises(BillingError) as caught:
            e_invoice_for(connection, sold.bill_id)
        assert caught.value.code == "details_missing"
        connection.execute(
            "UPDATE shops SET gstin = '32AAPFU0939F1Z4', legal_name = 'Asha Medicals', address = 'MG Road 1', "
            "place = 'Punalur', pin_code = 691305 WHERE shop_id = %s",
            (shop.pharmacy.shop_id,),
        )
        invoice = e_invoice_for(connection, sold.bill_id)
    assert invoice["ValDtls"]["TotInvVal"] == 168.0 and invoice["ItemList"][0]["IgstAmt"] == 8.0
    note = give_back(shop, sold.bill_id, {1: 10})
    with connect_as_app(shop.app_url) as connection, shop.work(connection):
        credit = e_invoice_for(connection, note.bill_id)
    assert credit["DocDtls"]["Typ"] == "CRN" and credit["ValDtls"]["TotInvVal"] == 84.0


def test_no_e_invoice_for_a_normal_customer(shop: BillingShop) -> None:
    """The portal only takes bills between businesses."""
    product, _ = shop.add_batch(10)
    sold = sell(shop, shop.bill(WantedLine(product, 10), payments={"cash": 10_500}))
    with (
        connect_as_app(shop.app_url) as connection,
        shop.work(connection),
        pytest.raises(BillingError, match="only for bills to a business"),
    ):
        e_invoice_for(connection, sold.bill_id)


# --- Many counters at once


def race(counters: int, action: Callable[[int], str]) -> Counter[str]:
    """Run an action on many threads at once and count the outcomes."""
    with ThreadPoolExecutor(counters) as pool:
        return Counter(pool.map(action, range(counters)))


def test_50_cashiers_sell_the_last_10_units(own_shop: BillingShop) -> None:
    """Exactly ten bills, forty clear refusals, stock zero. The race with 1,000 repetitions is in test_oversell_races.py."""
    product, _ = own_shop.add_batch(10)

    def cashier(_: int) -> str:
        try:
            sell(own_shop, own_shop.bill(WantedLine(product, 1), payments={"cash": 1_100}))
        except BatchChoiceError as error:
            return error.code
        return "sold"

    assert race(50, cashier) == {"sold": 10, "not_enough": 40}
    assert own_shop.stock_of(product) == 0


def test_mixed_work_never_blocks_itself(own_shop: BillingShop) -> None:
    """Sales with several products in random order, credit, returns and payments at once: no deadlock, the books agree."""
    products = [own_shop.add_batch(2_000, None)[0] for _ in range(5)]
    customer = make_customer(own_shop, 10**9)
    chance = random.Random(8)
    plans = [(chance.sample(products, 3), chance.random() < 0.5) for _ in range(120)]

    def counter(number: int) -> None:
        wanted, on_credit = plans[number]
        lines = [WantedLine(product, 10) for product in wanted]
        payments = {"credit" if on_credit else "cash": 31_500}
        sold = sell(own_shop, own_shop.bill(*lines, payments=payments, customer_id=customer))
        if number % 3 == 0:
            give_back(own_shop, sold.bill_id, {2: 5})
        if number % 4 == 0:
            event = AccountEvent(customer, "payment", -100, uuid.uuid4(), "test", method="upi")
            with connect_as_app(own_shop.app_url) as connection, own_shop.work(connection):
                record_event(connection, own_shop.pharmacy.tenant_id, event)

    with ThreadPoolExecutor(24) as pool:
        list(pool.map(counter, range(120)))  # any error, such as a deadlock, is raised here
    tenant = (own_shop.pharmacy.tenant_id,)
    sold_units = own_shop.ask("SELECT sum(units)::bigint FROM bill_lines WHERE tenant_id = %s", tenant)
    assert sum(own_shop.stock_of(product) for product in products) == 10_000 - sold_units
    on_bills = own_shop.ask(
        "SELECT coalesce(sum(amount_paise), 0)::bigint FROM bill_payments WHERE method = 'credit' AND tenant_id = %s",
        tenant,
    )
    assert owed(own_shop, customer) == on_bills - 30 * 100
    assert (
        own_shop.ask(
            "SELECT max(serial) - count(*) FROM bills WHERE kind = 'sale' AND tenant_id = %s", tenant
        )
        == 0
    )


def test_one_pharmacy_never_sees_the_bills_of_another(shop: BillingShop, own_shop: BillingShop) -> None:
    """Reading, returning and customers of a foreign pharmacy."""
    product, _ = shop.add_batch(10)
    sold = sell(shop, shop.bill(WantedLine(product, 10), payments={"cash": 10_500}))
    customer = make_customer(shop)
    with connect_as_app(own_shop.app_url) as connection, own_shop.work(connection, OWNER):
        assert read_bill(connection, sold.bill_id) is None
        for table in ("bills", "bill_lines", "bill_payments", "customers", "credit_entries", "stock_guards"):
            count = f"SELECT count(*) FROM {table} WHERE tenant_id = %s"
            if table != "stock_guards":  # the API may not read the guards at all
                assert connection.execute(count, (shop.pharmacy.tenant_id,)).fetchone() == (0,)
    with pytest.raises(BillingError):
        give_back(own_shop, sold.bill_id, {1: 1})
    with pytest.raises(BillingError):
        own_product, _ = own_shop.add_batch(10)
        sell(
            own_shop,
            own_shop.bill(WantedLine(own_product, 10), payments={"cash": 10_500}, customer_id=customer),
        )
