"""Recalls: alerts of the authorities and manufacturers, matched with every shelf at once.

THE IDEAS

1. MATCHING HAPPENS IN THE SAME STEP. When an alert is stored, the database compares it with the batches of every pharmacy and freezes
   what fits. When a batch arrives later, it is compared with every stored alert. There is no job that could run too late.

2. TWO ANSWERS, NOT ONE. Batch numbers are not unique in the world: "T-2401" can be a painkiller here and an ointment there.
       frozen     batch number and medicine (or maker and expiry) fit: nobody can sell it any more
       possible   the number fits, but the rest is unclear or was read from a bad scan: the counter sees a warning, a person looks
   A person can turn one into the other or release the batch, always with a reason.

3. NO SALE SLIPS THROUGH. Selling and freezing lock the same row (the batch), so they take turns. Whichever comes second sees what the
   first one did.

4. STATES ARE NEVER CHANGED, only added to. The newest decision counts, and the older ones show an inspector what happened when.
"""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

OWN_TENANT = "tenant_id = (SELECT current_tenant_id())"
APPEND_ONLY = ["safety_alerts", "batch_holds", "hold_decisions", "recall_steps"]
TENANT_TABLES = ["batch_holds", "hold_decisions", "recall_steps"]
ACTIONS = [
    ("recall.read", "See recalls and frozen batches"),
    ("recall.handle", "Freeze or release a batch, and record what was done with it"),
]
DESKTOP, OWNER_APP = "desktop", "owner"
PERMISSIONS = [
    ("owner", "recall.read", [DESKTOP, OWNER_APP]),
    ("owner", "recall.handle", [DESKTOP, OWNER_APP]),
    ("pharmacist", "recall.read", [DESKTOP]),
    ("pharmacist", "recall.handle", [DESKTOP]),
    ("cashier", "recall.read", [DESKTOP]),
    ("auditor", "recall.read", [OWNER_APP]),
]

# "ab-12 " and "AB12" are the same batch number.
CREATE_BATCH_KEY = """
CREATE FUNCTION batch_key(printed text) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT regexp_replace(upper(printed), '[^A-Z0-9]', '', 'g') $$
"""

# Characters that look alike become one, because some lists are scanned paper: "FOI T8O57" and "F01T8057" give the same text.
# Two batches with equal lookalike keys may still be different, so this alone never freezes anything.
CREATE_LOOKALIKE_KEY = """
CREATE FUNCTION lookalike_key(printed text) RETURNS text LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT translate(regexp_replace(upper(printed), '[^A-Z0-9]', '', 'g'), 'OQDILSBZG', '000115826') $$
"""

# The words of a name that say something. "Telmisartan Tablets IP 40 mg" gives {telmisartan}.
CREATE_TELLING_WORDS = """
CREATE FUNCTION telling_words(name text) RETURNS text[] LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$
    SELECT coalesce(array_agg(DISTINCT word), '{}') FROM regexp_split_to_table(lower(name), '[^a-z]+') AS word
    WHERE length(word) >= 4 AND word <> ALL (ARRAY[
        'tablet', 'tablets', 'capsule', 'capsules', 'syrup', 'injection', 'suspension', 'solution', 'oral', 'cream', 'ointment',
        'drops', 'powder', 'with', 'release', 'sustained', 'prolonged', 'extended', 'modified', 'film', 'coated', 'dispersible',
        'gastro', 'resistant', 'enteric', 'sodium', 'potassium', 'calcium', 'hydrochloride', 'sulphate', 'sulfate', 'phosphate',
        'maleate', 'tartrate', 'acid', 'topical', 'infusion', 'paediatric', 'pediatric', 'strength', 'forte', 'plus',
        'limited', 'private', 'pharma', 'pharmaceutical', 'pharmaceuticals', 'laboratories', 'laboratory', 'labs', 'healthcare',
        'health', 'care', 'india', 'indian', 'lifesciences', 'lifescience', 'life', 'sciences', 'science', 'drugs', 'drug',
        'remedies', 'biotech', 'industries', 'industrial', 'company', 'medicare', 'international', 'formulations', 'products'])
$$
"""

