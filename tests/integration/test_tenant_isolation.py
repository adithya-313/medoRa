"""Tenant A must see zero rows of tenant B: with raw SQL here, and through the API in test_data_api.py."""

from __future__ import annotations

import uuid
from collections.abc import Generator

import psycopg
import pytest

from cloud.audit.log import append_entry
from cloud.database.connection import (
    Connection,
    UnsafeDatabaseRoleError,
    connect_as_app,
    tenant_transaction,
)
from cloud.stock.ledger import record_movement
from tests.support.store_data import OWNER, Pharmacy, add_pharmacy, add_product
from tools.testing.postgres import fetch_value

pytestmark = pytest.mark.integration

TENANT_TABLES = [
    "tenants",
    "shops",
    "suppliers",
    "batches",
    "device_units",
    "stock_movements",
    "audit_log",
    "audit_chain_heads",
    "current_stock",
]


@pytest.fixture(scope="module")
def pharmacies(migrated_url: str, app_url: str) -> tuple[Pharmacy, Pharmacy]:
    """Two pharmacies that both have rows in every table."""
    with psycopg.connect(migrated_url) as admin:
        shared = add_product(admin, "Shared product")
        pair = add_pharmacy(admin, "Asha", shared), add_pharmacy(admin, "Binu", shared)
        device = add_product(admin, "Thermometer", product_type="device")
        admin.execute("INSERT INTO product_devices VALUES (%s, 'device', true, 12)", (device,))
        for pharmacy in pair:
            batch = fetch_value(
                admin,
                "INSERT INTO batches (tenant_id, product_id, batch_number, supplier_id, purchase_price_paise, "
                "mrp_paise) VALUES (%s, %s, 'D1', %s, 1, 1) RETURNING batch_id",
                (pharmacy.tenant_id, device, pharmacy.supplier_id),
            )
            admin.execute(
                "INSERT INTO device_units (tenant_id, shop_id, batch_id, product_id, serial_number) "
                "VALUES (%s, %s, %s, %s, 'S1')",
                (pharmacy.tenant_id, pharmacy.shop_id, batch, device),
            )
    with connect_as_app(app_url) as connection:
        for pharmacy in pair:
            with tenant_transaction(connection, pharmacy.tenant_id, acting_as=OWNER):
                record_movement(connection, pharmacy.tenant_id, pharmacy.movement())
    return pair


@pytest.fixture
def app(app_url: str) -> Generator[Connection, None, None]:
    """A connection with the API's low-privilege login."""
    with connect_as_app(app_url) as connection:
        yield connection


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_raw_sql_shows_only_own_rows(
    app: Connection, pharmacies: tuple[Pharmacy, Pharmacy], table: str
) -> None:
    """A query without any WHERE finds own rows and nothing else, even when asking for the other tenant."""
    own, other = pharmacies
    with tenant_transaction(app, own.tenant_id, acting_as=OWNER):
        rows = app.execute(f"SELECT DISTINCT tenant_id FROM {table}").fetchall()
        assert rows == [(own.tenant_id,)]
        asked = fetch_value(app, f"SELECT count(*) FROM {table} WHERE tenant_id = %s", (other.tenant_id,))
        assert asked == 0


@pytest.mark.parametrize("table", TENANT_TABLES)
def test_without_a_tenant_nothing_is_visible(app: Connection, pharmacies: object, table: str) -> None:
    """Forgetting to set the tenant shows no rows at all. In v1 the same mistake showed everything."""
    assert fetch_value(app, f"SELECT count(*) FROM {table}") == 0


