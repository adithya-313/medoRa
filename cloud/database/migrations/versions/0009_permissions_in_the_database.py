"""The database checks the permission matrix as well (Row-Level Security, second layer).

Step 0004 made the database hide other tenants' rows. This step adds "and only what your role may do". The API checks
first and gives the friendly answer. If a route ever forgets its check, the database still returns nothing and
stores nothing, because it reads the same matrix (role_permissions).

How it works. Before the API touches any data, it stores these settings for the running transaction
(see acting_settings in cloud/database/connection.py):

    app.tenant_id    which pharmacy             app.role         in which role
    app.person_id    who                        app.shop_scope   'all' or the ID of one shop
    app.consent_id   the access request, for medoRa staff only

A missing setting never means "everything": without a role nothing is allowed, and without a shop scope no shop is visible.

PERMISSIVE policies (the normal kind) say which rows may be seen; one matching policy is enough. RESTRICTIVE policies are
extra conditions that must all be true as well. The new conditions are restrictive and bind only the role medora_app, so
they can only take away, never add, and administrators and migrations are not affected.

What this cannot do: the settings come from the API. Somebody who fully controls the API's database login can claim any
role. This layer protects against mistakes in our program, not against a stolen database password.
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

FUNCTIONS = {
    "current_acting_role()": """
        CREATE FUNCTION current_acting_role() RETURNS text LANGUAGE sql STABLE PARALLEL SAFE
        AS $$ SELECT nullif(current_setting('app.role', true), '') $$
    """,
    "current_person_id()": """
        CREATE FUNCTION current_person_id() RETURNS uuid LANGUAGE sql STABLE PARALLEL SAFE
        AS $$ SELECT nullif(current_setting('app.person_id', true), '')::uuid $$
    """,
    # True if the running transaction may see all shops of the tenant.
    "sees_all_shops()": """
        CREATE FUNCTION sees_all_shops() RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE
        AS $$ SELECT coalesce(current_setting('app.shop_scope', true) = 'all', false) $$
    """,
    # The only visible shop, or empty. Empty is equal to nothing, so then no shop matches.
    "current_shop_id()": """
        CREATE FUNCTION current_shop_id() RETURNS uuid LANGUAGE sql STABLE PARALLEL SAFE
        AS $$ SELECT CASE WHEN sees_all_shops() THEN NULL
                          ELSE nullif(current_setting('app.shop_scope', true), '')::uuid END $$
    """,
    # Every part of the consent is checked: this request, this pharmacy, this person, this shop, and still open.
    # clock_timestamp() is the real time. now() would stand still at the start of the transaction.
    # PARALLEL SAFE matters for speed: one unmarked function in a rule would stop PostgreSQL from using several processor
    # cores for the whole query.
    "has_active_consent()": """
        CREATE FUNCTION has_active_consent() RETURNS boolean LANGUAGE sql VOLATILE PARALLEL SAFE
        AS $$ SELECT EXISTS (
            SELECT 1 FROM access_requests
            WHERE request_id = nullif(current_setting('app.consent_id', true), '')::uuid
              AND tenant_id = current_tenant_id()
              AND requested_by = current_person_id()
              AND shop_id = current_shop_id()
              AND decision = 'approved'
              AND revoked_at IS NULL
              AND clock_timestamp() < expires_at
        ) $$
    """,
    # The question every policy below asks. CASE guarantees that consent is only looked up where it is needed.
    "current_role_may(text)": """
        CREATE FUNCTION current_role_may(wanted_action text) RETURNS boolean LANGUAGE sql VOLATILE PARALLEL SAFE
        AS $$ SELECT EXISTS (
            SELECT 1 FROM role_permissions
            WHERE role = current_acting_role() AND action = wanted_action
              AND CASE WHEN needs_consent THEN has_active_consent() ELSE true END
        ) $$
    """,
    # Which action a ledger row stands for. The API uses the same function through SQL, so both always agree.
    "action_for_movement(text)": """
        CREATE FUNCTION action_for_movement(movement_type text) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE
        AS $$ SELECT CASE movement_type WHEN 'sold' THEN 'sale.record' WHEN 'received' THEN 'stock.receive'
                                        ELSE 'stock.adjust' END $$
    """,
}

# Accepting an invitation creates a job in a pharmacy the person has no rights in yet. SECURITY DEFINER runs this one step
# with the rights of the function's owner; the API itself has no permission to add a membership in any other way.
# FOR UPDATE makes two acceptances of the same code take turns, so the second one finds it used.
CREATE_ACCEPT = """
CREATE FUNCTION accept_invitation(wanted_code_hash bytea) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    invitation invitations%ROWTYPE;
    new_membership uuid;
