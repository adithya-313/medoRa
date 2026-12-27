"""Load a synthetic dataset into a migrated database.

    python -m data.synthetic.loader postgresql://user:password@host/medora

Needs an administrator account, because it fills the shared catalogue and several tenants. The movements are
copied in bulk instead of one by one, which is about a hundred times faster; the ledger's rules are checked all
the same. Movements that a manager would want to see later (everything except deliveries and sales) also get an
entry in the audit log.
"""

from __future__ import annotations

import sys
from collections.abc import Iterable
from datetime import datetime, time, timedelta, timezone
from uuid import UUID, uuid5

import psycopg

from cloud.audit.log import append_entry
from cloud.database.connection import Connection, tenant_transaction
from cloud.stock.ledger import MOVEMENT_COLUMNS, NewMovement
from data.synthetic.catalogue import PRODUCTS, DemoProduct, demo_gtin
from data.synthetic.generator import INDIA_OFFSET, NAMESPACE, Dataset, SyntheticConfig, generate, product_id

MANUFACTURER_LICENCE = "KL-DEMO-MFG-001"
SUPPLIER_LICENCE = "KL-DEMO-WHL-001"
# The document of all made-up products and salts. It says honestly that they are made up.
DOCUMENT = "synthetic-data"
ROUTINE_MOVEMENTS = ("received", "sold")
AUDIT_ENTRIES_PER_TRANSACTION = 500


def demo_id(name: str) -> UUID:
    """The fixed ID of anything else in the demo data, such as a category."""
    return uuid5(NAMESPACE, name)


def copy_rows(connection: Connection, table: str, columns: str, rows: Iterable[tuple[object, ...]]) -> None:
    """Send many rows to one table with PostgreSQL's bulk command COPY."""
    with connection.cursor() as cursor:
        with cursor.copy(f"COPY {table} ({columns}) FROM STDIN") as copy:
            for row in rows:
                copy.write_row(row)


def load_document(connection: Connection) -> None:
    """Add the licence entry and the document for the made-up catalogue."""
    page = "https://github.com/adithya-313/medoRa"
    copy_rows(
        connection,
        "catalogue_sources",
        "source_key, title, publisher, terms, terms_url, may_load, may_redistribute, legal_review",
        [
            (
                "synthetic",
                "Made-up demo data",
                "medoRa",
                "Not real, for tests only",
                page,
                True,
                True,
                "not_needed",
            )
        ],
    )
    first_day = "2026-01-01"
    copy_rows(
        connection,
        "source_documents",
        "document_key, source_key, source_url, notification_or_edition, published_on, effective_date, retrieved_at, "
        "is_official_copy",
        [
            (
                DOCUMENT,
                "synthetic",
                page,
                "data/synthetic",
                first_day,
                first_day,
                f"{first_day}T00:00:00Z",
                True,
            )
        ],
    )


def load_reference_lists(connection: Connection) -> None:
    """Fill categories, the manufacturer and the salts."""
    load_document(connection)
    top_names = sorted({product.category[0] for product in PRODUCTS})
    copy_rows(
        connection,
        "categories",
        "category_id, name",
        [(demo_id(f"category {name}"), name) for name in top_names],
    )
    sub_categories = sorted({product.category for product in PRODUCTS})
    copy_rows(
        connection,
        "categories",
        "category_id, parent_id, name",
        [
            (demo_id(f"category {top}/{name}"), demo_id(f"category {top}"), name)
            for top, name in sub_categories
        ],
    )
    copy_rows(
        connection,
        "manufacturers",
        "manufacturer_id, name, licence_number",
        [(demo_id("manufacturer"), "Malabar Demo Works", MANUFACTURER_LICENCE)],
    )
    salt_names = sorted({salt.name for product in PRODUCTS for salt in product.salts})
    copy_rows(
        connection,
        "salts",
        "salt_id, name, document_key",
        [(demo_id(f"salt {name}"), name, DOCUMENT) for name in salt_names],
    )


def product_row(number: int, product: DemoProduct) -> tuple[object, ...]:
    """Turn a demo product into a row of the products table."""
    return (
        product_id(product),
        product.name,
        product.product_type,
        demo_id(f"category {product.category[0]}/{product.category[1]}"),
        demo_id("manufacturer"),
        demo_gtin(number),
        product.hsn_code,
        product.gst_rate_basis_points,
        product.regulatory_class,
        product.storage_class,
        product.base_unit,
        product.units_per_pack,
        product.minimum_age_years,
        product.is_discreet,
        DOCUMENT,
    )


