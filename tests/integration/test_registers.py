"""The registers an inspector asks for: content, printing, and the audit that looks for gaps."""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from cloud.billing.returns import return_goods
from cloud.billing.storage import NewReturn, WantedLine
from cloud.compliance.pages import ShopHeader, antibiotic_notice, register_page
from cloud.compliance.preview import preview
from cloud.compliance.registers import (
    CompletenessReport,
    RegisterRow,
    as_csv,
    check_completeness,
    read_received,
    read_register,
)
from cloud.database.connection import connect_as_app
from tests.support.compliance_world import (
    ComplianceShop,
    load_rules_into,
    make_compliance_shop,
    new_prescription,
)

pytestmark = pytest.mark.integration
SHOP = ShopHeader("Asha Medicals", "KL-20B-1", "MG Road 1, Punalur")


def india_today() -> date:
    """Today in Kerala."""
    return (datetime.now(UTC) + timedelta(hours=5, minutes=30)).date()


@pytest.fixture(scope="module")
def loaded(migrated_url: str) -> str:
    """A database with the real laws."""
    load_rules_into(migrated_url)
    return migrated_url


@pytest.fixture
def shop(loaded: str, app_url: str) -> ComplianceShop:
    """A new pharmacy for every test, so that serial numbers begin at 1."""
    return make_compliance_shop(loaded, app_url)


def read(shop: ComplianceShop, register: str, day: date | None = None) -> list[RegisterRow]:
    """One day of a register, as the pharmacist sees it."""
    wanted = day or india_today()
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        return read_register(connection, shop.shop_id, register, wanted, wanted)


def audit(shop: ComplianceShop) -> CompletenessReport:
    """The audit of today."""
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        return check_completeness(connection, shop.shop_id, india_today(), india_today())


def test_a_register_has_everything_the_law_asks_for(shop: ComplianceShop) -> None:
    with psycopg.connect(shop.billing.admin_url) as admin:
        maker = admin.execute(
            "INSERT INTO manufacturers (name) VALUES (%s) RETURNING manufacturer_id",
            (f"Maker {uuid.uuid4()}",),
        ).fetchone()
        assert maker is not None
    product = shop.add_medicine({"Cefixime": "200 mg"}, "Taxim-O 200")
    shop.stock(product, batch_number="TX77", manufacturer_id=maker[0])
    given = new_prescription()
    bill = shop.sell(product, prescription=given)
    (row,) = read(shop, "schedule_h1")
    assert (row.serial, row.bill_number, row.product, row.units, row.returned_units) == (
        1,
        bill.number,
        "Taxim-O 200",
        10,
        0,
    )
    assert (row.batch_number, row.expires_on) == ("TX77", date(2029, 1, 31))
    assert row.manufacturer is not None
    assert row.manufacturer.startswith("Maker")
    assert (row.prescriber_name, row.prescriber_address) == (given.prescriber_name, given.prescriber_address)
    assert (row.patient_name, row.patient_address) == (given.patient_name, given.patient_address)
    assert (row.prescription_reference, row.prescribed_on, row.prescription_serial) == (
        given.reference,
        given.prescribed_on,
        1,
    )
    assert (row.pharmacist_name, row.council_number) == ("Beena", "KL-7001")
    assert read(shop, "schedule_x") == []


def test_serials_have_no_gaps_and_a_return_stays_in_its_line(shop: ComplianceShop) -> None:
    """A refused sale uses up no number, and every register counts for itself."""
    cefixime, tramadol = shop.add_medicine({"Cefixime": "200 mg"}), shop.add_medicine({"Tramadol": "50 mg"})
    shop.stock(cefixime)
    shop.stock(tramadol)
    first = shop.sell(cefixime, prescription=new_prescription())
    with pytest.raises(Exception, match="payments"):  # noqa: PT011 - the text says which error it is
        shop.sell(cefixime, prescription=new_prescription(), payments={"cash": 1})
    shop.sell(tramadol, prescription=new_prescription())
    shop.sell(cefixime, prescription=new_prescription())
    back = NewReturn(
        first.bill_id, {1: 4}, "too many", "cash", False, uuid.uuid4(), datetime.now(UTC), "test"
    )
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        return_goods(connection, shop.tenant_id, back)
    assert [(row.serial, row.units, row.returned_units) for row in read(shop, "schedule_h1")] == [
        (1, 10, 4),
        (2, 10, 0),
        (3, 10, 0),
    ]
    assert [row.serial for row in read(shop, "antibiotic")] == [1, 2]
    assert audit(shop) == CompletenessReport(3, 5, ())


