"""Products for the tests of the master data rules."""

from __future__ import annotations

from uuid import UUID

import psycopg

from cloud.database.connection import Connection
from data.master.curated import read_curated
from data.master.loader import load_tables
from tests.support.store_data import add_product
from tools.testing.postgres import fetch_value


def add_medicine(
    connection: Connection, name: str, strengths: dict[str, str], owner: UUID | None = None, **changes: object
) -> UUID:
    """Add a medicine with its salts, which must already be in the salt list.

    Args:
        connection: Administrator connection.
        name: Name of the product.
        strengths: Salt -> strength with unit, such as {"Amoxicillin": "500 mg"}.
        owner: Tenant that owns it privately, or None for the shared catalogue.
        changes: Other columns of the products table.
    """
    values = {"dosage_form": "tablet", "product_type": "otc"} | changes
    product_id = add_product(connection, name, owner=owner, **values)
    for salt, strength in strengths.items():
        number, unit = strength.split()
        connection.execute(
            "INSERT INTO product_compositions (product_id, product_type, salt_id, strength, strength_unit) "
            "VALUES (%s, %s, (SELECT salt_id FROM salts WHERE name = %s), %s, %s)",
            (product_id, values["product_type"], salt, number, unit),
        )
    return product_id


def flags_on(connection: Connection, product_id: UUID, day: str) -> dict[str, str | None]:
    """All flags of a product on a day: flag -> detail."""
    rows = connection.execute(
        "SELECT flag, detail FROM product_flags(%s, %s::date)", (product_id, day)
    ).fetchall()
    return dict(rows)


def class_on(connection: Connection, product_id: UUID, day: str) -> str:
    """The drug schedule of a product on a day."""
    schedule: str = fetch_value(connection, "SELECT regulatory_class_on(%s, %s::date)", (product_id, day))
    return schedule


def load_rules_into(admin_url: str) -> None:
    """Load the real hand-checked laws, unless this database has them already. Without laws nothing can be sold."""
    with psycopg.connect(admin_url) as admin:
        if fetch_value(admin, "SELECT count(*) FROM compliance_rules") == 0:
            load_tables(admin, read_curated(), "c" * 64)
