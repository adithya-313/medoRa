"""Bills and changes that were made without internet arrive later.

THE IDEAS (docs/sync/conflict-rules.md has them with examples)

1. EVERY COUNTER NUMBERS ITS EVENTS 1, 2, 3, ... The table counters remembers the last number, and sync_events every event. An event that
   arrives again has a number that is known already, so nothing can be stored twice.

2. A SALE THAT HAS HAPPENED IS NEVER REFUSED. The customer has left with the medicine. The functions that refuse a sale at the counter ask
   is_synced_sale() first: for a sale that arrives later they let it pass, and the program writes a task for the pharmacist.
   app.synced_at is the time of the sale. The API sets it only after it has checked the signature of the seller's offline pass.

3. THE NUMBER ON THE PRINTED BILL STAYS. A counter's own bills have its letter in the number: S1A/2627/000001. C is no letter for a
   counter, because S1C/... are credit notes.

4. WHAT HAS CHANGED SINCE MY LAST QUESTION? Every change of a batch or its stock writes the number of its transaction (xid8) into
   sync_touches. A counter asks for everything from a number on. Numbers of transactions are given out at the beginning, and a slow one
   can finish after a fast one with a higher number. Therefore the next question begins at the oldest transaction that was still running,
   not at the newest that was finished (cloud/sync/changes.py).
"""

import importlib

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None

OWN_TENANT = "tenant_id = (SELECT current_tenant_id())"
SHOP_IN_SCOPE = "((SELECT sees_all_shops()) OR shop_id = (SELECT current_shop_id()))"
TENANT_TABLES = [
    "counters",
    "sync_events",
    "parked_events",
    "pharmacist_tasks",
    "sync_touches",
    "shop_secrets",
]
DESKTOP, OWNER_APP = "desktop", "owner"
ACTIONS = [
    ("sync.use", "Send what a counter did without internet, and fetch what has changed"),
    ("task.read", "See what is left to clear up after selling without internet"),
    ("task.solve", "Say how such a task was solved"),
]
PERMISSIONS = [
    ("owner", "sync.use", [DESKTOP]),
    ("pharmacist", "sync.use", [DESKTOP]),
    ("cashier", "sync.use", [DESKTOP]),
    ("owner", "task.read", [DESKTOP, OWNER_APP]),
    ("pharmacist", "task.read", [DESKTOP]),
    ("cashier", "task.read", [DESKTOP]),
    ("auditor", "task.read", [OWNER_APP]),
    ("owner", "task.solve", [DESKTOP, OWNER_APP]),
    ("pharmacist", "task.solve", [DESKTOP]),
]

SYNCED_AT = """
CREATE FUNCTION synced_at() RETURNS timestamptz LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT nullif(current_setting('app.synced_at', true), '')::timestamptz $$
"""
IS_SYNCED_SALE = """
CREATE FUNCTION is_synced_sale() RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE AS $$ SELECT synced_at() IS NOT NULL $$
"""

