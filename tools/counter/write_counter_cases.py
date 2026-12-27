"""Write whole sales for the comparison of the counter with the cloud, from the cart to the finished bill.

    MEDORA_TEST_POSTGRES_URL=... python -m tools.counter.write_counter_cases

An invented shop gets medicines of every legal kind. Its data file is written down, then 400 random carts are sold through the cloud's real
functions, each in a transaction that is undone afterwards. The counter must give the same answers from the data file alone.

IDs are replaced by names such as "product-007", so the file only changes when an answer changes.
"""

from __future__ import annotations

import dataclasses
import json
import random
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from cloud.billing.fefo import BatchChoiceError
from cloud.billing.pricing import Cart, PricingError, price_cart
from cloud.billing.storage import NewBill, WantedLine, approval_for, choose_lines, create_bill
from cloud.compliance.facts import Prescription, SaleBlockedError, contains_antibiotic
from cloud.counter.data_file import counter_data
from cloud.database.connection import connect_as_app
from cloud.database.migrate import upgrade
from cloud.recalls.inbox import import_alerts
from cloud.recalls.readers import Alert
from data.master.curated import read_curated
from data.master.loader import load_tables
from tests.support.compliance_world import ComplianceShop, make_compliance_shop
from tools.testing.postgres import create_app_login, empty_database, postgres_server

FILE = Path("tests/fixtures/counter_cases.json")
SEED, CARTS = 20270101, 400
NOW = datetime(2026, 12, 28, 6, 0, tzinfo=UTC)
TODAY = date(2026, 12, 28)
# Days on which the carts are sold: now, after the law of 9 January 2027, and after those of July 2027 and July 2028.
SALE_DAYS = (0, 0, 0, 3, 12, 40, 200, 560)
TONIC = {"dosage_form": "oral_liquid", "base_unit": "ml", "units_per_pack": 60}
MEDICINES: list[tuple[str, dict[str, str], dict[str, Any]]] = [
    ("Dolo 650", {"Paracetamol": "650 mg"}, {}),
    ("Taxim-O 200", {"Cefixime": "200 mg"}, {}),
    ("Azee 500", {"Azithromycin": "500 mg"}, {"units_per_pack": 3}),
    ("Azee cream", {"Azithromycin": "10 mg"}, {"dosage_form": "topical", "base_unit": "g", "units_per_pack": 15}),
    ("Tramazac 50", {"Tramadol": "50 mg"}, {}),
    ("Ketmin 50", {"Ketamine": "50 mg"}, {"dosage_form": "injection", "base_unit": "ml", "units_per_pack": 1}),
    ("Amlong 5", {"Amlodipine": "5 mg"}, {"units_per_pack": 15}),
    ("Cold mix", {"Nimesulide": "100 mg", "Phenylephrine": "10 mg", "Chlorpheniramine": "2 mg", "Caffeine": "25 mg"}, {}),
    ("Nise 200", {"Nimesulide": "200 mg"}, {}),
    ("Strong tonic", {}, {"alcohol_percent": 40, **TONIC}),
    ("Tonic without label", {}, dict(TONIC)),
    ("Hot water bottle", {}, {"product_type": "otc", "base_unit": "piece", "units_per_pack": 1, "gst_rate_basis_points": 1800, "dosage_form": None}),
    ("Private item", {}, {"is_discreet": True, "base_unit": "piece", "units_per_pack": 3, "gst_rate_basis_points": 0, "dosage_form": None}),
]  # fmt: skip


def fill_shelves(shop: ComplianceShop, chance: random.Random) -> list[UUID]:
    """Three batches of every medicine: one soon expired, one usual, one large. Two of them are recalled."""
    products = []
    for position, (name, strengths, changes) in enumerate(MEDICINES):
        product = shop.add_medicine(strengths, name, **changes)
        products.append(product)
        shelf = ((20, 7), (300 + position, 40), (900 + position, 500))
        # Without expiry the ID would decide the order, and IDs are different in every run.
        for part, (days, units) in enumerate(shelf[:1] if name == "Hot water bottle" else shelf):
            shop.stock(
                product,
                units,
                batch_number=f"B{position:02}{part}X77",
                expires_on=None if name == "Hot water bottle" else TODAY + timedelta(days=days),
                manufactured_on=chance.choice([None, date(2026, 5, 1)]),
                mrp_paise=chance.randint(500, 60_000),
            )
    alerts = [
        # Same name and expiry: frozen. Another expiry: only possible.
        Alert("cdsco", "nsq", "Paracetamol Tablets", "B001X77", None, None, TODAY + timedelta(days=300), "fails Dissolution", "list 1",
              None, date(2026, 11, 30)),
        Alert("cdsco", "nsq", "Amlodipine Tablets", "B061X77", None, None, date(2030, 1, 31), "fails Assay", "list 2", None, date(2026, 11, 30)),
    ]  # fmt: skip
    with psycopg.connect(shop.billing.admin_url) as admin:
        import_alerts(admin, alerts)
    return products


