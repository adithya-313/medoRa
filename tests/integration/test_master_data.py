"""Master data in the database: provenance is compulsory, laws start on their day, bans are flagged, loading is safe."""

from __future__ import annotations

import copy
import uuid
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import psycopg
import pytest

from cloud.database.connection import Connection, connect_as_app, tenant_transaction
from cloud.database.migrate import downgrade, upgrade
from cloud.stock.ledger import record_movement
from data.master.__main__ import build
from data.master.curated import read_curated
from data.master.loader import load_snapshot, load_tables
from data.master.quality import QualityError
from data.master.snapshot import write_snapshot
from data.master.tables import SHAPES, Tables
from tests.support.master_world import add_medicine, class_on, flags_on
from tests.support.store_data import OWNER, add_pharmacy, add_product
from tools.testing.postgres import fetch_value

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def curated() -> Tables:
    """The real hand-checked data of the repository."""
    return read_curated()


@pytest.fixture
def admin(migrated_url: str, curated: Tables) -> Generator[Connection]:
    """An administrator connection with the real hand-checked data loaded; everything is undone after the test."""
    with psycopg.connect(migrated_url) as connection:
        load_tables(connection, curated, "0" * 64)
        yield connection
        connection.rollback()


# --- No fact without a source


def test_every_loaded_row_leads_to_a_document_and_a_licence(admin: Connection) -> None:
    """Exit gate: zero rows without provenance, checked in the database and not in the files."""
    tables_with_facts = admin.execute(
        "SELECT table_name FROM information_schema.columns WHERE column_name = 'document_key' AND table_schema = 'public'"
    ).fetchall()
    assert len(tables_with_facts) == 14
    for (table,) in tables_with_facts:
        # A pharmacy's own products are the only rows that may lack a document; here none exist.
        orphans = fetch_value(
            admin,
            f"SELECT count(*) FROM {table} fact "
            "LEFT JOIN source_documents document ON document.document_key = fact.document_key "
            "LEFT JOIN catalogue_sources source ON source.source_key = document.source_key WHERE source.terms IS NULL",
        )
        assert orphans == 0, table
    assert fetch_value(admin, "SELECT count(*) FROM salts") > 50


def test_a_shared_product_or_salt_without_a_document_is_refused(admin: Connection) -> None:
    """The database refuses it, so no program can forget it. A private product is allowed."""
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="products_shared_needs_document"),
        admin.transaction(),
    ):
        add_product(admin, "No source", document_key=None)
    with pytest.raises(psycopg.errors.NotNullViolation), admin.transaction():
        admin.execute("INSERT INTO salts (name) VALUES ('Unknown salt')")
    with pytest.raises(psycopg.errors.ForeignKeyViolation), admin.transaction():
        admin.execute("INSERT INTO salts (name, document_key) VALUES ('Unknown salt', 'no-such-document')")
    tenant = fetch_value(admin, "INSERT INTO tenants (name) VALUES ('P') RETURNING tenant_id")
    add_product(admin, "Own product", owner=tenant)


def test_a_source_that_may_not_be_loaded_cannot_have_documents(admin: Connection) -> None:
    """The ABDM registry needs access that medoRa does not have. Until then the database refuses its documents."""
    insert = (
        "INSERT INTO source_documents (document_key, source_key, may_load, source_url, notification_or_edition, "
        "published_on, effective_date, retrieved_at, is_official_copy) "
        "VALUES ('abdm', 'abdm', %s, 'https://drugregistry.abdm.gov.in', 'x', '2026-12-15', '2026-12-15', now(), true)"
    )
    with pytest.raises(psycopg.errors.ForeignKeyViolation), admin.transaction():
        admin.execute(insert, (True,))
    with pytest.raises(psycopg.errors.CheckViolation), admin.transaction():
        admin.execute(insert, (False,))
    with (
        pytest.raises(psycopg.errors.CheckViolation, match="review_before_redistribution"),
        admin.transaction(),
    ):
        admin.execute("UPDATE catalogue_sources SET may_redistribute = true WHERE source_key = 'nppa'")