# Compares one alert with one batch. NULL: nothing to do with each other.
# Example: the alert says "Telmisartan Tablets IP", batch 24305, expiry September 2026. On the shelf is Telma 40 (its salt is
# Telmisartan), batch 24305, expiry September 2026: frozen. An eye ointment with batch 24305 of another maker: possible.
CREATE_ALERT_FITS = """
CREATE FUNCTION alert_fits(alert safety_alerts, batch batches) RETURNS text LANGUAGE plpgsql STABLE AS $$
DECLARE
    our_names text;
    our_maker text;
    name_fits boolean;
    maker_fits boolean;
    expiry_fits boolean;
BEGIN
    IF alert.owner_tenant_id IS NOT NULL AND alert.owner_tenant_id <> batch.tenant_id THEN
        RETURN NULL;
    END IF;
    IF batch_key(alert.batch_number) <> batch_key(batch.batch_number)
       AND lookalike_key(alert.batch_number) <> lookalike_key(batch.batch_number) THEN
        RETURN NULL;
    END IF;
    -- An alert names the ingredient, our product often the brand. So both count as our name.
    SELECT concat_ws(' ', products.name, string_agg(salts.name, ' ')), max(manufacturers.name) INTO our_names, our_maker
    FROM products LEFT JOIN product_compositions USING (product_id) LEFT JOIN salts USING (salt_id)
    LEFT JOIN manufacturers ON manufacturers.manufacturer_id = coalesce(batch.manufacturer_id, products.manufacturer_id)
    WHERE products.product_id = batch.product_id GROUP BY products.name;
    name_fits := telling_words(alert.product_name) && telling_words(our_names);
    maker_fits := coalesce(telling_words(alert.manufacturer) && telling_words(our_maker), false);
    -- NULL if one side does not know the expiry. Only month and year are printed on packs.
    expiry_fits := date_trunc('month', alert.expires_on) = date_trunc('month', batch.expires_on);
    IF alert.was_read_exactly AND batch_key(alert.batch_number) = batch_key(batch.batch_number)
       AND expiry_fits IS NOT FALSE AND (name_fits OR (maker_fits AND expiry_fits)) THEN
        RETURN 'frozen';
    END IF;
    -- Very short numbers such as "01" are used by everybody. They only count together with the name.
    IF name_fits OR maker_fits OR (length(batch_key(alert.batch_number)) >= 5 AND expiry_fits IS NOT FALSE) THEN
        RETURN 'possible';
    END IF;
    RETURN NULL;
END $$
"""

# Stores the result for one batch. The batch is locked first: a sale of it that is being stored right now is finished before, and
# the next one has to wait and then sees the hold.
CREATE_HOLD = """
CREATE FUNCTION hold_batch(alert safety_alerts, batch batches) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    result text := alert_fits(alert, batch);
BEGIN
    IF result IS NULL THEN
        RETURN;
    END IF;
    PERFORM 1 FROM batches WHERE tenant_id = batch.tenant_id AND batch_id = batch.batch_id FOR UPDATE;
    INSERT INTO batch_holds (tenant_id, batch_id, alert_id, state) VALUES (batch.tenant_id, batch.batch_id, alert.alert_id, result)
    ON CONFLICT DO NOTHING;
END $$
"""
CREATE_MATCH_ALERT = """
CREATE FUNCTION match_new_alert() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    batch batches;
BEGIN
    -- ORDER BY: two imports at the same time lock in the same order and cannot block each other.
    FOR batch IN SELECT * FROM batches WHERE lookalike_key(batch_number) = lookalike_key(NEW.batch_number)
                 ORDER BY tenant_id, batch_id LOOP
        PERFORM hold_batch(NEW, batch);
    END LOOP;
    RETURN NULL;
END $$
"""
CREATE_MATCH_BATCH = """
CREATE FUNCTION match_new_batch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    alert safety_alerts;
BEGIN
    FOR alert IN SELECT * FROM safety_alerts WHERE lookalike_key(batch_number) = lookalike_key(NEW.batch_number) LOOP
        PERFORM hold_batch(alert, NEW);
    END LOOP;
    RETURN NULL;
END $$
"""

# The state of a batch that counts now: for every alert the newest decision of a person, or else the first result; then the strictest.
CREATE_BATCH_RECALL = """
CREATE FUNCTION batch_recall(wanted_batch uuid) RETURNS TABLE (state text, alert text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    SELECT now_state.state, string_agg(alert.product_name || ', batch ' || alert.batch_number || ': ' || alert.reason
                                       || ' (' || alert.reference || ')', '; ' ORDER BY alert.published_on DESC)
    FROM batch_holds hold JOIN safety_alerts alert USING (alert_id)
    CROSS JOIN LATERAL (
        SELECT coalesce((SELECT decision FROM hold_decisions
                         WHERE tenant_id = hold.tenant_id AND hold_id = hold.hold_id ORDER BY decision_id DESC LIMIT 1),
                        hold.state) AS state
    ) now_state
    WHERE hold.tenant_id = current_tenant_id() AND hold.batch_id = wanted_batch AND now_state.state <> 'released'
    GROUP BY now_state.state ORDER BY now_state.state = 'frozen' DESC LIMIT 1
$$
"""

