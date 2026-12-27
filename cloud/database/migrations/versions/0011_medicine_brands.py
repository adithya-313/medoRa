"""The government's list of medicine brands, and bans that apply only to one strength or dosage form.

Three ideas:

1. A BRAND IS NOT A PRODUCT. The list says what "Dolo 650" contains and who makes it. It knows no price, pack size or tax rate.
   So it has its own tables. A pharmacy's products stay in "products".

2. ONE RULE IN ONE PLACE. Bans, schedules and price ceilings depend on the ingredients and not on where we read them. The
   function composition_flags() therefore takes ingredients, and both product_flags() and brand_flags() ask it.

3. NOT KNOWN IS AN ANSWER. If the ingredients of a brand could not be read, brand_flags() says "composition_unknown". No answer
   at all would look like "nothing to worry about".

A ban can be narrower than its ingredients. The notification of August 2024 forbids aceclofenac 50 mg with paracetamol 125 mg.
The usual tablet with 100 mg and 325 mg is legal, and flagging it would teach pharmacists to ignore the warning.
"""

import importlib

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

# What medoRa knows from the ingredients alone, on one day, each with the document that says so.
#
# own_salts       the ingredients, sorted
# own_strengths   the same with their strength, as strength_key() writes it, in the same order
# own_form        tablet, capsule, ...; empty if not known
# compares_price  false if a price ceiling for "one tablet" would not fit this medicine
#
# A ban gives one of three answers:
#   nothing     another strength or form is forbidden, not this one
#   banned      everything that the notification names was compared, and it fits
#   check_ban   it might fit, and a person has to look: the notification is not exact, it has a condition that no program can
#               check, or it is about one dosage form and ours is not known
#
# Example: aceclofenac 50 mg + paracetamol 125 mg tablet gives "banned"; with 100 mg + 325 mg there is no answer.
CREATE_COMPOSITION_FLAGS = """
CREATE FUNCTION composition_flags(
    own_salts uuid[], own_strengths text[], own_form text, compares_price boolean, wanted_day date
)
RETURNS TABLE (flag text, detail text, document_key text) LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    SELECT rule.flag, NULL::text, rule.document_key
    FROM salt_schedule_rules(own_salts, own_form, wanted_day) rule
    UNION ALL
    SELECT CASE WHEN ban.names_every_salt AND ban.condition IS NULL AND (ban.only_form IS NULL OR own_form IS NOT NULL)
                THEN 'banned' ELSE 'check_ban' END,
           ban.notification || ': ' || ban.printed_name || coalesce(' (' || ban.condition || ')', ''),
           ban.document_key
    FROM banned_combinations ban
    CROSS JOIN LATERAL (
        SELECT array_agg(salt_id ORDER BY salt_id) AS salts,
               array_agg(salt_id || ' ' || strength_key(strength, strength_unit) ORDER BY salt_id) AS strengths,
               bool_and(strength IS NOT NULL) AS has_strengths
        FROM banned_combination_salts part WHERE part.notification = ban.notification
    ) listed
    WHERE ban.starts_on <= wanted_day AND (ban.ends_on IS NULL OR wanted_day < ban.ends_on)
      AND CASE WHEN ban.names_every_salt THEN own_salts = listed.salts ELSE own_salts @> listed.salts END
      AND (NOT listed.has_strengths OR own_strengths = listed.strengths)
      AND (ban.only_form IS NULL OR own_form IS NULL OR own_form = ban.only_form)
    UNION ALL
    SELECT 'essential', medicine.nlem_code || ' ' || medicine.name, medicine.document_key
    FROM essential_medicines medicine
    CROSS JOIN LATERAL (SELECT array_agg(salt_id ORDER BY salt_id) AS salts FROM essential_medicine_salts part
                        WHERE part.nlem_code = medicine.nlem_code) listed
    WHERE own_salts = listed.salts
    UNION ALL
    SELECT 'price_ceiling', ceiling.price_paise::text, ceiling.document_key
    FROM price_ceilings ceiling
    CROSS JOIN LATERAL (SELECT array_agg(salt_id || ' ' || strength_key(strength, strength_unit) ORDER BY salt_id) AS strengths
                        FROM price_ceiling_salts part WHERE part.ceiling_key = ceiling.ceiling_key) listed
    WHERE compares_price AND own_strengths = listed.strengths AND own_form = ceiling.dosage_form
    UNION ALL
    SELECT DISTINCT 'class_' || class.drug_class, NULL::text, class.document_key
    FROM salt_classes class WHERE class.salt_id = ANY (own_salts)
$$
"""

# The schedule rules that follow from the ingredients. If the dosage form is not known, the medicine is treated as covered:
# asking once too often is safer than not asking.
CREATE_SALT_RULES = """
CREATE FUNCTION salt_schedule_rules(own_salts uuid[], own_form text, wanted_day date)
RETURNS TABLE (flag text, document_key text) LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    SELECT DISTINCT rule.flag, rule.document_key
    FROM schedule_rules rule
    WHERE rule.starts_on <= wanted_day AND (rule.ends_on IS NULL OR wanted_day < rule.ends_on)
      AND NOT (rule.not_for_topical AND coalesce(own_form, 'other') = 'topical')
      AND (rule.salt_id = ANY (own_salts)
           OR EXISTS (SELECT 1 FROM salt_classes class
                      WHERE class.salt_id = ANY (own_salts) AND class.drug_class = rule.drug_class))
$$
"""

