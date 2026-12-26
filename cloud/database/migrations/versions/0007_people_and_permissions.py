"""People, their jobs, and the permission matrix.

Three different things are kept apart on purpose:
- people: who somebody is. A person belongs to no pharmacy, so the login and a pharmacist's registration number
  stay with the person when the job changes.
- memberships: where somebody works, in which role, from when until when. This is what a pharmacy owns.
- role_permissions: what a role may do. This is the permission matrix, and it is data: the API reads it for every
  request, and the database's own isolation rules (step 0009) read the same rows. There is no second copy.

To change the matrix: write a new migration that changes rows of role_permissions, and update the expected matrix in
tests/support/permission_matrix.py. A test compares the two, so nobody can widen a role by accident.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None

# role, where it applies, second factor needed at login, meaning
ROLES = [
    ("owner", "tenant", True, "Owns the pharmacy business; decides about people and support access"),
    ("pharmacist", "tenant", False, "Registered pharmacist working in one shop"),
    ("cashier", "tenant", False, "Sells at the counter of one shop"),
    ("auditor", "tenant", False, "Reads stock and the audit log, changes nothing"),
    ("government_viewer", "platform", False, "Sees totals over many pharmacies, never a single one"),
    ("sentinel_admin", "platform", True, "medoRa staff; a shop's details only with the owner's consent"),
    ("sentinel_support", "platform", True, "medoRa staff; sees less of a shop than sentinel_admin"),
]

ACTIONS = [
    ("shop.read", "See a shop's name, licence and tax number"),
    ("product.read", "Look up products"),
    ("stock.read", "See stock, batches and movements"),
    ("sale.record", "Record a sale"),
    ("stock.receive", "Record a delivery"),
    ("stock.adjust", "Record returns, expired goods and corrections"),
    ("audit.read", "Read and check the audit log"),
    ("member.read", "See who works in the pharmacy"),
    ("member.manage", "Invite people and end their access"),
    ("duty.read", "See which pharmacist is on duty"),
    ("duty.take", "Go on duty as the responsible pharmacist"),
    ("offline_pass.issue", "Get the pass that lets the counter work without internet"),
    ("consent.decide", "Approve, refuse or end support access to a shop"),
    ("access.request", "Ask an owner for access to a shop"),
    ("aggregate.read", "See totals over many pharmacies"),
]

DESKTOP, OWNER_APP, ADMIN = "desktop", "owner", "admin"

# medoRa staff never read the audit log, not even with consent: consent is given for one shop, but the log is one
# chain for all shops of the business.
# The matrix: role, action, apps in which it is allowed, works without internet, needs the owner's consent.
# An action that is not listed for a role is not allowed.
PERMISSIONS = [
    ("owner", "shop.read", [DESKTOP, OWNER_APP], False, False),
    ("owner", "product.read", [DESKTOP, OWNER_APP], True, False),
    ("owner", "stock.read", [DESKTOP, OWNER_APP], True, False),
    ("owner", "sale.record", [DESKTOP], True, False),
    ("owner", "stock.receive", [DESKTOP], False, False),
    ("owner", "stock.adjust", [DESKTOP], False, False),
    ("owner", "audit.read", [OWNER_APP], False, False),
    ("owner", "member.read", [OWNER_APP], False, False),
    ("owner", "member.manage", [OWNER_APP], False, False),
    ("owner", "duty.read", [DESKTOP, OWNER_APP], True, False),
    ("owner", "offline_pass.issue", [DESKTOP], False, False),
    ("owner", "consent.decide", [OWNER_APP], False, False),
    ("pharmacist", "shop.read", [DESKTOP], False, False),
    ("pharmacist", "product.read", [DESKTOP], True, False),
    ("pharmacist", "stock.read", [DESKTOP], True, False),
    ("pharmacist", "sale.record", [DESKTOP], True, False),
    ("pharmacist", "stock.receive", [DESKTOP], False, False),
    ("pharmacist", "stock.adjust", [DESKTOP], False, False),
    ("pharmacist", "duty.read", [DESKTOP], True, False),
    ("pharmacist", "duty.take", [DESKTOP], False, False),
    ("pharmacist", "offline_pass.issue", [DESKTOP], False, False),
    ("cashier", "shop.read", [DESKTOP], False, False),
    ("cashier", "product.read", [DESKTOP], True, False),
    ("cashier", "stock.read", [DESKTOP], True, False),
    ("cashier", "sale.record", [DESKTOP], True, False),
    ("cashier", "duty.read", [DESKTOP], True, False),
    ("cashier", "offline_pass.issue", [DESKTOP], False, False),
    ("auditor", "shop.read", [OWNER_APP], False, False),
    ("auditor", "product.read", [OWNER_APP], False, False),
    ("auditor", "stock.read", [OWNER_APP], False, False),
    ("auditor", "audit.read", [OWNER_APP], False, False),
    ("auditor", "duty.read", [OWNER_APP], False, False),
    ("government_viewer", "aggregate.read", [ADMIN], False, False),
    ("sentinel_admin", "aggregate.read", [ADMIN], False, False),
    ("sentinel_admin", "access.request", [ADMIN], False, False),
    ("sentinel_admin", "shop.read", [ADMIN], False, True),
    ("sentinel_admin", "product.read", [ADMIN], False, True),
    ("sentinel_admin", "stock.read", [ADMIN], False, True),
    ("sentinel_admin", "duty.read", [ADMIN], False, True),
    ("sentinel_support", "aggregate.read", [ADMIN], False, False),
    ("sentinel_support", "access.request", [ADMIN], False, False),
    ("sentinel_support", "shop.read", [ADMIN], False, True),
    ("sentinel_support", "product.read", [ADMIN], False, True),
    ("sentinel_support", "stock.read", [ADMIN], False, True),
]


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


def create_people() -> None:
    """Create people, their logins, and the registration that belongs to a pharmacist personally."""
    op.create_table(
        "people",
        identifier("person_id", "One human being, for every pharmacy the same"),
        sa.Column("display_name", sa.Text, nullable=False, comment="Name from the first login"),
        moment("created_at", "First login", required=True),
        sa.PrimaryKeyConstraint("person_id", name="people_pkey"),
        sa.CheckConstraint("btrim(display_name) <> ''", name="people_name_not_blank"),
        comment="Everybody who ever signed in. Belongs to no pharmacy",
    )
    op.create_table(
        "person_logins",
        sa.Column("issuer", sa.Text, nullable=False, comment="Address of the identity provider"),
        sa.Column("subject", sa.Text, nullable=False, comment="The provider's own ID for this person"),
        sa.Column("person_id", sa.Uuid, nullable=False),
        # The provider's ID never changes. An e-mail address can change hands, so it is never used to find people.
        sa.PrimaryKeyConstraint("issuer", "subject", name="person_logins_pkey"),
        sa.ForeignKeyConstraint(["person_id"], ["people.person_id"], name="person_logins_person_fkey"),
        comment="Which login belongs to which person",
    )
    op.create_table(
        "pharmacist_profiles",
        sa.Column("person_id", sa.Uuid, nullable=False),
        sa.Column(
            "council_number",
            sa.Text,
            nullable=False,
            comment="Kerala State Pharmacy Council registration, as the person entered it; not checked with the council",
        ),
        sa.Column("hpr_id", sa.Text, comment="Healthcare Professionals Registry ID; empty until it is used"),
        moment("updated_at", "Last change", required=True),
        sa.PrimaryKeyConstraint("person_id", name="pharmacist_profiles_pkey"),
        sa.ForeignKeyConstraint(["person_id"], ["people.person_id"], name="pharmacist_profiles_person_fkey"),
        sa.UniqueConstraint("council_number", name="pharmacist_profiles_council_number_unique"),
        sa.UniqueConstraint("hpr_id", name="pharmacist_profiles_hpr_id_unique"),
        sa.CheckConstraint("btrim(council_number) <> ''", name="pharmacist_profiles_council_not_blank"),
        sa.CheckConstraint("btrim(hpr_id) <> ''", name="pharmacist_profiles_hpr_not_blank"),
        comment="A pharmacist's registration. Belongs to the person and moves with them to a new shop",
    )


def create_matrix() -> None:
    """Create the permission matrix and fill it."""
    roles = op.create_table(
        "roles",
        sa.Column("role", sa.Text, nullable=False),
        sa.Column(
            "scope", sa.Text, nullable=False, comment="tenant: in one pharmacy. platform: medoRa itself"
        ),
        sa.Column(
            "needs_second_factor", sa.Boolean, nullable=False, comment="True: a password alone is not enough"
        ),
        sa.Column("description", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("role", name="roles_pkey"),
        sa.UniqueConstraint("role", "scope", name="roles_scope_unique"),
        sa.CheckConstraint("scope IN ('tenant', 'platform')", name="roles_scope_known"),
        comment="Rows of the permission matrix",
    )
    actions = op.create_table(
        "actions",
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("action", name="actions_pkey"),
        comment="Columns of the permission matrix",
    )
    permissions = op.create_table(
        "role_permissions",
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("action", sa.Text, nullable=False),
        sa.Column("apps", postgresql.ARRAY(sa.Text), nullable=False, comment="Apps in which it is allowed"),
        sa.Column("works_offline", sa.Boolean, nullable=False, comment="True: part of the offline pass"),
        sa.Column("needs_consent", sa.Boolean, nullable=False, comment="True: only while an owner allows it"),
        sa.PrimaryKeyConstraint("role", "action", name="role_permissions_pkey"),
        sa.ForeignKeyConstraint(["role"], ["roles.role"], name="role_permissions_role_fkey"),
        sa.ForeignKeyConstraint(["action"], ["actions.action"], name="role_permissions_action_fkey"),
        sa.CheckConstraint(
            "cardinality(apps) > 0 AND apps <@ ARRAY['desktop', 'owner', 'admin']",
            name="role_permissions_apps_known",
        ),
        sa.CheckConstraint(
            "NOT works_offline OR 'desktop' = ANY (apps)", name="role_permissions_offline_is_desktop"
        ),
        comment="The permission matrix. A pair that is missing here is not allowed",
    )
    role_columns = ("role", "scope", "needs_second_factor", "description")
    op.bulk_insert(roles, [dict(zip(role_columns, row, strict=True)) for row in ROLES])
    op.bulk_insert(actions, [dict(zip(("action", "description"), row, strict=True)) for row in ACTIONS])
    permission_columns = ("role", "action", "apps", "works_offline", "needs_consent")
    op.bulk_insert(permissions, [dict(zip(permission_columns, row, strict=True)) for row in PERMISSIONS])


def create_memberships() -> None:
    """Create the jobs in pharmacies, the invitations that lead to them, and medoRa's own staff."""
    # A role may only be used where it belongs. The scope is stored next to the role and fixed by a check, and the
    # link to roles compares both, so "government_viewer in a pharmacy" cannot be stored.
    tenant_scope = sa.CheckConstraint("scope = 'tenant'", name="memberships_scope_is_tenant")
    # Pharmacists and cashiers work in one shop. Owners and auditors have the whole business: the audit log is one
    # chain for all shops of a tenant, so somebody who may read it sees something of every shop anyway.
    shop_rule = "(role IN ('owner', 'auditor')) = (shop_id IS NULL)"
    op.create_table(
        "memberships",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        identifier("membership_id", "One job of one person"),
        sa.Column("person_id", sa.Uuid, nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("scope", sa.Text, nullable=False, server_default="tenant", comment="Always tenant"),
        sa.Column("shop_id", sa.Uuid, comment="The only shop this person may see; empty: all shops"),
        moment("started_at", "First day", required=True),
        moment("ended_at", "Access ended; empty: still active"),
        sa.PrimaryKeyConstraint("tenant_id", "membership_id", name="memberships_pkey"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="memberships_tenant_fkey"),
        sa.ForeignKeyConstraint(["person_id"], ["people.person_id"], name="memberships_person_fkey"),
        sa.ForeignKeyConstraint(
            ["role", "scope"], ["roles.role", "roles.scope"], name="memberships_role_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name="memberships_shop_fkey"
        ),
        tenant_scope,
        sa.CheckConstraint(shop_rule, name="memberships_shop_fits_role"),
        sa.CheckConstraint("ended_at >= started_at", name="memberships_end_after_start"),
        comment="Who works where, in which role. Ended jobs stay as history",
    )
    # One active job per person and shop, so a request can never belong to two roles at once.
    op.create_index(
        "memberships_one_active",
        "memberships",
        ["tenant_id", "person_id", "shop_id"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
        postgresql_nulls_not_distinct=True,
    )
    op.create_index("memberships_by_person", "memberships", ["person_id"])
    op.create_table(
        "invitations",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        identifier("invitation_id", "One invitation"),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("scope", sa.Text, nullable=False, server_default="tenant", comment="Always tenant"),
        sa.Column("shop_id", sa.Uuid, comment="Shop of the job; empty: all shops"),
        sa.Column(
            "code_hash",
            sa.LargeBinary,
            nullable=False,
            comment="SHA-256 of the secret code. The code itself is shown once and never stored",
        ),
        sa.Column("invited_by", sa.Uuid, comment="Empty for the first owner, who is set up by medoRa"),
        moment("created_at", "When it was made", required=True),
        moment("expires_at", "Useless from then on", required=True),
        moment("accepted_at", "When it was used; it works only once"),
        sa.PrimaryKeyConstraint("tenant_id", "invitation_id", name="invitations_pkey"),
        sa.UniqueConstraint("code_hash", name="invitations_code_unique"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="invitations_tenant_fkey"),
        sa.ForeignKeyConstraint(["invited_by"], ["people.person_id"], name="invitations_inviter_fkey"),
        sa.ForeignKeyConstraint(
            ["role", "scope"], ["roles.role", "roles.scope"], name="invitations_role_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name="invitations_shop_fkey"
        ),
        sa.CheckConstraint("scope = 'tenant'", name="invitations_scope_is_tenant"),
        sa.CheckConstraint(shop_rule, name="invitations_shop_fits_role"),
        sa.CheckConstraint("octet_length(code_hash) = 32", name="invitations_hash_length"),
        sa.CheckConstraint("expires_at > created_at", name="invitations_expire_later"),
        comment="Open and used invitations. Accepting one is the only way to get a job in a pharmacy",
    )
    op.create_table(
        "platform_staff",
        sa.Column("person_id", sa.Uuid, nullable=False),
        sa.Column("role", sa.Text, nullable=False),
        sa.Column("scope", sa.Text, nullable=False, server_default="platform", comment="Always platform"),
        moment("started_at", "First day", required=True),
        moment("ended_at", "Access ended; empty: still active"),
        sa.PrimaryKeyConstraint("person_id", name="platform_staff_pkey"),
        sa.ForeignKeyConstraint(["person_id"], ["people.person_id"], name="platform_staff_person_fkey"),
        sa.ForeignKeyConstraint(
            ["role", "scope"], ["roles.role", "roles.scope"], name="platform_staff_role_fkey"
        ),
        sa.CheckConstraint("scope = 'platform'", name="platform_staff_scope_is_platform"),
        comment="medoRa's own staff and government viewers. Changed only by an administrator, not by the API",
    )


def upgrade() -> None:
    """Create people first, because jobs point at them."""
    create_people()
    create_matrix()
    create_memberships()


def downgrade() -> None:
    """Remove everything in the opposite order."""
    for table in (
        "platform_staff",
        "invitations",
        "memberships",
        "role_permissions",
        "actions",
        "roles",
        "pharmacist_profiles",
        "person_logins",
        "people",
    ):
        op.drop_table(table)