def load_products(connection: Connection) -> None:
    """Fill the shared catalogue: products, their salts, and the extra facts about devices."""
    copy_rows(
        connection,
        "products",
        "product_id, name, product_type, category_id, manufacturer_id, gtin, hsn_code, gst_rate_basis_points, "
        "regulatory_class, storage_class, base_unit, units_per_pack, minimum_age_years, is_discreet, document_key",
        [product_row(number, product) for number, product in enumerate(PRODUCTS)],
    )
    compositions: list[tuple[object, ...]] = []
    devices: list[tuple[object, ...]] = []
    for product in PRODUCTS:
        for salt in product.salts:
            salt_values = (
                demo_id(f"salt {salt.name}"),
                salt.strength,
                salt.unit,
                salt.per_amount,
                salt.per_unit,
            )
            compositions.append((product_id(product), product.product_type, *salt_values))
        if product.warranty_months is not None:
            devices.append((product_id(product), product.product_type, True, product.warranty_months))
    copy_rows(
        connection,
        "product_compositions",
        "product_id, product_type, salt_id, strength, strength_unit, per_amount, per_unit",
        compositions,
    )
    copy_rows(
        connection, "product_devices", "product_id, product_type, has_serial_number, warranty_months", devices
    )


def load_stores(connection: Connection, dataset: Dataset) -> None:
    """Create tenants, shops, one supplier per tenant, and all batches."""
    tenant_ids = list(dict.fromkeys(shop.tenant_id for shop in dataset.shops))
    copy_rows(
        connection,
        "tenants",
        "tenant_id, name",
        [(tenant_id, f"Demo Pharmacy {number}") for number, tenant_id in enumerate(tenant_ids, start=1)],
    )
    copy_rows(
        connection,
        "shops",
        "tenant_id, shop_id, name, drug_licence_number",
        [(shop.tenant_id, shop.shop_id, shop.name, "KL-DEMO-RTL") for shop in dataset.shops],
    )
    copy_rows(
        connection,
        "suppliers",
        "tenant_id, supplier_id, name, licence_number",
        [
            (tenant_id, demo_id(f"supplier {tenant_id}"), "Demo Distributor", SUPPLIER_LICENCE)
            for tenant_id in tenant_ids
        ],
    )
    gtins = {product.key: demo_gtin(number) for number, product in enumerate(PRODUCTS)}
    rows: list[tuple[object, ...]] = []
    for batch in dataset.batches:
        rows.append(
            (
                batch.tenant_id,
                batch.batch_id,
                product_id(batch.product),
                batch.batch_number,
                gtins[batch.product.key],
                demo_id("manufacturer"),
                MANUFACTURER_LICENCE,
                demo_id(f"supplier {batch.tenant_id}"),
                SUPPLIER_LICENCE,
                batch.manufactured_on,
                batch.expires_on,
                batch.purchase_price_paise,
                batch.product.mrp_paise,
            )
        )
    copy_rows(
        connection,
        "batches",
        "tenant_id, batch_id, product_id, batch_number, gtin, manufacturer_id, manufacturer_licence_number, "
        "supplier_id, supplier_licence_number, manufactured_on, expires_on, purchase_price_paise, mrp_paise",
        rows,
    )


def load_duty_shifts(connection: Connection, dataset: Dataset) -> None:
    """Put one made-up pharmacist per shop on duty on every day with movements.

    The database refuses to store the sale of a controlled drug (such as cefixime, Schedule H1) without a pharmacist on
    duty at that moment. The shop is open from 8:00 to 21:00, so a shift from 7:30 to 21:15 covers every sale.
    """
    shifts: dict[tuple[UUID, object], tuple[object, ...]] = {}
    people: dict[UUID, tuple[UUID, str]] = {}
    for tenant_id, movement in dataset.movements:
        shop_id = movement.shop_id
        if shop_id not in people:
            people[shop_id] = (demo_id(f"pharmacist {shop_id}"), f"Demo Pharmacist {len(people) + 1}")
        person_id, name = people[shop_id]
        day = movement.occurred_at.astimezone(timezone(INDIA_OFFSET)).date()
        midnight = datetime.combine(day, time(), timezone(INDIA_OFFSET))
        starts, ends = midnight + timedelta(hours=7, minutes=30), midnight + timedelta(hours=21, minutes=15)
        council_number = f"KL-DEMO-{person_id.hex[:8].upper()}"
        shifts[(shop_id, day)] = (tenant_id, shop_id, person_id, name, council_number, starts, ends)
    copy_rows(connection, "people", "person_id, display_name", people.values())
    copy_rows(
        connection,
        "duty_shifts",
        "tenant_id, shop_id, person_id, pharmacist_name, council_number, started_at, ended_at",
        shifts.values(),
    )


