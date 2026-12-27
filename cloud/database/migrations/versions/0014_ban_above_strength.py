"""A ban can start above an amount: "all oral formulations containing nimesulide above 100 mg" (December 2025).

Until now the strengths of a ban were exact. The new column above_strength turns them into a limit: more than this is forbidden,
the amount itself is allowed.
"""

import importlib

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None

OLD_STRENGTHS = "AND (NOT listed.has_strengths OR own_strengths = listed.strengths)"
# Each strength is a text of three words: the salt, the amount and the unit (see strength_key in step 0010). The amounts are
# compared as numbers, because as text "200" would be smaller than "50".
NEW_STRENGTHS = """AND (NOT listed.has_strengths
           OR (NOT ban.above_strength AND own_strengths = listed.strengths)
           OR (ban.above_strength AND EXISTS (
                   SELECT 1 FROM unnest(own_strengths) own, unnest(listed.strengths) allowed
                   WHERE split_part(own, ' ', 1) = split_part(allowed, ' ', 1)
                     AND split_part(own, ' ', 3) = split_part(allowed, ' ', 3)
                     AND split_part(own, ' ', 2)::numeric > split_part(allowed, ' ', 2)::numeric)))"""


def previous_function() -> str:
    """The text of composition_flags() after step 0012, ready to replace the present one."""
    # The file name begins with a digit, so "import" cannot name it, but import_module can.
    before = importlib.import_module("cloud.database.migrations.versions.0012_ban_scope")
    text: str = before.previous_function()
    return text.replace(before.OLD_VERDICT, before.NEW_VERDICT).replace(before.OLD_MATCH, before.NEW_MATCH)


def upgrade() -> None:
    """Add the column and let the function use it."""
    op.add_column(
        "banned_combinations",
        sa.Column(
            "above_strength",
            sa.Boolean,
            nullable=False,
            server_default=sa.false(),
            comment="True: the strengths are limits, and only more than that is banned",
        ),
    )
    function = previous_function()
    # If the text ever read differently, replace() would change nothing, and the limit would silently be ignored.
    if OLD_STRENGTHS not in function:
        raise RuntimeError("composition_flags() of step 0012 does not have the expected text")
    op.execute(function.replace(OLD_STRENGTHS, NEW_STRENGTHS))


def downgrade() -> None:
    """Bring the old function back. Bans with a limit are removed: the old table would read them as exact strengths.

    They are copies of official texts, and the next load of a snapshot brings them back.
    """
    op.execute(previous_function())
    op.execute(
        "DELETE FROM banned_combination_salts WHERE notification IN "
        "(SELECT notification FROM banned_combinations WHERE above_strength)"
    )
    op.execute("DELETE FROM banned_combinations WHERE above_strength")
    op.drop_column("banned_combinations", "above_strength")
