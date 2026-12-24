"""Suppliers, batches and the stock ledger.

Stock is stored like a bank statement. The database does not hold "40 strips in stock"; it holds every movement:
+50 received, -10 sold. The current stock is the sum. Because rows are only ever added, every number on the
shelf can be explained, and a mistake is fixed by adding a correcting row, never by editing history.
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None

# Used by every table whose history must not change. Permissions already stop the app; this also stops a
# programmer or administrator who edits a row by accident.
CREATE_FORBID_CHANGE = """
CREATE FUNCTION forbid_change() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION '% only accepts new rows; % is not allowed', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'restrict_violation', HINT = 'Add a correcting row instead.';
END
$$
"""

# The link from batches to products cannot express "a shared product or one of my own", so this function checks
# it. Without it, a tenant that guessed an ID could attach stock to another tenant's private product.
CREATE_BATCH_PRODUCT_CHECK = """
CREATE FUNCTION forbid_foreign_private_product() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM products
        WHERE product_id = NEW.product_id
          AND (owner_tenant_id IS NULL OR owner_tenant_id = NEW.tenant_id)
    ) THEN
        RAISE EXCEPTION 'product % is not available to this tenant', NEW.product_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;
    RETURN NEW;
END
$$
"""

# A transfer is two rows: -20 in one shop, +20 in another. This runs when the transaction is about to finish
# (not after each row, when the second half is still missing) and refuses a transfer that creates or loses stock.
CREATE_TRANSFER_CHECK = """
CREATE FUNCTION require_balanced_transfer() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM stock_movements
        WHERE tenant_id = NEW.tenant_id AND transfer_id = NEW.transfer_id
        GROUP BY batch_id
        HAVING sum(quantity) <> 0
    ) THEN
        RAISE EXCEPTION 'transfer % does not add up to zero', NEW.transfer_id USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END
