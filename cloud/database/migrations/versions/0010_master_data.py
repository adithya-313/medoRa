"""Official facts about medicines, each with the document it comes from.

Three ideas:

1. NO FACT WITHOUT A SOURCE. Every row added here points at one source document (web address, notification, dates), and
   every document at one entry of the licence register. The database refuses anything else, also for the shared products and
   the salts from step 0002. Private products of one pharmacy are that pharmacy's own statement, so they need no document.

2. LAWS ARE ROWS WITH DATES. "Pregabalin is Schedule H1 from 16 November 2026" is one row in schedule_rules. Nobody changes
   a program when a rule starts; the functions below compare its dates with the day they are asked about.

3. FLAGS ARE CALCULATED, NOT STORED. product_flags() works out what applies to a product on a given day. A stored flag would
   be wrong from the first day on which a new rule starts.

If the database already holds shared products or salts, this step stops with an error, because nobody can say afterwards
where they came from. Nothing is live yet; load the data again after the upgrade.
"""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

DRUG_CLASSES = "'antimicrobial', 'vaccine', 'narcotic_psychotropic', 'anticancer'"
DOSAGE_FORMS = "'tablet', 'capsule', 'oral_liquid', 'injection', 'topical', 'drops', 'inhaler', 'other'"
NEW_TABLES = [
    "catalogue_sources",
    "source_documents",
    "catalogue_snapshots",
    "salt_spellings",
    "salt_classes",
    "schedule_rules",
    "banned_combinations",
    "banned_combination_salts",
    "essential_medicines",
    "essential_medicine_salts",
    "price_ceilings",
    "price_ceiling_salts",
    "jan_aushadhi_products",
    "pack_code_fields",
    "gst_rates",
    "category_templates",
]

# Strengths are compared in micrograms, so that 0.5 g, 500 mg and 500000 mcg are the same. ml, IU and percent cannot be
# converted and keep their own unit. trim_scale() removes zeros at the end: 500.0000 becomes 500.
CREATE_STRENGTH_KEY = """
CREATE FUNCTION strength_key(strength numeric, unit text) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT CASE unit WHEN 'g'  THEN trim_scale(strength * 1000000) || ' mcg'
                       WHEN 'mg' THEN trim_scale(strength * 1000) || ' mcg'
                       ELSE trim_scale(strength) || ' ' || unit END $$
"""

# The rules that apply to one product on one day. A rule names either a salt, a class of salts, or a limit for alcohol.
#
# Example: Pregabalin 75 mg on 15 November 2026: no row. On 16 November 2026: one row "schedule_h1".
#
# A product whose dosage form is unknown is treated as covered: asking once too often is safer than not asking.
# An alcohol limit can only be compared if the alcohol content is known. If it is not, product_flags() says so.
CREATE_ACTIVE_RULES = """
CREATE FUNCTION active_schedule_rules(wanted_product uuid, wanted_day date)
RETURNS TABLE (flag text, document_key text) LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    SELECT DISTINCT rule.flag, rule.document_key
    FROM products product
    JOIN schedule_rules rule ON rule.starts_on <= wanted_day AND (rule.ends_on IS NULL OR wanted_day < rule.ends_on)
    WHERE product.product_id = wanted_product
      AND NOT (rule.not_for_topical AND coalesce(product.dosage_form, 'other') = 'topical')
      AND (
        EXISTS (SELECT 1 FROM product_compositions part
                WHERE part.product_id = product.product_id
                  AND (part.salt_id = rule.salt_id
                       OR EXISTS (SELECT 1 FROM salt_classes class
                                  WHERE class.salt_id = part.salt_id AND class.drug_class = rule.drug_class)))
        OR (product.dosage_form = 'oral_liquid' AND product.base_unit = 'ml'
            AND product.alcohol_percent > rule.more_than_alcohol_percent
            AND product.units_per_pack > rule.more_than_pack_ml)
      )
$$
"""

# The schedule that counts on a day: the stricter one of what is printed in the catalogue and what the dated rules say.
CREATE_CLASS_ON = """
CREATE FUNCTION regulatory_class_on(wanted_product uuid, wanted_day date) RETURNS text
LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    SELECT CASE
        WHEN regulatory_class IN ('schedule_h1', 'schedule_x') THEN regulatory_class
        WHEN EXISTS (SELECT 1 FROM active_schedule_rules(product_id, wanted_day) WHERE flag = 'schedule_h1')
            THEN 'schedule_h1'
        ELSE regulatory_class
    END
    FROM products WHERE product_id = wanted_product
$$
"""

