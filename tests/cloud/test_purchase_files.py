"""Reading e-invoices and tables, and checking invoices. No database."""

from __future__ import annotations

import base64
import io
import json
from collections.abc import Callable
from datetime import date
from typing import Any
from uuid import uuid4

import openpyxl
import pytest
from hypothesis import given
from hypothesis import strategies as st

from cloud.importing.finding import is_same_medicine
from cloud.importing.tables import TableError, read_count, read_day, read_money, read_percent, read_table
from cloud.purchasing.e_invoice import paise, read_e_invoice
from cloud.purchasing.invoices import InvoiceLine, NewPurchase, check_invoice, find_mismatch, line_amounts
from cloud.purchasing.orders import PurchaseError, order_file, reminder
from tests.support.purchase_world import EXPIRY, SELLER_GSTIN, TODAY, as_file, as_table, e_invoice

pytestmark = pytest.mark.unit
PRODUCT = uuid4()


def line(**changes: Any) -> InvoiceLine:
    """10 + 1 strips of 10 for ₹80.00, 5% GST."""
    values: dict[str, Any] = {
        "product_id": PRODUCT, "batch_number": "B1", "expires_on": EXPIRY, "mrp_paise": 10_500, "units_per_pack": 10, "packs": 10,
        "free_packs": 1, "pack_price_paise": 8000, "discount_paise": 0, "hsn_code": "3004", "gst_rate_basis_points": 500,
    }  # fmt: skip
    return InvoiceLine(**values | changes)


def invoice(*lines: InvoiceLine, **changes: Any) -> NewPurchase:
    """An invoice of today."""
    values: dict[str, Any] = {
        "shop_id": uuid4(), "supplier_id": uuid4(), "invoice_number": "S-1", "invoice_date": TODAY, "received_on": TODAY, "idempotency_key": uuid4(), "actor": "test",
    }  # fmt: skip
    return NewPurchase(lines=lines, **values | changes)


def test_an_e_invoice_is_read_to_the_paisa() -> None:
    """Every number of the file arrives, also those that a float cannot hold exactly."""
    document = e_invoice(
        "SD/77",
        [
            {
                "name": "Dolo 650",
                "packs": 3,
                "free": 1,
                "price": 1005,
                "discount": 15,
                "rate": 12,
                "batch": " X9 ",
            }
        ],
    )
    read = read_e_invoice(as_file(document))
    (item,) = read.items
    assert (read.number, read.day, read.seller_gstin, read.total_paise) == (
        "SD/77",
        date(2026, 12, 27),
        SELLER_GSTIN,
        3360,
    )
    assert (item.packs, item.free_packs, item.pack_price_paise, item.discount_paise) == (3, 1, 1005, 15)
    assert (item.taxable_paise, item.cgst_paise, item.sgst_paise, item.igst_paise) == (3000, 180, 180, 0)
    assert (item.batch_number, item.expires_on, item.gst_rate_basis_points) == ("X9", date(2028, 6, 30), 1200)


def test_the_signed_form_of_the_portal_is_unwrapped() -> None:
    """The portal answers with a reference number and the invoice inside a signed text."""
    inner = json.dumps({"data": as_file(e_invoice("SD/78", [{"name": "A", "packs": 1, "price": 100}]))})
    body = base64.urlsafe_b64encode(inner.encode()).decode().rstrip("=")
    read = read_e_invoice(as_file({"Irn": "A" * 64, "SignedInvoice": f"head.{body}.signature"}))
    assert (read.number, read.irn) == ("SD/78", "a" * 64)


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (lambda document: document["DocDtls"].update(Typ="CRN"), "not_an_invoice"),
        (lambda document: document["SellerDtls"].update(Gstin="32AAACS1234F1ZX"), "unreadable"),
        (lambda document: document["ItemList"].clear(), "unreadable"),
        (lambda document: document["ItemList"][0].update(Qty=1.5), "unreadable"),
        (lambda document: document["ItemList"][0].pop("AssAmt"), "unreadable"),
        (lambda document: document["DocDtls"].update(Dt="2026-12-27"), "unreadable"),
        (lambda document: document.update(Irn="short"), "unreadable"),
        (lambda document: document.pop("ValDtls"), "unreadable"),
    ],
)
def test_a_damaged_e_invoice_is_refused(change: Callable[[dict[str, Any]], object], code: str) -> None:
    """Never a half-read invoice."""
    document = e_invoice("SD/79", [{"name": "A", "packs": 1, "price": 100}])
    change(document)
    with pytest.raises(PurchaseError) as error:
        read_e_invoice(as_file(document))
    assert error.value.code == code


@given(st.integers(0, 10**12))
def test_rupees_become_exactly_the_same_paise(amount: int) -> None:
    """Through the text of a file and back."""
    assert paise(json.loads(f"{amount // 100}.{amount % 100:02d}")) == amount


def test_the_amounts_of_a_line() -> None:
    """The example of the description, and the other state."""
    assert line_amounts(line(), is_inter_state=False) == (80_000, 2000, 2000, 0)
    assert line_amounts(line(discount_paise=1000), is_inter_state=True) == (79_000, 0, 0, 3950)


def test_an_invoice_has_to_add_up() -> None:
    """Up to a rupee is rounding and goes to the other amounts; more is a mistake."""
    checked = check_invoice(invoice(line(), total_paise=84_060))
    assert (checked.other_paise, checked.total_paise) == (60, 84_060)
    assert check_invoice(invoice(line(), other_paise=500)).total_paise == 84_500


