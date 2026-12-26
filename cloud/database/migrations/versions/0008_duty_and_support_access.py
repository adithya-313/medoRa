"""The pharmacist on duty, support access with the owner's consent, and the memory of used request proofs."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

# Schedule H1 and X are the classes for which a pharmacy keeps a register of every sale.
# TO CHANGE THIS: write a new migration that replaces this function; nothing else knows the list.
CREATE_IS_CONTROLLED = """
CREATE FUNCTION is_controlled_drug(regulatory_class text) RETURNS boolean
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT regulatory_class IN ('schedule_h1', 'schedule_x') $$
"""

# A pharmacist who forgets to go off duty must not be named for sales on the next day. After this time a shift counts as
# over even if nobody ended it. 14 hours covers a shop that is open from 8 in the morning until 9 in the evening.
CREATE_SHIFT_END = """
CREATE FUNCTION duty_shift_end(started_at timestamptz, ended_at timestamptz) RETURNS timestamptz
LANGUAGE sql IMMUTABLE PARALLEL SAFE
-- least() ignores an empty ended_at, so an open shift simply ends after 14 hours.
AS $$ SELECT least(ended_at, started_at + interval '14 hours') $$
"""

# Runs before every new row of the ledger. Example: a cashier sells a Schedule H1 tablet at 18:20. The shift of
# pharmacist Beena in this shop runs since 14:00, so her shift is written into the row. Whatever the program itself
# put into duty_shift_id is replaced, so nobody can name a pharmacist who was not there.
CREATE_ATTRIBUTION = """
CREATE FUNCTION attribute_controlled_sale() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.duty_shift_id := NULL;
    IF NEW.movement_type <> 'sold' OR NOT EXISTS (
        SELECT 1 FROM products
        WHERE product_id = NEW.product_id AND is_controlled_drug(products.regulatory_class)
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


def identifier(name: str, comment: str) -> sa.Column[object]:
    """A random unique ID (UUID), made by the database unless the program supplies one."""
    return sa.Column(
        name, sa.Uuid, nullable=False, server_default=sa.text("gen_random_uuid()"), comment=comment
    )


def moment(name: str, comment: str, required: bool = False) -> sa.Column[object]:
    """A point in time in UTC. A required one is filled in with "now" by the database's own clock."""
    default = sa.func.now() if required else None
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=not required, server_default=default, comment=comment
    )


def shop_link(table: str) -> sa.ForeignKeyConstraint:
    """The shop must exist and belong to the same tenant."""
    return sa.ForeignKeyConstraint(
        ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name=f"{table}_shop_fkey"
    )