# The functions below exist already. Only the parts with is_synced_sale() or synced_at() are new.
ATTRIBUTE_CONTROLLED_SALE = """
CREATE OR REPLACE FUNCTION attribute_controlled_sale() RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    NEW.duty_shift_id := NULL;
    IF NEW.movement_type <> 'sold' OR NOT EXISTS (
        SELECT 1 FROM products
        WHERE product_id = NEW.product_id AND is_controlled_drug(regulatory_class_on(products.product_id, (NEW.occurred_at AT TIME ZONE 'Asia/Kolkata')::date))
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
    IF NEW.duty_shift_id IS NULL AND NOT is_synced_sale() THEN
        RAISE EXCEPTION 'a controlled drug can only be sold while a pharmacist is on duty'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'stock_movements_controlled_sale_needs_pharmacist';
    END IF;
    RETURN NEW;
END
$$
"""
NUMBER_BILL = """
CREATE OR REPLACE FUNCTION number_bill() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    prefix text;
BEGIN
    -- This function runs with its owner's rights and before the isolation rules, so it checks the tenant itself.
    IF NEW.tenant_id IS NULL OR NEW.tenant_id IS DISTINCT FROM current_tenant_id() THEN
        RAISE EXCEPTION 'a bill belongs to the tenant of the transaction' USING ERRCODE = 'insufficient_privilege';
    END IF;
    NEW.financial_year := financial_year(NEW.billed_at);
    IF NEW.counter_letter <> '' AND (NEW.serial IS NULL OR NEW.kind <> 'sale' OR NOT is_synced_sale()) THEN
        RAISE EXCEPTION 'only a sale that a counter has already numbered can have a counter letter' USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO bill_counters AS counter (tenant_id, shop_id, kind, financial_year, counter_letter, last_serial)
    VALUES (NEW.tenant_id, NEW.shop_id, NEW.kind, NEW.financial_year, NEW.counter_letter, coalesce(nullif(NEW.serial, 0), 1))
    ON CONFLICT (tenant_id, shop_id, kind, financial_year, counter_letter) DO UPDATE
    -- A counter's own bill keeps the number that is printed on it. All others get the next one here.
    SET last_serial = CASE NEW.counter_letter WHEN '' THEN counter.last_serial + 1 ELSE greatest(counter.last_serial, NEW.serial) END
    RETURNING CASE NEW.counter_letter WHEN '' THEN last_serial ELSE NEW.serial END INTO NEW.serial;
    SELECT bill_prefix INTO prefix FROM shops WHERE tenant_id = NEW.tenant_id AND shop_id = NEW.shop_id;
    NEW.number := prefix || CASE NEW.kind WHEN 'return' THEN 'C' ELSE NEW.counter_letter END || '/' || NEW.financial_year || '/'
                  || lpad(NEW.serial::text, 6, '0');
    RETURN NEW;
END $$
"""
SIGN_APPROVAL = """
CREATE OR REPLACE FUNCTION sign_approval() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- The rule for the table would refuse others too, but only after this function, with a misleading answer.
    IF NOT current_role_may('sale.approve') THEN
        RAISE EXCEPTION 'your role does not allow sale.approve' USING ERRCODE = 'insufficient_privilege';
    END IF;
    NEW.approved_by := current_person_id();
    NEW.approved_at := coalesce(synced_at(), now());
    SELECT shift_id INTO NEW.shift_id FROM duty_shifts
    WHERE tenant_id = NEW.tenant_id AND shop_id = NEW.shop_id AND person_id = NEW.approved_by
      AND started_at <= NEW.approved_at AND (NEW.approved_at < duty_shift_end(started_at, ended_at) OR is_synced_sale())
    ORDER BY started_at DESC LIMIT 1;
    IF NEW.shift_id IS NULL AND NOT is_synced_sale() THEN
        RAISE EXCEPTION 'only the pharmacist on duty in this shop can approve a sale'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'sale_approvals_need_duty';
    END IF;
    RETURN NEW;
END $$
"""
CHECK_APPROVAL = """
CREATE OR REPLACE FUNCTION check_approval() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF NEW.approval_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM sale_approvals
        WHERE tenant_id = NEW.tenant_id AND approval_id = NEW.approval_id AND shop_id = NEW.shop_id
          AND (approved_at > now() - interval '15 minutes' OR is_synced_sale())
    ) THEN
        RAISE EXCEPTION 'the approval is too old or belongs to another shop'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bills_approval_is_valid';
    END IF;
    RETURN NEW;
END $$
"""
NUMBER_PRESCRIPTION = """
CREATE OR REPLACE FUNCTION number_prescription() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    sold_on date;
BEGIN
    IF NEW.tenant_id IS NULL OR NEW.tenant_id IS DISTINCT FROM current_tenant_id() THEN
        RAISE EXCEPTION 'a prescription belongs to the tenant of the transaction' USING ERRCODE = 'insufficient_privilege';
    END IF;
    SELECT shop_id, (billed_at AT TIME ZONE 'Asia/Kolkata')::date INTO NEW.shop_id, sold_on FROM bills
    WHERE tenant_id = NEW.tenant_id AND bill_id = NEW.bill_id;
    IF NEW.prescribed_on > sold_on THEN
        RAISE EXCEPTION 'the prescription is dated after the sale'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'prescriptions_not_from_the_future';
    END IF;
    NEW.same_prescription := prescription_key(NEW.prescriber_registration, NEW.reference, NEW.prescribed_on);
    -- Two sales with the same prescription wait for each other, so the second one sees the first.
    PERFORM pg_advisory_xact_lock(hashtextextended(NEW.tenant_id || NEW.same_prescription, 0));
    IF prescription_uses_left(NEW.prescriber_registration, NEW.reference, NEW.prescribed_on, NEW.repeats_allowed) < 1
       AND NOT is_synced_sale() THEN
        RAISE EXCEPTION 'the prescription has been used as often as allowed'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'prescriptions_used_up';
    END IF;
    NEW.serial := next_register_serial(NEW.tenant_id, NEW.shop_id, 'prescription');
    RETURN NEW;
END $$
"""
REGISTER_SALE = """
CREATE OR REPLACE FUNCTION register_sale() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    bill bills;
    sold_on date;
    class text;
    register_name text;
BEGIN
    IF NEW.kind <> 'sale' THEN
        RETURN NULL;
    END IF;
    SELECT * INTO bill FROM bills WHERE tenant_id = NEW.tenant_id AND bill_id = NEW.bill_id;
    sold_on := (bill.billed_at AT TIME ZONE 'Asia/Kolkata')::date;
    IF NOT is_synced_sale() AND EXISTS (SELECT 1 FROM product_flags(NEW.product_id, sold_on) WHERE flag = 'banned') THEN
        RAISE EXCEPTION 'a banned combination is never sold'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bill_lines_not_banned';
    END IF;
    class := prescription_class(NEW.product_id, sold_on);
    IF class = 'none' THEN
        RETURN NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM prescriptions WHERE tenant_id = NEW.tenant_id AND bill_id = NEW.bill_id) THEN
        IF is_synced_sale() THEN
            RETURN NULL;  -- The law had changed without the counter knowing. The pharmacist gets a task (cloud/sync/sales.py).
        END IF;
        RAISE EXCEPTION 'this medicine needs a prescription'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bill_lines_need_prescription';
    END IF;
    IF bill.approval_id IS NULL AND NOT is_synced_sale() THEN
        RAISE EXCEPTION 'the pharmacist on duty has to approve this medicine'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bill_lines_need_approval';
    END IF;
    FOR register_name IN
        SELECT name FROM (VALUES ('schedule_h1', class = 'schedule_h1'), ('schedule_x', class = 'schedule_x'),
                                 ('antibiotic', is_systemic_antibiotic(NEW.product_id))) AS choice (name, belongs)
        WHERE belongs ORDER BY name
    LOOP
        INSERT INTO register_entries (tenant_id, shop_id, register, serial, bill_id, line_number, prescription_class)
        VALUES (NEW.tenant_id, bill.shop_id, register_name,
                next_register_serial(NEW.tenant_id, bill.shop_id, register_name), NEW.bill_id, NEW.line_number, class);
    END LOOP;
    RETURN NULL;
END $$
"""
REFUSE_FROZEN_BATCH = """
CREATE OR REPLACE FUNCTION refuse_frozen_batch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM batches WHERE tenant_id = NEW.tenant_id AND batch_id = NEW.batch_id FOR KEY SHARE;
    IF NOT is_synced_sale() AND EXISTS (SELECT 1 FROM batch_recall(NEW.batch_id) WHERE state = 'frozen') THEN
        RAISE EXCEPTION 'this batch is recalled and must not be sold'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'stock_movements_batch_not_recalled';
    END IF;
    RETURN NEW;
END $$
"""
# Where the functions come from, so that downgrade can bring the old ones back.
CHANGED_FUNCTIONS = [
    (ATTRIBUTE_CONTROLLED_SALE, "0010_master_data", "CREATE_CONTROLLED_SALE"),
    (NUMBER_BILL, "0013_billing", "CREATE_NUMBERING"),
    (SIGN_APPROVAL, "0015_compliance", "CREATE_APPROVAL"),
    (CHECK_APPROVAL, "0015_compliance", "CREATE_APPROVAL_CHECK"),
    (NUMBER_PRESCRIPTION, "0015_compliance", "CREATE_PRESCRIPTION_CHECK"),
    (REGISTER_SALE, "0015_compliance", "CREATE_REGISTER_SALE"),
    (REFUSE_FROZEN_BATCH, "0016_recalls", "CREATE_REFUSE_FROZEN"),
]

