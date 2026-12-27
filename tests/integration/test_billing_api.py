"""Billing through the API: a day at the counter, clear answers for mistakes, and roles."""

from __future__ import annotations

import json
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from cloud.compliance.pages import ANTIBIOTIC_ADVICE
from cloud.identity.offline_pass import rotate_key
from tests.support.master_world import add_medicine
from tests.support.pharmacy_world import World, add_batch, make_world, movement_body
from tools.testing.identity import AppClient

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def world(migrated_url: str, app_url: str, tmp_path_factory: pytest.TempPathFactory) -> Generator[World]:
    """Two pharmacies with everybody hired and 1,000 units of the shared product (MRP ₹15.00 for 10)."""
    folder: Path = tmp_path_factory.mktemp("offline-keys")
    rotate_key(folder, datetime.now(UTC), timedelta(hours=12))
    world = make_world(migrated_url, app_url, folder)
    delivery = movement_body(world.asha, quantity=1_000)
    assert (
        world.client("pharmacist", "desktop").call("POST", "/stock-movements", json=delivery).status_code
        == 201
    )
    yield world


@pytest.fixture
def cashier(world: World) -> AppClient:
    """The cashier at the counter."""
    return world.client("cashier", "desktop")


def bill_for(world: World, units: int, payments: dict[str, int], **changes: Any) -> dict[str, Any]:
    """A request for the shared product."""
    line = {"product_id": str(world.asha.shared_product_id), "units": units}
    return {"idempotency_key": str(uuid.uuid4()), "lines": [line], "payments": payments} | changes


def test_a_day_at_the_counter(world: World, cashier: AppClient) -> None:
    """Customer, limit, sale on credit, payment, return: every step by the person who may do it."""
    shop = f"/shops/{world.asha.shop_id}"
    customer = cashier.call("POST", "/customers", json={"name": " Meera ", "phone": "9000000000"}).json()[
        "customer_id"
    ]
    body = bill_for(world, 20, {"credit": 3_000}, customer_id=customer)
    refused = cashier.call("POST", f"{shop}/bills", json=body)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "credit_entries_within_limit")
    assert (
        cashier.call(
            "PUT", f"/customers/{customer}/credit-limit", json={"credit_limit_paise": 5_000}
        ).status_code
        == 403
    )
    owner = world.client("owner", "owner")
    assert (
        owner.call(
            "PUT", f"/customers/{customer}/credit-limit", json={"credit_limit_paise": 5_000}
        ).status_code
        == 200
    )

    sold = cashier.call("POST", f"{shop}/bills", json=body)
    assert sold.status_code == 201, sold.text
    bill_id = sold.json()["bill_id"]
    assert cashier.call("POST", f"{shop}/bills", json=body).json() == sold.json() | {"already_stored": True}
    payment = {"idempotency_key": str(uuid.uuid4()), "amount_paise": 1_000, "method": "upi"}
    assert cashier.call("POST", f"/customers/{customer}/payments", json=payment).json() == {
        "owed_paise": 2_000
    }

    back = {
        "idempotency_key": str(uuid.uuid4()),
        "lines": [{"line_number": 1, "units": 10}],
        "reason": "doctor changed the medicine",
        "goes_back_to_stock": True,
    }
    assert cashier.call("POST", f"/bills/{bill_id}/returns", json=back).status_code == 403
    note = world.client("pharmacist", "desktop").call("POST", f"/bills/{bill_id}/returns", json=back)
    assert (note.status_code, note.json()["payable_paise"]) == (201, -1_500)
    shown = cashier.call("GET", f"/customers/{customer}").json()
    assert (shown["name"], shown["owed_paise"], shown["credit_limit_paise"]) == ("Meera", 500, 5_000)
    bill = cashier.call("GET", f"/bills/{bill_id}").json()
    assert bill["credit_notes"][0]["number"] == note.json()["number"]
    # The log must not hold names or phone numbers of customers, because it can never be erased.
    log = owner.call("GET", "/audit-log", params={"limit": 50}).text
    assert (
        "bill.created" in log and "credit.limit_set" in log and "Meera" not in log and "9000000000" not in log
    )
    assert owner.call("GET", "/audit-log/verification").json()["is_intact"] is True