def create_duty() -> None:
    """Create the shifts and connect controlled sales with them."""
    op.execute(CREATE_IS_CONTROLLED)
    op.execute(CREATE_SHIFT_END)
    op.create_table(
        "duty_shifts",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        identifier("shift_id", "One time on duty"),
        sa.Column("shop_id", sa.Uuid, nullable=False),
        sa.Column("person_id", sa.Uuid, nullable=False, comment="The responsible pharmacist"),
        # Copied as they were on this day, like the licences on a batch. The shop must be able to show its register
        # for years, also after the pharmacist has left and the shop can no longer read the personal profile.
        sa.Column("pharmacist_name", sa.Text, nullable=False, comment="Name on this day"),
        sa.Column("council_number", sa.Text, nullable=False, comment="Registration number on this day"),
        moment("started_at", "On duty from", required=True),
        moment("ended_at", "Off duty; empty: still on duty, at most 14 hours"),
        sa.PrimaryKeyConstraint("tenant_id", "shift_id", name="duty_shifts_pkey"),
        shop_link("duty_shifts"),
        sa.ForeignKeyConstraint(["person_id"], ["people.person_id"], name="duty_shifts_person_fkey"),
        sa.CheckConstraint("ended_at >= started_at", name="duty_shifts_end_after_start"),
        comment="Which pharmacist was responsible in which shop, and when",
    )
    op.create_index(
        "duty_shifts_one_open",
        "duty_shifts",
        ["tenant_id", "shop_id"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_index("duty_shifts_by_time", "duty_shifts", ["tenant_id", "shop_id", "started_at"])
    op.add_column(
        "stock_movements",
        sa.Column(
            "duty_shift_id",
            sa.Uuid,
            comment="For sales of controlled drugs: the shift of the responsible pharmacist. Set by the database",
        ),
    )
    op.create_foreign_key(
        "stock_movements_duty_fkey",
        "stock_movements",
        "duty_shifts",
        ["tenant_id", "duty_shift_id"],
        ["tenant_id", "shift_id"],
    )
    op.execute(CREATE_ATTRIBUTION)
    op.execute(
        "CREATE TRIGGER stock_movements_controlled_sale BEFORE INSERT ON stock_movements "
        "FOR EACH ROW EXECUTE FUNCTION attribute_controlled_sale()"
    )


def create_access_requests() -> None:
    """Create the requests with which medoRa staff ask an owner for access to one shop."""
    op.create_table(
        "access_requests",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        identifier("request_id", "One request; the staff app sends it along while the access is open"),
        sa.Column("shop_id", sa.Uuid, nullable=False, comment="The only shop it is about"),
        sa.Column("requested_by", sa.Uuid, nullable=False, comment="The only person who may use the access"),
        sa.Column("requester_name", sa.Text, nullable=False, comment="Name shown to the owner"),
        sa.Column("reason", sa.Text, nullable=False, comment="Why; shown to the owner"),
        sa.Column("minutes", sa.Integer, nullable=False, comment="How long the access lasts after approval"),
        moment("requested_at", "When staff asked", required=True),
        sa.Column("decision", sa.Text, comment="approved or refused; empty: the owner has not decided"),
        sa.Column("decided_by", sa.Uuid, comment="The owner who decided"),
        moment("decided_at", "When the owner decided"),
        moment("expires_at", "The access ends by itself at this moment"),
        moment("revoked_at", "The owner ended the access earlier"),
        moment("expiry_logged_at", "When the automatic end was written into the audit log"),
        sa.PrimaryKeyConstraint("tenant_id", "request_id", name="access_requests_pkey"),
        shop_link("access_requests"),
        sa.ForeignKeyConstraint(["requested_by"], ["people.person_id"], name="access_requests_person_fkey"),
        sa.ForeignKeyConstraint(["decided_by"], ["people.person_id"], name="access_requests_owner_fkey"),
        sa.CheckConstraint("btrim(reason) <> ''", name="access_requests_reason_not_blank"),
        # Four hours at most: enough for a difficult support case, too short to be forgotten open overnight.
        sa.CheckConstraint("minutes BETWEEN 1 AND 240", name="access_requests_minutes_range"),
        sa.CheckConstraint("decision IN ('approved', 'refused')", name="access_requests_decision_known"),
        sa.CheckConstraint(
            "(decision IS NULL) = (decided_at IS NULL) AND (decision IS NULL) = (decided_by IS NULL)",
            name="access_requests_decision_complete",
        ),
        # Every approval has an end. Without this rule a missing time could mean "forever".
        sa.CheckConstraint(
            "(decision IS NOT DISTINCT FROM 'approved') = (expires_at IS NOT NULL)",
            name="access_requests_approval_expires",
        ),
        sa.CheckConstraint(
            "expires_at <= decided_at + minutes * interval '1 minute'", name="access_requests_not_longer"
        ),
        sa.CheckConstraint(
            "revoked_at IS NULL OR decision = 'approved'", name="access_requests_only_approved_revoked"
        ),
        comment="Support access to one shop: asked by staff, decided by the owner, ends by itself",
    )
    op.create_index("access_requests_by_person", "access_requests", ["requested_by"])


def create_used_proofs() -> None:
    """Create the short memory that makes every signed request work only once."""
    op.create_table(
        "used_proofs",
        sa.Column("proof_hash", sa.LargeBinary, nullable=False, comment="SHA-256 of device key and proof ID"),
        moment("used_at", "When it arrived; deleted once the proof is too old to be accepted", required=True),
        sa.PrimaryKeyConstraint("proof_hash", name="used_proofs_pkey"),
        comment="Request proofs that were used in the last minutes. A second use is a replay and is refused",
    )
    op.create_index("used_proofs_by_time", "used_proofs", ["used_at"])


def upgrade() -> None:
    """Create the three parts."""
    create_duty()
    create_access_requests()
    create_used_proofs()


def downgrade() -> None:
    """Remove everything in the opposite order. The ledger loses only the link to the shifts."""
    op.drop_table("used_proofs")
    op.drop_table("access_requests")
    op.execute("DROP TRIGGER stock_movements_controlled_sale ON stock_movements")
    op.execute("DROP FUNCTION attribute_controlled_sale()")
    op.drop_constraint("stock_movements_duty_fkey", "stock_movements")
    op.drop_column("stock_movements", "duty_shift_id")
    op.drop_table("duty_shifts")
    op.execute("DROP FUNCTION duty_shift_end(timestamptz, timestamptz)")
    op.execute("DROP FUNCTION is_controlled_drug(text)")
