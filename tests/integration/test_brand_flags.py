"""Brands in the database: bans, schedules and price ceilings reach them, and "not known" is said aloud."""

from __future__ import annotations

import copy
from collections.abc import Generator
from pathlib import Path

import psycopg
import pytest

from cloud.database.connection import Connection
from data.master.__main__ import build
from data.master.loader import load_tables
from data.master.tables import SHAPES, Row, Tables
from tests.support.brand_package import write_package
from tests.support.master_world import add_medicine, flags_on

pytestmark = pytest.mark.integration
TODAY = "2026-12-27"


def ban(notification: str, salts: str, **changes: str) -> Row:
    """One forbidden combination, made up for the test."""
    empty = dict.fromkeys(SHAPES["banned_combinations"].columns, "")
    return (
        empty
        | {
            "notification": notification,
            "printed_name": salts.replace("|", " + "),
            "salts": salts,
            "covers": "exact",
            "above_strength": "false",
            "starts_on": "2024-08-12",
            "document_key": "medora-templates",
        }
        | changes
    )


@pytest.fixture(scope="module")
def tables(tmp_path_factory: pytest.TempPathFactory) -> Tables:
    """The hand-checked facts, the small brand package, and one price ceiling."""
    tables = build(None, None, None, write_package(tmp_path_factory.mktemp("brands") / "brands.zip"))
    tables["price_ceilings"].append(
        {
            "ceiling_key": "0001",
            "medicine": "Paracetamol",
            "strength_text": "Tablet 650 mg",
            "price_unit": "1 Tablet",
            "price_paise": "200",
            "dosage_form": "tablet",
            "strengths": "Paracetamol 650 mg",
            "document_key": "nlem-2022",
        }
    )
    return tables


@pytest.fixture
def admin(migrated_url: str) -> Generator[Connection]:
    """An administrator connection; everything is undone after the test."""
    with psycopg.connect(migrated_url) as connection:
        yield connection
        connection.rollback()


def load(admin: Connection, tables: Tables, *bans: Row) -> None:
    """Load the facts with some more bans."""
    changed = copy.deepcopy(tables)
    changed["banned_combinations"] += bans
    load_tables(admin, changed, "0" * 64)


def brand_flags(
    admin: Connection, trade_name: str, day: str = TODAY, form: str = "tablet"
) -> dict[str, str | None]:
    """All flags of one brand on a day: flag -> detail."""
    rows = admin.execute(
        "SELECT found.flag, found.detail FROM brand_medicines, brand_flags(brand_code, %s::date) found "
        "WHERE trade_name = %s AND dosage_form = %s",
        (day, trade_name, form),
    ).fetchall()
    return dict(rows)


def test_a_brand_gets_its_price_ceiling_and_its_schedule(admin: Connection, tables: Tables) -> None:
    """The list says acetaminophen, the price list says paracetamol: the same medicine."""
    load(admin, tables)
    assert brand_flags(admin, "Testpar") == {"price_ceiling": "200"}
    assert "schedule_h1" in brand_flags(admin, "Testcef", form="oral_liquid")


def test_a_price_ceiling_is_not_used_for_a_special_tablet(admin: Connection, tables: Tables) -> None:
    """A slow-release tablet has its own row in the price list. The price of the plain one would be wrong."""
    load(admin, tables)
    admin.execute("UPDATE brand_medicines SET printed_form = 'Prolonged-release oral tablet'")
    assert "price_ceiling" not in brand_flags(admin, "Testpar")


def test_a_price_ceiling_for_one_piece_is_not_used_for_a_liquid_amount(
    admin: Connection, tables: Tables
) -> None:
    """ "650 mg per 5 ml" is not "650 mg per tablet", although number, unit and salt are the same."""
    load(admin, tables)
    product = add_medicine(admin, "Per amount", {"Paracetamol": "650 mg"})
    assert flags_on(admin, product, TODAY)["price_ceiling"] == "200"
    admin.execute("UPDATE product_compositions SET per_amount = 5, per_unit = 'ml'")
    admin.execute("UPDATE brand_medicine_salts SET per_amount = 5, per_unit = 'ml'")
    assert "price_ceiling" not in flags_on(admin, product, TODAY)
    assert "price_ceiling" not in brand_flags(admin, "Testpar")


def test_a_skin_cream_is_exempt_from_h1_but_an_eye_ointment_is_not(admin: Connection, tables: Tables) -> None:
    """The exemption of Schedule H1 does not cover eye, ear and nose medicines."""
    load(admin, tables)
    assert "schedule_h1" not in brand_flags(admin, "Testmox", form="topical")
    assert "schedule_h1" in brand_flags(admin, "Testmox", form="other")


