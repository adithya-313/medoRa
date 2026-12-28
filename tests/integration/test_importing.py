"""Files on their way into the program: e-invoices, supplier files, product lists and opening stock."""

from __future__ import annotations

import random
from typing import Any
from uuid import UUID

import psycopg
import pytest

from cloud.importing.export import export_products, export_stock
from cloud.importing.jobs import (
    Choice,
    accept_new_products,
    cancel_job,
    finish_job,
    list_jobs,
    read_job,
    resolve_row,
)
from cloud.importing.tables import TableError
from cloud.purchasing.orders import PurchaseError
from tests.support.billing_world import make_billing_shop
from tests.support.purchase_world import TODAY, Buyer, as_file, as_table, e_invoice
from tests.support.store_data import add_product

pytestmark = pytest.mark.integration


@pytest.fixture
def buyer(migrated_url: str, app_url: str) -> Buyer:
    """A new pharmacy."""
    return Buyer(make_billing_shop(migrated_url, app_url))


def named(buyer: Buyer, name: str, **changes: Any) -> UUID:
    """A product that only this pharmacy has, without any batch."""
    with psycopg.connect(buyer.shop.admin_url) as admin:
        return add_product(admin, name, buyer.tenant_id, **changes)


def names_of(buyer: Buyer, number: int) -> dict[str, UUID]:
    """Products with names that nobody can mix up."""
    words = ("Amber", "Basalt", "Cobalt", "Dahlia", "Ember", "Fjord", "Garnet", "Hazel", "Indigo", "Jasper")
    return {
        f"{words[place % 10]}vex {100 + 7 * place}": named(buyer, f"{words[place % 10]}vex {100 + 7 * place}")
        for place in range(number)
    }


def lines_of(buyer: Buyer, purchase_id: UUID) -> list[tuple[Any, ...]]:
    """What was booked, line by line."""
    with psycopg.connect(buyer.shop.admin_url) as admin:
        return admin.execute(
            "SELECT products.name, packs, free_packs, pack_price_paise, discount_paise, taxable_paise, purchase_lines.cgst_paise, purchase_lines.sgst_paise, "
            "batch_number, expires_on::text, received_units FROM purchase_lines JOIN products USING (product_id) JOIN batches USING (tenant_id, batch_id) "
            "WHERE purchase_id = %s ORDER BY line_number",
            (purchase_id,),
        ).fetchall()


def test_fifty_e_invoices_arrive_line_by_line(buyer: Buyer) -> None:
    """The exit check with invented invoices (real ones do not exist yet): every line of 50 invoices is booked exactly as it was written."""
    chance = random.Random(9)  # noqa: S311  # Only test data.
    products = names_of(buyer, 10)
    for number in range(50):
        chosen = chance.sample(sorted(products), chance.randint(1, 8))
        items = [
            {
                "name": name, "packs": chance.randint(1, 40), "free": chance.choice([0, 0, 1, 2]), "price": chance.randint(100, 50_000),
                "discount": chance.randint(0, 100), "rate": chance.choice([0, 5, 12, 18]), "batch": f"N{number}", "expiry": "30/06/2028",
            }
            for name in chosen
        ]  # fmt: skip
        document = e_invoice(f"SD/{number}", items)
        job = buyer.upload("e_invoice", as_file(document), f"{number}.json")
        # An e-invoice has no MRP. Somebody reads it from the pack.
        for row in range(1, len(items) + 1):
            product = products[chosen[row - 1]]
            buyer.do(
                resolve_row,
                buyer.tenant_id,
                job,
                row,
                Choice(product, corrections={"mrp_paise": 60_000}),
                "test",
            )
        done = buyer.do(finish_job, buyer.tenant_id, job, "test", received_on=TODAY)
        wanted = [
            (
                line["PrdDesc"], line["Qty"], line["FreeQty"], *(round(line[key] * 100) for key in ("UnitPrice", "Discount", "AssAmt", "CgstAmt", "SgstAmt")),
                line["BchDtls"]["Nm"], "2028-06-30", (line["Qty"] + line["FreeQty"]) * 10,
            )
            for line in document["ItemList"]
        ]  # fmt: skip
        assert lines_of(buyer, done.purchase_id) == wanted
        total = buyer.shop.ask(
            "SELECT total_paise FROM purchases WHERE purchase_id = %s", (done.purchase_id,)
        )
        assert total == round(document["ValDtls"]["TotInvVal"] * 100)