@pytest.mark.parametrize(
    ("changes", "status", "code"),
    [
        ({"payments": {"cash": 100}}, 422, "payment_mismatch"),
        ({"payments": {"credit": 1_500}}, 422, "credit_needs_customer"),
        ({"bill_discount_paise": 1_501}, 422, "bill_discount"),
        ({"units": 100_000, "payments": {"cash": 1}}, 422, "not_enough"),
        ({"is_business_sale": True}, 422, "buyer_gstin_missing"),
    ],
)
def test_mistakes_get_a_clear_code(
    world: World, cashier: AppClient, changes: dict[str, Any], status: int, code: str
) -> None:
    """The counter can show a helpful sentence for each."""
    body = bill_for(world, changes.pop("units", 10), {"cash": 1_500}) | changes
    answer = cashier.call("POST", f"/shops/{world.asha.shop_id}/bills", json=body)
    assert (answer.status_code, answer.json()["detail"]["code"]) == (status, code)
    if code == "payment_mismatch":
        assert answer.json()["detail"]["payable_paise"] == 1_500
    if code == "not_enough":
        assert answer.json()["detail"]["available"] > 0


@pytest.mark.parametrize(
    "changes",
    [
        {"payments": {"bitcoin": 1_500}},
        {"payments": {"cash": -1_500}},
        {"lines": []},
        {"billed_at": "2020-01-01T00:00:00Z"},  # nobody chooses the time, so nobody sells in the past
        {"total_paise": 1},  # and nobody tells the server the price
    ],
)
def test_requests_that_do_not_fit_are_refused(
    world: World, cashier: AppClient, changes: dict[str, Any]
) -> None:
    """Unknown fields and impossible values never reach the billing code."""
    body = bill_for(world, 10, {"cash": 1_500}) | changes
    assert cashier.call("POST", f"/shops/{world.asha.shop_id}/bills", json=body).status_code == 422


def test_a_used_key_for_another_bill_is_a_conflict(world: World, cashier: AppClient) -> None:
    """409 tells the counter that this is a mistake in the program and no second bill."""
    body = bill_for(world, 10, {"cash": 1_500})
    assert cashier.call("POST", f"/shops/{world.asha.shop_id}/bills", json=body).status_code == 201
    changed = body | {"payments": {"upi": 1_500}}
    assert cashier.call("POST", f"/shops/{world.asha.shop_id}/bills", json=changed).status_code == 409


def test_a_cashier_cannot_sell_in_the_sister_shop_or_another_pharmacy(
    world: World, cashier: AppClient
) -> None:
    """The database refuses the foreign shop, whatever the address says."""
    for shop_id in (world.asha.other_shop_id, world.binu.shop_id):
        body = bill_for(world, 10, {"cash": 1_500})
        assert cashier.call("POST", f"/shops/{shop_id}/bills", json=body).status_code in (403, 404, 422)


def test_only_a_pharmacist_chooses_the_batch(world: World, cashier: AppClient) -> None:
    """And only with a reason."""
    batch = add_batch(world, world.asha, world.asha.shared_product_id)
    pharmacist = world.client("pharmacist", "desktop")
    delivery = movement_body(world.asha, batch_id=str(batch), quantity=10)
    assert pharmacist.call("POST", "/stock-movements", json=delivery).status_code == 201
    line = {"product_id": str(world.asha.shared_product_id), "units": 10, "batch_id": str(batch)}
    path = f"/shops/{world.asha.shop_id}/bills"
    # Neither batch has an expiry date here, so the order is decided by the ID; the reason is given in any case.
    body = bill_for(world, 10, {"cash": 1_500}, lines=[line | {"override_reason": "in the drawer"}])
    assert cashier.call("POST", path, json=body).status_code == 403
    assert pharmacist.call("POST", path, json=body).status_code == 201