def test_the_api_can_read_but_not_change_master_data(migrated_url: str, app_url: str) -> None:
    """Only the loader with an administrator login may change laws, prices and bans."""
    with connect_as_app(app_url) as connection:
        for table in (
            "schedule_rules",
            "banned_combinations",
            "price_ceilings",
            "source_documents",
            "gst_rates",
        ):
            connection.execute(f"SELECT count(*) FROM {table}")
            with pytest.raises(psycopg.errors.InsufficientPrivilege), connection.transaction():
                connection.execute(f"DELETE FROM {table}")


# --- Bans


def test_a_banned_combination_of_june_2026_is_flagged(admin: Connection) -> None:
    """Exit gate: from the YAML file to the flag. Any strength counts, one salt more or less does not."""
    banned = add_medicine(admin, "Glizi Chrome", {"Gliclazide": "80 mg", "Chromium picolinate": "200 mcg"})
    assert flags_on(admin, banned, "2026-06-15")["banned"] == "S.O. 3080(E): Gliclazide + Chromium Picolinate"
    assert "banned" not in flags_on(admin, banned, "2026-06-14")
    only_one = add_medicine(admin, "Gliclazide 80", {"Gliclazide": "80 mg"})
    assert "banned" not in flags_on(admin, only_one, "2026-12-27")
    one_more = add_medicine(
        admin,
        "Three salts",
        {"Gliclazide": "80 mg", "Chromium picolinate": "200 mcg", "Paracetamol": "500 mg"},
    )
    assert "banned" not in flags_on(admin, one_more, "2026-12-27")


def own_flags(connection: Connection, product_id: UUID, notification: str) -> set[str]:
    """The answers that one notification gives for a product, whatever other bans say."""
    rows = connection.execute(
        "SELECT flag FROM product_flags(%s, '2026-12-27') WHERE detail LIKE %s",
        (product_id, f"{notification}: %"),
    ).fetchall()
    return {flag for (flag,) in rows}


def test_each_ban_flags_its_own_combination(admin: Connection, curated: Tables) -> None:
    """Every line of every ban list works: with its own strength and form, and with a person asked where the text demands it."""
    for ban in curated["banned_combinations"]:
        salts = ban["salts"].split("|")
        strengths = ban["strengths"].split("|") if ban["strengths"] else ["10 mg"] * len(salts)
        if ban["above_strength"] == "true":
            strengths = [strength.replace("100 mg", "100.1 mg") for strength in strengths]
        parts = dict(zip(salts, strengths, strict=True))
        if ban["covers"] in ("any_medicine", "any_combination"):
            parts["Jojoba oil"] = "1 g"  # something that no list forbids
        product = add_medicine(admin, ban["notification"], parts, dosage_form=ban["only_form"] or "tablet")
        asks = ban["covers"] == "at_least" or ban["condition"] != ""
        assert own_flags(admin, product, ban["notification"]) == {"check_ban" if asks else "banned"}, ban


def test_a_banned_medicine_is_banned_alone_and_with_others(admin: Connection) -> None:
    """ "Cisapride and its formulations" covers every medicine with cisapride. It is forbidden since 10 February 2011."""
    alone = add_medicine(admin, "Alone", {"Cisapride": "10 mg"})
    mixed = add_medicine(admin, "Mixed", {"Cisapride": "10 mg", "Simethicone": "125 mg"})
    for product in (alone, mixed):
        assert "banned" in flags_on(admin, product, "2011-02-10")
        assert "banned" not in flags_on(admin, product, "2011-02-09")


def test_a_medicine_that_is_only_banned_in_combinations(admin: Connection) -> None:
    """ "Analgin with any other drug": analgin alone is not forbidden by that line."""
    alone = add_medicine(admin, "Alone", {"Metamizole": "500 mg"})
    mixed = add_medicine(admin, "Mixed", {"Metamizole": "500 mg", "Jojoba oil": "1 g"})
    assert "banned" not in flags_on(admin, alone, "2026-12-27")
    assert "banned" in flags_on(admin, mixed, "2026-12-27")