# One row per batch and transaction, and never a change of an old row. A single row per batch would be smaller, but two transactions would then
# wait for each other: a sale writes the audit log and touches the next batch, while a delivery has touched that batch and wants the audit log.
# The chaos run found this deadlock.
TOUCH_BATCH = """
CREATE FUNCTION touch_batch(for_tenant uuid, for_batch uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
    INSERT INTO sync_touches (tenant_id, batch_id, changed_xid) VALUES (for_tenant, for_batch, pg_current_xact_id())
    ON CONFLICT DO NOTHING
$$
"""
NOTE_BATCH = """
CREATE FUNCTION note_changed_batch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    PERFORM touch_batch(NEW.tenant_id, NEW.batch_id);
    RETURN NULL;
END $$
"""
NOTE_DECISION = """
CREATE FUNCTION note_decided_batch() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    PERFORM touch_batch(NEW.tenant_id, batch_id) FROM batch_holds WHERE tenant_id = NEW.tenant_id AND hold_id = NEW.hold_id;
    RETURN NULL;
END $$
"""
# Shared products and laws concern every pharmacy. After such a change every counter gets all its products and rules again. That is rare:
# it happens when medoRa's team loads a new version of the official lists.
NOTE_MASTER = """
CREATE FUNCTION note_changed_master_data() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    INSERT INTO master_changes (changed_xid) VALUES (pg_current_xact_id()) ON CONFLICT DO NOTHING;
    RETURN NULL;
END $$
"""
# A pharmacy's own product concerns nobody else.
NOTE_PRODUCT = """
CREATE FUNCTION note_changed_product() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF NEW.owner_tenant_id IS NULL THEN
        INSERT INTO master_changes (changed_xid) VALUES (pg_current_xact_id()) ON CONFLICT DO NOTHING;
    ELSE
        PERFORM touch_batch(batches.tenant_id, batch_id) FROM batches
        WHERE batches.tenant_id = NEW.owner_tenant_id AND product_id = NEW.product_id;
    END IF;
    RETURN NULL;
END $$
"""
NEW_FUNCTIONS = [
    "touch_batch(uuid, uuid)",
    "note_changed_batch()",
    "note_decided_batch()",
    "note_changed_master_data()",
    "note_changed_product()",
]
# The key with which the counters of one shop talk to each other. Two random IDs together have 244 random bits.
GIVE_SHOP_KEY = """
CREATE FUNCTION give_shop_key() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    INSERT INTO shop_secrets (tenant_id, shop_id) VALUES (NEW.tenant_id, NEW.shop_id);
    RETURN NULL;
END $$
"""
MASTER_TABLES = [
    "manufacturers",
    "product_compositions",
    "salts",
    "salt_classes",
    "schedule_rules",
    "banned_combinations",
    "banned_combination_salts",
    "price_ceilings",
    "price_ceiling_salts",
    "compliance_rules",
]
TOUCHING_TABLES = ["batches", "stock_movements", "batch_holds"]


