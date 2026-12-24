"""Tenant isolation: the database itself hides other tenants' rows.

In v1, forgetting "WHERE tenant_id = ..." in a single query showed one pharmacy's data to another, and that
happened in several places. Here PostgreSQL adds that condition to every query by itself (Row-Level Security).
A forgotten filter then returns fewer rows, never somebody else's.

How it works:
1. Before a program does anything for a tenant, it stores the tenant's ID in the setting app.tenant_id.
2. current_tenant_id() reads that setting.
3. Each table has a policy: only rows where tenant_id = current_tenant_id() exist, as far as the query can see.
4. If the setting is missing, current_tenant_id() is empty, nothing is equal to empty, and no rows are visible.

The rules bind the role medora_app, which the API uses. PostgreSQL superusers ignore them, so the API refuses
to start as one (see cloud/database/connection.py).
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

# Private tables: every row belongs to exactly one tenant.
TENANT_TABLES = ["tenants", "shops", "suppliers", "batches", "device_units", "stock_movements"]
# Shared lists without any private rows. The app may read them; only the catalogue import may change them.
SHARED_TABLES = ["categories", "manufacturers", "salts"]
# Details that are as visible as the product they describe.
PRODUCT_DETAIL_TABLES = ["product_compositions", "product_devices"]

CREATE_CURRENT_TENANT = """
CREATE FUNCTION current_tenant_id() RETURNS uuid
LANGUAGE sql STABLE PARALLEL SAFE
-- true: a missing setting gives NULL instead of an error. nullif: after a transaction ends, PostgreSQL leaves an
-- empty text behind, which must also count as "no tenant".
AS $$ SELECT nullif(current_setting('app.tenant_id', true), '')::uuid $$
"""

# Roles belong to the whole database server, not to one database, so the role may already exist.
CREATE_APP_ROLE = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'medora_app') THEN
        CREATE ROLE medora_app NOLOGIN NOSUPERUSER NOBYPASSRLS;
    END IF;
END
$$
"""


def protect_tenant_tables() -> None:
    """Switch on isolation for the private tables, for reading and for writing."""
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        # Normally a table's owner is exempt. FORCE removes that exemption, so a program that connects with the
        # owner's account by mistake is isolated as well.
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        # USING decides which rows can be seen; WITH CHECK decides which rows may be written. The SELECT around the
        # function makes PostgreSQL call it once per query instead of once per row.
        op.execute(
            f"CREATE POLICY {table}_own_tenant ON {table} "
            "USING (tenant_id = (SELECT current_tenant_id())) "
            "WITH CHECK (tenant_id = (SELECT current_tenant_id()))"
        )
        op.execute(f"GRANT SELECT ON {table} TO medora_app")


def protect_products() -> None:
    """Let every tenant read the shared catalogue plus its own products, but write only its own."""
    op.execute("ALTER TABLE products ENABLE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY products_read ON products FOR SELECT "
        "USING (owner_tenant_id IS NULL OR owner_tenant_id = (SELECT current_tenant_id()))"
    )
    op.execute(
        "CREATE POLICY products_add ON products FOR INSERT "
        "WITH CHECK (owner_tenant_id = (SELECT current_tenant_id()))"
    )
    op.execute(
        "CREATE POLICY products_change ON products FOR UPDATE "
        "USING (owner_tenant_id = (SELECT current_tenant_id())) "
        "WITH CHECK (owner_tenant_id = (SELECT current_tenant_id()))"
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON products TO medora_app")

    for table in PRODUCT_DETAIL_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        # The inner query on products is itself filtered by the policy above, so "the product is visible" is enough.
        op.execute(
            f"CREATE POLICY {table}_read ON {table} FOR SELECT "
            f"USING (EXISTS (SELECT 1 FROM products WHERE products.product_id = {table}.product_id))"
        )
        op.execute(
            f"CREATE POLICY {table}_add ON {table} FOR INSERT "
            f"WITH CHECK (EXISTS (SELECT 1 FROM products WHERE products.product_id = {table}.product_id "
            "AND products.owner_tenant_id = (SELECT current_tenant_id())))"
        )
        op.execute(f"GRANT SELECT, INSERT ON {table} TO medora_app")


def upgrade() -> None:
    """Create the role and the policies, and give the app only the permissions it needs."""
    op.execute(CREATE_APP_ROLE)
    op.execute(CREATE_CURRENT_TENANT)
    protect_tenant_tables()
    protect_products()
    for table in SHARED_TABLES:
        op.execute(f"GRANT SELECT ON {table} TO medora_app")
    op.execute("GRANT INSERT, UPDATE ON suppliers TO medora_app")
    op.execute("GRANT INSERT, UPDATE ON device_units TO medora_app")
    op.execute("GRANT INSERT ON batches TO medora_app")
    # Only INSERT: the app cannot change or delete a movement, even before the append-only trigger is asked.
    op.execute("GRANT INSERT ON stock_movements TO medora_app")


def downgrade() -> None:
    """Remove policies and permissions. The role stays, because other databases on the server may use it."""
    for table in SHARED_TABLES:
        op.execute(f"REVOKE ALL ON {table} FROM medora_app")
    for table in PRODUCT_DETAIL_TABLES:
        op.execute(f"REVOKE ALL ON {table} FROM medora_app")
        op.execute(f"DROP POLICY {table}_read ON {table}")
        op.execute(f"DROP POLICY {table}_add ON {table}")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute("REVOKE ALL ON products FROM medora_app")
    for policy in ("products_read", "products_add", "products_change"):
        op.execute(f"DROP POLICY {policy} ON products")
    op.execute("ALTER TABLE products DISABLE ROW LEVEL SECURITY")
    for table in TENANT_TABLES:
        op.execute(f"REVOKE ALL ON {table} FROM medora_app")
        op.execute(f"DROP POLICY {table}_own_tenant ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    op.execute("DROP FUNCTION current_tenant_id()")