@pytest.mark.parametrize(
    ("strength", "form", "day", "expected"),
    [
        ("100 mg", "tablet", "2026-12-27", False),  # the amount itself is allowed
        ("0.1 g", "tablet", "2026-12-27", False),  # the same amount, written differently
        ("101 mg", "tablet", "2026-12-27", True),
        ("0.2 g", "capsule", "2026-12-27", True),
        (
            "1000 mg",
            "tablet",
            "2026-12-27",
            True,
        ),  # as text, "1000000 mcg" would come before "100000 mcg" plus one
        ("50 mg", "tablet", "2026-12-27", False),
        ("200 mg", "topical", "2026-12-27", False),  # only what is swallowed
        ("200 mg", "tablet", "2025-12-29", False),
        ("200 mg", "tablet", "2025-12-30", True),
    ],
)
def test_nimesulide_is_banned_above_100_mg(
    admin: Connection, strength: str, form: str, day: str, expected: bool
) -> None:
    """The first ban with a limit. A slow-release tablet is allowed, and the database does not know that, so a person is asked."""
    alone = add_medicine(admin, "Alone", {"Nimesulide": strength}, dosage_form=form)
    mixed = add_medicine(admin, "Mixed", {"Nimesulide": strength, "Jojoba oil": "1 g"}, dosage_form=form)
    for product in (alone, mixed):
        flags = flags_on(admin, product, day)
        assert ("check_ban" in flags) is expected
        assert "banned" not in flags


def test_a_nimesulide_syrup_is_compared_by_its_printed_amount(admin: Connection) -> None:
    """ "200 mg per 5 ml" is above the limit of 100 mg, the usual "50 mg per 5 ml" is not."""
    for amount, expected in (("50 mg", False), ("200 mg", True)):
        syrup = add_medicine(admin, "Syrup", {"Nimesulide": amount}, dosage_form="oral_liquid")
        admin.execute(
            "UPDATE product_compositions SET per_amount = 5, per_unit = 'ml' WHERE product_id = %s", (syrup,)
        )
        assert ("check_ban" in flags_on(admin, syrup, "2026-12-27")) is expected


def test_common_legal_medicines_are_not_flagged(admin: Connection) -> None:
    """Each of these stands next to a ban that differs in strength, form or a second salt. A false alarm would teach people to
    ignore the real ones."""
    legal: list[tuple[dict[str, str], str]] = [
        (
            {"Aceclofenac": "100 mg", "Paracetamol": "325 mg"},
            "tablet",
        ),  # banned: 50 mg + 125 mg, and slow release
        ({"Norfloxacin": "400 mg", "Tinidazole": "600 mg"}, "tablet"),  # banned: eye ointment
        ({"Ofloxacin": "200 mg", "Ornidazole": "500 mg"}, "tablet"),  # banned: suspension and injection
        ({"Metformin": "500 mg", "Pioglitazone": "15 mg"}, "tablet"),  # banned: other strengths
        ({"Gliclazide": "80 mg", "Metformin": "500 mg"}, "tablet"),  # banned: 325 mg and 400 mg of metformin
        ({"Chlorpheniramine": "2 mg", "Dextromethorphan": "10 mg"}, "oral_liquid"),
        ({"Gatifloxacin": "3 mg"}, "drops"),  # banned: tablets, capsules, liquids, injections
        ({"Chloramphenicol": "5 mg", "Dexamethasone": "1 mg"}, "drops"),  # banned: internal use
        ({"Dextropropoxyphene": "65 mg"}, "injection"),
    ]
    for parts, form in legal[:-1]:
        flags = flags_on(admin, add_medicine(admin, "Legal", parts, dosage_form=form), "2026-12-27")
        assert not {"banned", "check_ban"} & set(flags), (parts, flags)
    parts, form = legal[-1]
    flags = flags_on(admin, add_medicine(admin, "Cancer pain", parts, dosage_form=form), "2026-12-27")
    assert "cancer pain only" in str(flags["check_ban"])
    assert "banned" not in flags