def test_a_day_is_a_day_in_kerala(shop: ComplianceShop) -> None:
    """A sale at 00:10 in Kerala belongs to the new day, although it is still yesterday in UTC."""
    product = shop.add_medicine({"Cefixime": "200 mg"})
    shop.stock(product)
    bill = shop.sell(product, prescription=new_prescription())
    with psycopg.connect(shop.billing.admin_url) as admin:
        admin.execute("ALTER TABLE bills DISABLE TRIGGER USER")
        admin.execute(
            "UPDATE bills SET billed_at = '2026-12-30 18:40+00' WHERE bill_id = %s", (bill.bill_id,)
        )
        admin.execute("ALTER TABLE bills ENABLE TRIGGER USER")
    assert [len(read(shop, "schedule_h1", date(2026, 12, day))) for day in (30, 31)] == [0, 1]


def test_the_schedule_x_register_also_shows_deliveries(shop: ComplianceShop) -> None:
    product = shop.add_medicine({"Methylphenidate": "10 mg"}, "Inspiral 10")
    shop.stock(product, 50, batch_number="MX1", supplier_licence_number="KL-SUP-9")
    shop.stock(shop.add_medicine({"Paracetamol": "500 mg"}), 50)
    shop.sell(product, prescription=new_prescription(copy_kept=True))
    today = india_today()
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        received = read_received(connection, shop.shop_id, today, today)
    assert [
        (row.product, row.units, row.supplier, row.supplier_licence, row.batch_number) for row in received
    ] == [("Inspiral 10", 50, "Supplier", "KL-SUP-9", "MX1")]
    page = register_page(SHOP, "schedule_x", read(shop, "schedule_x"), received, today, today)
    assert page.count('<section class="drug">') == 1
    for text in ("Inspiral 10", "KL-SUP-9", "rule 65(21)", "Ravi Kumar", "Beena", "KL-7001"):
        assert text in page


def test_names_cannot_become_commands_on_a_page_or_in_excel(shop: ComplianceShop) -> None:
    """Somebody could enter <script> or =HYPERLINK(...) as a name."""
    product = shop.add_medicine({"Cefixime": "200 mg"})
    shop.stock(product)
    shop.sell(
        product, prescription=new_prescription(patient_name="<script>x</script>", patient_address="=1+1")
    )
    rows = read(shop, "schedule_h1")
    page = register_page(SHOP, "schedule_h1", rows, [], india_today(), india_today())
    assert "<script>" not in page
    assert "&lt;script&gt;" in page
    (cells,) = csv.DictReader(io.StringIO(as_csv(rows)))
    assert cells["patient_address"] == "'=1+1"
    assert cells["patient_name"] == "<script>x</script>"


def test_empty_registers_say_so() -> None:
    """An empty page could also be a printing error."""
    today = india_today()
    assert "No sales." in register_page(SHOP, "schedule_h1", [], [], today, today)
    assert "No sales and no deliveries." in register_page(SHOP, "schedule_x", [], [], today, today)


def test_the_notice_is_in_english_and_malayalam() -> None:
    page = antibiotic_notice()
    assert "Antibiotics are not sold without a doctor&#x27;s prescription" in page
    assert "ആന്റിബയോട്ടിക്കുകൾ" in page


# --- The audit finds what is missing. The registers are damaged as administrator, because nobody else can.