@pytest.mark.parametrize(
    ("wrong", "code"),
    [
        (invoice(line(), total_paise=84_101), "wrong_total"),
        (invoice(line(amounts=(80_101, 2000, 2000, 0))), "wrong_amount"),
        (invoice(line(packs=0, free_packs=0)), "wrong_amount"),
        (invoice(line(discount_paise=80_001)), "wrong_amount"),
        (invoice(line(gst_rate_basis_points=10_001)), "wrong_amount"),
        (invoice(line(mrp_paise=-1)), "wrong_amount"),
        (invoice(line(expires_on=date(2026, 12, 27))), "expired"),
        (invoice(line(), invoice_date=date(2026, 12, 29)), "dates"),
        (invoice(), "lines"),
    ],
)
def test_a_wrong_invoice_is_refused(wrong: NewPurchase, code: str) -> None:
    """Each with its own word."""
    with pytest.raises(PurchaseError) as error:
        check_invoice(wrong)
    assert error.value.code == code


def test_what_does_not_fit_is_said_in_words() -> None:
    """Box, invoice and order."""
    assert find_mismatch(line(), None) is None
    assert find_mismatch(line(received_units=95), None) == "15 fewer in the box than on the invoice"
    assert find_mismatch(line(), {}) == "not ordered"
    assert find_mismatch(line(), {PRODUCT: 7950}) == "0.50 rupees more per pack than agreed"
    assert find_mismatch(line(), {PRODUCT: 8050}) is None


def test_a_table_is_found_below_a_heading() -> None:
    """As Marg and others print it: names above, sums below, its own words for the columns."""
    text = "Sample Pharmacy\nStock on 28-12-2026\n\n" + as_table(
        ["Item Name", "Batch No.", "Exp. Date", "M.R.P.", "Cl. Stock"],
        ["Dolo 650", "B1", "06/28", "33.60", 5],
        ["", "", "", "Total", 5],
    )
    assert read_table(text.encode(), "stock.csv") == [
        {"name": "Dolo 650", "batch_number": "B1", "expires_on": "06/28", "mrp": "33.60", "packs": "5"}
    ]


def test_an_excel_file_and_other_separators_give_the_same() -> None:
    """The first sheet of a workbook, and a text with semicolons in the old Windows alphabet."""
    book = openpyxl.Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.append(["Product", "Batch", "MRP"])
    sheet.append(["Café 5", "B1", 12.5])
    out = io.BytesIO()
    book.save(out)
    wanted = [{"name": "Café 5", "batch_number": "B1", "mrp": "12.5"}]
    assert read_table(out.getvalue(), "a.xlsx") == wanted
    assert read_table("Product;Batch;MRP\nCafé 5;B1;12.5\n".encode("cp1252"), "a.csv") == wanted
    with pytest.raises(TableError):
        read_table(b"hello\nworld\n", "a.csv")
    with pytest.raises(TableError):
        read_table(b"PK\x03\x04 no workbook", "a.xlsx")


def test_values_are_read_or_refused_but_never_guessed() -> None:
    """Money, numbers, percent and days."""
    assert (read_money("₹ 1,234.50", "x"), read_money("Rs. 5", "x"), read_money("-", "x")) == (
        123_450,
        500,
        None,
    )
    assert (read_count("12.00", "x"), read_count("", "x")) == (12, None)
    assert (read_percent("12%"), read_percent("2.5")) == (1200, 250)
    # Without a day, a medicine may be used until the end of the month.
    assert (read_day("06/28"), read_day("2028-06-30"), read_day("30/06/2028"), read_day("Feb-28")) == (
        EXPIRY,
        EXPIRY,
        EXPIRY,
        date(2028, 2, 29),
    )
    for wrong in ("abc", "1.234", "-5"):
        with pytest.raises(TableError):
            read_money(wrong, "x")
    with pytest.raises(TableError):
        read_count("1.5", "x")
    with pytest.raises(TableError):
        read_day("31/31/2028")


def test_the_file_and_the_reminder_for_a_supplier() -> None:
    """Whole packs, rounded up; and a sentence only if the order is late."""
    order = {"number": 12, "shop": "Sample Pharmacy", "state": "sent", "expected_on": date(2026, 12, 20), "lines": [{"product": 'A "forte"', "units": 25, "units_per_pack": 10}]}  # fmt: skip
    assert order_file(order) == "Order,Product,Pack,Packs\n12,\"A 'forte'\",10,3\n"
    assert reminder(order, 0) is None
    late = "rder 12 of Sample Pharmacy was promised for 20 December and is 3 days late. When will it come?"
    assert reminder(order, 3) == f"O{late}"
    assert reminder(order | {"state": "part_received"}, 3) == f"The rest of o{late}"


@pytest.mark.parametrize(
    ("name", "other", "is_same"),
    [
        ("DOLO 650 TAB 15'S", "Dolo 650 Tablet", True),
        ("Dolo Forte", "Dolo 650", False),
        ("Dolo", "Dolo 650", False),
        ("Dollo 650", "Dolo 650", False),
        ("Telma H 40", "Telma 40", False),
    ],
)
def test_only_the_same_medicine_is_booked_without_a_person(name: str, other: str, is_same: bool) -> None:
    """The examples of the description, and a few more that would be expensive mistakes."""
    assert is_same_medicine(name, other) is is_same