def test_controlled_medicines_have_their_class(admin: Connection) -> None:
    """Tramadol was known before, Etizolam came with the act, Fentanyl with the second list. Paracetamol is not controlled."""
    for salt, expected in (
        ("Tramadol", True),
        ("Etizolam", True),
        ("Codeine", True),
        ("Fentanyl", True),
        ("Pethidine", True),
        ("Methadone", True),
        ("Oxycodone", True),
        ("Paracetamol", False),
    ):
        flags = flags_on(admin, add_medicine(admin, salt, {salt: "1 mg"}), "2026-12-27")
        assert ("class_narcotic_psychotropic" in flags) is expected
    # From July 2027 the pack needs a code (Schedule H2 names the class).
    product = add_medicine(admin, "Etizolam", {"Etizolam": "0.5 mg"})
    assert "qr_code" not in flags_on(admin, product, "2027-06-30")
    assert "qr_code" in flags_on(admin, product, "2027-07-01")


@pytest.mark.parametrize(
    ("salt", "day_before", "first_day"),
    [("Oxytocin", "2018-08-31", "2018-09-01"), ("Tapentadol", "2021-10-31", "2021-11-01")],
)
def test_h1_starts_on_the_day_that_the_gazette_names(
    admin: Connection, salt: str, day_before: str, first_day: str
) -> None:
    """Both gazettes name a later day than their own date. A website had given us the date of the gazette."""
    product = add_medicine(admin, salt, {salt: "10 mg"}, product_type="rx", regulatory_class="schedule_h")
    assert (class_on(admin, product, day_before), class_on(admin, product, first_day)) == (
        "schedule_h",
        "schedule_h1",
    )


def test_a_product_without_a_price_is_loaded_as_unknown(admin: Connection, curated: Tables) -> None:
    """353 products of the Jan Aushadhi list have the price 0, "under process". Nobody may see them as free."""
    tables = copy.deepcopy(curated)
    row = dict.fromkeys(SHAPES["jan_aushadhi_products"].columns, "")
    row |= {"drug_code": "1", "generic_name": "Test", "unit_size": "10's", "document_key": "medora-templates"}
    tables["jan_aushadhi_products"] = [row]
    load_tables(admin, tables, "6" * 64)
    assert admin.execute("SELECT mrp_paise FROM jan_aushadhi_products").fetchall() == [(None,)]


def test_an_inexact_ban_asks_a_person(admin: Connection) -> None:
    """ "Aloe vera + Vitamin E + Herbal" may fit any product with these two, so it is a question and not a verdict."""
    cream = add_medicine(
        admin,
        "Herbal cream",
        {"Aloe vera": "1 g", "Vitamin E": "10 mg", "Allantoin": "5 mg"},
        dosage_form="topical",
    )
    assert "check_ban" in flags_on(admin, cream, "2026-12-27")
    assert "banned" not in flags_on(admin, cream, "2026-12-27")


# --- Schedules with dates


def test_pregabalin_becomes_schedule_h1_on_its_day(admin: Connection) -> None:
    """The same product, asked for two days. No program changed in between."""
    product = add_medicine(
        admin, "Pregabalin 75", {"Pregabalin": "75 mg"}, product_type="rx", regulatory_class="schedule_h"
    )
    assert class_on(admin, product, "2026-11-15") == "schedule_h"
    assert class_on(admin, product, "2026-11-16") == "schedule_h1"