BEGIN
    IF current_person_id() IS NULL THEN
        RAISE EXCEPTION 'nobody is signed in' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT * INTO invitation FROM invitations
    WHERE tenant_id = current_tenant_id() AND code_hash = wanted_code_hash
      AND accepted_at IS NULL AND clock_timestamp() < expires_at
    FOR UPDATE;
    IF NOT FOUND THEN
        RETURN NULL;
    END IF;
    UPDATE invitations SET accepted_at = clock_timestamp()
    WHERE tenant_id = invitation.tenant_id AND invitation_id = invitation.invitation_id;
    INSERT INTO memberships (tenant_id, person_id, role, shop_id)
    VALUES (invitation.tenant_id, current_person_id(), invitation.role, invitation.shop_id)
    RETURNING membership_id INTO new_membership;
    RETURN new_membership;
END
$$
"""

# Access ends by itself: has_active_consent() simply becomes false. This function only writes down that it happened.
# It can be called by anybody at any time, because it can do nothing except log ends that are already in the past.
CREATE_LOG_EXPIRED = """
CREATE FUNCTION log_expired_access(new_request_id text) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
DECLARE
    ended access_requests%ROWTYPE;
    logged integer := 0;
BEGIN
    -- SKIP LOCKED: if another request is writing the same entry at this moment, it is not written twice.
    FOR ended IN
        SELECT * FROM access_requests
        WHERE tenant_id = current_tenant_id() AND decision = 'approved' AND revoked_at IS NULL
          AND expiry_logged_at IS NULL AND expires_at <= clock_timestamp()
        ORDER BY expires_at
        FOR UPDATE SKIP LOCKED
    LOOP
        UPDATE access_requests SET expiry_logged_at = clock_timestamp()
        WHERE tenant_id = ended.tenant_id AND request_id = ended.request_id;
        PERFORM append_audit_entry(
            'medoRa (automatic)', 'support.access_expired', 'access_request', ended.request_id::text,
            json_build_object(
                'expired_at', to_char(ended.expires_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
                'shop_id', ended.shop_id
            )::text,
            new_request_id
        );
        logged := logged + 1;
    END LOOP;
    RETURN logged;
END
$$
"""

# Totals over all pharmacies for government viewers and medoRa staff. A total over two pharmacies would tell each of them
# the other one's numbers, so a line only appears if at least five pharmacies are in it. The period is fixed: with free dates,
# somebody could subtract two totals and find a single day or shop.
# The function belongs to its own role, which may read a few columns of all tenants and nothing else.
CREATE_TOTALS = """
CREATE FUNCTION pharmacy_totals()
RETURNS TABLE (product_type text, pharmacies bigint, shops bigint, units_sold bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp
AS $$
BEGIN
    IF NOT current_role_may('aggregate.read') THEN
        RAISE EXCEPTION 'this role may not see totals' USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN QUERY
        SELECT products.product_type, count(DISTINCT sales.tenant_id), count(DISTINCT sales.shop_id),
               (-sum(sales.quantity))::bigint
        FROM stock_movements AS sales
        JOIN products ON products.product_id = sales.product_id
        WHERE sales.movement_type = 'sold' AND sales.occurred_at >= now() - interval '30 days'
        GROUP BY products.product_type
        HAVING count(DISTINCT sales.tenant_id) >= 5
        ORDER BY products.product_type;
END
$$
"""

# Roles belong to the whole database server, so the role may already exist.
CREATE_TOTALS_ROLE = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'medora_totals') THEN
        CREATE ROLE medora_totals NOLOGIN NOSUPERUSER NOBYPASSRLS;
    END IF;
END
$$
"""

NEW_TENANT_TABLES = ["memberships", "invitations", "duty_shifts", "access_requests"]
OWN_TENANT = "tenant_id = (SELECT current_tenant_id())"
SHOP_IN_SCOPE = "((SELECT sees_all_shops()) OR shop_id = (SELECT current_shop_id()))"
ME = "(SELECT current_person_id())"


def may(action: str) -> str:
    """SQL that is true if the acting role may do this. The SELECT makes PostgreSQL ask once per query, not per row."""
    return f"(SELECT current_role_may('{action}'))"


MAY_WRITE_MOVEMENT = (
    "CASE action_for_movement(movement_type) "
    f"WHEN 'sale.record' THEN {may('sale.record')} "
    f"WHEN 'stock.receive' THEN {may('stock.receive')} ELSE {may('stock.adjust')} END"
)

# table, command, condition. Each line becomes one restrictive policy for the API's role.
RULES = [
    ("tenants", "SELECT", may("shop.read")),
    ("shops", "SELECT", f"{may('shop.read')} AND {SHOP_IN_SCOPE}"),
    ("suppliers", "SELECT", may("stock.read")),
    ("suppliers", "INSERT", may("stock.receive")),
    ("suppliers", "UPDATE", may("stock.receive")),
    ("batches", "SELECT", may("stock.read")),
    ("batches", "INSERT", may("stock.receive")),
    ("device_units", "SELECT", f"{may('stock.read')} AND {SHOP_IN_SCOPE}"),
    ("device_units", "INSERT", f"{may('stock.receive')} AND {SHOP_IN_SCOPE}"),
    ("device_units", "UPDATE", f"{may('stock.receive')} AND {SHOP_IN_SCOPE}"),
    ("stock_movements", "SELECT", f"{may('stock.read')} AND {SHOP_IN_SCOPE}"),
    ("stock_movements", "INSERT", f"{MAY_WRITE_MOVEMENT} AND {SHOP_IN_SCOPE}"),
    ("products", "SELECT", may("product.read")),
    ("products", "INSERT", may("stock.receive")),
    ("products", "UPDATE", may("stock.receive")),
    ("product_compositions", "INSERT", may("stock.receive")),
    ("product_devices", "INSERT", may("stock.receive")),
    ("audit_log", "SELECT", may("audit.read")),
    ("audit_chain_heads", "SELECT", may("audit.read")),
    # Everybody may see their own job; other people's jobs need the permission.
    ("memberships", "SELECT", f"{may('member.read')} OR person_id = {ME}"),
    ("memberships", "UPDATE", may("member.manage")),
    ("invitations", "SELECT", may("member.read")),
    ("invitations", "INSERT", f"{may('member.manage')} AND invited_by = {ME}"),
    ("duty_shifts", "SELECT", f"{may('duty.read')} AND {SHOP_IN_SCOPE}"),
    # Only for oneself, and only with the registration number from one's own profile.
    (
        "duty_shifts",
        "INSERT",
        f"{may('duty.take')} AND {SHOP_IN_SCOPE} AND person_id = {ME} AND EXISTS (SELECT 1 FROM pharmacist_profiles "
        "WHERE pharmacist_profiles.person_id = duty_shifts.person_id "
        "AND pharmacist_profiles.council_number = duty_shifts.council_number)",
    ),
    ("duty_shifts", "UPDATE", f"({may('duty.take')} OR {may('member.manage')}) AND {SHOP_IN_SCOPE}"),
    ("access_requests", "SELECT", f"{may('consent.decide')} OR requested_by = {ME}"),
    ("access_requests", "INSERT", f"{may('access.request')} AND requested_by = {ME}"),
    ("access_requests", "UPDATE", may("consent.decide")),
]

# What the API may do at all. UPDATE names single columns, so for example nobody can move a job to another person.
GRANTS = [
    ("SELECT, INSERT", "people"),
    ("SELECT, INSERT", "person_logins"),
    ("SELECT, INSERT, UPDATE", "pharmacist_profiles"),
    ("SELECT", "roles"),
    ("SELECT", "actions"),
    ("SELECT", "role_permissions"),
    ("SELECT, UPDATE (ended_at)", "memberships"),
    ("SELECT, INSERT (tenant_id, role, shop_id, code_hash, invited_by, expires_at)", "invitations"),
    ("SELECT", "platform_staff"),
    (
        "SELECT, INSERT (tenant_id, shop_id, person_id, pharmacist_name, council_number), UPDATE (ended_at)",
        "duty_shifts",
    ),
    (
        "SELECT, INSERT (tenant_id, shop_id, requested_by, requester_name, reason, minutes), "
        "UPDATE (decision, decided_by, decided_at, expires_at, revoked_at)",
        "access_requests",
    ),
    ("SELECT, INSERT, DELETE", "used_proofs"),
]
# The few columns the totals are made of.
TOTALS_GRANTS = [
    ("tenant_id, shop_id, product_id, movement_type, quantity, occurred_at", "stock_movements"),
    ("product_id, product_type", "products"),
    ("role, action, needs_consent", "role_permissions"),
]
DEFINER_FUNCTIONS = ["accept_invitation(bytea)", "log_expired_access(text)", "pharmacy_totals()"]


def policy_name(table: str, command: str) -> str:
    """The name of the restrictive policy, for example stock_movements_role_may_select."""
    return f"{table}_role_may_{command.lower()}"


def protect_people() -> None:
    """Personal tables: everybody sees their own row; a pharmacy sees the people who work there now."""
    for table in ("people", "person_logins", "pharmacist_profiles", "platform_staff"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    # The query on memberships is itself filtered: it only finds jobs in the current pharmacy, and only for roles that
    # may see its staff. When a job ends, the pharmacy loses sight of the person's data at that moment.
    works_here = (
        "EXISTS (SELECT 1 FROM memberships WHERE memberships.person_id = {table}.person_id "
        "AND memberships.tenant_id = (SELECT current_tenant_id()) AND memberships.ended_at IS NULL {more})"
    )
    colleague = works_here.format(table="people", more="")
    employed_pharmacist = works_here.format(
        table="pharmacist_profiles", more="AND memberships.role = 'pharmacist'"
    )
    op.execute(f"CREATE POLICY people_read ON people FOR SELECT USING (person_id = {ME} OR {colleague})")
    op.execute(f"CREATE POLICY people_add ON people FOR INSERT WITH CHECK (person_id = {ME})")
    # At this point nobody knows yet who is asking. The API names the login it has just verified, and only that row exists.
    this_login = "issuer = current_setting('app.login_issuer', true) AND subject = current_setting('app.login_subject', true)"
    op.execute(f"CREATE POLICY person_logins_read ON person_logins FOR SELECT USING ({this_login})")
    op.execute(
        f"CREATE POLICY person_logins_add ON person_logins FOR INSERT WITH CHECK ({this_login} AND person_id = {ME})"
    )
    op.execute(
        "CREATE POLICY pharmacist_profiles_read ON pharmacist_profiles FOR SELECT "
        f"USING (person_id = {ME} OR {employed_pharmacist})"
    )
    op.execute(
        f"CREATE POLICY pharmacist_profiles_add ON pharmacist_profiles FOR INSERT WITH CHECK (person_id = {ME})"
    )
    op.execute(
        "CREATE POLICY pharmacist_profiles_change ON pharmacist_profiles FOR UPDATE "
        f"USING (person_id = {ME}) WITH CHECK (person_id = {ME})"
    )
    op.execute(f"CREATE POLICY platform_staff_read ON platform_staff FOR SELECT USING (person_id = {ME})")


def protect_new_tenant_tables() -> None:
    """Isolate the new tables per tenant in the same way as step 0004."""
    for table in NEW_TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_own_tenant ON {table} USING ({OWN_TENANT}) WITH CHECK ({OWN_TENANT})"
        )
    # After login the API must find out where a person works, before any pharmacy is chosen. Then, and only then, a
    # person sees their own rows of all pharmacies.
    for table, column in (("memberships", "person_id"), ("access_requests", "requested_by")):
        op.execute(
            f"CREATE POLICY {table}_own_person ON {table} FOR SELECT "
            f"USING ((SELECT current_tenant_id()) IS NULL AND {column} = {ME})"
        )


def add_role_rules() -> None:
    """Create one restrictive policy per line of RULES."""
    for table, command, condition in RULES:
        clauses = {
            "SELECT": f"USING ({condition})",
            "INSERT": f"WITH CHECK ({condition})",
            "UPDATE": f"USING ({condition}) WITH CHECK ({condition})",
        }
        op.execute(
            f"CREATE POLICY {policy_name(table, command)} ON {table} AS RESTRICTIVE FOR {command} TO medora_app "
            f"{clauses[command]}"
        )


def create_totals() -> None:
    """Create the totals function and give its role the columns it adds up."""
    op.execute(CREATE_TOTALS_ROLE)
    op.execute(CREATE_TOTALS)
    for columns, table in TOTALS_GRANTS:
        op.execute(f"GRANT SELECT ({columns}) ON {table} TO medora_totals")
    op.execute(
        "CREATE POLICY stock_movements_totals ON stock_movements FOR SELECT TO medora_totals USING (true)"
    )
    # Private products of a pharmacy count towards their product type; their names cannot be read.
    op.execute("CREATE POLICY products_totals ON products FOR SELECT TO medora_totals USING (true)")
    # PostgreSQL only lets a role own a function where it may create things, so that right is lent for one command.
    op.execute("GRANT CREATE ON SCHEMA public TO medora_totals")
    op.execute("ALTER FUNCTION pharmacy_totals() OWNER TO medora_totals")
    op.execute("REVOKE CREATE ON SCHEMA public FROM medora_totals")


def upgrade() -> None:
    """Create the functions first, because the policies use them."""
    for statement in FUNCTIONS.values():
        op.execute(statement)
    protect_new_tenant_tables()
    protect_people()
    add_role_rules()
    op.execute(CREATE_ACCEPT)
    op.execute(CREATE_LOG_EXPIRED)
    create_totals()
    for rights, table in GRANTS:
        op.execute(f"GRANT {rights} ON {table} TO medora_app")
    for signature in DEFINER_FUNCTIONS:
        # New functions may be called by everybody unless that is taken away.
        op.execute(f"REVOKE EXECUTE ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO medora_app")


def downgrade() -> None:
    """Remove everything in the opposite order. The roles stay, because other databases on the server may use them."""
    for rights, table in GRANTS:
        op.execute(f"REVOKE {rights} ON {table} FROM medora_app")
    op.execute("DROP POLICY products_totals ON products")
    op.execute("DROP POLICY stock_movements_totals ON stock_movements")
    for columns, table in TOTALS_GRANTS:
        op.execute(f"REVOKE SELECT ({columns}) ON {table} FROM medora_totals")
    for signature in DEFINER_FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature}")
    for table, command, _ in RULES:
        op.execute(f"DROP POLICY {policy_name(table, command)} ON {table}")
    for table, names in {
        "people": ["read", "add"],
        "person_logins": ["read", "add"],
        "pharmacist_profiles": ["read", "add", "change"],
        "platform_staff": ["read"],
        "memberships": ["own_person", "own_tenant"],
        "access_requests": ["own_person", "own_tenant"],
        "invitations": ["own_tenant"],
        "duty_shifts": ["own_tenant"],
    }.items():
        for name in names:
            op.execute(f"DROP POLICY {table}_{name} ON {table}")
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} DISABLE ROW LEVEL SECURITY")
    for signature in reversed(FUNCTIONS):
        op.execute(f"DROP FUNCTION {signature}")