def may(action: str) -> str:
    """SQL that is true if the acting role may do this (see step 0009)."""
    return f"(SELECT current_role_may('{action}'))"


RULES = [
    ("counters", "SELECT", f"{may('sync.use')} AND {SHOP_IN_SCOPE}"),
    ("counters", "INSERT", f"{may('sync.use')} AND {SHOP_IN_SCOPE}"),
    ("counters", "UPDATE", f"{may('sync.use')} AND {SHOP_IN_SCOPE}"),
    ("sync_events", "SELECT", may("sync.use")),
    ("sync_events", "INSERT", may("sync.use")),
    # A parked event can hold a prescription. So it is as protected as the registers.
    ("parked_events", "SELECT", f"{may('register.read')} AND {SHOP_IN_SCOPE}"),
    ("parked_events", "INSERT", f"{may('sync.use')} AND {SHOP_IN_SCOPE}"),
    ("parked_events", "UPDATE", f"{may('task.solve')} AND {SHOP_IN_SCOPE}"),
    ("pharmacist_tasks", "SELECT", f"{may('task.read')} AND {SHOP_IN_SCOPE}"),
    ("pharmacist_tasks", "INSERT", f"{may('sync.use')} AND {SHOP_IN_SCOPE}"),
    ("pharmacist_tasks", "UPDATE", f"{may('task.solve')} AND {SHOP_IN_SCOPE}"),
    ("sync_touches", "SELECT", may("sync.use")),
    ("shop_secrets", "SELECT", f"{may('sync.use')} AND {SHOP_IN_SCOPE}"),
]
GRANTS = [
    (
        "SELECT, INSERT (tenant_id, counter_id, shop_id, letter), UPDATE (last_sequence, last_hlc, last_seen_at)",
        "counters",
    ),
    ("SELECT, INSERT", "sync_events"),
    ("SELECT, INSERT, UPDATE (solved_at)", "parked_events"),
    (
        "SELECT, INSERT (tenant_id, shop_id, kind, bill_id, product_id, batch_id, units, detail), "
        "UPDATE (solved_at, solved_by, solution)",
        "pharmacist_tasks",
    ),
    ("SELECT", "sync_touches"),
    ("SELECT", "master_changes"),
    ("SELECT", "shop_secrets"),
    ("UPDATE (edited_hlc)", "customers"),
    ("INSERT (customer_id, edited_hlc)", "customers"),
]