@pytest.mark.parametrize(
    ("day", "form", "alcohol", "pack", "expected"),
    [
        ("2027-01-08", "oral_liquid", "40.0", 100, "none"),
        ("2027-01-09", "oral_liquid", "40.0", 100, "schedule_h1"),
        ("2027-01-09", "oral_liquid", "12.1", 31, "schedule_h1"),
        ("2027-01-09", "oral_liquid", "12.0", 100, "none"),  # "more than 12%"
        ("2027-01-09", "oral_liquid", "40.0", 30, "none"),  # "more than 30 ml"
        ("2027-01-09", "topical", "70.0", 100, "none"),  # hand rub is not swallowed
    ],
)
def test_the_january_2027_alcohol_rule(
    admin: Connection, day: str, form: str, alcohol: str, pack: int, expected: str
) -> None:
    """Oral liquids with more than 12% alcohol in packs over 30 ml, from 9 January 2027."""
    product = add_product(
        admin, "Tonic", dosage_form=form, alcohol_percent=alcohol, units_per_pack=pack, base_unit="ml"
    )
    assert class_on(admin, product, day) == expected
    assert "check_alcohol" not in flags_on(admin, product, day)


def test_an_unknown_alcohol_content_is_reported(admin: Connection) -> None:
    """Without the number nobody can know whether the rule applies, so the answer is not a silent no."""
    syrup = add_product(admin, "Syrup", dosage_form="oral_liquid", units_per_pack=100, base_unit="ml")
    assert "check_alcohol" in flags_on(admin, syrup, "2027-01-09")
    assert "check_alcohol" not in flags_on(admin, syrup, "2027-01-08")


def test_a_cream_is_not_schedule_h1_but_an_unknown_form_is(admin: Connection) -> None:
    """Creams are exempt. If the form is not known, asking once too often is the safe side."""
    for form, expected in (("topical", False), ("drops", True), ("tablet", True), (None, True)):
        product = add_medicine(admin, f"Moxi {form}", {"Moxifloxacin": "400 mg"}, dosage_form=form)
        assert ("schedule_h1" in flags_on(admin, product, "2026-12-27")) is expected


def test_the_pack_code_starts_in_july_2028_for_antimicrobials(admin: Connection) -> None:
    """The plan said 2027; the notification gives antimicrobials one year more than vaccines and cancer medicines."""
    antibiotic = add_medicine(admin, "Amoxi", {"Amoxicillin": "500 mg"})
    assert "qr_code" not in flags_on(admin, antibiotic, "2028-06-30")
    assert "qr_code" in flags_on(admin, antibiotic, "2028-07-01")
    assert "class_antimicrobial" in flags_on(admin, antibiotic, "2026-12-27")
    vaccine = add_medicine(admin, "Vaccine", {"Paracetamol": "1 ml"}, dosage_form="injection")
    admin.execute(
        "INSERT INTO salt_classes SELECT salt_id, 'vaccine', 'medora-templates' FROM salts WHERE name = 'Paracetamol'"
    )
    assert "qr_code" not in flags_on(admin, vaccine, "2027-06-30")
    assert "qr_code" in flags_on(admin, vaccine, "2027-07-01")


def test_a_rule_can_be_added_and_ended_with_data_only(admin: Connection, curated: Tables) -> None:
    """A new law is one new line in a file. Here Ibuprofen is H1 for exactly one month; before and after it is Schedule H."""
    tables = copy.deepcopy(curated)
    tables["schedule_rules"].append(
        dict.fromkeys(SHAPES["schedule_rules"].columns, "")
        | {
            "rule_key": "schedule_h1/ibuprofen/2027-03-01",
            "flag": "schedule_h1",
            "salt": "Ibuprofen",
            "not_for_topical": "false",
            "starts_on": "2027-03-01",
            "ends_on": "2027-04-01",
            "document_key": "medora-templates",
        }
    )
    load_tables(admin, tables, "1" * 64)
    product = add_medicine(admin, "Ibu", {"Ibuprofen": "400 mg"})
    days = ("2027-02-28", "2027-03-01", "2027-03-31", "2027-04-01")
    assert [class_on(admin, product, day) for day in days] == [
        "schedule_h",
        "schedule_h1",
        "schedule_h1",
        "schedule_h",
    ]


