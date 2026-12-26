"""Tenants, shops and the full-store product catalogue.

A tenant is one pharmacy business; it owns one or more shops. The catalogue describes what can be sold: not
only medicines, but everything on a Kerala medical store's shelves.

The catalogue is shared. The facts about a product (name, GST, who makes it) are the same for every store, so
they are stored once, with an empty owner_tenant_id. A store can also add its own private products, which carry
its tenant_id and are invisible to everyone else.
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

PRODUCT_TYPES = "'rx', 'otc', 'wellness', 'personal_care', 'sexual_wellness', 'device', 'ayush', 'cold_chain'"
MEDICINE_TYPES = "'rx', 'otc', 'ayush', 'cold_chain'"

# The GTIN is the number under the barcode. Its last digit is calculated from the others, so a mistyped or
# misread number can be recognised. From the right, the digits before the check digit are multiplied by
# 3, 1, 3, 1, ... and added up; the check digit rounds that sum up to the next multiple of 10.
CREATE_GTIN_CHECK = """
CREATE FUNCTION is_valid_gtin14(gtin text) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
AS $$
    SELECT CASE
        WHEN gtin !~ '^[0-9]{14}$' THEN false
        ELSE (
            SELECT sum(substr(gtin, position, 1)::int * CASE WHEN position % 2 = 1 THEN 3 ELSE 1 END) % 10 = 0
            FROM generate_series(1, 14) AS position
        )
    END
$$
"""

# Walks from the new parent up to the root. Meeting the category itself on the way means a loop, and a loop
# would make every program that walks the tree run forever.
CREATE_CATEGORY_LOOP_CHECK = """
CREATE FUNCTION forbid_category_loop() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF EXISTS (
        WITH RECURSIVE ancestors AS (
            SELECT NEW.parent_id AS category_id
            UNION
            SELECT categories.parent_id
            FROM categories
            JOIN ancestors ON categories.category_id = ancestors.category_id
        )
        SELECT 1 FROM ancestors WHERE category_id = NEW.category_id
    ) THEN
        RAISE EXCEPTION 'category % cannot be placed under itself', NEW.name USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$