# Every sale writes a stock movement, with or without a bill, so this one place covers all of them.
# FOR KEY SHARE waits if hold_batch() is working on this batch. The question after it is a new statement and therefore sees the result.
CREATE_REFUSE_FROZEN = """
CREATE FUNCTION refuse_frozen_batch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM batches WHERE tenant_id = NEW.tenant_id AND batch_id = NEW.batch_id FOR KEY SHARE;
    IF EXISTS (SELECT 1 FROM batch_recall(NEW.batch_id) WHERE state = 'frozen') THEN
        RAISE EXCEPTION 'this batch is recalled and must not be sold'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'stock_movements_batch_not_recalled';
    END IF;
    RETURN NEW;
END $$
"""

# Decisions are taken one after the other, so the newest is always the last one.
CREATE_DECISION_LOCK = """
CREATE FUNCTION lock_held_batch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM batches JOIN batch_holds USING (tenant_id, batch_id)
    WHERE batches.tenant_id = NEW.tenant_id AND batch_holds.hold_id = NEW.hold_id FOR UPDATE OF batches;
    RETURN NEW;
END $$
"""


def may(action: str) -> str:
    """SQL that is true if the acting role may do this (see step 0009)."""
    return f"(SELECT current_role_may('{action}'))"


RULES = [
    ("batch_holds", "SELECT", may("recall.read")),
    ("hold_decisions", "SELECT", may("recall.read")),
    ("hold_decisions", "INSERT", may("recall.handle")),
    ("recall_steps", "SELECT", may("recall.read")),
    ("recall_steps", "INSERT", may("recall.handle")),
    # A pharmacy can only add its own letters of manufacturers. Public alerts come from the import program.
    ("safety_alerts", "INSERT", f"{may('recall.handle')} AND owner_tenant_id = (SELECT current_tenant_id())"),
]


def text(name: str, comment: str | None = None, nullable: bool = False) -> sa.Column[object]:
    """A text column."""
    return sa.Column(name, sa.Text, nullable=nullable, comment=comment)


def number(name: str) -> sa.Column[object]:
    """A number that counts up by itself."""
    return sa.Column(name, sa.BigInteger, sa.Identity(always=True), nullable=False)


def moment(name: str) -> sa.Column[object]:
    """A moment, filled in by the database's own clock."""
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def to_hold(table: str) -> sa.ForeignKeyConstraint:
    """The link of a row to the frozen batch."""
    return sa.ForeignKeyConstraint(
        ["tenant_id", "hold_id"], ["batch_holds.tenant_id", "batch_holds.hold_id"], name=f"{table}_hold_fkey"
    )


def create_alerts() -> None:
    """Create the list of alerts."""
    op.create_table(
        "safety_alerts",
        sa.Column("alert_id", sa.Uuid, nullable=False, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "owner_tenant_id", sa.Uuid, comment="Empty: public. Filled: a letter that only this pharmacy got"
        ),
        text("alert_key", "Made from source, product and batch, so that reading a list twice adds nothing"),
        text("source", "cdsco, state or manufacturer"),
        text("kind", "nsq (not of standard quality), spurious, adulterated, misbranded or recall"),
        sa.Column(
            "recall_class",
            sa.SmallInteger,
            comment="1: dangerous, 2, or 3: harmless, as in the CDSCO guidelines; empty: not said",
        ),
        text("product_name", "As printed"),
        text("batch_number", "As printed"),
        text("manufacturer", "As printed, often with the address", nullable=True),
        sa.Column("manufactured_on", sa.Date),
        sa.Column("expires_on", sa.Date, comment="Last day of the printed month"),
        text("reason", "Why, for example the test that failed"),
        text("reference", "Where it stands, such as the title and row of a list"),
        text("source_url", nullable=True),
        sa.Column("published_on", sa.Date, nullable=False),
        sa.Column(
            "was_read_exactly",
            sa.Boolean,
            nullable=False,
            server_default=sa.true(),
            comment="False: read from scanned paper, so characters can be wrong. Such an alert never freezes by itself",
        ),
        moment("received_at"),
        sa.PrimaryKeyConstraint("alert_id", name="safety_alerts_pkey"),
        sa.UniqueConstraint(
            "alert_key", "owner_tenant_id", name="safety_alerts_once", postgresql_nulls_not_distinct=True
        ),
        sa.ForeignKeyConstraint(["owner_tenant_id"], ["tenants.tenant_id"], name="safety_alerts_owner_fkey"),
        sa.CheckConstraint("source IN ('cdsco', 'state', 'manufacturer')", name="safety_alerts_source_known"),
        sa.CheckConstraint(
            "kind IN ('nsq', 'spurious', 'adulterated', 'misbranded', 'recall')",
            name="safety_alerts_kind_known",
        ),
        sa.CheckConstraint("recall_class BETWEEN 1 AND 3", name="safety_alerts_class_known"),
        sa.CheckConstraint("batch_key(batch_number) <> ''", name="safety_alerts_batch_filled"),
        sa.CheckConstraint("btrim(product_name) <> ''", name="safety_alerts_product_filled"),
        comment="Alerts about bad batches, from authorities and manufacturers",
    )
    op.execute("CREATE INDEX safety_alerts_by_batch ON safety_alerts (lookalike_key(batch_number))")
    op.execute("CREATE INDEX batches_by_lookalike ON batches (lookalike_key(batch_number))")