def test_a_sale_needs_a_pharmacist_from_the_first_minute_of_the_rule_in_india(
    migrated_url: str, app_url: str, curated: Tables
) -> None:
    """The dated rule reaches the counter. Midnight in Kerala is 18:30 UTC of the day before."""
    with psycopg.connect(migrated_url) as admin:
        load_tables(admin, curated, "2" * 64)
        tonic = add_product(
            admin, "Tonic", dosage_form="oral_liquid", alcohol_percent=40, units_per_pack=100, base_unit="ml"
        )
        pharmacy = add_pharmacy(admin, "Alcohol", tonic)

    def sell(moment: datetime) -> None:
        movement = pharmacy.movement("sold", -1, occurred_at=moment, idempotency_key=uuid.uuid4())
        with (
            connect_as_app(app_url) as connection,
            tenant_transaction(connection, pharmacy.tenant_id, acting_as=OWNER),
        ):
            record_movement(connection, pharmacy.tenant_id, movement)

    sell(datetime(2027, 1, 8, 18, 29, tzinfo=UTC))
    with pytest.raises(psycopg.errors.CheckViolation, match="pharmacist"):
        sell(datetime(2027, 1, 8, 18, 30, tzinfo=UTC))


# --- Prices and the national list


def official(tables: Tables) -> Tables:
    """The hand-checked data plus two rows as they would come from the official lists."""
    extended = copy.deepcopy(tables)
    extended["essential_medicines"].append(
        {
            "nlem_code": "6.2.1.1",
            "name": "Amoxicillin",
            "care_levels": "P,S,T",
            "dosage_forms": "Capsule 250 mg Capsule 500 mg",
            "salts": "Amoxicillin",
            "document_key": "nlem-2022",
        }
    )
    extended["price_ceilings"].append(
        {
            "ceiling_key": "0049",
            "medicine": "Amoxicillin",
            "strength_text": "Capsule 500mg",
            "price_unit": "1 Capsule",
            "price_paise": "754",
            "dosage_form": "capsule",
            "strengths": "Amoxicillin 500 mg",
            "document_key": "nlem-2022",
        }
    )
    return extended


def test_a_price_ceiling_needs_the_same_salt_strength_and_form(admin: Connection, curated: Tables) -> None:
    """Amoxicillin 500 mg capsules may cost 7.54 rupees each. 250 mg or a tablet has no such ceiling here."""
    load_tables(admin, official(curated), "3" * 64)
    capsule = add_medicine(admin, "Amox 500", {"Amoxicillin": "0.5 g"}, dosage_form="capsule")
    flags = flags_on(admin, capsule, "2026-12-27")
    assert (flags["price_ceiling"], flags["essential"]) == ("754", "6.2.1.1 Amoxicillin")
    for strength, form in (("250 mg", "capsule"), ("500 mg", "tablet"), ("500 mcg", "capsule")):
        other = add_medicine(admin, f"Amox {strength} {form}", {"Amoxicillin": strength}, dosage_form=form)
        assert "price_ceiling" not in flags_on(admin, other, "2026-12-27")
    combination = add_medicine(
        admin, "Amox combi", {"Amoxicillin": "500 mg", "Cloxacillin": "500 mg"}, dosage_form="capsule"
    )
    assert not {"price_ceiling", "essential"} & set(flags_on(admin, combination, "2026-12-27"))


def test_a_category_gives_tax_licence_and_discretion(admin: Connection) -> None:
    """A shampoo has 5%, a sunscreen 18%, though both are cosmetics; condoms are tax-free, class C and discreet."""
    rows = admin.execute(
        "SELECT name, rate_basis_points, licence_kind, device_class, is_discreet FROM category_templates "
        "JOIN categories USING (category_id) JOIN gst_rates USING (rate_key) "
        "WHERE name IN ('Hair care', 'Skin care', 'Condoms') ORDER BY name"
    ).fetchall()
    assert rows == [
        ("Condoms", 0, "medical_device", "C", True),
        ("Hair care", 500, "cosmetic", None, False),
        ("Skin care", 1800, "cosmetic", None, False),
    ]