"""


def identifier(name: str, comment: str) -> sa.Column[object]:
    """A random unique ID (UUID), made by the database unless the program supplies one.

    Random IDs let a counter computer create records while offline without two computers picking the same one.
    """
    return sa.Column(
        name, sa.Uuid, nullable=False, server_default=sa.text("gen_random_uuid()"), comment=comment
    )


def created_at() -> sa.Column[object]:
    """When the row was added, stored in UTC."""
    return sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def create_tenant_tables() -> None:
    """Create tenants and shops."""
    op.create_table(
        "tenants",
        identifier("tenant_id", "The pharmacy business"),
        sa.Column("name", sa.Text, nullable=False),
        created_at(),
        sa.PrimaryKeyConstraint("tenant_id", name="tenants_pkey"),
        sa.CheckConstraint("btrim(name) <> ''", name="tenants_name_not_blank"),
        comment="One row per pharmacy business. Every private row in the database belongs to one tenant",
    )
    op.create_table(
        "shops",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        identifier("shop_id", "One physical store"),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("drug_licence_number", sa.Text, comment="Retail drug licence of this store"),
        sa.Column("gstin", sa.String(15), comment="GST registration number, 15 characters"),
        created_at(),
        # The key contains the tenant. Tables that point at a shop must name the tenant as well, so the database
        # itself refuses a row of tenant A that points at a shop of tenant B.
        sa.PrimaryKeyConstraint("tenant_id", "shop_id", name="shops_pkey"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="shops_tenant_fkey"),
        sa.CheckConstraint("btrim(name) <> ''", name="shops_name_not_blank"),
        sa.CheckConstraint("gstin ~ '^[0-9A-Z]{15}$'", name="shops_gstin_format"),
        comment="Stores of a tenant. Stock is counted per shop",
    )


def create_reference_tables() -> None:
    """Create the shared lists that products refer to: categories, manufacturers and salts."""
    op.execute(CREATE_CATEGORY_LOOP_CHECK)
    op.create_table(
        "categories",
        identifier("category_id", "One node of the category tree"),
        sa.Column("parent_id", sa.Uuid, comment="The category above this one; empty for a top category"),
        sa.Column("name", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("category_id", name="categories_pkey"),
        sa.ForeignKeyConstraint(["parent_id"], ["categories.category_id"], name="categories_parent_fkey"),
        # NULLS NOT DISTINCT: also stops two top categories (parent empty) from having the same name.
        sa.UniqueConstraint(
            "parent_id", "name", name="categories_name_unique", postgresql_nulls_not_distinct=True
        ),
        sa.CheckConstraint("btrim(name) <> ''", name="categories_name_not_blank"),
        comment="Category tree, for example Medicines > Fever and pain",
    )
    op.execute(
        "CREATE TRIGGER categories_no_loop BEFORE INSERT OR UPDATE OF parent_id ON categories "
        "FOR EACH ROW EXECUTE FUNCTION forbid_category_loop()"
    )
    op.create_table(
        "manufacturers",
        identifier("manufacturer_id", "The company that makes the product"),
        sa.Column("name", sa.Text, nullable=False),
        sa.Column("licence_number", sa.Text, comment="Manufacturing licence printed on medicine packs"),
        sa.PrimaryKeyConstraint("manufacturer_id", name="manufacturers_pkey"),
        sa.UniqueConstraint("name", name="manufacturers_name_unique"),
        sa.CheckConstraint("btrim(name) <> ''", name="manufacturers_name_not_blank"),
        comment="Companies that make products",
    )
    op.create_table(
        "salts",
        identifier("salt_id", "One active ingredient"),
        sa.Column("name", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("salt_id", name="salts_pkey"),
        sa.UniqueConstraint("name", name="salts_name_unique"),
        sa.CheckConstraint("btrim(name) <> ''", name="salts_name_not_blank"),
        comment="Active ingredients (called salts in Indian pharmacies), for example Paracetamol",
    )


def create_products() -> None:
    """Create the products table with the rules every product must follow."""
    op.execute(CREATE_GTIN_CHECK)
    op.create_table(
        "products",
        identifier("product_id", "One sellable product in one pack size"),
        sa.Column(
            "owner_tenant_id", sa.Uuid, comment="Empty: shared catalogue. Filled: private to that tenant"
        ),
        sa.Column("name", sa.Text, nullable=False, comment="Name as printed on the pack"),
        sa.Column("product_type", sa.Text, nullable=False, comment="Which part of the store it belongs to"),
        sa.Column("category_id", sa.Uuid, nullable=False),
        sa.Column("manufacturer_id", sa.Uuid),
        sa.Column("gtin", sa.String(14), comment="Barcode number (GS1 GTIN), padded to 14 digits with zeros"),
        sa.Column("hsn_code", sa.String(8), nullable=False, comment="Tax classification: 4, 6 or 8 digits"),
        sa.Column(
            "gst_rate_basis_points",
            sa.Integer,
            nullable=False,
            comment="GST in hundredths of a percent: 500 means 5%. Whole numbers avoid rounding errors",
        ),
        sa.Column(
            "regulatory_class",
            sa.Text,
            nullable=False,
            comment="Drug schedule that decides how it may be sold",
        ),
        sa.Column("storage_class", sa.Text, nullable=False, comment="room, cool, refrigerated or frozen"),
        sa.Column("base_unit", sa.Text, nullable=False, comment="What stock counts: tablet, ml, piece, ..."),
        sa.Column("units_per_pack", sa.Integer, nullable=False, comment="Base units in one pack, such as 10"),
        sa.Column("minimum_age_years", sa.SmallInteger, comment="Youngest customer allowed; empty: no limit"),
        sa.Column(
            "is_discreet",
            sa.Boolean,
            nullable=False,
            server_default=sa.false(),
            comment="True: show a neutral name on customer screens, messages and parcels",
        ),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        created_at(),
        sa.PrimaryKeyConstraint("product_id", name="products_pkey"),
        # Looks redundant, but lets the composition and device tables below point at "a product of this type".
        sa.UniqueConstraint("product_id", "product_type", name="products_id_type_unique"),
        sa.ForeignKeyConstraint(["owner_tenant_id"], ["tenants.tenant_id"], name="products_owner_fkey"),
        sa.ForeignKeyConstraint(["category_id"], ["categories.category_id"], name="products_category_fkey"),
        sa.ForeignKeyConstraint(
            ["manufacturer_id"], ["manufacturers.manufacturer_id"], name="products_manufacturer_fkey"
        ),
        sa.CheckConstraint("btrim(name) <> ''", name="products_name_not_blank"),
        sa.CheckConstraint(f"product_type IN ({PRODUCT_TYPES})", name="products_type_known"),
        sa.CheckConstraint("is_valid_gtin14(gtin)", name="products_gtin_valid"),
        sa.CheckConstraint("hsn_code ~ '^([0-9]{4}|[0-9]{6}|[0-9]{8})$'", name="products_hsn_format"),
        sa.CheckConstraint("gst_rate_basis_points BETWEEN 0 AND 10000", name="products_gst_range"),
        sa.CheckConstraint(
            "regulatory_class IN ('none', 'schedule_g', 'schedule_h', 'schedule_h1', 'schedule_x')",
            name="products_regulatory_class_known",
        ),
        # A prescription product without a prescription schedule would be sold without asking for one.
        sa.CheckConstraint(
            "product_type <> 'rx' OR regulatory_class IN ('schedule_h', 'schedule_h1', 'schedule_x')",
            name="products_rx_needs_schedule",
        ),
        sa.CheckConstraint(
            "storage_class IN ('room', 'cool', 'refrigerated', 'frozen')", name="products_storage_known"
        ),
        sa.CheckConstraint(
            "product_type <> 'cold_chain' OR storage_class IN ('refrigerated', 'frozen')",
            name="products_cold_chain_needs_cold",
        ),
        sa.CheckConstraint("btrim(base_unit) <> ''", name="products_base_unit_not_blank"),
        sa.CheckConstraint("units_per_pack > 0", name="products_units_positive"),
        sa.CheckConstraint("minimum_age_years BETWEEN 1 AND 120", name="products_age_range"),
        comment="Everything a store can sell, with its tax, legal and storage rules",
    )
    # A barcode may appear once in the shared catalogue and once per tenant in its private products.
    op.create_index(
        "products_gtin_unique",
        "products",
        ["gtin", "owner_tenant_id"],
        unique=True,
        postgresql_where=sa.text("gtin IS NOT NULL"),
        postgresql_nulls_not_distinct=True,
    )


def create_product_details() -> None:
    """Create the tables that hold facts only some product types have."""
    op.create_table(
        "product_compositions",
        sa.Column("product_id", sa.Uuid, nullable=False),
        sa.Column("product_type", sa.Text, nullable=False),
        sa.Column("salt_id", sa.Uuid, nullable=False),
        sa.Column("strength", sa.Numeric(12, 4), nullable=False, comment="Amount of the salt, such as 250"),
        sa.Column("strength_unit", sa.Text, nullable=False, comment="mg, mcg, g, ml, IU or percent"),
        sa.Column(
            "per_amount", sa.Numeric(12, 4), comment="For liquids: 5 in '250 mg per 5 ml'. Empty: per unit"
        ),
        sa.Column("per_unit", sa.Text, comment="For liquids: ml in '250 mg per 5 ml'"),
        sa.PrimaryKeyConstraint("product_id", "salt_id", name="product_compositions_pkey"),
        # Together, the next two rules mean: only medicines can have a composition. The type stored here must be
        # the product's real type, and it must be a medicine type.
        sa.ForeignKeyConstraint(
            ["product_id", "product_type"],
            ["products.product_id", "products.product_type"],
            name="product_compositions_product_fkey",
        ),
        sa.CheckConstraint(f"product_type IN ({MEDICINE_TYPES})", name="product_compositions_medicine_only"),
        sa.ForeignKeyConstraint(["salt_id"], ["salts.salt_id"], name="product_compositions_salt_fkey"),
        sa.CheckConstraint("strength > 0", name="product_compositions_strength_positive"),
        sa.CheckConstraint(
            "strength_unit IN ('mg', 'mcg', 'g', 'ml', 'IU', 'percent')",
            name="product_compositions_unit_known",
        ),
        sa.CheckConstraint(
            "(per_amount IS NULL) = (per_unit IS NULL)", name="product_compositions_per_both_or_none"
        ),
        sa.CheckConstraint("per_amount > 0", name="product_compositions_per_positive"),
        comment="Which salts a medicine contains, and how much of each",
    )
    op.create_table(
        "product_devices",
        sa.Column("product_id", sa.Uuid, nullable=False),
        sa.Column("product_type", sa.Text, nullable=False),
        sa.Column(
            "has_serial_number", sa.Boolean, nullable=False, comment="True: each piece has its own number"
        ),
        sa.Column("warranty_months", sa.SmallInteger, nullable=False, comment="0 means no warranty"),
        sa.PrimaryKeyConstraint("product_id", name="product_devices_pkey"),
        sa.ForeignKeyConstraint(
            ["product_id", "product_type"],
            ["products.product_id", "products.product_type"],
            name="product_devices_product_fkey",
        ),
        sa.CheckConstraint("product_type = 'device'", name="product_devices_device_only"),
        sa.CheckConstraint("warranty_months BETWEEN 0 AND 240", name="product_devices_warranty_range"),
        comment="Extra facts about devices such as thermometers and BP monitors",
    )


def upgrade() -> None:
    """Create the tables in an order where every table exists before another one points at it."""
    create_tenant_tables()
    create_reference_tables()
    create_products()
    create_product_details()


def downgrade() -> None:
    """Remove everything in the opposite order."""
    op.drop_table("product_devices")
    op.drop_table("product_compositions")
    op.drop_table("products")
    op.execute("DROP FUNCTION is_valid_gtin14(text)")
    op.drop_table("salts")
    op.drop_table("manufacturers")
    op.drop_table("categories")
    op.execute("DROP FUNCTION forbid_category_loop()")
    op.drop_table("shops")
    op.drop_table("tenants")