def create_holds() -> None:
    """Create holds, decisions and the record of what was done."""
    op.create_table(
        "batch_holds",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        number("hold_id"),
        sa.Column("batch_id", sa.Uuid, nullable=False),
        sa.Column("alert_id", sa.Uuid, nullable=False),
        text("state", "First result of the comparison: frozen or possible"),
        moment("created_at"),
        sa.PrimaryKeyConstraint("tenant_id", "hold_id", name="batch_holds_pkey"),
        sa.UniqueConstraint("tenant_id", "batch_id", "alert_id", name="batch_holds_once"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "batch_id"],
            ["batches.tenant_id", "batches.batch_id"],
            name="batch_holds_batch_fkey",
        ),
        sa.ForeignKeyConstraint(["alert_id"], ["safety_alerts.alert_id"], name="batch_holds_alert_fkey"),
        sa.CheckConstraint("state IN ('frozen', 'possible')", name="batch_holds_state_known"),
        comment="Batches of a pharmacy that an alert names. Written only by the database itself",
    )
    op.create_table(
        "hold_decisions",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        number("decision_id"),
        sa.Column("hold_id", sa.BigInteger, nullable=False),
        text("decision", "frozen: it is this medicine. released: it is another one, it may be sold"),
        text("reason", "What was compared"),
        text("actor"),
        moment("decided_at"),
        sa.PrimaryKeyConstraint("tenant_id", "decision_id", name="hold_decisions_pkey"),
        to_hold("hold_decisions"),
        sa.CheckConstraint("decision IN ('frozen', 'released')", name="hold_decisions_known"),
        sa.CheckConstraint("btrim(reason) <> ''", name="hold_decisions_have_reason"),
        comment="What a person decided about a held batch. The newest decision counts",
    )
    op.create_table(
        "recall_steps",
        sa.Column("tenant_id", sa.Uuid, nullable=False),
        number("step_id"),
        sa.Column("hold_id", sa.BigInteger, nullable=False),
        sa.Column("shop_id", sa.Uuid, nullable=False),
        text("step", "returned_to_supplier, supplier_informed or inspector_informed"),
        sa.Column("units", sa.Integer, nullable=False, comment="Base units it is about"),
        sa.Column("movement_id", sa.BigInteger, comment="For a return: the stock movement"),
        text("note", "To whom, and the number of the letter or delivery note"),
        text("actor"),
        moment("recorded_at"),
        sa.PrimaryKeyConstraint("tenant_id", "step_id", name="recall_steps_pkey"),
        to_hold("recall_steps"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name="recall_steps_shop_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "movement_id"],
            ["stock_movements.tenant_id", "stock_movements.movement_id"],
            name="recall_steps_movement_fkey",
        ),
        sa.CheckConstraint(
            "step IN ('returned_to_supplier', 'supplier_informed', 'inspector_informed')",
            name="recall_steps_known",
        ),
        sa.CheckConstraint(
            "(step = 'returned_to_supplier') = (movement_id IS NOT NULL)",
            name="recall_steps_return_moves_stock",
        ),
        sa.CheckConstraint("units >= 0", name="recall_steps_units_sensible"),
        sa.CheckConstraint("btrim(note) <> ''", name="recall_steps_have_note"),
        comment="What the shop did about a recall, as the CDSCO guidelines ask for",
    )