def test_the_tenant_is_forgotten_after_the_transaction(
    app: Connection, pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """A connection that is used again for the next customer does not carry the previous tenant with it."""
    with tenant_transaction(app, pharmacies[0].tenant_id, acting_as=OWNER):
        assert fetch_value(app, "SELECT count(*) FROM shops") == 2
    assert fetch_value(app, "SELECT count(*) FROM shops") == 0


def test_private_products_are_private(app: Connection, pharmacies: tuple[Pharmacy, Pharmacy]) -> None:
    """Shared products are visible to both tenants, private ones only to their owner."""
    own, other = pharmacies
    with tenant_transaction(app, own.tenant_id, acting_as=OWNER):
        rows = app.execute("SELECT product_id FROM products").fetchall()
    visible = {row[0] for row in rows}
    assert {own.shared_product_id, own.private_product_id} <= visible
    assert other.private_product_id not in visible


def test_writing_for_another_tenant_is_refused(
    app: Connection, pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """Isolation also covers writing: a row with the other tenant's ID is refused."""
    own, other = pharmacies
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
        with tenant_transaction(app, own.tenant_id, acting_as=OWNER):
            record_movement(app, other.tenant_id, other.movement())


def test_own_rows_cannot_point_at_another_tenants_things(
    app: Connection, pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """Knowing the ID of a foreign shop, batch or private product does not help."""
    own, other = pharmacies
    movements = [own.movement(shop_id=other.shop_id), own.movement(batch_id=other.shared_batch_id)]
    for movement in movements:
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            with tenant_transaction(app, own.tenant_id, acting_as=OWNER):
                record_movement(app, own.tenant_id, movement)
    with pytest.raises(psycopg.errors.ForeignKeyViolation, match="not available to this tenant"):
        with tenant_transaction(app, own.tenant_id, acting_as=OWNER):
            app.execute(
                "INSERT INTO batches (tenant_id, product_id, batch_number, supplier_id, purchase_price_paise, "
                "mrp_paise) VALUES (%s, %s, 'X', %s, 1, 1)",
                (own.tenant_id, other.private_product_id, own.supplier_id),
            )


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE stock_movements SET quantity = 1",
        "DELETE FROM stock_movements",
        "UPDATE audit_log SET actor = 'x'",
        "DELETE FROM audit_log",
        "UPDATE audit_chain_heads SET sequence = 0",
        "INSERT INTO audit_chain_heads VALUES (gen_random_uuid(), 1, '')",
        "UPDATE products SET owner_tenant_id = NULL",
        "SET ROLE postgres",
    ],
)
def test_the_app_has_no_permission_to_change_history(
    app: Connection, pharmacies: tuple[Pharmacy, Pharmacy], statement: str
) -> None:
    """The API's own login cannot edit the ledger, the audit log or shared data, nor get more rights."""
    with pytest.raises((psycopg.errors.InsufficientPrivilege, psycopg.errors.InvalidParameterValue)):
        with tenant_transaction(app, pharmacies[0].tenant_id, acting_as=OWNER):
            app.execute(statement)


def test_an_audit_entry_cannot_be_added_without_a_tenant(app: Connection) -> None:
    """The function that adds entries refuses to work when it does not know whose history it is."""
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="no tenant is set"):
        append_entry(app, "x", "x", "x", "x", {})


def test_the_api_refuses_an_account_that_ignores_isolation(migrated_url: str) -> None:
    """A superuser would see every tenant's rows, so connecting as one is an error."""
    with pytest.raises(UnsafeDatabaseRoleError):
        connect_as_app(migrated_url)


def test_a_table_owner_who_is_not_superuser_is_isolated_too(
    migrated_url: str, pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """FORCE ROW LEVEL SECURITY: even the owner of a table sees only the chosen tenant's rows."""
    owner = f"owner_{uuid.uuid4().hex}"
    with psycopg.connect(migrated_url) as admin:
        admin.execute(f"CREATE ROLE {owner}")
        admin.execute(f"GRANT CREATE, USAGE ON SCHEMA public TO {owner}")
        admin.execute(f"ALTER TABLE shops OWNER TO {owner}")
        admin.execute(f"SET LOCAL ROLE {owner}")
        assert fetch_value(admin, "SELECT count(*) FROM shops") == 0
        admin.rollback()