def text(name: str, comment: str | None = None, nullable: bool = False) -> sa.Column[object]:
    """A text column."""
    return sa.Column(name, sa.Text, nullable=nullable, comment=comment)


def identifier(name: str, comment: str | None = None, nullable: bool = False) -> sa.Column[object]:
    """An ID column."""
    return sa.Column(name, sa.Uuid, nullable=nullable, comment=comment)


def moment(name: str, comment: str | None = None, nullable: bool = False) -> sa.Column[object]:
    """A moment. A required one is filled in by the database's own clock."""
    default = None if nullable else sa.func.now()
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=nullable, server_default=default, comment=comment
    )


def to_shop(table: str) -> sa.ForeignKeyConstraint:
    """The link of a row to its shop."""
    return sa.ForeignKeyConstraint(
        ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name=f"{table}_shop_fkey"
    )


def to_counter(table: str) -> sa.ForeignKeyConstraint:
    """The link of a row to its counter."""
    return sa.ForeignKeyConstraint(
        ["tenant_id", "counter_id"],
        ["counters.tenant_id", "counters.counter_id"],
        name=f"{table}_counter_fkey",
    )


def create_counters_and_events() -> None:
    """Create the counters, their events, and the events that could not be stored."""
    op.create_table(
        "counters",
        identifier("tenant_id"),
        identifier("counter_id", "Chosen by the counter when it is set up"),
        identifier("shop_id"),
        text("letter", "Stands in every bill number of this counter"),
        sa.Column(
            "last_sequence",
            sa.BigInteger,
            nullable=False,
            server_default="0",
            comment="Last event that arrived",
        ),
        text("last_hlc", "Hybrid clock of that event", nullable=True),
        moment("registered_at"),
        moment("last_seen_at"),
        sa.PrimaryKeyConstraint("tenant_id", "counter_id", name="counters_pkey"),
        sa.UniqueConstraint("tenant_id", "shop_id", "letter", name="counters_letter_unique"),
        to_shop("counters"),
        sa.CheckConstraint("letter ~ '^[ABD-Z]$'", name="counters_letter_format"),
        comment="The computers that sell in a shop",
    )
    op.create_table(
        "sync_events",
        identifier("tenant_id"),
        identifier("counter_id"),
        sa.Column(
            "sequence", sa.BigInteger, nullable=False, comment="1, 2, 3, ... without gaps for every counter"
        ),
        identifier("event_id"),
        text("kind", "bill.sold or contact.edited"),
        text("hlc", "Hybrid logical clock; orders events of different counters"),
        text("content_sha256", "Recognises the same event again"),
        text("outcome", "stored, superseded (a newer change was there already) or parked"),
        moment("received_at"),
        sa.PrimaryKeyConstraint("tenant_id", "counter_id", "sequence", name="sync_events_pkey"),
        sa.UniqueConstraint("tenant_id", "event_id", name="sync_events_id_unique"),
        to_counter("sync_events"),
        sa.CheckConstraint("sequence > 0", name="sync_events_sequence_positive"),
        sa.CheckConstraint("outcome IN ('stored', 'superseded', 'parked')", name="sync_events_outcome_known"),
        comment="Everything that counters have sent. Never changed",
    )
    op.create_table(
        "parked_events",
        identifier("tenant_id"),
        identifier("shop_id"),
        identifier("counter_id"),
        sa.Column("sequence", sa.BigInteger, nullable=False),
        text("content", "The whole event as it arrived"),
        text("problem", "Why it could not be stored"),
        moment("parked_at"),
        moment("solved_at", "When it could be stored after all", nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "counter_id", "sequence", name="parked_events_pkey"),
        to_shop("parked_events"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "counter_id", "sequence"],
            ["sync_events.tenant_id", "sync_events.counter_id", "sync_events.sequence"],
            name="parked_events_event_fkey",
        ),
        comment="Events that could not be stored. They are kept whole, so nothing is ever lost",
    )


