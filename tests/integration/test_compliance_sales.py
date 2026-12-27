"""The legal rules at the moment of a sale, with the real laws and a real database."""

from __future__ import annotations

import dataclasses
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from cloud.billing.storage import BillingError, NewBill, WantedLine, check_before_sale, create_bill
from cloud.compliance.approvals import approve, content_fingerprint
from cloud.compliance.facts import (
    NoRulesError,
    Prescription,
    SaleBlockedError,
    contains_antibiotic,
    is_above_ceiling,
)
from cloud.database.connection import ActingAs, connect_as_app
from cloud.stock.ledger import NewMovement, record_movement
from tests.support.compliance_world import (
    STRIP,
    ComplianceShop,
    load_rules_into,
    make_compliance_shop,
    new_prescription,
)

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def shop(migrated_url: str, app_url: str) -> ComplianceShop:
    """A pharmacy with the real rules."""
    load_rules_into(migrated_url)
    return make_compliance_shop(migrated_url, app_url)


def broken(shop: ComplianceShop, *lines: WantedLine | UUID, **changes: Any) -> list[str]:
    """Try to sell and return the rules that blocked it."""
    before = shop.ask("SELECT count(*) FROM bills")
    with pytest.raises(SaleBlockedError) as refused:
        shop.sell(*lines, **changes)
    assert shop.ask("SELECT count(*) FROM bills") == before
    return refused.value.broken_rules()


def stocked(shop: ComplianceShop, strengths: dict[str, str], **changes: Any) -> UUID:
    """A new medicine with one batch on the shelf."""
    batch = {
        name: changes.pop(name)
        for name in ("batch_number", "expires_on", "manufactured_on", "mrp_paise")
        if name in changes
    }
    product = shop.add_medicine(strengths, **changes)
    shop.stock(product, **batch)
    return product


# --- Which medicines need a prescription


@pytest.mark.parametrize(
    ("strengths", "changes", "expected"),
    [
        ({"Cefixime": "200 mg"}, {}, "schedule_h1"),
        ({"Cetirizine": "10 mg"}, {}, "schedule_h"),
        ({"Amlodipine": "5 mg"}, {}, "schedule_h"),
        ({"Methylphenidate": "10 mg"}, {}, "schedule_x"),
        ({"Ketamine": "50 mg"}, {"dosage_form": "injection"}, "schedule_x"),
        ({"Amoxicillin": "500 mg"}, {}, "schedule_h"),  # "Antibiotics" is entry 32 of Schedule H
        (
            {"Amoxicillin": "500 mg"},
            {"dosage_form": None},
            "schedule_h",
        ),  # form unknown: asked once too often
        (
            {"Metronidazole": "10 mg"},
            {"dosage_form": "topical"},
            "none",
        ),  # a cream with an antibiotic is exempt too
        ({"Clotrimazole": "1 mg"}, {"dosage_form": "topical"}, "none"),  # creams are exempt (note 2) ...
        (
            {"Clobetasol": "1 mg"},
            {"dosage_form": "topical"},
            "schedule_h",
        ),  # ... but not with a steroid (note 4)
        ({"Hydroquinone": "20 mg"}, {"dosage_form": "topical"}, "schedule_h"),
        ({"Paracetamol": "500 mg"}, {}, "none"),
        ({"Paracetamol": "500 mg", "Tramadol": "37.5 mg"}, {}, "schedule_h1"),  # the strictest part counts
    ],
)
def test_the_law_decides_the_class_and_not_the_person_who_enters_a_product(
    shop: ComplianceShop, strengths: dict[str, str], changes: dict[str, Any], expected: str
) -> None:
    product = shop.add_medicine(strengths, **changes)
    assert shop.ask("SELECT prescription_class(%s, '2026-12-27')", product) == expected