# Everything medoRa knows about one product on one day, each with the document that says so.
#
# banned         the product contains exactly the salts of a forbidden combination. Strength does not matter for a ban.
# check_ban      a ban that does not name every ingredient ("... + Herbal") might fit; a person has to look.
# check_alcohol  an alcohol rule is in force, this is an oral liquid above the pack size, and its alcohol is not known.
# essential      the product's salts are an entry of the national list. Strength and form are NOT compared.
# price_ceiling  there is a maximum price for exactly these salts, strengths and this dosage form (detail: paise per unit).
CREATE_FLAGS = """
CREATE FUNCTION product_flags(wanted_product uuid, wanted_day date)
RETURNS TABLE (flag text, detail text, document_key text) LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    WITH product AS (
        SELECT * FROM products WHERE product_id = wanted_product
    ), own AS (
        SELECT array_agg(salt_id ORDER BY salt_id) AS salts,
               array_agg(salt_id || ' ' || strength_key(strength, strength_unit) ORDER BY salt_id) AS strengths,
               bool_or(per_amount IS NOT NULL) AS is_per_amount
        FROM product_compositions WHERE product_id = wanted_product
    )
    SELECT rule.flag, NULL::text, rule.document_key FROM active_schedule_rules(wanted_product, wanted_day) rule
    UNION ALL
    SELECT CASE WHEN ban.names_every_salt THEN 'banned' ELSE 'check_ban' END,
           ban.notification || ': ' || ban.printed_name, ban.document_key
    FROM banned_combinations ban
    CROSS JOIN LATERAL (SELECT array_agg(salt_id ORDER BY salt_id) AS salts FROM banned_combination_salts part
                        WHERE part.notification = ban.notification) listed
    CROSS JOIN own
    WHERE ban.starts_on <= wanted_day AND (ban.ends_on IS NULL OR wanted_day < ban.ends_on)
      AND CASE WHEN ban.names_every_salt THEN own.salts = listed.salts ELSE own.salts @> listed.salts END
    UNION ALL
    SELECT 'check_alcohol', NULL, rule.document_key
    FROM product JOIN schedule_rules rule
      ON rule.starts_on <= wanted_day AND (rule.ends_on IS NULL OR wanted_day < rule.ends_on)
    WHERE product.dosage_form = 'oral_liquid' AND product.base_unit = 'ml' AND product.alcohol_percent IS NULL
      AND product.units_per_pack > rule.more_than_pack_ml
    UNION ALL
    SELECT 'essential', medicine.nlem_code || ' ' || medicine.name, medicine.document_key
    FROM essential_medicines medicine
    CROSS JOIN LATERAL (SELECT array_agg(salt_id ORDER BY salt_id) AS salts FROM essential_medicine_salts part
                        WHERE part.nlem_code = medicine.nlem_code) listed
    CROSS JOIN own
    WHERE own.salts = listed.salts
    UNION ALL
    SELECT 'price_ceiling', ceiling.price_paise::text, ceiling.document_key
    FROM price_ceilings ceiling
    CROSS JOIN LATERAL (SELECT array_agg(salt_id || ' ' || strength_key(strength, strength_unit) ORDER BY salt_id) AS strengths
                        FROM price_ceiling_salts part WHERE part.ceiling_key = ceiling.ceiling_key) listed
    CROSS JOIN own CROSS JOIN product
    WHERE own.strengths = listed.strengths AND NOT own.is_per_amount AND product.dosage_form = ceiling.dosage_form
    UNION ALL
    SELECT DISTINCT 'class_' || class.drug_class, NULL::text, class.document_key
    FROM product_compositions part JOIN salt_classes class ON class.salt_id = part.salt_id
    WHERE part.product_id = wanted_product
    UNION ALL
    SELECT 'discreet', NULL, product.document_key FROM product WHERE product.is_discreet
$$
"""