def create_tasks() -> None:
    """Create what the pharmacist has to clear up."""
    op.create_table(
        "pharmacist_tasks",
        identifier("tenant_id"),
        sa.Column("task_id", sa.BigInteger, sa.Identity(always=True), nullable=False),
        identifier("shop_id"),
        text("kind", "oversold, recalled_sold, ...: see docs/sync/conflict-rules.md"),
        identifier("bill_id", nullable=True),
        identifier("product_id", nullable=True),
        identifier("batch_id", nullable=True),
        sa.Column("units", sa.Integer, comment="For oversold: the stock after the sale, below zero"),
        text("detail", "What happened, in words"),
        moment("created_at"),
        moment("solved_at", nullable=True),
        text("solved_by", nullable=True),
        text("solution", "What was done", nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "task_id", name="pharmacist_tasks_pkey"),
        to_shop("pharmacist_tasks"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "bill_id"], ["bills.tenant_id", "bills.bill_id"], name="pharmacist_tasks_bill_fkey"
        ),
        sa.CheckConstraint(
            "kind IN ('oversold', 'recalled_sold', 'banned_sold', 'prescription_missing', 'prescription_reused', "
            "'approved_off_duty', 'parked')",
            name="pharmacist_tasks_kind_known",
        ),
        sa.CheckConstraint(
            "(solved_at IS NULL) = (solved_by IS NULL) AND (solved_at IS NULL) = (coalesce(btrim(solution), '') = '')",
            name="pharmacist_tasks_solved_completely",
        ),
        comment="What has to be cleared up after selling without internet",
    )
    op.execute(
        "CREATE INDEX pharmacist_tasks_open ON pharmacist_tasks (tenant_id, shop_id, task_id) WHERE solved_at IS NULL"
    )


def create_change_marks() -> None:
    """Create the tables that say what has changed, and the key of a shop."""
    op.execute(
        "CREATE TABLE sync_touches (tenant_id uuid NOT NULL, batch_id uuid NOT NULL, changed_xid xid8 NOT NULL, "
        "CONSTRAINT sync_touches_pkey PRIMARY KEY (tenant_id, changed_xid, batch_id))"
    )
    op.execute(
        "COMMENT ON TABLE sync_touches IS 'Transactions that changed a batch, its stock or its recall'"
    )
    op.execute(
        "CREATE TABLE master_changes (changed_xid xid8 NOT NULL, CONSTRAINT master_changes_pkey PRIMARY KEY (changed_xid))"
    )
    op.execute(
        "COMMENT ON TABLE master_changes IS 'Transactions that changed shared products, laws or price ceilings'"
    )
    op.create_table(
        "shop_secrets",
        identifier("tenant_id"),
        identifier("shop_id"),
        sa.Column(
            "lan_key",
            sa.LargeBinary,
            nullable=False,
            server_default=sa.text(
                "decode(replace(gen_random_uuid()::text || gen_random_uuid()::text, '-', ''), 'hex')"
            ),
            comment="Encrypts what the counters of a shop tell each other in the local network",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "shop_id", name="shop_secrets_pkey"),
        to_shop("shop_secrets"),
        sa.CheckConstraint("length(lan_key) = 32", name="shop_secrets_key_length"),
        comment="One random key per shop, only for its own counters",
    )
    op.execute("INSERT INTO shop_secrets (tenant_id, shop_id) SELECT tenant_id, shop_id FROM shops")
    op.execute(
        "INSERT INTO sync_touches (tenant_id, batch_id, changed_xid) SELECT tenant_id, batch_id, pg_current_xact_id() FROM batches"
    )