def test_a_ban_for_one_strength_leaves_the_others_alone(admin: Connection, tables: Tables) -> None:
    """Aceclofenac 50 mg + paracetamol 125 mg is forbidden. The usual 100 mg + 325 mg is not."""
    load(
        admin,
        tables,
        ban("S.O. 1(E)", "Aceclofenac|Paracetamol", strengths="50 mg|125 mg", only_form="tablet"),
    )
    rows = admin.execute(
        "SELECT name, EXISTS (SELECT 1 FROM brand_flags(brand_code, '2026-12-27') WHERE flag = 'banned') "
        "FROM brand_medicines WHERE trade_name = 'Testaceclo' ORDER BY name"
    ).fetchall()
    assert rows == [("Testaceclo Junior oral tablet", True), ("Testaceclo oral tablet", False)]
    # 0.05 g is 50 mg: a product that a shop typed in differently is the same medicine.
    same = add_medicine(admin, "Typed differently", {"Aceclofenac": "0.05 g", "Paracetamol": "125000 mcg"})
    assert "banned" in flags_on(admin, same, TODAY)


@pytest.mark.parametrize(
    ("form", "expected"), [("injection", "banned"), ("tablet", None), (None, "check_ban")]
)
def test_a_ban_for_one_form(
    admin: Connection, tables: Tables, form: str | None, expected: str | None
) -> None:
    """Forbidden as an injection only. If the form of a product is not known, a person has to look."""
    load(admin, tables, ban("S.O. 2(E)", "Aceclofenac|Paracetamol", only_form="injection"))
    product = add_medicine(admin, "Any", {"Aceclofenac": "10 mg", "Paracetamol": "10 mg"}, dosage_form=form)
    found = {"banned", "check_ban"} & set(flags_on(admin, product, TODAY))
    assert found == ({expected} if expected else set())


def test_a_ban_with_a_condition_asks_a_person(admin: Connection, tables: Tables) -> None:
    """A court cancelled a ban, and the appeal is open. No program can decide that, so the reason is shown."""
    load(
        admin,
        tables,
        ban("S.O. 3(E)", "Amoxicillin|Clavulanic acid", condition="cancelled by a court, appeal open"),
    )
    flags = brand_flags(admin, "Testclav")
    assert "banned" not in flags
    assert (
        flags["check_ban"] == "S.O. 3(E): Amoxicillin + Clavulanic acid (cancelled by a court, appeal open)"
    )


def test_an_unknown_composition_is_never_silent(admin: Connection, tables: Tables) -> None:
    """No flag at all would look like "this medicine is fine"."""
    load(admin, tables)
    assert brand_flags(admin, "Testodd") == {"composition_unknown": "Gliclazide 80 mg oral tablet"}
    known = admin.execute(
        "SELECT count(*) FROM brand_medicines brand, brand_flags(brand_code, '2026-12-27') found "
        "WHERE found.flag = 'composition_unknown' "
        "AND EXISTS (SELECT 1 FROM brand_medicine_salts part WHERE part.brand_code = brand.brand_code)"
    ).fetchone()
    assert known == (0,)


def test_a_product_and_a_brand_with_the_same_ingredients_get_the_same_answer(
    admin: Connection, tables: Tables
) -> None:
    """One rule in one place: the same tablet, once from the list and once typed in by a shop."""
    load(admin, tables, ban("S.O. 4(E)", "Amoxicillin|Clavulanic acid"))
    product = add_medicine(admin, "Same", {"Amoxicillin": "500 mg", "Clavulanic acid": "125 mg"})
    for day in ("2024-08-11", "2024-08-12", "2028-06-30", "2028-07-01"):
        assert flags_on(admin, product, day) == brand_flags(admin, "Testclav", day)
    assert "banned" in brand_flags(admin, "Testclav")


def test_loading_again_replaces_the_brands(admin: Connection, tables: Tables, tmp_path: Path) -> None:
    """A brand that left the list leaves the database, together with its ingredients."""
    load(admin, tables)
    one_brand = [("Testnew oral tablet", "Gliclazide 80 mg oral tablet", 1, "Oral tablet")]
    load(admin, build(None, None, None, write_package(tmp_path / "new.zip", one_brand)))
    assert admin.execute("SELECT trade_name FROM brand_medicines").fetchall() == [("Testnew",)]
    assert admin.execute("SELECT count(*) FROM brand_medicine_salts").fetchone() == (1,)