def test_a_complete_sale_is_written_into_all_registers(shop: ComplianceShop) -> None:
    """Cefixime is Schedule H1 and an antibiotic, so one line stands in two registers."""
    product = stocked(shop, {"Cefixime": "200 mg"})
    given = new_prescription()
    bill = shop.sell(product, prescription=given)
    registers = shop.ask(
        "SELECT array_agg(register || ' ' || prescription_class ORDER BY register) FROM register_entries WHERE bill_id = %s",
        bill.bill_id,
    )
    assert registers == ["antibiotic schedule_h1", "schedule_h1 schedule_h1"]
    name, council = shop.ask(
        "SELECT ARRAY[pharmacist_name, council_number] FROM bills JOIN sale_approvals USING (tenant_id, approval_id) "
        "JOIN duty_shifts USING (tenant_id, shift_id) WHERE bill_id = %s",
        bill.bill_id,
    )
    assert (name, council) == ("Beena", "KL-7001")
    assert shop.ask("SELECT patient_name FROM prescriptions WHERE bill_id = %s", bill.bill_id) == "Ravi Kumar"


def test_everything_that_is_missing_is_named_at_once(shop: ComplianceShop) -> None:
    """The cashier should not have to try eight times."""
    product = stocked(shop, {"Methylphenidate": "10 mg"})
    assert broken(shop, product, by=shop.cashier) == [
        "prescription.date",
        "prescription.patient_address",
        "prescription.patient_name",
        "prescription.pharmacist",
        "prescription.prescriber_address",
        "prescription.prescriber_name",
        "prescription.prescriber_registration",
        "prescription.reference",
        "prescription.second_copy",
    ]
    assert broken(shop, product, prescription=new_prescription()) == ["prescription.second_copy"]
    shop.sell(product, prescription=new_prescription(copy_kept=True))


def test_a_medicine_without_prescription_stays_simple(shop: ComplianceShop) -> None:
    """No approval, no register, and a prescription that was entered for nothing is not kept."""
    product = stocked(shop, {"Paracetamol": "500 mg"})
    bill = shop.sell(product, by=shop.cashier, prescription=new_prescription())
    assert bill.warnings == ()
    assert shop.ask("SELECT approval_id IS NULL FROM bills WHERE bill_id = %s", bill.bill_id)
    for table in ("prescriptions", "register_entries"):
        assert shop.ask(f"SELECT count(*) FROM {table} WHERE bill_id = %s", bill.bill_id) == 0


# --- Bans, expiry, price and codes


def test_a_banned_combination_is_blocked_with_the_number_of_the_ban(shop: ComplianceShop) -> None:
    strengths = {
        "Nimesulide": "100 mg",
        "Phenylephrine": "10 mg",
        "Chlorpheniramine": "2 mg",
        "Caffeine": "25 mg",
    }
    product = stocked(shop, strengths)
    with pytest.raises(SaleBlockedError) as refused:
        shop.sell(product, prescription=new_prescription())
    (found,) = [item for item in refused.value.lines[0].decisions if item.outcome == "block"]
    assert (found.rule_key, found.citation) == ("ban.forbidden", "Drugs and Cosmetics Act 1940, section 26A")
    assert found.detail is not None
    assert "S.O. 254(E)" in found.detail


def test_a_possible_ban_needs_the_pharmacist(shop: ComplianceShop) -> None:
    """Nimesulide 200 mg: banned, except for slow release, and only a person can see that on the pack."""
    product = stocked(shop, {"Nimesulide": "200 mg"})
    given = new_prescription()
    assert "ban.needs_a_look" in broken(shop, product, by=shop.cashier, prescription=given)
    shop.sell(product, prescription=given)


def test_the_printed_price_is_compared_with_the_ceiling() -> None:
    """₹2.00 per tablet and 5% GST allow ₹21.00 for ten."""
    assert is_above_ceiling(2_100, 10, 500, "200") is False
    assert is_above_ceiling(2_101, 10, 500, "200") is True
    assert is_above_ceiling(2_101, 10, 500, "200; 215") is False  # the higher one counts
    assert is_above_ceiling(2_101, 10, 500, None) is None