def extend_billing() -> None:
    """Let a counter's own numbers in, and remember when a customer was changed."""
    op.add_column(
        "bills",
        text_with_default(
            "counter_letter", "For a bill that a counter has numbered itself: its letter; otherwise empty"
        ),
    )
    op.drop_constraint("bills_serial_unique", "bills")
    op.create_unique_constraint(
        "bills_serial_unique",
        "bills",
        ["tenant_id", "shop_id", "kind", "financial_year", "counter_letter", "serial"],
    )
    op.add_column(
        "bill_counters", text_with_default("counter_letter", "Empty for bills that are numbered in the cloud")
    )
    op.drop_constraint("bill_counters_pkey", "bill_counters")
    op.create_primary_key(
        "bill_counters_pkey",
        "bill_counters",
        ["tenant_id", "shop_id", "kind", "financial_year", "counter_letter"],
    )
    op.add_column(
        "customers", text("edited_hlc", "Hybrid clock of the last change by a counter", nullable=True)
    )
    op.alter_column("sale_approvals", "shift_id", nullable=True)
    # A cashier cannot choose another batch at the counter either. If it did happen, the sale is real and must be stored.
    op.execute("DROP POLICY bill_lines_role_may_insert ON bill_lines")
    op.execute(BILL_LINES_POLICY.format(override=f"({may('batch.override')} OR is_synced_sale())"))


def text_with_default(name: str, comment: str) -> sa.Column[object]:
    """A text column that is empty unless it is filled in."""
    return sa.Column(name, sa.Text, nullable=False, server_default="", comment=comment)


BILL_LINES_POLICY = (
    "CREATE POLICY bill_lines_role_may_insert ON bill_lines AS RESTRICTIVE FOR INSERT TO medora_app WITH CHECK ("
    f"CASE kind WHEN 'return' THEN {may('sale.return')} ELSE {may('sale.record')} END "
    "AND EXISTS (SELECT 1 FROM bills WHERE bills.tenant_id = bill_lines.tenant_id AND bills.bill_id = bill_lines.bill_id) "
    "AND (override_reason IS NULL OR {override}))"
)


def protect_tables() -> None:
    """Isolation per tenant, role rules, append-only triggers and grants."""
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_own_tenant ON {table} USING ({OWN_TENANT}) WITH CHECK ({OWN_TENANT})"
        )
    for table, command, condition in RULES:
        clauses = {
            "SELECT": f"USING ({condition})",
            "INSERT": f"WITH CHECK ({condition})",
            "UPDATE": f"USING ({condition}) WITH CHECK ({condition})",
        }
        op.execute(
            f"CREATE POLICY {table}_role_may_{command.lower()} ON {table} AS RESTRICTIVE FOR {command} "
            f"TO medora_app {clauses[command]}"
        )
    op.execute(
        "CREATE TRIGGER sync_events_append_only BEFORE UPDATE OR DELETE ON sync_events "
        "FOR EACH ROW EXECUTE FUNCTION forbid_change()"
    )
    op.execute(
        "CREATE TRIGGER sync_events_no_truncate BEFORE TRUNCATE ON sync_events "
        "FOR EACH STATEMENT EXECUTE FUNCTION forbid_change()"
    )
    for rights, table in GRANTS:
        op.execute(f"GRANT {rights} ON {table} TO medora_app")


