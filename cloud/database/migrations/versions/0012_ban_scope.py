"""A ban can cover a medicine alone, or a medicine together with anything else.

Until now a ban named a complete list of ingredients. The official lists since 1983 have two more kinds:

    any_medicine      "Cisapride and its formulations": every medicine that contains it
    any_combination   "Analgin with any other drug": forbidden together with something, allowed alone

The yes/no column names_every_salt cannot say that. The column "covers" replaces it: true becomes "exact" and false becomes
"at_least" (the gazette is not exact, so a person has to look).

A second, small change: a Jan Aushadhi product may have no price. The official list prints 0 for products whose price is "under
process". Stored as 0, it would look like a free medicine, so the column may now be empty.
"""

import importlib

from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None

FORMS = "'tablet', 'capsule', 'oral_liquid', 'injection', 'topical', 'drops', 'inhaler'"
OLD_COMMENT = "False: the text is not exact, so a person has to check"
COVERS_COMMENT = (
    "exact: only these salts; any_medicine: all that contain them; any_combination: them with any other; "
    "at_least: not exact, a person has to look"
)
NO_PRICE_COMMENT = "Printed price of the pack; empty: the official list has no price yet"
OLD_VERDICT = "CASE WHEN ban.names_every_salt AND"
NEW_VERDICT = "CASE WHEN ban.covers <> 'at_least' AND"
OLD_MATCH = "CASE WHEN ban.names_every_salt THEN own_salts = listed.salts ELSE own_salts @> listed.salts END"
# own_salts @> listed.salts means: our ingredients include all listed ones.
# cardinality() counts them. More than listed means that something else is in the medicine too.
NEW_MATCH = """CASE ban.covers
              WHEN 'exact' THEN own_salts = listed.salts
              WHEN 'any_combination' THEN own_salts @> listed.salts AND cardinality(own_salts) > cardinality(listed.salts)
              ELSE own_salts @> listed.salts END"""


def previous_function() -> str:
    """The text of composition_flags() as step 0011 wrote it, ready to replace the present one."""
    # The file name begins with a digit, so "import" cannot name it, but import_module can.
    before = importlib.import_module("cloud.database.migrations.versions.0011_medicine_brands")
    text: str = before.CREATE_COMPOSITION_FLAGS
    return text.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")


def set_allowed_forms(forms: str) -> None:
    """Replace the list of dosage forms that a ban may name."""
    op.drop_constraint("banned_combinations_form_known", "banned_combinations")
    op.create_check_constraint(
        "banned_combinations_form_known", "banned_combinations", f"only_form IN ({forms})"
    )


def upgrade() -> None:
    """Turn the yes/no column into the four kinds, let the function use them, and allow products without a price."""
    # Changed in place and not dropped: that way going back gives exactly the table of step 0011.
    op.execute(
        "ALTER TABLE banned_combinations ALTER COLUMN names_every_salt TYPE text "
        "USING CASE WHEN names_every_salt THEN 'exact' ELSE 'at_least' END"
    )
    op.alter_column(
        "banned_combinations", "names_every_salt", new_column_name="covers", comment=COVERS_COMMENT
    )
    op.create_check_constraint(
        "banned_combinations_covers_known",
        "banned_combinations",
        "covers IN ('exact', 'any_medicine', 'any_combination', 'at_least')",
    )
    # "other" is new: one ban of 2024 is about an eye ointment, and medoRa counts those as "other".
    set_allowed_forms(f"{FORMS}, 'other'")
    function = previous_function()
    # If step 0011 ever read differently, replace() would change nothing, and bans would silently keep the old meaning.
    if OLD_VERDICT not in function or OLD_MATCH not in function:
        raise RuntimeError("composition_flags() of step 0011 does not have the expected text")
    op.execute(function.replace(OLD_VERDICT, NEW_VERDICT).replace(OLD_MATCH, NEW_MATCH))
    op.alter_column("jan_aushadhi_products", "mrp_paise", nullable=True, comment=NO_PRICE_COMMENT)


def downgrade() -> None:
    """Bring the yes/no column back. The two new kinds become false, "a person has to look", which is the careful answer.

    What the old tables cannot hold is removed: products without a price, and bans for the form "other". Both are copies of
    official lists, and the next load of a snapshot brings them back.
    """
    op.execute("DELETE FROM jan_aushadhi_products WHERE mrp_paise IS NULL")
    op.alter_column("jan_aushadhi_products", "mrp_paise", nullable=False, comment="Printed price of the pack")
    op.execute(
        "DELETE FROM banned_combination_salts WHERE notification IN "
        "(SELECT notification FROM banned_combinations WHERE only_form = 'other')"
    )
    op.execute("DELETE FROM banned_combinations WHERE only_form = 'other'")
    set_allowed_forms(FORMS)
    op.drop_constraint("banned_combinations_covers_known", "banned_combinations")
    op.alter_column("banned_combinations", "covers", new_column_name="names_every_salt", comment=OLD_COMMENT)
    op.execute(
        "ALTER TABLE banned_combinations ALTER COLUMN names_every_salt TYPE boolean USING names_every_salt = 'exact'"
    )
    op.execute(previous_function())