def warned(shop: ComplianceShop, product: UUID, **line: Any) -> dict[str, str | None]:
    """Sell a strip and return the warnings as {rule: detail}."""
    bill = shop.sell(WantedLine(product, STRIP, **line))
    stored = shop.ask(
        "SELECT coalesce(array_agg(rule_key ORDER BY rule_key), '{}') FROM bill_findings WHERE bill_id = %s AND outcome = 'warn'",
        bill.bill_id,
    )
    assert stored == sorted(found.rule_key for _, found in bill.warnings)
    return {found.rule_key: found.detail for _, found in bill.warnings}


def test_expiry_and_codes_only_warn(shop: ComplianceShop) -> None:
    soon = datetime.now(UTC).date() + timedelta(days=10)
    product = stocked(shop, {"Paracetamol": "500 mg"}, batch_number="AB12", expires_on=soon)
    assert warned(shop, product) == {"expiry.soon": None}
    code = f"Batch No: AB12\nExp: {soon:%d/%m/%Y}"
    assert warned(shop, product, scanned_code=code) == {"expiry.soon": None}
    false_pack = warned(shop, product, scanned_code="Batch No: ZZ99\nExp: 01/2031")
    assert false_pack == {"expiry.soon": None, "pack_code.mismatch": "differs: batch_number, expires_on"}
    assert warned(shop, product, scanned_code="hello") == {"expiry.soon": None, "pack_code.unreadable": None}


def test_only_packs_made_under_the_rule_need_a_code(shop: ComplianceShop) -> None:
    """Cancer medicines need a code from July 2027, but only if they were made from then on."""
    with psycopg.connect(shop.billing.admin_url) as admin:
        admin.execute(
            "INSERT INTO salt_classes (salt_id, drug_class, document_key) SELECT salt_id, 'anticancer', 'medora-templates' "
            "FROM salts WHERE name = 'Letrozole' ON CONFLICT DO NOTHING"
        )
    moment = datetime(2027, 8, 1, 6, 0, tzinfo=UTC)
    for made_on, expected in ((date(2027, 6, 30), False), (date(2027, 7, 1), True), (None, True)):
        product = stocked(shop, {"Letrozole": "2.5 mg"}, manufactured_on=made_on)
        new = shop.bill(product, billed_at=moment, prescription=new_prescription())
        with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
            (line,) = check_before_sale(connection, new)
        assert ("pack_code.not_scanned" in {found.rule_key for found in line.decisions}) is expected


def test_unusual_patterns_only_warn(shop: ComplianceShop) -> None:
    """The fourth strip of Tramadol in a month, also under another brand, and a very large quantity."""
    first = stocked(shop, {"Tramadol": "50 mg"})
    second = stocked(shop, {"Tramadol": "100 mg"})
    patient = {"patient_name": f"Patient {uuid.uuid4().hex[:6]}"}
    for product in (first, second, first):
        assert shop.sell(product, prescription=new_prescription(**patient)).warnings == ()
    shouted = {"patient_name": f"  {patient['patient_name'].upper()} "}
    fourth = shop.sell(second, prescription=new_prescription(**shouted))
    assert [found.rule_key for _, found in fourth.warnings] == ["pattern.frequent_repeats"]
    somebody_else = shop.sell(second, prescription=new_prescription(patient_address="Other Road"))
    assert somebody_else.warnings == ()
    # 102 tablets are eleven strips, one of them opened. They come from two batches, 60 and 42, and are added up.
    large = shop.add_medicine({"Tramadol": "50 mg"})
    shop.stock(large, 60, expires_on=date(2028, 1, 31))
    shop.stock(large, 200)
    many = shop.sell(WantedLine(large, 102), prescription=new_prescription())
    assert [(line, found.rule_key) for line, found in many.warnings] == [
        (1, "pattern.large_quantity"),
        (2, "pattern.large_quantity"),
    ]


# --- A prescription is used once


