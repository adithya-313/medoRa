"""Small made-up pharmacies for the integration tests."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, datetime
from uuid import UUID

from cloud.database.connection import ActingAs, Connection
from cloud.stock.ledger import NewMovement
from tools.testing.postgres import fetch_value

# The ledger, audit and isolation tests are not about roles, so they act as the role that may do everything there.
OWNER = ActingAs("owner")
NOON = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)


@dataclasses.dataclass(frozen=True)
class Pharmacy:
    """One tenant with two shops, one supplier, a private product, and one batch each of two products."""

    tenant_id: UUID
    shop_id: UUID
    other_shop_id: UUID
    supplier_id: UUID
    shared_product_id: UUID
    private_product_id: UUID
    shared_batch_id: UUID
    private_batch_id: UUID

    def movement(
        self, movement_type: str = "received", quantity: int = 100, **changes: object
    ) -> NewMovement:
        """Build a valid movement of the shared product, with some attributes changed."""
        movement = NewMovement(
            shop_id=self.shop_id,
            product_id=self.shared_product_id,
            batch_id=self.shared_batch_id,
            movement_type=movement_type,
            quantity=quantity,
            actor="test",
            occurred_at=NOON,
            idempotency_key=uuid.uuid4(),
        )
        return dataclasses.replace(movement, **changes)  # type: ignore[arg-type]


def add_test_document(connection: Connection) -> str:
    """Add the document that made-up shared products and salts point at. Calling it again changes nothing."""
    connection.execute(
        "INSERT INTO catalogue_sources (source_key, title, publisher, terms, terms_url, may_load, may_redistribute, "
        "legal_review) VALUES ('test', 'Test data', 'medoRa', 'Made up', 'https://example.org', true, true, 'not_needed') "
        "ON CONFLICT DO NOTHING"
    )
    connection.execute(
        "INSERT INTO source_documents (document_key, source_key, source_url, notification_or_edition, published_on, "
        "effective_date, retrieved_at, is_official_copy) VALUES ('test', 'test', 'https://example.org', 'Test', "
        "'2026-01-01', '2026-01-01', '2026-01-01T00:00:00Z', true) ON CONFLICT DO NOTHING"
    )
    return "test"


def add_product(connection: Connection, name: str, owner: UUID | None = None, **changes: object) -> UUID:
    """Add a simple over-the-counter product as administrator, with some columns changed; return its ID.

    Args:
        connection: Administrator connection.
        name: Name of the product.
        owner: Tenant that owns it privately, or None for the shared catalogue.
        changes: Column names with other values than the usual ones.
    """
    values: dict[str, object] = {
        "owner_tenant_id": owner,
        "name": name,
        "product_type": "otc",
        "category_id": fetch_value(
            connection,
            "INSERT INTO categories (name) VALUES (%s) RETURNING category_id",
            (f"{uuid.uuid4()}",),
        ),
        "hsn_code": "3004",
        "gst_rate_basis_points": 500,
        "regulatory_class": "none",
        "storage_class": "room",
        "base_unit": "tablet",
        "units_per_pack": 10,
        # A pharmacy's own product needs no document; a shared one is refused without it (migration 0010).
        "document_key": add_test_document(connection) if owner is None else None,
    }
    values |= changes
    columns = ", ".join(values)
    placeholders = ", ".join(["%s"] * len(values))
    query = f"INSERT INTO products ({columns}) VALUES ({placeholders}) RETURNING product_id"
    product_id: UUID = fetch_value(connection, query, tuple(values.values()))
    return product_id


def add_pharmacy(connection: Connection, name: str, shared_product_id: UUID) -> Pharmacy:
    """Create one complete tenant as administrator."""
    tenant_id = fetch_value(connection, "INSERT INTO tenants (name) VALUES (%s) RETURNING tenant_id", (name,))
    shops: list[UUID] = []
    for shop_name in ("Main", "Branch"):
        query = "INSERT INTO shops (tenant_id, name) VALUES (%s, %s) RETURNING shop_id"
        shops.append(fetch_value(connection, query, (tenant_id, shop_name)))
    supplier_id = fetch_value(
        connection,
        "INSERT INTO suppliers (tenant_id, name) VALUES (%s, 'Supplier') RETURNING supplier_id",
        (tenant_id,),
    )
    private_product_id = add_product(connection, f"{name} private product", owner=tenant_id)
    batches: list[UUID] = []
    for product_id in (shared_product_id, private_product_id):
        query = (
            "INSERT INTO batches (tenant_id, product_id, batch_number, supplier_id, purchase_price_paise, mrp_paise) "
            "VALUES (%s, %s, 'B1', %s, 1000, 1500) RETURNING batch_id"
        )
        batches.append(fetch_value(connection, query, (tenant_id, product_id, supplier_id)))
    return Pharmacy(
        tenant_id=tenant_id,
        shop_id=shops[0],
        other_shop_id=shops[1],
        supplier_id=supplier_id,
        shared_product_id=shared_product_id,
        private_product_id=private_product_id,
        shared_batch_id=batches[0],
        private_batch_id=batches[1],
    )
