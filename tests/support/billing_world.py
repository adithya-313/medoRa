"""A pharmacy with stock and prices for the billing tests."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import psycopg

from cloud.billing.storage import NewBill, WantedLine
from cloud.database.connection import ActingAs, connect_as_app, tenant_transaction
from cloud.stock.ledger import record_movement
from tests.support.master_world import load_rules_into
from tests.support.store_data import NOON, OWNER, Pharmacy, add_pharmacy, add_product
from tools.testing.postgres import fetch_value

PHARMACIST = ActingAs("pharmacist")
SALE_TIME = datetime(2026, 12, 27, 6, 0, tzinfo=UTC)  # 11:30 in Kerala


@dataclasses.dataclass(frozen=True)
class BillingShop:
    """One pharmacy and both database addresses."""

    pharmacy: Pharmacy
    admin_url: str
    app_url: str

    def add_batch(
        self,
        units: int,
        expires_on: date | None = date(2028, 1, 31),
        mrp_paise: int = 10_500,
        product_id: UUID | None = None,
        **product: Any,
    ) -> tuple[UUID, UUID]:
        """Add a batch with stock, of a new product unless one is named. Returns product and batch ID."""
        with psycopg.connect(self.admin_url) as admin:
            if product_id is None:
                product_id = add_product(admin, f"Product {uuid.uuid4()}", **product)
            batch_id: UUID = fetch_value(
                admin,
                "INSERT INTO batches (tenant_id, product_id, batch_number, supplier_id, purchase_price_paise, mrp_paise, "
                "expires_on) VALUES (%s, %s, %s, %s, 1, %s, %s) RETURNING batch_id",
                (
                    self.pharmacy.tenant_id,
                    product_id,
                    uuid.uuid4().hex[:12],
                    self.pharmacy.supplier_id,
                    mrp_paise,
                    expires_on,
                ),
            )
        if units:
            movement = self.pharmacy.movement(quantity=units, product_id=product_id, batch_id=batch_id)
            with connect_as_app(self.app_url) as connection, self.work(connection):
                record_movement(connection, self.pharmacy.tenant_id, movement)
        return product_id, batch_id

    def add_many_products(self, number: int, units: int) -> list[UUID]:
        """Add many products with one batch and the same stock each. Written directly, because one by one would take minutes."""
        first, _ = self.add_batch(0)
        with psycopg.connect(self.admin_url) as admin, self.work(admin):
            products = [
                row[0]
                for row in admin.execute(
                    "INSERT INTO products (owner_tenant_id, name, product_type, category_id, hsn_code, gst_rate_basis_points, "
                    "regulatory_class, storage_class, base_unit, units_per_pack) SELECT %s, 'Race ' || n, 'otc', category_id, "
                    "'3004', 500, 'none', 'room', 'tablet', 10 FROM products, generate_series(1, %s) AS n "
                    "WHERE product_id = %s RETURNING product_id",
                    (self.pharmacy.tenant_id, number, first),
                )
            ]
            admin.execute(
                "INSERT INTO batches (tenant_id, product_id, batch_number, supplier_id, purchase_price_paise, mrp_paise) "
                "SELECT %s, product_id, 'R', %s, 1, 10500 FROM unnest(%s) AS product_id",
                (self.pharmacy.tenant_id, self.pharmacy.supplier_id, products),
            )
            admin.execute(
                "INSERT INTO stock_movements (tenant_id, shop_id, product_id, batch_id, movement_type, quantity, actor, "
                "idempotency_key, occurred_at) SELECT tenant_id, %s, product_id, batch_id, 'received', %s, 'test', "
                "gen_random_uuid(), %s FROM batches WHERE tenant_id = %s AND product_id = ANY (%s)",
                (self.pharmacy.shop_id, units, NOON, self.pharmacy.tenant_id, products),
            )
        return products

    def work(self, connection: Any, acting_as: ActingAs = OWNER, frozen_view: bool = False) -> Any:
        """A transaction in the name of a role of this pharmacy."""
        return tenant_transaction(connection, self.pharmacy.tenant_id, frozen_view, acting_as)

    def bill(self, *lines: WantedLine, payments: dict[str, int], **changes: Any) -> NewBill:
        """A sale in this shop, with some attributes changed."""
        values: dict[str, Any] = {
            "idempotency_key": uuid.uuid4(),
            "billed_at": SALE_TIME,
            "actor": "test",
        } | changes
        return NewBill(self.pharmacy.shop_id, tuple(lines), payments, **values)

    def ask(self, query: str, values: tuple[object, ...] = ()) -> Any:
        """One value, read as administrator."""
        with psycopg.connect(self.admin_url) as admin:
            return fetch_value(admin, query, values)

    def references(self, number: str) -> list[str]:
        """The stock movements of one bill as short texts, such as "sold-10"."""
        query = (
            "SELECT array_agg(movement_type || quantity ORDER BY movement_id) FROM stock_movements "
            "WHERE tenant_id = %s AND reference = %s"
        )
        return list(self.ask(query, (self.pharmacy.tenant_id, number)))

    def stock_of(self, product_id: UUID) -> int:
        """Units left in the shop."""
        query = "SELECT coalesce(sum(quantity), 0)::bigint FROM stock_movements WHERE shop_id = %s AND product_id = %s"
        return int(self.ask(query, (self.pharmacy.shop_id, product_id)))


def make_billing_shop(admin_url: str, app_url: str) -> BillingShop:
    """Create a new pharmacy; tests that count things get their own."""
    load_rules_into(admin_url)
    with psycopg.connect(admin_url) as admin:
        pharmacy = add_pharmacy(admin, f"Billing {uuid.uuid4()}", add_product(admin, "Shared"))
    return BillingShop(pharmacy, admin_url, app_url)


__all__ = ["NOON", "OWNER", "PHARMACIST", "SALE_TIME", "BillingShop", "make_billing_shop"]