def test_a_person_decides_once_and_the_next_file_needs_no_question(buyer: Buyer) -> None:
    """The supplier writes the name in his own way. The first time we ask, the second time we know."""
    product = named(buyer, "Quartzol 250 Tablet")
    item = {"name": "XYZ SPECIAL 77", "packs": 1, "price": 100}
    first = buyer.upload("e_invoice", as_file(e_invoice("SD/1", [item])))
    row = buyer.do(read_job, first)["rows"][0]
    assert (row["state"], row["product_id"]) == ("review", None) and "which product" in row["problem"]
    with pytest.raises(PurchaseError) as error:
        buyer.do(finish_job, buyer.tenant_id, first, "test", received_on=TODAY)
    assert error.value.code == "lines_open"
    buyer.do(resolve_row, buyer.tenant_id, first, 1, Choice(product, corrections={"mrp_paise": 200}), "test")
    second = buyer.upload("e_invoice", as_file(e_invoice("SD/2", [item | {"name": "xyz  special 77"}])))
    row = buyer.do(read_job, second)["rows"][0]
    assert (row["product_id"], row["matched_by"], row["problem"]) == (
        product,
        "learned",
        "MRP missing: look at the pack",
    )


def test_an_invoice_for_somebody_else_and_a_file_twice(buyer: Buyer) -> None:
    """Both are refused. After cancelling, the same file is welcome again."""
    buyer.shop.ask(
        "UPDATE shops SET gstin = '32AAPFU0939F1Z4' WHERE shop_id = %s RETURNING 1", (buyer.shop_id,)
    )
    item = [{"name": "A", "packs": 1, "price": 100}]
    with pytest.raises(PurchaseError) as error:
        buyer.upload("e_invoice", as_file(e_invoice("SD/1", item, buyer="27AAPFU0939F1ZV")))
    assert error.value.code == "other_buyer"
    text = as_file(e_invoice("SD/1", item))
    job = buyer.upload("e_invoice", text)
    with pytest.raises(PurchaseError) as error:
        buyer.upload("e_invoice", text)
    assert error.value.code == "known_file"
    buyer.do(cancel_job, job, "test")
    buyer.upload("e_invoice", text)
    with pytest.raises(PurchaseError) as error:
        buyer.do(finish_job, buyer.tenant_id, job, "test")
    assert error.value.code == "job_closed"


def test_a_supplier_table_becomes_a_delivery_for_an_order(buyer: Buyer) -> None:
    """The same way for a CSV file; the tax is calculated by us, and the order moves on."""
    product = named(buyer, "Quartzol 250")
    order = buyer.order((product, 100))
    text = as_table(
        ["Item Name", "Batch", "Exp", "MRP", "Rate", "Qty", "Free"],
        ["QUARTZOL 250", "B7", "06/28", "105.00", "80.00", 10, 1],
    )
    job = buyer.upload(
        "supplier_file", text, supplier_id=buyer.supplier_id, invoice_number="S-9", invoice_date=TODAY
    )
    done = buyer.do(finish_job, buyer.tenant_id, job, "test", order_id=order, received_on=TODAY)
    assert lines_of(buyer, done.purchase_id) == [
        ("Quartzol 250", 10, 1, 8000, 0, 80_000, 2000, 2000, "B7", "2028-06-30", 110)
    ]
    assert buyer.shop.ask("SELECT state FROM purchase_orders WHERE order_id = %s", (order,)) == "received"


def test_stock_and_masters_survive_a_round_trip(buyer: Buyer, migrated_url: str, app_url: str) -> None:
    """The exit check: export, import into an empty pharmacy, export again. Both files are the same, letter by letter."""
    chance = random.Random(3)  # noqa: S311  # Only test data.
    for place, (name, product) in enumerate(names_of(buyer, 10).items()):
        changes = {"expires_on": None} if place == 0 else {}
        for batch in range(chance.randint(1, 3)):
            line = buyer.line(
                product,
                chance.randint(1, 20),
                batch_number=f"{name[:2]}{batch}",
                pack_price_paise=chance.randint(100, 9000),
                **changes,
            )
            buyer.buy(line)
    named(
        buyer,
        'Näme, with "signs" 5',
        regulatory_class="schedule_h",
        product_type="rx",
        gst_rate_basis_points=1250,
        units_per_pack=15,
    )
    # Every test pharmacy has a product called "... private product". Without this line, the two would look alike and wait for a person.
    buyer.shop.ask(
        "UPDATE products SET is_active = false WHERE product_id = %s RETURNING 1",
        (buyer.shop.pharmacy.private_product_id,),
    )
    products, stock = buyer.do(export_products, buyer.shop_id), buyer.do(export_stock, buyer.shop_id)

    other = Buyer(make_billing_shop(migrated_url, app_url))
    other.shop.ask(
        "UPDATE products SET is_active = false WHERE product_id = %s RETURNING 1",
        (other.shop.pharmacy.private_product_id,),
    )
    masters = other.upload("products", products)
    assert other.do(accept_new_products, other.tenant_id, masters, "test") == 11
    assert other.do(finish_job, other.tenant_id, masters, "test").waiting == 0
    opening = other.upload("opening_stock", stock)
    done = other.do(finish_job, other.tenant_id, opening, "test")
    assert done.waiting == 0 and done.booked == len(stock.splitlines()) - 1
    assert other.do(export_products, other.shop_id) == products
    assert other.do(export_stock, other.shop_id) == stock
    assert [job["state"] for job in other.do(list_jobs, other.shop_id)] == ["done", "done"]


