"""The catalogue's rules are enforced by the database, whichever program writes to it."""

from __future__ import annotations

import random
from collections.abc import Generator

import psycopg
import pytest

from cloud.catalogue.gtin import check_digit
from cloud.database.connection import Connection
from tests.support.store_data import add_product, add_test_document
from tools.testing.postgres import fetch_value

pytestmark = pytest.mark.integration


@pytest.fixture
def admin(migrated_url: str) -> Generator[Connection, None, None]:
    """An administrator connection whose changes are undone after each test."""
    with psycopg.connect(migrated_url) as connection:
        yield connection
        connection.rollback()


@pytest.mark.parametrize(
    ("changes", "broken_rule"),
    [
        ({"product_type": "toy"}, "products_type_known"),
        ({"product_type": "rx"}, "products_rx_needs_schedule"),
        ({"product_type": "cold_chain"}, "products_cold_chain_needs_cold"),
        ({"gst_rate_basis_points": 10001}, "products_gst_range"),
        ({"hsn_code": "30045"}, "products_hsn_format"),
        ({"gtin": "02000000000018"}, "products_gtin_valid"),
        ({"units_per_pack": 0}, "products_units_positive"),
        ({"minimum_age_years": 0}, "products_age_range"),
        ({"storage_class": "warm"}, "products_storage_known"),
        ({"regulatory_class": "schedule_z"}, "products_regulatory_class_known"),
        ({"name": "  "}, "products_name_not_blank"),
    ],
)
def test_impossible_products_are_refused(
    admin: Connection, changes: dict[str, object], broken_rule: str
) -> None:
    """Each row breaks exactly one rule, and the database names that rule."""
    with pytest.raises(psycopg.errors.CheckViolation) as error:
        add_product(admin, changes.pop("name", "Test"), **changes)  # type: ignore[arg-type]
    assert error.value.diag.constraint_name == broken_rule


@pytest.mark.parametrize(
    "changes",
    [
        {"product_type": "rx", "regulatory_class": "schedule_h1"},
        {"product_type": "cold_chain", "storage_class": "refrigerated", "regulatory_class": "schedule_g"},
        {"product_type": "sexual_wellness", "is_discreet": True, "gst_rate_basis_points": 0},
        {"product_type": "wellness", "minimum_age_years": 18},
        {"product_type": "ayush"},
        {"product_type": "personal_care"},
        {"product_type": "device"},
    ],
)
def test_every_part_of_the_store_fits_in_the_catalogue(admin: Connection, changes: dict[str, object]) -> None:
    """All eight product types (over-the-counter is the default) can be stored."""
    add_product(admin, "Test", **changes)  # type: ignore[arg-type]


def test_python_and_database_agree_on_barcode_check_digits(admin: Connection) -> None:
    """500 random numbers: the right check digit is accepted and a wrong one refused by the database."""
    chooser = random.Random(1)
    for _ in range(500):
        digits = "".join(chooser.choices("0123456789", k=13))
        right = check_digit(digits)
        wrong = (right + chooser.randint(1, 9)) % 10
        assert fetch_value(admin, "SELECT is_valid_gtin14(%s)", (f"{digits}{right}",)) is True
        assert fetch_value(admin, "SELECT is_valid_gtin14(%s)", (f"{digits}{wrong}",)) is False


def test_a_barcode_is_unique_in_the_shared_catalogue(admin: Connection) -> None:
    """Two shared products cannot have the same barcode; a tenant's private copy of it is allowed."""
    gtin = f"0200000000001{check_digit('0200000000001')}"
    add_product(admin, "First", gtin=gtin)
    tenant = fetch_value(admin, "INSERT INTO tenants (name) VALUES ('T') RETURNING tenant_id")
    add_product(admin, "Private", owner=tenant, gtin=gtin)
    with pytest.raises(psycopg.errors.UniqueViolation):
        add_product(admin, "Second", gtin=gtin)


def test_a_category_cannot_be_placed_under_itself(admin: Connection) -> None:
    """Medicines > Pain > Medicines would be an endless loop, directly or through other categories."""
    ids = []
    parent = None
    for name in ("Medicines", "Pain", "Headache"):
        query = "INSERT INTO categories (parent_id, name) VALUES (%s, %s) RETURNING category_id"
        parent = fetch_value(admin, query, (parent, name))
        ids.append(parent)
    for new_parent in (ids[2], ids[0]):
        with pytest.raises(psycopg.errors.CheckViolation, match="under itself"), admin.transaction():
            admin.execute("UPDATE categories SET parent_id = %s WHERE category_id = %s", (new_parent, ids[0]))


def test_only_medicines_have_salts_and_only_devices_have_warranties(admin: Connection) -> None:
    """The type stored with the details must be the product's real type, so lying about it does not work."""
    document = add_test_document(admin)
    query = "INSERT INTO salts (name, document_key) VALUES ('Paracetamol', %s) RETURNING salt_id"
    salt = fetch_value(admin, query, (document,))
    medicine = add_product(admin, "Tablet")
    shampoo = add_product(admin, "Shampoo", product_type="personal_care")
    insert = (
        "INSERT INTO product_compositions (product_id, product_type, salt_id, strength, strength_unit) "
        "VALUES (%s, %s, %s, 500, 'mg')"
    )
    admin.execute(insert, (medicine, "otc", salt))
    with pytest.raises(psycopg.errors.CheckViolation), admin.transaction():
        admin.execute(insert, (shampoo, "personal_care", salt))
    with pytest.raises(psycopg.errors.ForeignKeyViolation), admin.transaction():
        admin.execute(insert, (shampoo, "otc", salt))
    with pytest.raises(psycopg.errors.ForeignKeyViolation), admin.transaction():
        admin.execute("INSERT INTO product_devices VALUES (%s, 'device', true, 12)", (shampoo,))