$$
"""


def identifier(name: str, comment: str) -> sa.Column[object]:
    """A random unique ID (UUID), made by the database unless the program supplies one."""
    return sa.Column(
        name, sa.Uuid, nullable=False, server_default=sa.text("gen_random_uuid()"), comment=comment
    )


def create_suppliers_and_batches() -> None:
    """Create the suppliers, the batches they deliver, and the serial numbers of single devices."""
    op.create_table(
        "suppliers",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        identifier("supplier_id", "A distributor this tenant buys from"),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("licence_number", sa.Text, comment="Wholesale drug licence of the supplier"),
        sa.Column("gstin", sa.String(15), comment="GST registration number, 15 characters"),
        sa.PrimaryKeyConstraint("tenant_id", "supplier_id", name="suppliers_pkey"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="suppliers_tenant_fkey"),
        sa.CheckConstraint("btrim(name) <> ''", name="suppliers_name_not_blank"),
        sa.CheckConstraint("gstin ~ '^[0-9A-Z]{15}$'", name="suppliers_gstin_format"),
        comment="Distributors, one list per tenant",
    )
    op.execute(CREATE_BATCH_PRODUCT_CHECK)
    op.create_table(
        "batches",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        identifier("batch_id", "medoRa's own ID for this batch"),
        sa.Column("product_id", sa.Uuid, nullable=False),
        sa.Column("batch_number", sa.Text, nullable=False, comment="Batch number printed on the pack"),
        sa.Column("gtin", sa.String(14), comment="Barcode number seen on this batch's packs"),
        sa.Column("manufacturer_id", sa.Uuid),
        # Licences are copied here as they were on the day of delivery. If a company changes its licence later,
        # a recall or inspection still sees the number that applied to this batch.
        sa.Column("manufacturer_licence_number", sa.Text, comment="As printed on this batch"),
        sa.Column("supplier_id", sa.Uuid, nullable=False),
        sa.Column("supplier_licence_number", sa.Text, comment="Supplier's licence on the day of delivery"),
        sa.Column("manufactured_on", sa.Date),
        sa.Column("expires_on", sa.Date, comment="Last day it may be sold; empty if it cannot expire"),
        sa.Column(
            "purchase_price_paise", sa.BigInteger, nullable=False, comment="Price paid for one pack, in paise"
        ),
        sa.Column(
            "mrp_paise", sa.BigInteger, nullable=False, comment="Maximum retail price of one pack, in paise"
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("tenant_id", "batch_id", name="batches_pkey"),
        # Lets the ledger store the product next to the batch and still guarantee that the two belong together.
        sa.UniqueConstraint("tenant_id", "batch_id", "product_id", name="batches_id_product_unique"),
        sa.UniqueConstraint(
            "tenant_id", "product_id", "supplier_id", "batch_number", name="batches_number_unique"
        ),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="batches_tenant_fkey"),
        sa.ForeignKeyConstraint(["product_id"], ["products.product_id"], name="batches_product_fkey"),
        sa.ForeignKeyConstraint(
            ["manufacturer_id"], ["manufacturers.manufacturer_id"], name="batches_manufacturer_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "supplier_id"],
            ["suppliers.tenant_id", "suppliers.supplier_id"],
            name="batches_supplier_fkey",
        ),
        sa.CheckConstraint("btrim(batch_number) <> ''", name="batches_number_not_blank"),
        sa.CheckConstraint("is_valid_gtin14(gtin)", name="batches_gtin_valid"),
        sa.CheckConstraint("manufactured_on < expires_on", name="batches_made_before_expiry"),
        sa.CheckConstraint("purchase_price_paise >= 0", name="batches_purchase_price_not_negative"),
        sa.CheckConstraint("mrp_paise >= 0", name="batches_mrp_not_negative"),
        comment="One delivery batch of one product. Expiry, price and origin belong to the batch",
    )
    op.execute(
        "CREATE TRIGGER batches_product_available BEFORE INSERT OR UPDATE OF product_id, tenant_id ON batches "
        "FOR EACH ROW EXECUTE FUNCTION forbid_foreign_private_product()"
    )
    op.create_table(
        "device_units",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        identifier("device_unit_id", "One physical piece of a device"),
        sa.Column("shop_id", sa.Uuid, nullable=False),
        sa.Column("batch_id", sa.Uuid, nullable=False),
        sa.Column("product_id", sa.Uuid, nullable=False),
        sa.Column("serial_number", sa.Text, nullable=False, comment="Number printed on this one piece"),
        sa.Column("warranty_ends_on", sa.Date, comment="Filled in when it is sold; empty before that"),
        sa.PrimaryKeyConstraint("tenant_id", "device_unit_id", name="device_units_pkey"),
        sa.UniqueConstraint("tenant_id", "product_id", "serial_number", name="device_units_serial_unique"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name="device_units_shop_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "batch_id", "product_id"],
            ["batches.tenant_id", "batches.batch_id", "batches.product_id"],
            name="device_units_batch_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["product_id"], ["product_devices.product_id"], name="device_units_device_fkey"
        ),
        sa.CheckConstraint("btrim(serial_number) <> ''", name="device_units_serial_not_blank"),
        comment="Single devices with a serial number, for warranty and recalls",
    )


def create_ledger() -> None:
    """Create the stock ledger and the rules that keep it append-only and in balance."""
    op.create_table(
        "stock_movements",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        sa.Column(
            "movement_id",
            sa.BigInteger,
            sa.Identity(always=True),
            nullable=False,
            comment="Counts up by itself; the program cannot choose it",
        ),
        sa.Column("shop_id", sa.Uuid, nullable=False),
        sa.Column("product_id", sa.Uuid, nullable=False),
        sa.Column("batch_id", sa.Uuid, nullable=False),
        sa.Column("movement_type", sa.Text, nullable=False, comment="Why the stock changed"),
        sa.Column(
            "quantity",
            sa.BigInteger,
            nullable=False,
            comment="Base units: positive came in, negative went out",
        ),
        sa.Column("transfer_id", sa.Uuid, comment="Links the two halves of a move between shops"),
        sa.Column("corrects_movement_id", sa.BigInteger, comment="The earlier row that this row corrects"),
        sa.Column("reason", sa.Text, comment="Required for adjustments"),
        sa.Column("reference", sa.Text, comment="Bill or invoice this movement belongs to"),
        sa.Column("actor", sa.Text, nullable=False, comment="Who did it"),
        sa.Column(
            "idempotency_key",
            sa.Uuid,
            nullable=False,
            comment="Chosen by the till. Sending the same movement twice is then stored only once",
        ),
        sa.Column(
            "occurred_at", sa.DateTime(timezone=True), nullable=False, comment="When it happened, in UTC"
        ),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
            comment="When it reached the cloud. Later than occurred_at if the till was offline",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "movement_id", name="stock_movements_pkey"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="stock_movements_idempotency_unique"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name="stock_movements_shop_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "batch_id", "product_id"],
            ["batches.tenant_id", "batches.batch_id", "batches.product_id"],
            name="stock_movements_batch_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "corrects_movement_id"],
            ["stock_movements.tenant_id", "stock_movements.movement_id"],
            name="stock_movements_corrects_fkey",
        ),
        # Each kind of movement can only go in the direction that makes sense. "returned" goes both ways:
        # positive when a customer brings something back, negative when the store sends it back to a supplier.
        sa.CheckConstraint(
            "CASE movement_type "
            "WHEN 'received' THEN quantity > 0 "
            "WHEN 'sold' THEN quantity < 0 "
            "WHEN 'expired' THEN quantity < 0 "
            "WHEN 'returned' THEN quantity <> 0 "
            "WHEN 'adjusted' THEN quantity <> 0 "
            "WHEN 'transferred' THEN quantity <> 0 "
            "ELSE false END",
            name="stock_movements_direction",
        ),
        sa.CheckConstraint(
            "movement_type <> 'adjusted' OR (reason IS NOT NULL AND btrim(reason) <> '')",
            name="stock_movements_adjustment_needs_reason",
        ),
        sa.CheckConstraint(
            "(movement_type = 'transferred') = (transfer_id IS NOT NULL)",
            name="stock_movements_transfer_link",
        ),
        sa.CheckConstraint(
            "corrects_movement_id IS NULL OR movement_type = 'adjusted'",
            name="stock_movements_correction_is_adjustment",
        ),
        sa.CheckConstraint("btrim(actor) <> ''", name="stock_movements_actor_not_blank"),
        comment="The stock ledger: every change of stock, forever. Current stock is the sum of quantity",
    )
    # Sorted the way stock is asked for. It also contains the quantity, so PostgreSQL can add up a product's
    # stock from this index alone without opening the big table.
    op.create_index(
        "stock_movements_by_batch",
        "stock_movements",
        ["tenant_id", "shop_id", "product_id", "batch_id"],
        postgresql_include=["quantity"],
    )
    op.create_index(
        "stock_movements_by_transfer",
        "stock_movements",
        ["tenant_id", "transfer_id"],
        postgresql_where=sa.text("transfer_id IS NOT NULL"),
    )
    op.execute(CREATE_FORBID_CHANGE)
    op.execute(
        "CREATE TRIGGER stock_movements_append_only BEFORE UPDATE OR DELETE ON stock_movements "
        "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER stock_movements_no_truncate BEFORE TRUNCATE ON stock_movements "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
    )
    op.execute(CREATE_TRANSFER_CHECK)
    op.execute(
        "CREATE CONSTRAINT TRIGGER stock_movements_transfer_balanced AFTER INSERT ON stock_movements "
        "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.transfer_id IS NOT NULL) "
        "EXECUTE FUNCTION require_balanced_transfer()"
    )


def upgrade() -> None:
    """Create suppliers, batches and device units first, because the ledger points at them."""
    create_suppliers_and_batches()
    create_ledger()


def downgrade() -> None:
    """Remove everything in the opposite order. Dropping a table also drops its triggers."""
    op.drop_table("stock_movements")
    op.execute("DROP FUNCTION require_balanced_transfer()")
    op.execute("DROP FUNCTION forbid_change()")
    op.drop_table("device_units")
    op.drop_table("batches")
    op.execute("DROP FUNCTION forbid_foreign_private_product()")
    op.drop_table("suppliers")