def test_a_prescription_is_used_only_as_often_as_the_doctor_allowed(shop: ComplianceShop) -> None:
    product = stocked(shop, {"Amlodipine": "5 mg"})
    once = new_prescription(reference="op/ 12-34")
    shop.sell(product, prescription=once)
    copy = dataclasses.replace(once, reference="OP 1234", prescriber_registration="tcmc12345")
    assert broken(shop, product, prescription=copy) == ["prescription.used_up"]
    # The doctor had allowed one repeat, and the shop had forgotten to enter it.
    with_repeat = dataclasses.replace(once, repeats_allowed=1)
    shop.sell(product, prescription=with_repeat)
    assert broken(shop, product, prescription=with_repeat) == ["prescription.used_up"]
    other_day = dataclasses.replace(once, prescribed_on=date(2026, 1, 5))
    shop.sell(product, prescription=other_day)


def test_the_same_prescription_in_two_shops_at_once(
    shop: ComplianceShop, migrated_url: str, app_url: str
) -> None:
    """Both shops see "not used yet" at the same moment. Only one may win.

    Two shops and two medicines on purpose: inside one shop the lock on the bill number would already make the sales take turns.
    """
    shop = make_compliance_shop(
        migrated_url, app_url
    )  # a pharmacy of its own, because both shops get a pharmacist here
    main, branch = shop.shop_id, shop.billing.pharmacy.other_shop_id
    with psycopg.connect(shop.billing.admin_url) as admin:
        admin.execute(
            "INSERT INTO duty_shifts (tenant_id, shop_id, person_id, pharmacist_name, council_number, started_at) "
            "VALUES (%s, %s, %s, 'Beena', 'KL-7001', now() - interval '1 hour')",
            (shop.tenant_id, branch, shop.on_duty.person_id),
        )
    carts = []
    for shop_id in (main, branch):
        product = shop.add_medicine({"Amlodipine": "5 mg"})
        shop.stock(product, 1_000, shop_id=shop_id)
        carts.append((shop_id, product))

    def try_to_sell(cart: tuple[UUID, UUID], given: Prescription, start: threading.Barrier) -> str:
        new = dataclasses.replace(shop.bill(cart[1], prescription=given), shop_id=cart[0])
        with connect_as_app(shop.billing.app_url) as connection:
            start.wait()
            try:
                with shop.work(connection):
                    create_bill(connection, shop.tenant_id, new)
            except SaleBlockedError as error:
                return error.broken_rules()[0]
            except psycopg.errors.CheckViolation as error:
                return str(error.diag.constraint_name)
        return "sold"

    late_refusals = 0
    for _ in range(40):
        given, start = new_prescription(), threading.Barrier(2)
        with ThreadPoolExecutor(2) as counters:
            answers = list(counters.map(try_to_sell, carts, [given] * 2, [start] * 2))
        assert answers.count("sold") == 1, answers
        assert set(answers) <= {"sold", "prescription.used_up", "prescriptions_used_up"}
        late_refusals += "prescriptions_used_up" in answers
    # At least once both programs had said yes, and only the database could decide. Otherwise this test would prove nothing.
    assert late_refusals > 0


def test_sales_with_and_without_prescription_never_block_each_other(shop: ComplianceShop) -> None:
    """All locks are taken in the same order. If not, two counters would wait for each other forever (a deadlock)."""
    simple, listed = shop.add_medicine({"Paracetamol": "500 mg"}), shop.add_medicine({"Cefixime": "200 mg"})
    for product in (simple, listed):
        shop.stock(product, 10_000)

    def sell_twenty(number: int) -> None:
        for _ in range(20):
            if number % 2:
                shop.sell(simple)
            else:
                shop.sell(listed, prescription=new_prescription())

    with ThreadPoolExecutor(8) as counters:
        list(counters.map(sell_twenty, range(8)))  # list() lets every error out of the threads


# --- The pharmacist's approval


def give_approval(shop: ComplianceShop, new: NewBill, by: ActingAs | None = None) -> UUID:
    """The pharmacist approves a cart."""
    content = content_fingerprint(
        new.shop_id, [(line.product_id, line.units) for line in new.lines], new.prescription
    )
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection, by):
        return approve(connection, shop.tenant_id, new.shop_id, content, "Beena")