# Replaces the function from step 0008. Only the condition changed: it asks for the schedule on the day of the sale, in
# Indian time. Example: high-alcohol syrup sold on 9 January 2027 at 00:10 in Kerala is Schedule H1 (18:40 UTC of the 8th).
CREATE_CONTROLLED_SALE = """
CREATE OR REPLACE FUNCTION attribute_controlled_sale() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.duty_shift_id := NULL;
    IF NEW.movement_type <> 'sold' OR NOT EXISTS (
        SELECT 1 FROM products
        WHERE product_id = NEW.product_id AND is_controlled_drug({schedule})
    ) THEN
        RETURN NEW;
    END IF;

    -- occurred_at, not "now": a sale made offline at 18:20 may arrive here an hour later.
    SELECT shift_id INTO NEW.duty_shift_id
    FROM duty_shifts
    WHERE tenant_id = NEW.tenant_id AND shop_id = NEW.shop_id
      AND started_at <= NEW.occurred_at AND NEW.occurred_at < duty_shift_end(started_at, ended_at)
    ORDER BY started_at DESC
    LIMIT 1;
    IF NEW.duty_shift_id IS NULL THEN
        RAISE EXCEPTION 'a controlled drug can only be sold while a pharmacist is on duty'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'stock_movements_controlled_sale_needs_pharmacist';
    END IF;
    RETURN NEW;
END
$$
"""
SCHEDULE_ON_THE_DAY = (
    "regulatory_class_on(products.product_id, (NEW.occurred_at AT TIME ZONE 'Asia/Kolkata')::date)"
)


def text(name: str, comment: str | None = None, nullable: bool = False) -> sa.Column[object]:
    """A text column."""
    return sa.Column(name, sa.Text, nullable=nullable, comment=comment)


def day(name: str, comment: str, nullable: bool = False) -> sa.Column[object]:
    """A date column."""
    return sa.Column(name, sa.Date, nullable=nullable, comment=comment)


def salt_id(nullable: bool = False) -> sa.Column[object]:
    """The active ingredient a row talks about."""
    return sa.Column("salt_id", sa.Uuid, nullable=nullable)


def document(table: str) -> list[sa.schema.SchemaItem]:
    """The column and the link that every table of facts has: which document says this."""
    return [
        text("document_key", "The document that says so"),
        sa.ForeignKeyConstraint(
            ["document_key"], ["source_documents.document_key"], name=f"{table}_document_fkey"
        ),
    ]


def salt_link(table: str) -> sa.ForeignKeyConstraint:
    """The link from a salt_id column to the list of salts."""
    return sa.ForeignKeyConstraint(["salt_id"], ["salts.salt_id"], name=f"{table}_salt_fkey")


def period_check(table: str) -> sa.CheckConstraint:
    """A rule that ends must end after it started."""
    return sa.CheckConstraint("ends_on > starts_on", name=f"{table}_period")


def create_source_tables() -> None:
    """Create the licence register, the documents and the history of loaded snapshots."""
    op.create_table(
        "catalogue_sources",
        text("source_key", "Short name, such as nppa"),
        text("title"),
        text("publisher"),
        text("terms", "What the publisher allows, in our words"),
        text("terms_url", "Where the terms can be read"),
        sa.Column("may_load", sa.Boolean, nullable=False, comment="May medoRa store data from it"),
        sa.Column(
            "may_redistribute", sa.Boolean, nullable=False, comment="May medoRa hand the full list on"
        ),
        text("legal_review", "not_needed, pending or done"),
        sa.PrimaryKeyConstraint("source_key", name="catalogue_sources_pkey"),
        # Lets a document point at "this source, and it may be loaded".
        sa.UniqueConstraint("source_key", "may_load", name="catalogue_sources_key_load_unique"),
        sa.CheckConstraint(
            "legal_review IN ('not_needed', 'pending', 'done')", name="catalogue_sources_review_known"
        ),
        sa.CheckConstraint(
            "NOT may_redistribute OR legal_review <> 'pending'",
            name="catalogue_sources_review_before_redistribution",
        ),
        comment="Licence register: one row per source of facts, with its terms",
    )
    op.create_table(
        "source_documents",
        text("document_key", "Short name, such as nlem-2022"),
        text("source_key"),
        sa.Column("may_load", sa.Boolean, nullable=False, server_default=sa.true(), comment="Always true"),
        text("source_url", "Where we read it"),
        text("notification_or_edition", "Notification number or edition"),
        day("published_on", "Day of publication"),
        day("effective_date", "First day on which it applies"),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False, comment="When we read it"),
        sa.Column(
            "is_official_copy",
            sa.Boolean,
            nullable=False,
            comment="False: read on another website, still to be compared with the official text",
        ),
        text("content_sha256", "Fingerprint of the downloaded file; empty if read by hand", nullable=True),
        sa.PrimaryKeyConstraint("document_key", name="source_documents_pkey"),
        # Together: a document can only belong to a source that may be loaded.
        sa.ForeignKeyConstraint(
            ["source_key", "may_load"],
            ["catalogue_sources.source_key", "catalogue_sources.may_load"],
            name="source_documents_source_fkey",
        ),
        sa.CheckConstraint("may_load", name="source_documents_source_may_be_loaded"),
        sa.CheckConstraint("source_url ~ '^https?://'", name="source_documents_url_format"),
        sa.CheckConstraint(
            "btrim(notification_or_edition) <> ''", name="source_documents_edition_not_blank"
        ),
        sa.CheckConstraint("content_sha256 ~ '^[0-9a-f]{64}$'", name="source_documents_sha256_format"),
        comment="Every document a fact was taken from",
    )
    op.create_table(
        "catalogue_snapshots",
        text("snapshot_sha256", "Fingerprint of all files of the snapshot"),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("row_counts", sa.dialects.postgresql.JSONB, nullable=False, comment="Rows per table"),
        sa.PrimaryKeyConstraint("snapshot_sha256", "loaded_at", name="catalogue_snapshots_pkey"),
        comment="Which snapshot of the master data was loaded when; the newest one is in force",
    )