def device_unit_rows(dataset: Dataset) -> list[tuple[object, ...]]:
    """Give every delivered device a serial number.

    The warranty date stays empty: it is set when a device is sold to a customer, and billing comes in Phase 3.
    """
    batches_by_id = {batch.batch_id: batch for batch in dataset.batches}
    rows: list[tuple[object, ...]] = []
    for tenant_id, movement in dataset.movements:
        batch = batches_by_id[movement.batch_id]
        if movement.movement_type != "received" or batch.product.warranty_months is None:
            continue
        for number in range(1, movement.quantity + 1):
            serial_number = f"SN-{batch.batch_number}-{number:04d}"
            unit_id = demo_id(f"device {serial_number}")
            product = movement.product_id
            rows.append((tenant_id, unit_id, movement.shop_id, batch.batch_id, product, serial_number))
    return rows


def movement_row(tenant_id: UUID, movement: NewMovement) -> tuple[object, ...]:
    """Turn a movement into a row. The values are in the order of MOVEMENT_COLUMNS."""
    return (tenant_id, *(getattr(movement, column) for column in MOVEMENT_COLUMNS.split(", ")))


def load_audit_entries(connection: Connection, dataset: Dataset) -> int:
    """Add an audit entry for every movement that is not routine, and return how many were added.

    They are saved in groups. Every entry changes the row that holds the end of the chain, and PostgreSQL can only
    clean up old versions of a row after the transaction; one huge transaction would become slower and slower.
    """
    by_tenant: dict[UUID, list[NewMovement]] = {}
    for tenant_id, movement in dataset.movements:
        if movement.movement_type not in ROUTINE_MOVEMENTS:
            by_tenant.setdefault(tenant_id, []).append(movement)
    added = 0
    for tenant_id, movements in by_tenant.items():
        for start in range(0, len(movements), AUDIT_ENTRIES_PER_TRANSACTION):
            with tenant_transaction(connection, tenant_id):
                for movement in movements[start : start + AUDIT_ENTRIES_PER_TRANSACTION]:
                    details = {"batch_id": str(movement.batch_id), "quantity": movement.quantity}
                    action = f"stock.{movement.movement_type}"
                    key = str(movement.idempotency_key)
                    append_entry(connection, movement.actor, action, "stock_movement", key, details)
                    added += 1
    return added


def load(connection: Connection, dataset: Dataset) -> int:
    """Load a dataset into an empty, migrated database.

    Args:
        connection: Administrator connection with autocommit switched on.
        dataset: The simulated stores.

    Returns:
        The number of audit entries that were added.
    """
    with connection.transaction():
        load_reference_lists(connection)
        load_products(connection)
        load_stores(connection, dataset)
        load_duty_shifts(connection, dataset)
        copy_rows(
            connection,
            "device_units",
            "tenant_id, device_unit_id, shop_id, batch_id, product_id, serial_number",
            device_unit_rows(dataset),
        )
        # The generator makes up a year of stock movements but no bills. Since Phase 6 the ledger refuses the sale of a prescription
        # medicine without a bill, so this one check is off for the made-up history. ALTER TABLE belongs to the transaction: whatever
        # happens, no other connection ever sees the check switched off.
        connection.execute("ALTER TABLE stock_movements DISABLE TRIGGER stock_movements_need_bill")
        copy_rows(
            connection,
            "stock_movements",
            f"tenant_id, {MOVEMENT_COLUMNS}",
            (movement_row(tenant_id, movement) for tenant_id, movement in dataset.movements),
        )
        # The checks that wait for the end (transfers must balance) run now, because a table with waiting checks cannot be altered.
        connection.execute("SET CONSTRAINTS ALL IMMEDIATE")
        connection.execute("ALTER TABLE stock_movements ENABLE TRIGGER stock_movements_need_bill")
    # Tells PostgreSQL how much data there is now, so that it plans the following queries well.
    connection.execute("ANALYZE")
    return load_audit_entries(connection, dataset)


def main(arguments: list[str]) -> int:
    """Generate the standard dataset and load it. Returns 0, or 2 for a wrong command line."""
    if len(arguments) != 1:
        print("Usage: python -m data.synthetic.loader postgresql://user:password@host/medora")
        return 2
    dataset = generate(SyntheticConfig())
    with psycopg.connect(arguments[0], autocommit=True) as connection:
        audit_entries = load(connection, dataset)
    print(
        f"{len(dataset.movements)} movements, {len(dataset.batches)} batches, {audit_entries} audit entries"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