# --- Loading


def test_loading_twice_changes_nothing(admin: Connection, curated: Tables) -> None:
    """Same snapshot, same content. Only the history gets one more line, and the counters are told to fetch the laws again."""

    def contents() -> dict[str, int]:
        names = [
            name
            for (name,) in admin.execute(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'"
            )
        ]
        return {name: fetch_value(admin, f"SELECT count(*) FROM {name}") for name in names}

    before = contents()
    load_tables(admin, curated, "0" * 64)
    after = contents()
    assert after.pop("catalogue_snapshots") == before.pop("catalogue_snapshots") + 1
    assert after.pop("master_changes") == before.pop("master_changes") + 1
    assert after == before


def test_a_removed_ban_disappears_and_products_keep_their_salts(admin: Connection, curated: Tables) -> None:
    """The newest snapshot is the whole truth, and loading it never breaks products that point at a salt."""
    product = add_medicine(admin, "Glizi", {"Gliclazide": "80 mg", "Chromium picolinate": "200 mcg"})
    tables = copy.deepcopy(curated)
    tables["banned_combinations"] = [
        row for row in tables["banned_combinations"] if row["notification"] != "S.O. 3080(E)"
    ]
    load_tables(admin, tables, "4" * 64)
    assert "banned" not in flags_on(admin, product, "2026-12-27")
    parts = "SELECT count(*) FROM product_compositions WHERE product_id = %s"
    assert fetch_value(admin, parts, (product,)) == 2


def test_bad_data_leaves_the_old_snapshot_in_force(admin: Connection, curated: Tables) -> None:
    """One wrong row stops the whole load."""
    tables = copy.deepcopy(curated)
    tables["banned_combinations"][0]["document_key"] = "no-such-document"
    with pytest.raises(QualityError, match="no-such-document"):
        load_tables(admin, tables, "5" * 64)
    assert fetch_value(admin, "SELECT count(*) FROM banned_combinations") == len(
        curated["banned_combinations"]
    )


def test_from_the_files_to_the_database(empty_database_url: str, tmp_path: Path) -> None:
    """The commands end to end: build, write, load; the database knows which snapshot it holds."""
    from cloud.database.migrate import upgrade

    upgrade(empty_database_url)
    manifest = write_snapshot(build(None, None, None), tmp_path)
    assert load_snapshot(empty_database_url, tmp_path) == manifest.sha256
    with psycopg.connect(empty_database_url) as connection:
        stored = connection.execute("SELECT snapshot_sha256, row_counts FROM catalogue_snapshots").fetchone()
    assert stored == (manifest.sha256, manifest.rows)


def test_going_back_one_step_keeps_the_careful_answer(empty_database_url: str, curated: Tables) -> None:
    """The old table knows only "exact" and "look at it". The two new kinds must become "look at it", never "exact"."""
    upgrade(empty_database_url)
    with psycopg.connect(empty_database_url) as connection:
        load_tables(connection, curated, "7" * 64)
    downgrade(empty_database_url, "0011")
    with psycopg.connect(empty_database_url) as connection:
        rows = connection.execute(
            "SELECT names_every_salt, count(*) FROM banned_combinations GROUP BY 1"
        ).fetchall()
    # The old tables cannot hold a ban for the form "other" or one with a limit, so those are left out until the next load.
    kept = [
        row
        for row in curated["banned_combinations"]
        if row["only_form"] != "other" and row["above_strength"] == "false"
    ]
    exact = sum(1 for row in kept if row["covers"] == "exact")
    assert dict(rows) == {True: exact, False: len(kept) - exact}
    upgrade(empty_database_url)