def create_salt_tables() -> None:
    """Create other spellings and classes of salts."""
    op.create_table(
        "salt_spellings",
        text("spelling", "Small letters, single spaces, no punctuation"),
        salt_id(),
        sa.PrimaryKeyConstraint("spelling", name="salt_spellings_pkey"),
        salt_link("salt_spellings"),
        comment="Other spellings of a salt. One spelling belongs to exactly one salt",
    )
    op.create_table(
        "salt_classes",
        salt_id(),
        text("drug_class"),
        *document("salt_classes"),
        sa.PrimaryKeyConstraint("salt_id", "drug_class", name="salt_classes_pkey"),
        salt_link("salt_classes"),
        sa.CheckConstraint(f"drug_class IN ({DRUG_CLASSES})", name="salt_classes_known"),
        comment="Groups of salts that a law treats alike, such as antimicrobials",
    )


def create_rule_tables() -> None:
    """Create the dated legal rules: schedules, bans and the fields of the pack code."""
    op.create_table(
        "schedule_rules",
        text("rule_key", "Made from flag, subject and start"),
        text("flag", "schedule_h1, or qr_code for packs that must carry a code (Schedule H2)"),
        salt_id(nullable=True),
        text("drug_class", nullable=True),
        sa.Column("more_than_alcohol_percent", sa.Numeric(4, 1), comment="Alcohol content by volume"),
        sa.Column("more_than_pack_ml", sa.Integer, comment="Pack size of the oral liquid"),
        sa.Column("not_for_topical", sa.Boolean, nullable=False, comment="True: creams and gels are exempt"),
        day("starts_on", "First day of the rule"),
        day("ends_on", "First day without the rule; empty: still in force", nullable=True),
        *document("schedule_rules"),
        sa.PrimaryKeyConstraint("rule_key", name="schedule_rules_pkey"),
        salt_link("schedule_rules"),
        sa.CheckConstraint("flag IN ('schedule_h1', 'qr_code')", name="schedule_rules_flag_known"),
        sa.CheckConstraint(f"drug_class IN ({DRUG_CLASSES})", name="schedule_rules_class_known"),
        # A rule without a subject would cover nothing, and one with two subjects would be ambiguous.
        sa.CheckConstraint(
            "num_nonnulls(salt_id, drug_class, more_than_alcohol_percent) = 1",
            name="schedule_rules_one_subject",
        ),
        sa.CheckConstraint(
            "(more_than_alcohol_percent IS NULL) = (more_than_pack_ml IS NULL)",
            name="schedule_rules_alcohol_needs_pack",
        ),
        period_check("schedule_rules"),
        comment="Which medicines fall under a legal schedule, and from which day",
    )
    op.create_table(
        "banned_combinations",
        text("notification", "Number of the notification"),
        text("printed_name", "The combination as printed in the gazette"),
        sa.Column(
            "names_every_salt",
            sa.Boolean,
            nullable=False,
            comment="False: the text is not exact, so a person has to check",
        ),
        day("starts_on", "First day of the ban"),
        day("ends_on", "First day without the ban; empty: still banned", nullable=True),
        *document("banned_combinations"),
        sa.PrimaryKeyConstraint("notification", name="banned_combinations_pkey"),
        period_check("banned_combinations"),
        comment="Fixed-dose combinations that may not be sold (Section 26A)",
    )
    op.create_table(
        "banned_combination_salts",
        text("notification"),
        salt_id(),
        sa.PrimaryKeyConstraint("notification", "salt_id", name="banned_combination_salts_pkey"),
        sa.ForeignKeyConstraint(
            ["notification"],
            ["banned_combinations.notification"],
            name="banned_combination_salts_ban_fkey",
            ondelete="CASCADE",
        ),
        salt_link("banned_combination_salts"),
        comment="The salts of a forbidden combination",
    )
    op.create_table(
        "pack_code_fields",
        sa.Column("position", sa.SmallInteger, nullable=False, comment="Order in the rule"),
        text("field_name", "What must be stored in the code"),
        *document("pack_code_fields"),
        sa.PrimaryKeyConstraint("position", name="pack_code_fields_pkey"),
        comment="What the QR code or barcode on a Schedule H2 pack must contain",
    )