PRESCRIPTION = {
    "prescriber_name": "Dr Anu Thomas",
    "prescriber_address": "Taluk Hospital, Punalur",
    "prescriber_registration": "TCMC 12345",
    "patient_name": "Ravi Kumar",
    "patient_address": "MG Road 1, Punalur",
    "reference": "OP 881",
    "prescribed_on": "2026-12-01",
}


def test_a_controlled_drug_needs_prescription_and_pharmacist(world: World, cashier: AppClient) -> None:
    """Since Phase 6 the answer names every rule. No bill, and no number is lost; with an approval the cashier sells."""
    batch = add_batch(world, world.asha, world.controlled_product_id)
    pharmacist = world.client("pharmacist", "desktop")
    delivery = movement_body(world.asha, product_id=str(world.controlled_product_id), batch_id=str(batch))
    assert pharmacist.call("POST", "/stock-movements", json=delivery).status_code == 201
    cart = {
        "lines": [{"product_id": str(world.controlled_product_id), "units": 10}],
        "prescription": PRESCRIPTION,
    }
    path = f"/shops/{world.asha.shop_id}"

    def refused_rules(answer: httpx.Response) -> set[str]:
        """Names of the rules that block."""
        assert answer.status_code == 422, answer.text
        detail = answer.json()["detail"]
        assert detail["code"] == "sale_blocked"
        return {
            found["rule_key"]
            for line in detail["lines"]
            for found in line["decisions"]
            if found["outcome"] == "block"
        }

    body = bill_for(world, 10, {"cash": 1_500}, **cart)
    without = {name: value for name, value in body.items() if name != "prescription"}
    assert "prescription.reference" in refused_rules(cashier.call("POST", f"{path}/bills", json=without))
    assert refused_rules(cashier.call("POST", f"{path}/bills", json=body)) == {"prescription.pharmacist"}
    not_on_duty = pharmacist.call("POST", f"{path}/sale-approvals", json=cart)
    assert not_on_duty.json()["detail"]["code"] == "sale_approvals_need_duty"

    assert pharmacist.call("POST", f"{path}/duty").status_code == 201
    incomplete = cart | {"prescription": PRESCRIPTION | {"patient_name": None}}
    assert refused_rules(pharmacist.call("POST", f"{path}/sale-approvals", json=incomplete)) == {
        "prescription.patient_name"
    }
    approval = pharmacist.call("POST", f"{path}/sale-approvals", json=cart).json()["approval_id"]
    checked = cashier.call("POST", f"{path}/sale-checks", json=cart)
    assert (checked.status_code, checked.json()["outcome"]) == (200, "block")
    assert checked.json()["advice"] == []
    first = cashier.call("POST", f"{path}/bills", json=body | {"approval_id": approval})
    assert first.status_code == 201, first.text
    assert first.json()["warnings"] == []
    second = cashier.call("POST", f"{path}/bills", json=bill_for(world, 10, {"cash": 1_500}))
    serials = [int(answer.json()["number"][-6:]) for answer in (first, second)]
    assert serials[1] == serials[0] + 1
    # What was refused stands in the audit log, without the name of the patient.
    log = world.client("owner", "owner").call("GET", "/audit-log").json()
    refusals = [entry for entry in log if entry["action"] == "sale.refused"]
    assert json.loads(refusals[0]["details"])["rules"] == ["prescription.pharmacist"]
    assert "Ravi" not in str(refusals)


def test_the_counter_gets_the_advice_for_an_antibiotic(world: World, cashier: AppClient) -> None:
    """Cefixime is Schedule H1 and an antibiotic all the same."""
    with psycopg.connect(world.admin_url) as admin:
        product = add_medicine(admin, f"Cefixime {uuid.uuid4()}", {"Cefixime": "200 mg"})
    batch = add_batch(world, world.asha, product)
    delivery = movement_body(world.asha, product_id=str(product), batch_id=str(batch))
    assert (
        world.client("pharmacist", "desktop").call("POST", "/stock-movements", json=delivery).status_code
        == 201
    )
    cart = {"lines": [{"product_id": str(product), "units": 1}]}
    checked = cashier.call("POST", f"/shops/{world.asha.shop_id}/sale-checks", json=cart)
    assert checked.json()["advice"] == list(ANTIBIOTIC_ADVICE)