def protect_tables() -> None:
    """Isolation per tenant, role rules, append-only triggers and grants."""
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_own_tenant ON {table} USING ({OWN_TENANT}) WITH CHECK ({OWN_TENANT})"
        )
    op.execute("ALTER TABLE safety_alerts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE safety_alerts FORCE ROW LEVEL SECURITY")
    op.execute(
        "CREATE POLICY safety_alerts_public_or_own ON safety_alerts "
        "USING (owner_tenant_id IS NULL OR owner_tenant_id = (SELECT current_tenant_id()))"
    )
    for table, command, condition in RULES:
        clause = f"USING ({condition})" if command == "SELECT" else f"WITH CHECK ({condition})"
        op.execute(
            f"CREATE POLICY {table}_role_may_{command.lower()} ON {table} AS RESTRICTIVE FOR {command} "
            f"TO medora_app {clause}"
        )
    for table in APPEND_ONLY:
        op.execute(
            f"CREATE TRIGGER {table}_append_only BEFORE UPDATE OR DELETE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
        )
        op.execute(
            f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
        )
    for rights, table in (
        ("SELECT, INSERT", "safety_alerts"),
        ("SELECT", "batch_holds"),
        ("SELECT, INSERT (tenant_id, hold_id, decision, reason, actor)", "hold_decisions"),
        (
            "SELECT, INSERT (tenant_id, hold_id, shop_id, step, units, movement_id, note, actor)",
            "recall_steps",
        ),
    ):
        op.execute(f"GRANT {rights} ON {table} TO medora_app")


TRIGGERS = [
    "safety_alerts_match AFTER INSERT ON safety_alerts FOR EACH ROW EXECUTE FUNCTION match_new_alert()",
    "batches_match AFTER INSERT ON batches FOR EACH ROW EXECUTE FUNCTION match_new_batch()",
    "hold_decisions_lock BEFORE INSERT ON hold_decisions FOR EACH ROW EXECUTE FUNCTION lock_held_batch()",
    "stock_movements_not_recalled BEFORE INSERT ON stock_movements FOR EACH ROW WHEN (NEW.movement_type = 'sold') "
    "EXECUTE FUNCTION refuse_frozen_batch()",
]


def upgrade() -> None:
    """Create tables, functions, triggers and permissions."""
    op.execute(CREATE_BATCH_KEY)
    op.execute(CREATE_LOOKALIKE_KEY)
    create_alerts()
    create_holds()
    for statement in (
        CREATE_TELLING_WORDS,
        CREATE_ALERT_FITS,
        CREATE_HOLD,
        CREATE_MATCH_ALERT,
        CREATE_MATCH_BATCH,
        CREATE_BATCH_RECALL,
        CREATE_REFUSE_FROZEN,
        CREATE_DECISION_LOCK,
    ):
        op.execute(statement)
    for trigger in TRIGGERS:
        op.execute(f"CREATE TRIGGER {trigger}")
    op.execute("REVOKE EXECUTE ON FUNCTION hold_batch(safety_alerts, batches) FROM PUBLIC")
    op.execute("REVOKE EXECUTE ON FUNCTION batch_recall(uuid) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION batch_recall(uuid) TO medora_app")
    for action, description in ACTIONS:
        op.execute(f"INSERT INTO actions (action, description) VALUES ('{action}', '{description}')")
    for role, action, apps in PERMISSIONS:
        app_list = ", ".join(f"'{app}'" for app in apps)
        op.execute(
            "INSERT INTO role_permissions (role, action, apps, works_offline, needs_consent) "
            f"VALUES ('{role}', '{action}', ARRAY[{app_list}], false, false)"
        )
    protect_tables()


def downgrade() -> None:
    """Remove everything in the opposite order."""
    names = ", ".join(f"'{action}'" for action, _ in ACTIONS)
    op.execute(f"DELETE FROM role_permissions WHERE action IN ({names})")
    op.execute(f"DELETE FROM actions WHERE action IN ({names})")
    op.execute("DROP TRIGGER stock_movements_not_recalled ON stock_movements")
    op.execute("DROP TRIGGER batches_match ON batches")
    op.execute("DROP INDEX batches_by_lookalike")
    op.execute("DROP FUNCTION batch_recall(uuid)")
    op.execute("DROP FUNCTION hold_batch(safety_alerts, batches)")
    op.execute("DROP FUNCTION alert_fits(safety_alerts, batches)")
    for table in ("recall_steps", "hold_decisions", "batch_holds", "safety_alerts"):
        op.drop_table(table)
    for function in (
        "lock_held_batch()",
        "refuse_frozen_batch()",
        "match_new_batch()",
        "match_new_alert()",
        "telling_words(text)",
        "lookalike_key(text)",
        "batch_key(text)",
    ):
        op.execute(f"DROP FUNCTION {function}")