DAMAGES: dict[str, tuple[str, str]] = {
    "prescription": ("DELETE FROM prescriptions WHERE bill_id = %s", "no prescription"),
    "approval": ("UPDATE bills SET approval_id = NULL WHERE bill_id = %s", "no pharmacist has approved it"),
    "entry": (
        "DELETE FROM register_entries WHERE bill_id = %s AND register = 'schedule_h1'",
        "missing in the register schedule_h1",
    ),
    "wrong entry": (
        "UPDATE register_entries SET register = 'schedule_x' WHERE bill_id = %s AND register = 'schedule_h1'",
        "wrongly in the register schedule_x",
    ),
    "late approval": (
        "UPDATE sale_approvals SET approved_at = approved_at - interval '1 day' "
        "WHERE approval_id = (SELECT approval_id FROM bills WHERE bill_id = %s)",
        "the approval does not belong to the time of the sale",
    ),
    "serial": (
        "UPDATE register_entries SET serial = 7 WHERE bill_id = %s AND register = 'antibiotic'",
        "are missing",
    ),
}


@pytest.mark.parametrize("damage", DAMAGES)
def test_the_audit_finds_every_kind_of_gap(shop: ComplianceShop, damage: str) -> None:
    product = shop.add_medicine({"Cefixime": "200 mg"})
    shop.stock(product)
    bill = shop.sell(product, prescription=new_prescription())
    assert audit(shop).problems == ()
    statement, expected = DAMAGES[damage]
    with psycopg.connect(shop.billing.admin_url) as admin:
        admin.execute(
            "SET LOCAL session_replication_role = replica"
        )  # switches all triggers off for this change
        admin.execute(statement, (bill.bill_id,))
    assert any(expected in problem for problem in audit(shop).problems)


# --- Coming laws


def test_the_preview_shows_what_a_coming_law_changes(shop: ComplianceShop) -> None:
    """9 January 2027: strong alcoholic tonics become Schedule H1. July 2028: antibiotics need a code."""

    def stocked(strengths: dict[str, str], name: str, **changes: Any) -> UUID:
        product = shop.add_medicine(strengths, name, **changes)
        shop.stock(product, 60)
        return product

    tonic = {"dosage_form": "oral_liquid", "base_unit": "ml", "units_per_pack": 60}
    stocked({}, "Strong tonic", alcohol_percent=40, **tonic)
    stocked({}, "Tonic without label", **tonic)
    stocked({"Cefixime": "200 mg"}, "Taxim")
    stocked({"Paracetamol": "500 mg"}, "Dolo")
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        january = preview(connection, shop.shop_id, date(2027, 1, 8), date(2027, 1, 9))
        summer = preview(connection, shop.shop_id, date(2027, 1, 9), date(2028, 7, 1))
        same = preview(connection, shop.shop_id, date(2027, 1, 9), date(2027, 1, 10))
    assert [
        (item.name, item.class_before, item.class_after, item.new_flags) for item in january["products"]
    ] == [
        ("Strong tonic", "none", "schedule_h1", ()),
        ("Tonic without label", "none", "none", ("check_alcohol",)),
    ]
    assert [rule.key for rule in january["rules"]["begin"]] == ["alcohol.unknown"]
    assert [(item.name, item.new_flags) for item in summer["products"]] == [("Taxim", ("qr_code",))]
    assert [rule.key for rule in summer["rules"]["begin"]] == ["pack_code.not_scanned"]
    assert same == {"products": [], "rules": {"begin": [], "end": []}}


def test_a_synthetic_inspection_day(shop: ComplianceShop) -> None:
    """Exit gate in small: many mixed sales, then the audit. The showcase does it with 500."""
    names = ("Cefixime", "Amoxicillin", "Tramadol", "Amlodipine", "Paracetamol")
    products = {name: shop.add_medicine({name: "100 mg"}) for name in names}
    for product in products.values():
        shop.stock(product, 1_000)
    for number in range(40):
        product = products[names[number % 5]]
        shop.sell(WantedLine(product, 10), prescription=new_prescription(patient_name=f"Patient {number}"))
    report = audit(shop)
    # 32 of 40 need a prescription. Cefixime stands in two registers, Amoxicillin and Tramadol in one, Amlodipine in none.
    assert report == CompletenessReport(32, 32, ())