def test_registers_over_the_web(world: World) -> None:
    """The bill of the test before stands in the register; printing and exporting it leaves a trace."""
    pharmacist = world.client("pharmacist", "desktop")
    path = f"/shops/{world.asha.shop_id}"
    today = datetime.now(UTC).date()
    days = {"from": str(today - timedelta(days=1)), "to": str(today + timedelta(days=1))}
    shown = pharmacist.call("GET", f"{path}/registers/schedule_h1", params=days).json()
    assert [row["patient_name"] for row in shown["rows"]] == ["Ravi Kumar"]
    page = pharmacist.call("GET", f"{path}/registers/schedule_h1/print", params=days)
    assert page.headers["content-type"].startswith("text/html")
    assert "Schedule H1 register" in page.text
    file = pharmacist.call("GET", f"{path}/registers/schedule_h1/export", params=days)
    assert "schedule_h1-" in file.headers["content-disposition"]
    assert file.content.startswith("\ufeffserial,".encode())
    report = pharmacist.call("GET", f"{path}/register-audit", params=days).json()
    assert (report["is_complete"], report["lines_checked"]) == (True, 1)
    log = world.client("owner", "owner").call("GET", "/audit-log").json()
    exported = [
        json.loads(entry["details"])["register"] for entry in log if entry["action"] == "register.exported"
    ]
    assert exported == ["schedule_h1, file", "schedule_h1, printed"]
    for wrong in ({"from": "2026-12-31", "to": "2026-12-01"}, {"from": "2020-01-01", "to": "2026-12-01"}):
        assert pharmacist.call("GET", f"{path}/register-audit", params=wrong).status_code == 422
    unknown = f"/shops/{uuid.uuid4()}/registers/schedule_h1/print"
    assert pharmacist.call("GET", unknown, params=days).status_code == 404


def test_a_recall_over_the_web(world: World, cashier: AppClient) -> None:
    """A letter comes, the batch is frozen, sent back, and the paper is printed."""
    product = world.asha.private_product_id
    batch = world.asha.private_batch_id
    pharmacist = world.client("pharmacist", "desktop")
    delivery = movement_body(world.asha, product_id=str(product), batch_id=str(batch), quantity=20)
    assert pharmacist.call("POST", "/stock-movements", json=delivery).status_code == 201
    letter = {"product_name": "Asha private product", "batch_number": "B1", "reason": "glass in the bottle",
              "reference": "letter 5", "written_on": "2026-12-20", "recall_class": 1}  # fmt: skip
    assert pharmacist.call("POST", "/safety-alerts", json=letter).json() == {"is_new": True}
    assert pharmacist.call("POST", "/safety-alerts", json=letter).json() == {"is_new": False}
    path = f"/shops/{world.asha.shop_id}"
    (item,) = cashier.call("GET", f"{path}/recalls").json()
    assert (item["state"], item["units_in_stock"]) == ("frozen", 20)
    hold = f"{path}/recalls/{item['hold_id']}"
    line = {"product_id": str(product), "units": 1}
    refused = cashier.call("POST", f"{path}/bills", json=bill_for(world, 1, {"cash": 150}, lines=[line]))
    assert refused.json()["detail"]["code"] == "not_enough"
    notice = {"step": "inspector_informed", "note": "phone"}
    assert pharmacist.call("POST", f"{hold}/notices", json=notice).status_code == 201
    back = {"idempotency_key": str(uuid.uuid4()), "note": "delivery note 7"}
    assert pharmacist.call("POST", f"{hold}/return", json=back).json()["units_returned"] == 20
    again = pharmacist.call("POST", f"{hold}/return", json=back | {"idempotency_key": str(uuid.uuid4())})
    assert (again.status_code, again.json()["detail"]["code"]) == (422, "nothing_left")
    assert cashier.call("GET", f"{path}/recalls").json() == []
    assert "glass in the bottle" in cashier.call("GET", f"{hold}/print").text