def create_official_lists() -> None:
    """Create the national list of essential medicines, the price ceilings and the Jan Aushadhi list."""
    op.create_table(
        "essential_medicines",
        text("nlem_code", "Number in the national list, such as 6.2.1.1"),
        text("name"),
        text("care_levels", "P primary, S secondary, T tertiary"),
        text("dosage_forms", "Forms and strengths as printed"),
        *document("essential_medicines"),
        sa.PrimaryKeyConstraint("nlem_code", name="essential_medicines_pkey"),
        comment="National List of Essential Medicines",
    )
    op.create_table(
        "essential_medicine_salts",
        text("nlem_code"),
        salt_id(),
        sa.PrimaryKeyConstraint("nlem_code", "salt_id", name="essential_medicine_salts_pkey"),
        sa.ForeignKeyConstraint(
            ["nlem_code"],
            ["essential_medicines.nlem_code"],
            name="essential_medicine_salts_medicine_fkey",
            ondelete="CASCADE",
        ),
        salt_link("essential_medicine_salts"),
        comment="The salts of an essential medicine",
    )
    op.create_table(
        "price_ceilings",
        text("ceiling_key", "Row number in the official list"),
        text("medicine", "Name as printed"),
        text("strength_text", "Form and strength as printed"),
        text("price_unit", "What the price is for, such as 1 Tablet"),
        sa.Column("price_paise", sa.BigInteger, nullable=False, comment="Highest price per unit without GST"),
        text("dosage_form", "Only filled if form, salts and strengths could be read safely", nullable=True),
        *document("price_ceilings"),
        sa.PrimaryKeyConstraint("ceiling_key", name="price_ceilings_pkey"),
        sa.CheckConstraint("price_paise > 0", name="price_ceilings_price_positive"),
        sa.CheckConstraint(f"dosage_form IN ({DOSAGE_FORMS})", name="price_ceilings_form_known"),
        comment="Government price ceilings (NPPA)",
    )
    op.create_table(
        "price_ceiling_salts",
        text("ceiling_key"),
        salt_id(),
        sa.Column("strength", sa.Numeric(12, 4), nullable=False),
        text("strength_unit"),
        sa.PrimaryKeyConstraint("ceiling_key", "salt_id", name="price_ceiling_salts_pkey"),
        sa.ForeignKeyConstraint(
            ["ceiling_key"],
            ["price_ceilings.ceiling_key"],
            name="price_ceiling_salts_ceiling_fkey",
            ondelete="CASCADE",
        ),
        salt_link("price_ceiling_salts"),
        comment="Salts and strengths of a price ceiling",
    )
    op.create_table(
        "jan_aushadhi_products",
        text("drug_code", "Number in the Jan Aushadhi list"),
        text("generic_name"),
        text("unit_size"),
        sa.Column("mrp_paise", sa.BigInteger, nullable=False, comment="Printed price of the pack"),
        text("group_name", "Therapeutic group", nullable=True),
        *document("jan_aushadhi_products"),
        sa.PrimaryKeyConstraint("drug_code", name="jan_aushadhi_products_pkey"),
        sa.CheckConstraint("mrp_paise > 0", name="jan_aushadhi_products_mrp_positive"),
        comment="Cheaper government-shop medicines, for comparison",
    )