def test_the_cashier_sells_with_an_approval_exactly_once(shop: ComplianceShop) -> None:
    product = stocked(shop, {"Cefixime": "200 mg"})
    given = new_prescription()
    assert broken(shop, product, by=shop.cashier, prescription=given) == ["prescription.pharmacist"]
    approval = give_approval(shop, shop.bill(product, prescription=given))
    # Changing anything afterwards makes it worthless.
    for changes in (
        {"prescription": dataclasses.replace(given, patient_name="Somebody Else")},
        {"lines": 2},
    ):
        lines = [WantedLine(product, 20)] if "lines" in changes else [product]
        rest = {name: value for name, value in changes.items() if name != "lines"}
        with pytest.raises(BillingError, match="approval"):
            shop.sell(*lines, by=shop.cashier, **{"prescription": given, "approval_id": approval} | rest)
    new = shop.bill(product, prescription=given, approval_id=approval)
    with connect_as_app(shop.billing.app_url) as connection:
        with shop.work(connection, shop.cashier):
            bill = create_bill(connection, shop.tenant_id, new)
        # The answer got lost and the counter sends the same request again.
        with shop.work(connection, shop.cashier):
            assert create_bill(connection, shop.tenant_id, new).bill_id == bill.bill_id
    with pytest.raises(BillingError, match="approval"):
        shop.sell(product, by=shop.cashier, prescription=given, approval_id=approval)


def make_older(shop: ComplianceShop, approval_id: UUID, minutes: int) -> None:
    """Let time pass for one approval."""
    with psycopg.connect(shop.billing.admin_url) as admin:
        admin.execute(
            "SET LOCAL session_replication_role = replica"
        )  # switches the "never change" trigger off
        admin.execute(
            "UPDATE sale_approvals SET approved_at = now() - %s * interval '1 minute' WHERE approval_id = %s",
            (minutes, approval_id),
        )


def test_an_approval_gets_old(shop: ComplianceShop) -> None:
    product = stocked(shop, {"Cefixime": "200 mg"})
    given = new_prescription()
    approval = give_approval(shop, shop.bill(product, prescription=given))
    make_older(shop, approval, minutes=16)
    with pytest.raises(BillingError, match="too old"):
        shop.sell(product, by=shop.cashier, prescription=given, approval_id=approval)


def test_who_may_approve(shop: ComplianceShop) -> None:
    """Not the cashier, not a pharmacist who is not on duty, and not in the sister shop."""
    new = shop.bill(stocked(shop, {"Cefixime": "200 mg"}), prescription=new_prescription())
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        # The person is on duty, but the job in use is "cashier".
        give_approval(shop, new, ActingAs("cashier", shop.on_duty.person_id))
    with pytest.raises(psycopg.errors.CheckViolation, match="on duty"):
        give_approval(shop, new, ActingAs("pharmacist", shop.cashier.person_id))
    elsewhere = dataclasses.replace(new, shop_id=shop.billing.pharmacy.other_shop_id)
    with pytest.raises(psycopg.errors.CheckViolation, match="on duty"):
        give_approval(shop, elsewhere)


# --- The last barrier: the database itself, against a program that forgets to ask


def raw_bill(admin: psycopg.Connection[Any], shop: ComplianceShop, approval_id: UUID | None = None) -> UUID:
    """Store the head of a bill directly, as a wrong program would."""
    bill_id = uuid.uuid4()
    admin.execute(
        "INSERT INTO bills (tenant_id, bill_id, shop_id, kind, price_includes_tax, is_inter_state, rounds_to_rupee, total_paise, "
        "round_off_paise, payable_paise, billed_at, actor, idempotency_key, request_sha256, approval_id) "
        "VALUES (%s, %s, %s, 'sale', true, false, true, 10500, 0, 10500, now(), 'x', gen_random_uuid(), 'x', %s)",
        (shop.tenant_id, bill_id, shop.shop_id, approval_id),
    )
    return bill_id