# Same answers as in step 0010. The part about ingredients moved to salt_schedule_rules(); the alcohol rule stays here, because
# it needs the pack size, which only a product has.
REPLACE_ACTIVE_RULES = """
CREATE OR REPLACE FUNCTION active_schedule_rules(wanted_product uuid, wanted_day date)
RETURNS TABLE (flag text, document_key text) LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    SELECT by_salt.flag, by_salt.document_key
    FROM products product
    CROSS JOIN LATERAL salt_schedule_rules(
        ARRAY(SELECT salt_id FROM product_compositions part WHERE part.product_id = product.product_id),
        product.dosage_form, wanted_day) by_salt
    WHERE product.product_id = wanted_product
    UNION
    SELECT rule.flag, rule.document_key
    FROM products product
    JOIN schedule_rules rule ON rule.starts_on <= wanted_day AND (rule.ends_on IS NULL OR wanted_day < rule.ends_on)
    WHERE product.product_id = wanted_product
      AND product.dosage_form = 'oral_liquid' AND product.base_unit = 'ml'
      AND product.alcohol_percent > rule.more_than_alcohol_percent
      AND product.units_per_pack > rule.more_than_pack_ml
$$
"""

# Same answers as in step 0010, except that bans now look at strength, form and condition. Both the first and the second part name the
# schedule rules of the ingredients; UNION keeps each line only once.
REPLACE_PRODUCT_FLAGS = """
CREATE OR REPLACE FUNCTION product_flags(wanted_product uuid, wanted_day date)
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
    SELECT found.flag, found.detail, found.document_key
    FROM product CROSS JOIN own
    CROSS JOIN LATERAL composition_flags(own.salts, own.strengths, product.dosage_form, NOT own.is_per_amount, wanted_day) found
    UNION
    SELECT rule.flag, NULL::text, rule.document_key FROM active_schedule_rules(wanted_product, wanted_day) rule
    UNION ALL
    SELECT 'check_alcohol', NULL, rule.document_key
    FROM product JOIN schedule_rules rule
      ON rule.starts_on <= wanted_day AND (rule.ends_on IS NULL OR wanted_day < rule.ends_on)
    WHERE product.dosage_form = 'oral_liquid' AND product.base_unit = 'ml' AND product.alcohol_percent IS NULL
      AND product.units_per_pack > rule.more_than_pack_ml
    UNION ALL
    SELECT 'discreet', NULL, product.document_key FROM product WHERE product.is_discreet
$$
"""

# Everything medoRa knows about a brand on one day.
#
# A price ceiling is only compared for plain tablets and capsules. The price list has separate rows for other kinds, such as
# modified-release tablets, and those rows are not tied to strengths yet.
CREATE_BRAND_FLAGS = """
CREATE FUNCTION brand_flags(wanted_brand text, wanted_day date)
RETURNS TABLE (flag text, detail text, document_key text) LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    WITH brand AS (
        SELECT * FROM brand_medicines WHERE brand_code = wanted_brand
    ), own AS (
        SELECT array_agg(salt_id ORDER BY salt_id) AS salts,
               array_agg(salt_id || ' ' || strength_key(strength, strength_unit) ORDER BY salt_id) AS strengths,
               bool_or(per_amount IS NOT NULL) AS is_per_amount
        FROM brand_medicine_salts WHERE brand_code = wanted_brand
    )
    SELECT found.flag, found.detail, found.document_key
    FROM brand CROSS JOIN own
    CROSS JOIN LATERAL composition_flags(
        own.salts, own.strengths, brand.dosage_form,
        NOT own.is_per_amount AND brand.printed_form IN ('Oral tablet', 'Oral capsule'), wanted_day) found
    UNION ALL
    SELECT 'composition_unknown', brand.generic_name, brand.document_key
    FROM brand CROSS JOIN own WHERE own.salts IS NULL
$$
"""


def text(name: str, comment: str | None = None, nullable: bool = False) -> sa.Column[object]:
    """A text column."""
    return sa.Column(name, sa.Text, nullable=nullable, comment=comment)