def random_prescription(chance: random.Random) -> Prescription | None:
    """Usually complete, sometimes with a gap, sometimes none."""
    if chance.random() < 0.25:
        return None
    given = Prescription(
        "Dr Anu Thomas", "Taluk Hospital, Punalur", "TCMC 12345", "Ravi Kumar", "MG Road 1", "OP 881", TODAY - timedelta(days=1),
        repeats_allowed=chance.choice([0, 0, 2]), copy_kept=chance.random() < 0.5,
    )  # fmt: skip
    if chance.random() < 0.3:
        gap = chance.choice([field.name for field in dataclasses.fields(Prescription)][:7])
        nothing: dict[str, Any] = {gap: None}
        given = dataclasses.replace(given, **nothing)
    return given


def random_line(chance: random.Random, products: list[UUID]) -> WantedLine:
    """A product with amount, discount and perhaps a scanned code."""
    position = chance.randrange(len(products))
    code = chance.choice([None, None, None, f"Batch No: B{position:02}1X77", "Batch No: ZZ999", "???"])
    return WantedLine(
        products[position],
        chance.choice([1, 2, 5, 7, 8, 10, 30, 45, 120, 600]),
        discount_basis_points=chance.choice([0, 0, 0, 500, 1_000]),
        scanned_code=code,
    )


def answer_of_the_cloud(shop: ComplianceShop, new: NewBill, is_approved: bool) -> dict[str, Any]:
    """Sell, write down the answer, and undo everything."""
    by = shop.on_duty if is_approved else shop.cashier
    with connect_as_app(shop.billing.app_url) as connection:
        try:
            with shop.work(connection, by):
                assert approval_for(connection, new)[0] is is_approved
                sold = choose_lines(connection, new)
                picks = [[str(line.product_id), str(line.batch_id), line.cart_line.units] for line in sold]
                has_antibiotic = contains_antibiotic(connection, [line.product_id for line in new.lines])
        except BatchChoiceError as problem:
            return {"error": problem.code}
        # The amount to pay is only known afterwards. So the first try pays nothing and the message of the error is not needed.
        try:
            with shop.work(connection, by):
                return {"picks": picks, "advice": has_antibiotic, **sell(connection, shop, new)}
        except SaleBlockedError as blocked:
            lines = [describe(line.decisions) for line in blocked.lines]
            return {"picks": picks, "advice": has_antibiotic, "decisions": lines, "bill": None}
        except PricingError as problem:
            return {"error": problem.code}


class UndoneError(Exception):
    """Raised on purpose, so that the transaction is undone."""


def describe(decisions: Any) -> list[list[str | None]]:
    """Name, outcome and detail of every rule for one line."""
    return [[found.rule_key, found.outcome, found.detail] for found in decisions]


def sell(connection: Any, shop: ComplianceShop, new: NewBill) -> dict[str, Any]:
    """Make the bill with the right payment, read it back, and undo it."""
    sold = choose_lines(connection, new)
    priced = price_cart(Cart(tuple(line.cart_line for line in sold), new.bill_discount_paise))
    paid = {"cash": priced.payable_paise} if priced.payable_paise else {}
    result: dict[str, Any] = {}
    try:
        with connection.transaction():
            stored = create_bill(connection, shop.tenant_id, dataclasses.replace(new, payments=paid))
            findings = connection.execute(
                "SELECT line_number, rule_key, outcome, detail FROM bill_findings WHERE bill_id = %s ORDER BY line_number, rule_key",
                (stored.bill_id,),
            ).fetchall()
            lines = [
                [[key, outcome, detail] for number, key, outcome, detail in findings if number == position]
                for position in range(1, len(sold) + 1)
            ]
            amounts = connection.execute(
                "SELECT gross_paise, discount_paise, taxable_paise, cgst_paise, sgst_paise, igst_paise, total_paise FROM bill_lines "
                "WHERE bill_id = %s ORDER BY line_number",
                (stored.bill_id,),
            ).fetchall()
            bill = {
                "total": stored.total_paise,
                "round_off": stored.round_off_paise,
                "payable": stored.payable_paise,
                "lines": [list(row) for row in amounts],
            }
            result = {"decisions": lines, "bill": bill}
            raise UndoneError
    except UndoneError:
        return result


