"""Which batch is sold, tax numbers, bill numbers and the e-invoice file."""

from __future__ import annotations

import json
from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cloud.billing.documents import (
    DocumentError,
    InvoiceItem,
    Party,
    build_e_invoice,
    financial_year,
    format_number,
    is_valid_gstin,
)
from cloud.billing.fefo import BatchChoiceError, BatchStock, Pick, choose_batches
from cloud.billing.pricing import Cart, CartLine, price_cart

pytestmark = pytest.mark.unit

TODAY = date(2026, 12, 27)
JANUARY, JUNE = date(2027, 1, 31), date(2027, 6, 30)


def stock(*batches: tuple[str, int, date | None]) -> list[BatchStock]:
    """Build batches from (name, units, expiry)."""
    return [BatchStock(*batch) for batch in batches]


# --- First expired, first out


def test_the_first_to_expire_is_sold_first() -> None:
    """The example of the docstring: 10 from A, 5 from B, nothing from the expired C; A gets a warning."""
    batches = stock(("B", 50, JUNE), ("C", 20, date(2026, 12, 26)), ("A", 10, JANUARY))
    assert choose_batches(batches, 15, TODAY) == [Pick("A", 10, True), Pick("B", 5, False)]


def test_the_last_good_day_and_the_day_after() -> None:
    """expires_on is the last day on which it may be sold."""
    batches = stock(("A", 1, TODAY))
    assert choose_batches(batches, 1, TODAY) == [Pick("A", 1, True)]
    with pytest.raises(BatchChoiceError) as caught:
        choose_batches(batches, 1, date(2026, 12, 28))
    assert (caught.value.code, caught.value.available) == ("not_enough", 0)


@pytest.mark.parametrize(
    ("expiry", "warns"), [(date(2027, 3, 27), True), (date(2027, 3, 28), False), (None, False)]
)
def test_the_warning_starts_90_days_before(expiry: date | None, warns: bool) -> None:
    """27 March 2027 is 90 days after 27 December 2026."""
    assert choose_batches(stock(("A", 1, expiry)), 1, TODAY)[0].warns_near_expiry is warns


def test_goods_without_expiry_wait() -> None:
    """A batch that will expire is sold before one that never does; equal dates are ordered by ID."""
    batches = stock(("A", 1, None), ("C", 1, JUNE), ("B", 1, JUNE))
    assert [pick.batch_id for pick in choose_batches(batches, 3, TODAY)] == ["B", "C", "A"]


@pytest.mark.parametrize(
    ("chosen", "reason", "code"),
    [
        ("expired", "in the drawer", "expired"),
        ("empty", "in the drawer", "not_enough"),
        ("other", "in the drawer", "unknown_batch"),
        ("later", None, "reason_missing"),
        ("later", "  ", "reason_missing"),
        ("later", "in the drawer", None),
        ("first", None, None),
    ],
)
def test_a_pharmacist_may_choose_another_good_batch(
    chosen: str, reason: str | None, code: str | None
) -> None:
    """With a reason, but never an expired one."""
    batches = stock(
        ("first", 5, JANUARY), ("later", 5, JUNE), ("expired", 5, date(2026, 1, 1)), ("empty", 0, JUNE)
    )
    if code is None:
        assert [pick.batch_id for pick in choose_batches(batches, 2, TODAY, chosen, reason)] == [chosen]
        return
    with pytest.raises(BatchChoiceError) as caught:
        choose_batches(batches, 2, TODAY, chosen, reason)
    assert caught.value.code == code


@given(
    st.lists(
        st.tuples(st.integers(-5, 50), st.none() | st.dates(date(2026, 12, 1), date(2027, 12, 31))),
        max_size=8,
    ),
    st.integers(1, 120),
)
def test_choices_always_follow_the_rules(content: list[tuple[int, date | None]], units: int) -> None:
    """For any stock: the right number, nothing expired, no batch overdrawn, and no earlier batch left unused."""
    batches = [BatchStock(f"{number:02d}", *entry) for number, entry in enumerate(content)]
    good = {b.batch_id: b for b in batches if b.units > 0 and (b.expires_on is None or b.expires_on >= TODAY)}
    try:
        picks = choose_batches(batches, units, TODAY)
    except BatchChoiceError as error:
        assert error.available == sum(b.units for b in good.values()) < units
        return
    assert sum(pick.units for pick in picks) == units
    assert all(0 < pick.units <= good[pick.batch_id].units for pick in picks)
    last = good[picks[-1].batch_id].expires_on or date.max
    unused = [b for b in good.values() if b.batch_id not in {pick.batch_id for pick in picks}]
    assert all((b.expires_on or date.max) >= last for b in unused)
    assert all(pick.units == good[pick.batch_id].units for pick in picks[:-1])


def test_nothing_cannot_be_sold() -> None:
    """Zero units would be an empty line."""
    with pytest.raises(BatchChoiceError):
        choose_batches(stock(("A", 1, None)), 0, TODAY)


# --- Tax numbers and bill numbers