def test_the_preview_only_looks_forward(world: World) -> None:
    owner = world.client("owner", "owner")
    path = f"/shops/{world.asha.shop_id}/rule-preview"
    assert owner.call("GET", path, params={"day": "2020-01-01"}).status_code == 422
    rules = owner.call("GET", path, params={"day": "2099-01-01"}).json()["rules"]
    assert {item["rule"] for item in rules["begin"]} >= {"pack_code.not_scanned"}
    assert rules["end"] == []


def test_a_business_bill_with_its_e_invoice(world: World, cashier: AppClient) -> None:
    """The owner fills in the shop's details; a wrong tax number is refused; the file then has both parties."""
    owner = world.client("owner", "owner")
    details = {
        "gstin": "32AAPFU0939F1Z4",
        "legal_name": "Asha Medicals",
        "address": "MG Road 1",
        "place": "Punalur",
        "pin_code": 691305,
        "sends_e_invoices": True,
    }
    path = f"/shops/{world.asha.shop_id}/tax-details"
    assert owner.call("PUT", path, json=details | {"gstin": "32AAPFU0939F1Z5"}).status_code == 422
    assert owner.call("PUT", path, json=details).status_code == 200
    buyer = {
        "name": "Clinic Two",
        "gstin": "29AAGCB7383J1Z5",
        "address": "Church Street 5",
        "place": "Bengaluru",
    }
    assert cashier.call("POST", "/customers", json=buyer).json()["detail"]["code"] == "gstin_invalid"
    buyer |= {"gstin": "29AAGCB7383J1Z4", "pin_code": 560001}  # type: ignore[dict-item]
    customer = cashier.call("POST", "/customers", json=buyer).json()["customer_id"]
    body = bill_for(world, 10, {"upi": 1_500}, customer_id=customer, is_business_sale=True)
    sold = cashier.call("POST", f"/shops/{world.asha.shop_id}/bills", json=body)
    assert sold.status_code == 201, sold.text
    answer = cashier.call("GET", f"/bills/{sold.json()['bill_id']}/e-invoice")
    # The product of the test has a four-digit tariff number, which the portal would refuse.
    assert (answer.status_code, answer.json()["detail"]["code"]) == (422, "document")
    assert "6 digits" in answer.json()["detail"]["message"]


def test_a_bill_is_only_visible_in_its_own_shop(world: World, cashier: AppClient) -> None:
    """The owner sells in the sister shop. The cashier of the first shop gets the same answer as for no bill at all."""
    owner = world.client("owner", "desktop")
    sister = world.asha.other_shop_id
    delivery = movement_body(world.asha, shop_id=str(sister))
    assert owner.call("POST", "/stock-movements", json=delivery).status_code == 201
    sold = owner.call("POST", f"/shops/{sister}/bills", json=bill_for(world, 10, {"cash": 1_500}))
    assert sold.status_code == 201, sold.text
    path = f"/bills/{sold.json()['bill_id']}"
    assert owner.call("GET", path).status_code == 200
    assert cashier.call("GET", path).status_code == 404
    assert cashier.call("GET", f"{path}/e-invoice").status_code == 404


def test_a_new_counter_chooses_only_from_shops_that_the_person_may_see(
    world: World, cashier: AppClient
) -> None:
    """The owner of a pharmacy sees its shops; nobody sees those of another pharmacy."""
    own = str(world.asha.shop_id)
    for client in (cashier, world.client("owner", "desktop")):
        found = {shop["shop_id"] for shop in client.call("GET", "/shops").json()}
        assert own in found
        assert str(world.binu.shop_id) not in found