def make_file(admin_url: str, app_url: str) -> str:
    """The content of the file. The database must be empty except for its tables."""
    tables = read_curated()
    # Invented, so that both sides of the comparison with a price ceiling occur.
    tables["price_ceilings"] = [
        {
            "ceiling_key": name,
            "medicine": name,
            "strength_text": f"Tablet {strength}",
            "price_unit": "1 Tablet",
            "price_paise": "2500",
            "dosage_form": "tablet",
            "strengths": f"{name} {strength}",
            "document_key": "nlem-2022",
        }
        for name, strength in (("Paracetamol", "650 mg"), ("Cefixime", "200 mg"), ("Amlodipine", "5 mg"))
    ]
    with psycopg.connect(admin_url) as admin:
        load_tables(admin, tables, "c" * 64)
    chance = random.Random(SEED)
    shop = make_compliance_shop(admin_url, app_url)
    with psycopg.connect(admin_url) as admin:
        admin.execute(
            "UPDATE shops SET name = 'Asha Medicals', legal_name = NULL, bill_prefix = 'K1' WHERE shop_id = %s",
            (shop.shop_id,),
        )
        for days in set(SALE_DAYS):
            # The ledger wants to know which pharmacist was on duty at the moment of the sale, not today.
            admin.execute(
                "INSERT INTO duty_shifts (tenant_id, shop_id, person_id, pharmacist_name, council_number, started_at, ended_at) "
                "VALUES (%s, %s, %s, 'Beena', 'KL-7001', %s, %s)",
                (
                    shop.tenant_id,
                    shop.shop_id,
                    shop.on_duty.person_id,
                    NOW + timedelta(days=days),
                    NOW + timedelta(days=days, hours=13),
                ),
            )
    products = fill_shelves(shop, chance)
    with connect_as_app(app_url) as connection, shop.work(connection):
        data = counter_data(connection, shop.shop_id, NOW)
    names = {str(shop.shop_id): "shop-1"}
    names |= {str(product): f"product-{number:03}" for number, product in enumerate(products)}
    names |= {str(batch["batch_id"]): f"batch-{batch['batch_number']}" for batch in data["batches"]}
    sales = []
    for _ in range(CARTS):
        lines = tuple(random_line(chance, products) for _ in range(chance.randint(1, 4)))
        moment = NOW + timedelta(days=chance.choice(SALE_DAYS), hours=chance.choice([0, 12, 12.5]))
        new = NewBill(
            shop.shop_id,
            lines,
            {},
            UUID(int=chance.getrandbits(128)),
            moment,
            "test",
            prescription=random_prescription(chance),
        )
        is_approved = chance.random() < 0.75
        sales.append(
            {
                "billed_at": moment.isoformat(),
                "lines": [dataclasses.asdict(line) for line in lines],
                "prescription": None if new.prescription is None else dataclasses.asdict(new.prescription),
                "is_approved": is_approved,
                "answer": answer_of_the_cloud(shop, new, is_approved),
            }
        )
    text = '{"data": ' + json.dumps(data, default=str, ensure_ascii=False, indent=1)
    text += (
        ',\n"sales": [\n'
        + ",\n".join(json.dumps(sale, default=str, ensure_ascii=False) for sale in sales)
        + "\n]}\n"
    )
    for real, name in names.items():
        text = text.replace(real, name)
    return text


def main() -> None:
    """Make a database, write the file and remove the database."""
    with postgres_server() as server_url, empty_database(server_url) as admin_url:
        upgrade(admin_url)
        FILE.write_text(make_file(admin_url, create_app_login(admin_url)), encoding="utf-8")
    print(f"wrote {FILE}")


if __name__ == "__main__":
    main()