def test_gstin() -> None:
    """A published example is valid; every single changed character is noticed."""
    good = "27AAPFU0939F1ZV"
    assert is_valid_gstin(good)
    for position in range(15):
        for other in "0Z7K":
            changed = good[:position] + other + good[position + 1 :]
            assert is_valid_gstin(changed) is (changed == good), changed
    assert not is_valid_gstin("") and not is_valid_gstin(good.lower()) and not is_valid_gstin(good + "0")


@pytest.mark.parametrize(
    ("day", "expected"),
    [
        (date(2027, 3, 31), "2627"),
        (date(2027, 4, 1), "2728"),
        (date(2026, 12, 27), "2627"),
        (date(2099, 4, 1), "9900"),
    ],
)
def test_the_financial_year_begins_in_april(day: date, expected: str) -> None:
    """31 March is the last day of the old year."""
    assert financial_year(day) == expected


def test_bill_numbers_fit_the_law() -> None:
    """At most 16 characters, also for the longest prefix of a credit note."""
    assert format_number("K1", False, "2627", 123) == "K1/2627/000123"
    assert format_number("ABC", True, "2627", 1) == "ABCC/2627/000001"
    with pytest.raises(DocumentError):
        format_number("ABC", True, "2627", 1_000_000)


# --- The e-invoice

SELLER = Party("32AAPFU0939F1Z4", "Asha Medicals", "MG Road 1", "Punalur", 691305)
BUYER = Party("29AAGCB7383J1Z4", "Clinic Two", "Church Street 5", "Bengaluru", 560001)
ITEM = InvoiceItem("Syringe", "90183100", 10, "piece", 500, "B1", JUNE)


def test_the_e_invoice_has_the_fields_of_the_form() -> None:
    """Names, date format and sums of INV-01; the portal recalculates the same sums."""
    line = CartLine(10, 1, 1_000, 1_200, 500, 1000)
    bill = price_cart(Cart((line,), price_includes_tax=False, is_inter_state=True))
    invoice = build_e_invoice("K1/2627/000001", TODAY, SELLER, BUYER, [ITEM], bill)
    assert invoice["DocDtls"] == {"Typ": "INV", "No": "K1/2627/000001", "Dt": "27/12/2026"}
    assert invoice["SellerDtls"]["Stcd"] == "32" and invoice["BuyerDtls"]["Pos"] == "29"
    entry = invoice["ItemList"][0]
    # 10 x 10.00 = 100.00; 10% off = 90.00; 5% IGST = 4.50; 94.50, paid as 95.
    assert (entry["Qty"], entry["Unit"], entry["UnitPrice"], entry["TotAmt"]) == (10, "PCS", 10.0, 100.0)
    assert (entry["Discount"], entry["AssAmt"], entry["IgstAmt"], entry["TotItemVal"]) == (
        10.0,
        90.0,
        4.5,
        94.5,
    )
    assert entry["BchDtls"] == {"Nm": "B1", "ExpDt": "30/06/2027"}
    assert invoice["ValDtls"] == {
        "AssVal": 90.0,
        "CgstVal": 0.0,
        "SgstVal": 0.0,
        "IgstVal": 4.5,
        "RndOffAmt": 0.5,
        "TotInvVal": 95.0,
    }
    json.dumps(invoice)


def test_the_e_invoice_of_a_price_with_tax_inside() -> None:
    """The portal wants amounts without tax: 105.00 appears as 100.00 + 2.50 + 2.50."""
    bill = price_cart(Cart((CartLine(10, 10, 10_500, 10_500, 500),)))
    entry = build_e_invoice("K1C/2627/000001", TODAY, SELLER, SELLER, [ITEM], bill, is_credit_note=True)[
        "ItemList"
    ][0]
    assert (entry["TotAmt"], entry["Discount"], entry["AssAmt"]) == (100.0, 0.0, 100.0)
    assert (entry["CgstAmt"], entry["SgstAmt"], entry["TotItemVal"]) == (2.5, 2.5, 105.0)


def test_wrong_details_are_refused_here_and_not_by_the_portal() -> None:
    """Tax number, PIN code, short names, short tariff numbers, missing items."""
    bill = price_cart(Cart((CartLine(1, 1, 100, 100, 500),)))

    def build(seller: Party = SELLER, items: list[InvoiceItem] | None = None) -> None:
        build_e_invoice("K1/2627/000001", TODAY, seller, BUYER, [ITEM] if items is None else items, bill)

    build()
    for seller in (
        Party("32AAPFU0939F1ZZ", "Asha Medicals", "MG Road 1", "Punalur", 691305),
        Party(SELLER.gstin, "Asha Medicals", "MG Road 1", "Punalur", 69130),
        Party(SELLER.gstin, "A", "MG Road 1", "Punalur", 691305),
    ):
        with pytest.raises(DocumentError):
            build(seller)
    short = InvoiceItem("Syringe", "9018", 10, "piece", 500, "B1", None)
    for items in ([], [short]):
        with pytest.raises(DocumentError):
            build(items=items)
