"""Feature flags, experiments and exposures from Phase 1.

Phase 1 created these three tables from a loose SQL file. From Phase 2 on, migrations are the only way tables
are created, so that file is gone and the same tables start here, unchanged.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def moment(name: str) -> sa.Column[object]:
    """A point in time that is filled in with "now" if nothing is given. Stored with its time zone, in UTC."""
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    """Create the three tables."""
    op.create_table(
        "feature_flags",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("flag_key", sa.String(255), nullable=False, comment="Name of the switch"),
        sa.Column("shop_id", sa.String(255), comment="Empty: the setting for everyone. Filled: for one shop"),
        sa.Column("enabled", sa.Boolean, nullable=False),
        moment("created_at"),
        moment("updated_at"),
        comment="On/off switches for features, for everyone or for one shop",
    )
    # A normal unique rule treats two empty shop_id values as different, which would allow two global settings
    # for one flag. Two partial indexes close that gap: one for global rows, one for shop rows.
    op.create_index(
        "uq_feature_flags_global",
        "feature_flags",
        ["flag_key"],
        unique=True,
        postgresql_where=sa.text("shop_id IS NULL"),
    )
    op.create_index(
        "uq_feature_flags_shop",
        "feature_flags",
        ["flag_key", "shop_id"],
        unique=True,
        postgresql_where=sa.text("shop_id IS NOT NULL"),
    )
    op.create_table(
        "experiments",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("experiment_key", sa.String(255), nullable=False),
        sa.Column("variants", postgresql.JSONB, nullable=False, comment="Variant names with their weights"),
        sa.Column("status", sa.Text, nullable=False),
        moment("created_at"),
        sa.UniqueConstraint("experiment_key", name="experiments_experiment_key_key"),
        sa.CheckConstraint("status IN ('draft', 'running', 'stopped')", name="experiments_status_check"),
        comment="Experiments that compare variants between shops",
    )
    op.create_table(
        "exposures",
        sa.Column("id", sa.BigInteger, primary_key=True),
        sa.Column("experiment_key", sa.String(255), nullable=False),
        sa.Column("shop_id", sa.String(255), nullable=False),
        sa.Column("variant", sa.String(255), nullable=False),
        moment("exposed_at"),
        sa.ForeignKeyConstraint(
            ["experiment_key"], ["experiments.experiment_key"], name="exposures_experiment_key_fkey"
        ),
        # One row per shop and experiment, so reporting the same exposure twice is harmless.
        sa.UniqueConstraint("experiment_key", "shop_id", name="uq_exposures_key_shop"),
        comment="Which shop saw which variant of an experiment",
    )


def downgrade() -> None:
    """Remove the three tables. exposures goes first because it points at experiments."""
    op.drop_table("exposures")
    op.drop_table("experiments")
    op.drop_table("feature_flags")