def upgrade() -> None:
    """Create tables, functions, triggers and permissions."""
    op.execute(SYNCED_AT)
    op.execute(IS_SYNCED_SALE)
    extend_billing()
    create_counters_and_events()
    create_tasks()
    create_change_marks()
    for statement, _, _ in CHANGED_FUNCTIONS:
        op.execute(statement)
    for statement in (TOUCH_BATCH, NOTE_BATCH, NOTE_DECISION, NOTE_MASTER, NOTE_PRODUCT, GIVE_SHOP_KEY):
        op.execute(statement)
    for function in (*NEW_FUNCTIONS, "give_shop_key()"):
        op.execute(f"REVOKE EXECUTE ON FUNCTION {function} FROM PUBLIC")
    for table in TOUCHING_TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_note_change AFTER INSERT OR UPDATE ON {table} "
            "FOR EACH ROW EXECUTE FUNCTION note_changed_batch()"
        )
    op.execute(
        "CREATE TRIGGER hold_decisions_note_change AFTER INSERT ON hold_decisions "
        "FOR EACH ROW EXECUTE FUNCTION note_decided_batch()"
    )
    op.execute(
        "CREATE TRIGGER products_note_change AFTER INSERT OR UPDATE ON products "
        "FOR EACH ROW EXECUTE FUNCTION note_changed_product()"
    )
    for table in MASTER_TABLES:
        op.execute(
            f"CREATE TRIGGER {table}_note_change AFTER INSERT OR UPDATE OR DELETE ON {table} "
            "FOR EACH STATEMENT EXECUTE FUNCTION note_changed_master_data()"
        )
    op.execute(
        "CREATE TRIGGER shops_give_key AFTER INSERT ON shops FOR EACH ROW EXECUTE FUNCTION give_shop_key()"
    )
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
    """Remove everything in the opposite order. Fails if bills with a counter's letter exist, because their numbers would be lost."""
    names = ", ".join(f"'{action}'" for action, _ in ACTIONS)
    op.execute(f"DELETE FROM role_permissions WHERE action IN ({names})")
    op.execute(f"DELETE FROM actions WHERE action IN ({names})")
    op.execute("DROP TRIGGER shops_give_key ON shops")
    for table in (*TOUCHING_TABLES, "hold_decisions", "products", *MASTER_TABLES):
        op.execute(f"DROP TRIGGER {table}_note_change ON {table}")
    for function in (*NEW_FUNCTIONS, "give_shop_key()"):
        op.execute(f"DROP FUNCTION {function}")
    for _, module, name in CHANGED_FUNCTIONS:
        step = importlib.import_module(f"cloud.database.migrations.versions.{module}")
        old = getattr(step, name).replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", 1)
        # Only the function of step 0010 has a gap in its text; there it says from where the schedule comes.
        op.execute(old.replace("{schedule}", getattr(step, "SCHEDULE_ON_THE_DAY", "")))
    for table in (
        "shop_secrets",
        "master_changes",
        "sync_touches",
        "pharmacist_tasks",
        "parked_events",
        "sync_events",
        "counters",
    ):
        op.execute(f"DROP TABLE {table}")
    op.execute("DROP POLICY bill_lines_role_may_insert ON bill_lines")
    op.execute(BILL_LINES_POLICY.format(override=may("batch.override")))
    op.alter_column("sale_approvals", "shift_id", nullable=False)
    op.drop_column("customers", "edited_hlc")
    op.drop_constraint("bill_counters_pkey", "bill_counters")
    op.drop_column("bill_counters", "counter_letter")
    op.create_primary_key(
        "bill_counters_pkey", "bill_counters", ["tenant_id", "shop_id", "kind", "financial_year"]
    )
    op.drop_constraint("bills_serial_unique", "bills")
    op.drop_column("bills", "counter_letter")
    op.create_unique_constraint(
        "bills_serial_unique", "bills", ["tenant_id", "shop_id", "kind", "financial_year", "serial"]
    )
    op.execute("DROP FUNCTION is_synced_sale()")
    op.execute("DROP FUNCTION synced_at()")