def create_brand_tables() -> None:
    """Create the brands and their ingredients."""
    op.create_table(
        "brand_medicines",
        text("brand_code", "Number of the brand in the Common Drug Codes for India"),
        text("name", "Full name, such as Dolo 650 mg oral tablet"),
        text("trade_name", "The brand alone, such as Dolo"),
        text("supplier", "The company behind the brand"),
        text(
            "generic_name",
            "Ingredients, strengths and form as printed; empty: not in the list",
            nullable=True,
        ),
        text("printed_form", "Dosage form as printed, such as Film-coated oral tablet", nullable=True),
        text("dosage_form", "Our word for it, as in products.dosage_form", nullable=True),
        text("document_key"),
        sa.PrimaryKeyConstraint("brand_code", name="brand_medicines_pkey"),
        sa.ForeignKeyConstraint(
            ["document_key"], ["source_documents.document_key"], name="brand_medicines_document_fkey"
        ),
        sa.CheckConstraint("btrim(name) <> ''", name="brand_medicines_name_not_blank"),
        sa.CheckConstraint(
            "dosage_form IN ('tablet', 'capsule', 'oral_liquid', 'injection', 'topical', 'drops', 'inhaler', 'other')",
            name="brand_medicines_form_known",
        ),
        comment="Medicine brands sold in India, from the government's list. No prices, pack sizes or tax rates",
    )
    op.create_table(
        "brand_medicine_salts",
        text("brand_code"),
        sa.Column("salt_id", sa.Uuid, nullable=False),
        # Without a limit for the digits: the list goes from 0.00001 ml to 5,000,000 units.
        sa.Column("strength", sa.Numeric, nullable=False, comment="Amount of the salt, such as 250"),
        text("strength_unit", "mg, mcg, g, ml, IU or unit"),
        sa.Column(
            "per_amount", sa.Numeric, comment="5 in '250 mg per 5 ml'. Empty: per tablet, vial or puff"
        ),
        text("per_unit", "ml in '250 mg per 5 ml'", nullable=True),
        sa.PrimaryKeyConstraint("brand_code", "salt_id", name="brand_medicine_salts_pkey"),
        sa.ForeignKeyConstraint(
            ["brand_code"],
            ["brand_medicines.brand_code"],
            name="brand_medicine_salts_brand_fkey",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["salt_id"], ["salts.salt_id"], name="brand_medicine_salts_salt_fkey"),
        sa.CheckConstraint("strength > 0", name="brand_medicine_salts_strength_positive"),
        sa.CheckConstraint(
            "strength_unit IN ('mg', 'mcg', 'g', 'ml', 'IU', 'unit')", name="brand_medicine_salts_unit_known"
        ),
        sa.CheckConstraint(
            "(per_amount IS NULL) = (per_unit IS NULL)", name="brand_medicine_salts_per_both_or_none"
        ),
        sa.CheckConstraint("per_amount > 0", name="brand_medicine_salts_per_positive"),
        comment="Which salts a brand contains, and how much of each. No row: the composition is not known",
    )
    # To find all brands with an ingredient, for example the same medicine from another company.
    op.create_index("brand_medicine_salts_by_salt", "brand_medicine_salts", ["salt_id"])


def make_bans_exact() -> None:
    """Let a ban name one dosage form, exact strengths, or a condition that only a person can check."""
    op.add_column(
        "banned_combinations",
        text("only_form", "The ban covers only this dosage form; empty: every form", nullable=True),
    )
    op.add_column(
        "banned_combinations",
        text(
            "condition", "What a person has to check, such as a court decision; empty: nothing", nullable=True
        ),
    )
    op.create_check_constraint(
        "banned_combinations_form_known",
        "banned_combinations",
        "only_form IN ('tablet', 'capsule', 'oral_liquid', 'injection', 'topical', 'drops', 'inhaler')",
    )
    op.create_check_constraint(
        "banned_combinations_condition_not_blank", "banned_combinations", "btrim(condition) <> ''"
    )
    op.add_column(
        "banned_combination_salts",
        sa.Column("strength", sa.Numeric, comment="Only this strength is banned; empty: every strength"),
    )
    op.add_column("banned_combination_salts", text("strength_unit", nullable=True))
    op.create_check_constraint(
        "banned_combination_salts_strength_both_or_none",
        "banned_combination_salts",
        "(strength IS NULL) = (strength_unit IS NULL)",
    )


def upgrade() -> None:
    """Create the tables, then the functions. A function can only call one that exists already."""
    create_brand_tables()
    make_bans_exact()
    for table in ("brand_medicines", "brand_medicine_salts"):
        op.execute(f"GRANT SELECT ON {table} TO medora_app")
    for statement in (
        CREATE_SALT_RULES,
        CREATE_COMPOSITION_FLAGS,
        REPLACE_ACTIVE_RULES,
        REPLACE_PRODUCT_FLAGS,
        CREATE_BRAND_FLAGS,
    ):
        op.execute(statement)


def downgrade() -> None:
    """Bring back the two functions of step 0010, then remove everything in the opposite order."""
    # The file name begins with a digit, so "import" cannot name it, but import_module can.
    before = importlib.import_module("cloud.database.migrations.versions.0010_master_data")
    op.execute("DROP FUNCTION brand_flags(text, date)")
    op.execute(before.CREATE_FLAGS.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
    op.execute(before.CREATE_ACTIVE_RULES.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
    op.execute("DROP FUNCTION composition_flags(uuid[], text[], text, boolean, date)")
    op.execute("DROP FUNCTION salt_schedule_rules(uuid[], text, date)")
    op.drop_column("banned_combination_salts", "strength_unit")
    op.drop_column("banned_combination_salts", "strength")
    op.drop_column("banned_combinations", "condition")
    op.drop_column("banned_combinations", "only_form")
    op.drop_table("brand_medicine_salts")
    op.drop_table("brand_medicines")