def test_a_medicine_without_its_schedule_is_never_added_alone(buyer: Buyer) -> None:
    """Otherwise a prescription medicine could be sold as an ordinary one. A person says what it is."""
    text = as_table(["Name", "HSN", "GST", "Pack"], ["Quartzol 250", "3004", "5", "10"])
    job = buyer.upload("products", text)
    assert buyer.do(accept_new_products, buyer.tenant_id, job, "test") == 0
    buyer.do(
        resolve_row, buyer.tenant_id, job, 1, Choice(is_new=True, corrections={"schedule": "H1"}), "test"
    )
    query = "SELECT regulatory_class || ' ' || product_type FROM products WHERE name = 'Quartzol 250' AND owner_tenant_id = %s"
    assert buyer.shop.ask(query, (buyer.tenant_id,)) == "schedule_h1 rx"


def test_a_name_that_looks_like_a_known_one_waits_for_a_person(buyer: Buyer) -> None:
    """Otherwise the same medicine would stand in the list twice, and once without its salts and its laws."""
    named(buyer, "Quartzol 250")
    rows = [[name, "3004", "5", "10", "none"] for name in ("Quartzol Forte", "Quartzl 250 mg", "Nebulix 5")]
    job = buyer.upload("products", as_table(["Name", "HSN", "GST", "Pack", "Schedule"], *rows))
    assert buyer.do(accept_new_products, buyer.tenant_id, job, "test") == 1
    assert buyer.do(finish_job, buyer.tenant_id, job, "test").waiting == 2


@pytest.mark.parametrize("corrections", [{"mrp_paise": "12"}, {"mrp_paise": -1}, {"mrp_paise": True}, {"expires_on": "31/31/28"}, {"gst_rate": 5}])  # fmt: skip
def test_a_wrong_correction_is_answered_at_once(buyer: Buyer, corrections: dict[str, Any]) -> None:
    """And a day in the Indian way is understood."""
    product = named(buyer, "Quartzol 250")
    item = {"name": "Quartzol 250", "packs": 1, "price": 100}
    job = buyer.upload("e_invoice", as_file(e_invoice("SD/1", [item])))
    with pytest.raises(TableError):
        buyer.do(resolve_row, buyer.tenant_id, job, 1, Choice(product, corrections=corrections), "test")
    good = Choice(product, corrections={"mrp_paise": 200, "expires_on": "07/28"})
    buyer.do(resolve_row, buyer.tenant_id, job, 1, good, "test")
    done = buyer.do(finish_job, buyer.tenant_id, job, "test", received_on=TODAY)
    assert lines_of(buyer, done.purchase_id)[0][9] == "2028-07-31"


def test_clear_lines_of_opening_stock_do_not_wait_for_the_others(buyer: Buyer) -> None:
    """And no line is booked twice, however often somebody presses the button."""
    product = named(buyer, "Quartzol 250")
    text = as_table(
        ["Name", "Batch", "Expiry", "MRP", "Qty"],
        ["Quartzol 250", "B1", "06/28", "105", 5],
        ["Unheard of", "B2", "06/28", "105", 5],
    )
    job = buyer.upload("opening_stock", text)
    for booked in (1, 0):
        done = buyer.do(finish_job, buyer.tenant_id, job, "test")
        assert (done.booked, done.waiting) == (booked, 1)
    buyer.do(resolve_row, buyer.tenant_id, job, 2, Choice(), "test")  # Leave it out.
    assert buyer.do(finish_job, buyer.tenant_id, job, "test").waiting == 0
    assert buyer.shop.stock_of(product) == 50