def raw_line(admin: psycopg.Connection[Any], shop: ComplianceShop, bill_id: UUID, product: UUID) -> None:
    """Store a line of it."""
    admin.execute(
        "INSERT INTO bill_lines (tenant_id, bill_id, kind, line_number, product_id, batch_id, units, units_per_pack, "
        "pack_price_paise, mrp_paise, gst_rate_basis_points, hsn_code, gross_paise, discount_paise, taxable_paise, cgst_paise, "
        "sgst_paise, igst_paise, total_paise) SELECT tenant_id, %s, 'sale', 1, product_id, batch_id, 10, 10, 10500, 10500, 500, "
        "'3004', 10500, 0, 10000, 250, 250, 0, 10500 FROM batches WHERE product_id = %s",
        (bill_id, product),
    )


def test_the_database_refuses_what_the_program_forgot(shop: ComplianceShop) -> None:
    cefixime = stocked(shop, {"Cefixime": "200 mg"})
    strengths = {
        "Nimesulide": "100 mg",
        "Phenylephrine": "10 mg",
        "Chlorpheniramine": "2 mg",
        "Caffeine": "25 mg",
    }
    banned = stocked(shop, strengths)

    def rule_that_stops(product: UUID, with_prescription: bool = False) -> str | None:
        with (
            psycopg.connect(shop.billing.admin_url) as admin,
            pytest.raises(psycopg.errors.CheckViolation) as error,
        ):
            admin.execute("SELECT set_config('app.tenant_id', %s, true)", (str(shop.tenant_id),))
            bill_id = raw_bill(admin, shop)
            if with_prescription:
                admin.execute(
                    "INSERT INTO prescriptions (tenant_id, bill_id, prescriber_name, prescriber_address, prescriber_registration, "
                    "patient_name, patient_address, reference, prescribed_on) "
                    "VALUES (%s, %s, 'a', 'b', 'c', 'd', 'e', gen_random_uuid()::text, '2026-01-01')",
                    (shop.tenant_id, bill_id),
                )
            raw_line(admin, shop, bill_id, product)
        return error.value.diag.constraint_name

    assert rule_that_stops(cefixime) == "bill_lines_need_prescription"
    assert rule_that_stops(cefixime, with_prescription=True) == "bill_lines_need_approval"
    assert rule_that_stops(banned) == "bill_lines_not_banned"

    # An old approval, although the program should have noticed.
    approval = give_approval(shop, shop.bill(cefixime, prescription=new_prescription()))
    make_older(shop, approval, minutes=16)
    with psycopg.connect(shop.billing.admin_url) as admin:
        admin.execute("SELECT set_config('app.tenant_id', %s, true)", (str(shop.tenant_id),))
        with pytest.raises(psycopg.errors.CheckViolation, match="too old"):
            raw_bill(admin, shop, approval)


def test_the_stock_ledger_is_no_way_around_the_prescription(shop: ComplianceShop) -> None:
    """A single "sold" movement without a bill is refused for these medicines, and still possible for others."""

    def sell_without_bill(product: UUID) -> None:
        batch = shop.ask("SELECT batch_id FROM batches WHERE product_id = %s", product)
        movement = NewMovement(
            shop.shop_id, product, batch, "sold", -1, "test", datetime.now(UTC), uuid.uuid4()
        )
        with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
            record_movement(connection, shop.tenant_id, movement)

    sell_without_bill(stocked(shop, {"Paracetamol": "500 mg"}))
    with pytest.raises(psycopg.errors.CheckViolation, match="only be sold with a bill"):
        sell_without_bill(stocked(shop, {"Amlodipine": "5 mg"}))