def create_store_wide_tables() -> None:
    """Create GST rates and what a new product inherits from its category."""
    op.create_table(
        "gst_rates",
        text("rate_key", "Short name, such as medicines"),
        text("hsn_code", "Beginning of the tariff number"),
        sa.Column("rate_basis_points", sa.Integer, nullable=False, comment="500 means 5%"),
        text("entry", "Schedule and serial number in the notification"),
        text("covers", "What it is for"),
        *document("gst_rates"),
        sa.PrimaryKeyConstraint("rate_key", name="gst_rates_pkey"),
        sa.CheckConstraint("rate_basis_points BETWEEN 0 AND 10000", name="gst_rates_range"),
        comment="GST rates of the goods a medical store sells",
    )
    op.create_table(
        "category_templates",
        sa.Column("category_id", sa.Uuid, nullable=False),
        text("product_type"),
        text("rate_key"),
        text("licence_kind", "drug, ayush, food, cosmetic, medical_device or none"),
        text("device_class", "Risk class A (low) to D (high); empty: not known or no device", nullable=True),
        sa.Column("is_discreet", sa.Boolean, nullable=False, comment="Neutral name on customer screens"),
        *document("category_templates"),
        sa.PrimaryKeyConstraint("category_id", name="category_templates_pkey"),
        sa.ForeignKeyConstraint(
            ["category_id"], ["categories.category_id"], name="category_templates_category_fkey"
        ),
        sa.ForeignKeyConstraint(["rate_key"], ["gst_rates.rate_key"], name="category_templates_rate_fkey"),
        sa.CheckConstraint("device_class IN ('A', 'B', 'C', 'D')", name="category_templates_class_known"),
        sa.CheckConstraint(
            "licence_kind IN ('drug', 'ayush', 'food', 'cosmetic', 'medical_device', 'none')",
            name="category_templates_licence_known",
        ),
        comment="What a new product inherits from its category",
    )


def extend_catalogue() -> None:
    """Add provenance, dosage form and alcohol content to the tables of step 0002."""
    op.add_column("salts", text("document_key", "The document in which this salt is named"))
    op.create_foreign_key(
        "salts_document_fkey", "salts", "source_documents", ["document_key"], ["document_key"]
    )
    op.add_column("products", text("document_key", "Where the product's facts come from", nullable=True))
    op.add_column(
        "products", text("dosage_form", "tablet, capsule, ...; empty: not known or no medicine", nullable=True)
    )
    op.add_column(
        "products",
        sa.Column(
            "alcohol_percent", sa.Numeric(4, 1), comment="Alcohol by volume in oral liquids; empty: not known"
        ),
    )
    op.create_foreign_key(
        "products_document_fkey", "products", "source_documents", ["document_key"], ["document_key"]
    )
    op.create_check_constraint(
        "products_shared_needs_document", "products", "owner_tenant_id IS NOT NULL OR document_key IS NOT NULL"
    )
    op.create_check_constraint("products_form_known", "products", f"dosage_form IN ({DOSAGE_FORMS})")
    op.create_check_constraint("products_alcohol_range", "products", "alcohol_percent BETWEEN 0 AND 100")


def upgrade() -> None:
    """Create the tables, then the functions that read them."""
    create_source_tables()
    create_salt_tables()
    create_rule_tables()
    create_official_lists()
    create_store_wide_tables()
    extend_catalogue()
    for table in NEW_TABLES:
        op.execute(f"GRANT SELECT ON {table} TO medora_app")
    op.execute(CREATE_STRENGTH_KEY)
    op.execute(CREATE_ACTIVE_RULES)
    op.execute(CREATE_CLASS_ON)
    op.execute(CREATE_FLAGS)
    op.execute(CREATE_CONTROLLED_SALE.format(schedule=SCHEDULE_ON_THE_DAY))


def downgrade() -> None:
    """Bring back the simple trigger, then remove everything in the opposite order."""
    op.execute(CREATE_CONTROLLED_SALE.format(schedule="products.regulatory_class"))
    op.execute("DROP FUNCTION product_flags(uuid, date)")
    op.execute("DROP FUNCTION regulatory_class_on(uuid, date)")
    op.execute("DROP FUNCTION active_schedule_rules(uuid, date)")
    op.execute("DROP FUNCTION strength_key(numeric, text)")
    for column in ("alcohol_percent", "dosage_form", "document_key"):
        op.drop_column("products", column)
    op.drop_column("salts", "document_key")
    for table in reversed(NEW_TABLES):
        op.drop_table(table)
