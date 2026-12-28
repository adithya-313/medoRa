"""The invented pharmacy of the trial: shop, people, medicines with stock."""

from __future__ import annotations

import dataclasses
import random
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from cloud.database.connection import Connection
from tests.support.compliance_world import ComplianceShop, load_rules_into, make_compliance_shop
from tools.testing.postgres import fetch_value

SHOP_NAME = "Sunrise Medicals (trial)"
SEED = 8
TONIC = {"dosage_form": "oral_liquid", "base_unit": "ml", "units_per_pack": 100}
# Name, ingredients, other values, price of one pack in paise. Names of real brands, invented prices.
MEDICINES: list[tuple[str, dict[str, str], dict[str, Any], int]] = [
    ("Dolo 650", {"Paracetamol": "650 mg"}, {"units_per_pack": 15}, 3_360),
    ("Dolo 500", {"Paracetamol": "500 mg"}, {"units_per_pack": 15}, 1_500),
    ("Cetzine 10", {"Cetirizine": "10 mg"}, {"units_per_pack": 15}, 3_100),
    ("Telma 40", {"Telmisartan": "40 mg"}, {"units_per_pack": 30}, 23_700),
    ("Amlong 5", {"Amlodipine": "5 mg"}, {"units_per_pack": 15}, 4_800),
    ("Glycomet 500", {"Metformin": "500 mg"}, {"units_per_pack": 20}, 4_200),
    ("Pan 40", {"Pantoprazole": "40 mg"}, {"units_per_pack": 15}, 15_500),
    ("Azithral 500", {"Azithromycin": "500 mg"}, {"units_per_pack": 5}, 11_900),
    ("Taxim-O 200", {"Cefixime": "200 mg"}, {"units_per_pack": 10}, 11_250),
    ("Augmentin 625", {"Amoxicillin": "500 mg", "Clavulanic acid": "125 mg"}, {"units_per_pack": 10}, 20_100),
    ("Ascoril syrup", {"Ambroxol": "15 mg"}, dict(TONIC), 11_800),
    ("Hot water bottle", {}, {"product_type": "otc", "base_unit": "piece", "units_per_pack": 1, "gst_rate_basis_points": 1800, "dosage_form": None}, 34_900),
]  # fmt: skip


@dataclasses.dataclass(frozen=True)
class TrialShop:
    """What the server and the chaos run need to know."""

    world: ComplianceShop
    # Subject at the login page -> name.
    people: dict[str, str]
    products: dict[str, UUID]


def add_login(admin: Connection, issuer: str, subject: str, person_id: UUID) -> None:
    """Connect a person with their login."""
    admin.execute(
        "INSERT INTO person_logins (issuer, subject, person_id) VALUES (%s, %s, %s)",
        (issuer, subject, person_id),
    )


def hire(admin: Connection, world: ComplianceShop, person_id: UUID, role: str) -> None:
    """Give a person a job. An owner has the whole pharmacy, the others have one shop."""
    shop_id = None if role == "owner" else world.shop_id
    admin.execute(
        "INSERT INTO memberships (tenant_id, person_id, role, shop_id) VALUES (%s, %s, %s, %s)",
        (world.tenant_id, person_id, role, shop_id),
    )


def make_trial_shop(admin_url: str, app_url: str, issuer: str, strips: int = 40) -> TrialShop:
    """Fill an empty database.

    Args:
        admin_url: The database as administrator, with all migrations.
        app_url: The same with the API's login.
        issuer: Address of the login page.
        strips: Packs per batch.
    """
    load_rules_into(admin_url)
    world = make_compliance_shop(admin_url, app_url)
    assert world.on_duty.person_id is not None
    assert world.cashier.person_id is not None
    chance = random.Random(SEED)
    with psycopg.connect(admin_url) as admin:
        admin.execute(
            "UPDATE shops SET name = %s, legal_name = 'Sunrise Trial', address = 'MG Road 1', place = 'Kochi', pin_code = 682016 "
            "WHERE shop_id = %s",
            (SHOP_NAME, world.shop_id),
        )
        owner = fetch_value(admin, "INSERT INTO people (display_name) VALUES ('Lakshmi') RETURNING person_id")
        for subject, person_id, role in (
            ("beena", world.on_duty.person_id, "pharmacist"),
            ("manu", world.cashier.person_id, "cashier"),
            ("lakshmi", owner, "owner"),
        ):
            add_login(admin, issuer, subject, person_id)
            hire(admin, world, person_id, role)
        admin.execute(
            "INSERT INTO pharmacist_profiles (person_id, council_number) VALUES (%s, %s)",
            (world.on_duty.person_id, "KL-7001"),
        )
    products = {}
    today = datetime.now(UTC).date()
    for name, strengths, changes, price in MEDICINES:
        product = world.add_medicine(strengths, name, **changes)
        products[name] = product
        for part, days in enumerate((60, 400, 800)):
            world.stock(
                product,
                strips * changes["units_per_pack"],
                batch_number=f"{name[:2].upper()}{chance.randint(100, 999)}{part}",
                expires_on=last_day_of_month(today + timedelta(days=days)),
                mrp_paise=price,
            )
    with psycopg.connect(admin_url, autocommit=True) as admin:
        # A database that has just been filled does not know how large its tables are and searches slowly (14 s instead of 0.6 s for the
        # first question of a counter). A real one does this by itself within a minute.
        admin.execute("ANALYZE")
    people = {"beena": "Beena, pharmacist", "manu": "Manu, cashier", "lakshmi": "Lakshmi, owner"}
    return TrialShop(world, people, products)


def last_day_of_month(day: date) -> date:
    """Packs show only month and year; the last day of that month is the last good one."""
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