def test_nothing_can_be_changed_or_read_by_the_wrong_person(shop: ComplianceShop) -> None:
    """The registers are paper: written once. And the cashier does not read the names of patients."""
    bill = shop.sell(stocked(shop, {"Cefixime": "200 mg"}), prescription=new_prescription())
    tables = ("sale_approvals", "prescriptions", "register_entries", "bill_findings")
    for table in tables:
        for statement in (f"DELETE FROM {table}", f"TRUNCATE {table} CASCADE"):
            with psycopg.connect(shop.billing.admin_url) as admin, pytest.raises(psycopg.Error):
                admin.execute(statement)
    with connect_as_app(shop.billing.app_url) as connection:
        with shop.work(connection, shop.cashier):
            for table in ("prescriptions", "register_entries"):
                assert connection.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
        with shop.work(connection):
            seen = connection.execute(
                "SELECT count(*) FROM prescriptions WHERE bill_id = %s", (bill.bill_id,)
            ).fetchone()
            assert seen == (1,)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), shop.work(connection):
            connection.execute(
                "INSERT INTO register_entries (tenant_id, shop_id, register, serial, bill_id, line_number, prescription_class) "
                "VALUES (%s, %s, 'schedule_h1', 999, %s, 1, 'x')",
                (shop.tenant_id, shop.shop_id, bill.bill_id),
            )


def test_a_prescription_from_the_future_is_refused(shop: ComplianceShop) -> None:
    product = stocked(shop, {"Amlodipine": "5 mg"})
    tomorrow = datetime.now(UTC).date() + timedelta(days=2)
    with pytest.raises(psycopg.errors.CheckViolation, match="dated after"):
        shop.sell(product, prescription=new_prescription(prescribed_on=tomorrow))


def test_without_laws_nothing_is_sold(migrated_url: str, shop: ComplianceShop) -> None:
    """A server on which nobody has loaded the laws must not look as if everything were allowed."""
    new = shop.bill(stocked(shop, {"Paracetamol": "500 mg"}))
    with psycopg.connect(migrated_url) as admin:
        admin.execute("SELECT set_config('app.tenant_id', %s, true)", (str(shop.tenant_id),))
        admin.execute("DELETE FROM compliance_rules")
        with pytest.raises(NoRulesError):
            create_bill(admin, shop.tenant_id, new)
        admin.rollback()


def test_a_law_can_change_without_a_new_program(shop: ComplianceShop) -> None:
    """Exit gate and ADR-009: one new row, and the next sale obeys it."""
    product = stocked(shop, {"Paracetamol": "500 mg"})
    shop.sell(product)
    with psycopg.connect(shop.billing.admin_url) as admin:
        admin.execute(
            "INSERT INTO compliance_rules VALUES ('test.no_more', 'block', '{}', '{packs above 0}', 'Test.', 'Test.', 'Test', "
            "current_date - 1, NULL, 'medora-templates')"
        )
    try:
        assert broken(shop, product) == ["test.no_more"]
    finally:
        with psycopg.connect(shop.billing.admin_url) as admin:
            admin.execute("DELETE FROM compliance_rules WHERE rule_key = 'test.no_more'")
    shop.sell(product)


def test_a_prescription_number_in_malayalam_is_a_number_too(shop: ComplianceShop) -> None:
    """Two patients of one doctor on one day. Their numbers have no Latin letter and no digit, and are still different."""
    product = stocked(shop, {"Amlodipine": "5 mg"})
    first = new_prescription(reference="രവി", patient_name="Ravi")
    shop.sell(product, prescription=first)
    shop.sell(product, prescription=dataclasses.replace(first, reference="അനു", patient_name="Anu"))
    assert broken(shop, product, prescription=first) == ["prescription.used_up"]


@pytest.mark.parametrize(
    ("strengths", "form", "expected"),
    [
        ({"Cefixime": "200 mg"}, "tablet", True),  # also Schedule H1
        ({"Azithromycin": "500 mg"}, "tablet", True),  # also Schedule H
        ({"Amoxicillin": "500 mg"}, "tablet", True),
        ({"Azithromycin": "500 mg"}, "topical", False),
        ({"Amlodipine": "5 mg"}, "tablet", False),
    ],
)
def test_every_antibiotic_is_recognised_for_the_advice(
    shop: ComplianceShop, strengths: dict[str, str], form: str, expected: bool
) -> None:
    product = shop.add_medicine(strengths, dosage_form=form)
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        assert contains_antibiotic(connection, [product]) is expected
        assert contains_antibiotic(connection, []) is False
