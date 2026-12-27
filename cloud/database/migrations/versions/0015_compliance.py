"""Prescriptions, registers, approvals and the rule table.

THE IDEAS

1. THE DATABASE WRITES THE REGISTERS. Whenever a line of a bill is stored, register_sale() looks up what the law says about this
   medicine on this day and writes the entries of the Schedule H1 register, the Schedule X register and the antibiotic ledger. No
   program can forget it, and no entry can be added, changed or removed by hand.

2. NO PRESCRIPTION, NO SALE. The same function refuses the line if the bill has no prescription or no pharmacist approved it. The
   program has checked that before (cloud/compliance); this is the last barrier, also against a program with a mistake.

3. ONE APPROVAL, ONE BILL. A pharmacist on duty approves exactly these medicines for exactly this prescription (sale_approvals holds
   a fingerprint of both). The approval is good for 15 minutes and for one bill.

4. THE CASHIER WRITES, BUT DOES NOT READ. Names and addresses of patients can be read by the owner, the pharmacist and the auditor.
   For the cashier's checks the database only answers with numbers ("used twice before").

Nothing here is ever changed or deleted, so the registers are kept longer than the three years that the law asks for.
"""

import importlib

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None

OWN_TENANT = "tenant_id = (SELECT current_tenant_id())"
SHOP_IN_SCOPE = "((SELECT sees_all_shops()) OR shop_id = (SELECT current_shop_id()))"
APPEND_ONLY = ["sale_approvals", "prescriptions", "register_entries", "bill_findings"]
TENANT_TABLES = [*APPEND_ONLY, "register_counters"]

ACTIONS = [
    ("sale.approve", "Approve the sale of a prescription medicine"),
    ("register.read", "See registers and prescriptions, with the names of patients"),
]
DESKTOP, OWNER_APP = "desktop", "owner"
PERMISSIONS = [
    ("pharmacist", "sale.approve", [DESKTOP]),
    ("owner", "register.read", [DESKTOP, OWNER_APP]),
    ("pharmacist", "register.read", [DESKTOP]),
    ("auditor", "register.read", [OWNER_APP]),
]

# Until now a product was Schedule H or X only if somebody had entered it. Now the lists of the law decide as well. The strictest wins:
# X, then H1, then H.
SCHEDULE_ON = """
CREATE OR REPLACE FUNCTION regulatory_class_on(wanted_product uuid, wanted_day date) RETURNS text
LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    WITH rules AS (SELECT array_agg(flag) AS flags FROM active_schedule_rules(wanted_product, wanted_day))
    SELECT CASE WHEN regulatory_class = 'schedule_x' OR 'schedule_x' = ANY (flags) THEN 'schedule_x'
                WHEN regulatory_class = 'schedule_h1' OR 'schedule_h1' = ANY (flags) THEN 'schedule_h1'
                WHEN 'schedule_h' = ANY (flags) THEN 'schedule_h'
                ELSE regulatory_class END
    FROM products CROSS JOIN rules WHERE product_id = wanted_product
$$
"""

# An antibiotic that works in the whole body. A cream is not one. If nobody has entered the form, it counts as one: asking for a
# prescription once too often is safer than once too little.
CREATE_ANTIBIOTIC = """
CREATE FUNCTION is_systemic_antibiotic(wanted_product uuid) RETURNS boolean LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    SELECT EXISTS (
        SELECT 1 FROM products
        JOIN product_compositions USING (product_id)
        JOIN salt_classes USING (salt_id)
        WHERE products.product_id = wanted_product AND salt_classes.drug_class = 'antimicrobial'
          AND coalesce(products.dosage_form, 'other') <> 'topical'
    )
$$
"""

# Why a prescription is needed on this day: schedule_x, schedule_h1, schedule_h, antibiotic, or none.
CREATE_CLASS = """
CREATE FUNCTION prescription_class(wanted_product uuid, wanted_day date) RETURNS text LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    SELECT CASE WHEN schedule IN ('schedule_x', 'schedule_h1', 'schedule_h') THEN schedule
                WHEN is_systemic_antibiotic(wanted_product) THEN 'antibiotic' ELSE 'none' END
    FROM regulatory_class_on(wanted_product, wanted_day) AS schedule
$$
"""

# Fills in who approved and which time on duty it belongs to. A program cannot name somebody else.
CREATE_APPROVAL = """
CREATE FUNCTION sign_approval() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- The rule for the table would refuse others too, but only after this function, with a misleading answer.
    IF NOT current_role_may('sale.approve') THEN
        RAISE EXCEPTION 'your role does not allow sale.approve' USING ERRCODE = 'insufficient_privilege';
    END IF;
    NEW.approved_by := current_person_id();
    NEW.approved_at := now();
    SELECT shift_id INTO NEW.shift_id FROM duty_shifts
    WHERE tenant_id = NEW.tenant_id AND shop_id = NEW.shop_id AND person_id = NEW.approved_by
      AND started_at <= NEW.approved_at AND NEW.approved_at < duty_shift_end(started_at, ended_at)
    ORDER BY started_at DESC LIMIT 1;
    IF NEW.shift_id IS NULL THEN
        RAISE EXCEPTION 'only the pharmacist on duty in this shop can approve a sale'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'sale_approvals_need_duty';
    END IF;
    RETURN NEW;
END $$
"""

# An approval belongs to one shop and gets old. (That it is used only once is a unique constraint on bills.)
CREATE_APPROVAL_CHECK = """
CREATE FUNCTION check_approval() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF NEW.approval_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM sale_approvals
        WHERE tenant_id = NEW.tenant_id AND approval_id = NEW.approval_id AND shop_id = NEW.shop_id
          AND approved_at > now() - interval '15 minutes'
    ) THEN
        RAISE EXCEPTION 'the approval is too old or belongs to another shop'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bills_approval_is_valid';
    END IF;
    RETURN NEW;
END $$
"""

# Gives out the next number of a register. The row stays locked until the transaction ends, so numbers have no gaps.
CREATE_NEXT_SERIAL = """
CREATE FUNCTION next_register_serial(for_tenant uuid, for_shop uuid, for_register text) RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    given integer;
BEGIN
    INSERT INTO register_counters AS counter (tenant_id, shop_id, register, last_serial)
    VALUES (for_tenant, for_shop, for_register, 1)
    ON CONFLICT (tenant_id, shop_id, register) DO UPDATE SET last_serial = counter.last_serial + 1
    RETURNING last_serial INTO given;
    RETURN given;
END $$
"""

# The same prescription: same doctor, same number, same date. Capital letters, spaces and signs such as / and - do not matter. Letters of
# every script stay, because a reference can be written in Malayalam.
CREATE_PRESCRIPTION_KEY = """
CREATE FUNCTION prescription_key(registration text, reference text, prescribed_on date) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE
AS $$ SELECT regexp_replace(lower(registration), '[[:space:][:punct:]]', '', 'g') || '/'
          || regexp_replace(lower(reference), '[[:space:][:punct:]]', '', 'g') || '/' || (prescribed_on - date '2000-01-01') $$
"""

# How often a prescription may still be used, this time included. A prescription without repeats: 1 the first time, then 0.
# If the number of repeats was entered differently on two days, the higher one counts.
CREATE_USES_LEFT = """
CREATE FUNCTION prescription_uses_left(registration text, reference text, prescribed_on date, repeats integer) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    -- $1 to $4 are the inputs in their order. Their names cannot be used here: "reference" would mean the column of the table.
    SELECT (greatest($4, max(stored.repeats_allowed)) + 1 - count(*))::integer
    FROM prescriptions stored
    WHERE stored.tenant_id = current_tenant_id() AND stored.same_prescription = prescription_key($1, $2, $3)
$$
"""

# The number in the prescription register, and the last barrier against using a prescription twice at two counters at once.
CREATE_PRESCRIPTION_CHECK = """
CREATE FUNCTION number_prescription() RETURNS trigger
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
    IF prescription_uses_left(NEW.prescriber_registration, NEW.reference, NEW.prescribed_on, NEW.repeats_allowed) < 1 THEN
        RAISE EXCEPTION 'the prescription has been used as often as allowed'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'prescriptions_used_up';
    END IF;
    NEW.serial := next_register_serial(NEW.tenant_id, NEW.shop_id, 'prescription');
    RETURN NEW;
END $$
"""

# Sales of the same medicine (the same salts) to the same patient in the 30 days before. Only a number leaves this function.
CREATE_EARLIER_SALES = """
CREATE FUNCTION earlier_sales(wanted_product uuid, patient text, address text, before timestamptz) RETURNS integer
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp
AS $$
    WITH wanted AS (
        SELECT array_agg(salt_id ORDER BY salt_id) AS salts FROM product_compositions WHERE product_id = wanted_product
    )
    SELECT count(DISTINCT bills.bill_id)::integer
    FROM prescriptions JOIN bills USING (tenant_id, bill_id) JOIN bill_lines line USING (tenant_id, bill_id)
    CROSS JOIN wanted
    WHERE prescriptions.tenant_id = current_tenant_id()
      AND lower(btrim(prescriptions.patient_name)) = lower(btrim(patient))
      AND lower(btrim(prescriptions.patient_address)) = lower(btrim(address))
      AND bills.billed_at < before AND bills.billed_at > before - interval '30 days'
      AND (line.product_id = wanted_product OR wanted.salts = (
          SELECT array_agg(salt_id ORDER BY salt_id) FROM product_compositions part WHERE part.product_id = line.product_id))
$$
"""

# Runs for every stored line of a sale. Example: Cefixime 200 mg on 5 January 2027 is Schedule H1 and an antibiotic, so the line gets
# the next number in the H1 register and the next one in the antibiotic ledger.
CREATE_REGISTER_SALE = """
CREATE FUNCTION register_sale() RETURNS trigger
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
    IF EXISTS (SELECT 1 FROM product_flags(NEW.product_id, sold_on) WHERE flag = 'banned') THEN
        RAISE EXCEPTION 'a banned combination is never sold'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bill_lines_not_banned';
    END IF;
    class := prescription_class(NEW.product_id, sold_on);
    IF class = 'none' THEN
        RETURN NULL;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM prescriptions WHERE tenant_id = NEW.tenant_id AND bill_id = NEW.bill_id) THEN
        RAISE EXCEPTION 'this medicine needs a prescription'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bill_lines_need_prescription';
    END IF;
    IF bill.approval_id IS NULL THEN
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

# The ledger of stock also accepts single movements, without a bill (POST /stock-movements). That must not be a way around the
# prescription. The check runs at the end of the transaction, when the bill and its lines are there.
CREATE_MOVEMENT_CHECK = """
CREATE FUNCTION require_bill_for_sale() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    sold_on date := (NEW.occurred_at AT TIME ZONE 'Asia/Kolkata')::date;
BEGIN
    IF EXISTS (
        SELECT 1 FROM bills JOIN bill_lines USING (tenant_id, bill_id)
        WHERE bills.tenant_id = NEW.tenant_id AND bills.number = NEW.reference AND bills.shop_id = NEW.shop_id
          AND bill_lines.batch_id = NEW.batch_id
    ) THEN
        RETURN NULL;  -- register_sale() has already checked it
    END IF;
    IF prescription_class(NEW.product_id, sold_on) <> 'none'
       OR EXISTS (SELECT 1 FROM product_flags(NEW.product_id, sold_on) WHERE flag = 'banned') THEN
        RAISE EXCEPTION 'this medicine can only be sold with a bill'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'stock_movements_prescription_sale_needs_bill';
    END IF;
    RETURN NULL;
END $$
"""

DEFINER_FUNCTIONS = [
    "prescription_uses_left(text, text, date, integer)",
    "earlier_sales(uuid, text, text, timestamptz)",
]
INTERNAL_FUNCTIONS = ["next_register_serial(uuid, uuid, text)"]


def may(action: str) -> str:
    """SQL that is true if the acting role may do this (see step 0009)."""
    return f"(SELECT current_role_may('{action}'))"


SEES_BILL = "EXISTS (SELECT 1 FROM bills WHERE bills.tenant_id = {table}.tenant_id AND bills.bill_id = {table}.bill_id)"
RULES = [
    ("sale_approvals", "SELECT", f"({may('sale.record')} OR {may('register.read')}) AND {SHOP_IN_SCOPE}"),
    ("sale_approvals", "INSERT", f"{may('sale.approve')} AND {SHOP_IN_SCOPE}"),
    ("prescriptions", "SELECT", f"{may('register.read')} AND {SHOP_IN_SCOPE}"),
    ("prescriptions", "INSERT", f"{may('sale.record')} AND {SEES_BILL.format(table='prescriptions')}"),
    ("register_entries", "SELECT", f"{may('register.read')} AND {SHOP_IN_SCOPE}"),
    ("bill_findings", "SELECT", SEES_BILL.format(table="bill_findings")),
    ("bill_findings", "INSERT", f"{may('sale.record')} AND {SEES_BILL.format(table='bill_findings')}"),
]
GRANTS = [
    ("SELECT", "compliance_rules"),
    ("SELECT, INSERT (tenant_id, approval_id, shop_id, content_sha256)", "sale_approvals"),
    (
        "SELECT, INSERT (tenant_id, bill_id, prescriber_name, prescriber_address, prescriber_registration, patient_name, "
        "patient_address, reference, prescribed_on, repeats_allowed, copy_kept)",
        "prescriptions",
    ),
    ("SELECT", "register_entries"),
    ("SELECT, INSERT", "bill_findings"),
]


def text(name: str, comment: str | None = None, nullable: bool = False) -> sa.Column[object]:
    """A text column."""
    return sa.Column(name, sa.Text, nullable=nullable, comment=comment)


def identifier(name: str, comment: str | None = None, nullable: bool = False) -> sa.Column[object]:
    """An ID column."""
    return sa.Column(name, sa.Uuid, nullable=nullable, comment=comment)


def created_at(name: str, comment: str | None = None) -> sa.Column[object]:
    """A moment, filled in by the database's own clock."""
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now(), comment=comment
    )


def to_bill(table: str) -> sa.ForeignKeyConstraint:
    """The link of a row to its bill."""
    return sa.ForeignKeyConstraint(
        ["tenant_id", "bill_id"], ["bills.tenant_id", "bills.bill_id"], name=f"{table}_bill_fkey"
    )


def to_shop(table: str) -> sa.ForeignKeyConstraint:
    """The link of a row to its shop."""
    return sa.ForeignKeyConstraint(
        ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name=f"{table}_shop_fkey"
    )


def create_rule_table() -> None:
    """Create the table of rules. It belongs to no tenant: the law is the same for everybody."""
    op.create_table(
        "compliance_rules",
        text("rule_key", "Short name, such as prescription.patient_address"),
        text("outcome", "block or warn"),
        sa.Column(
            "applies_to", sa.ARRAY(sa.Text), nullable=False, comment="Whom it concerns; empty: every sale"
        ),
        sa.Column("broken_if", sa.ARRAY(sa.Text), nullable=False, comment="When it is broken"),
        text("reason", "Shown at the counter"),
        text("remedy", "What can be done now"),
        text("citation", "Paragraph of the law"),
        sa.Column("starts_on", sa.Date, nullable=False, comment="First day of the rule"),
        sa.Column("ends_on", sa.Date, comment="First day without the rule; empty: still in force"),
        text("document_key", "The document that says so"),
        sa.PrimaryKeyConstraint("rule_key", "starts_on", name="compliance_rules_pkey"),
        sa.ForeignKeyConstraint(
            ["document_key"], ["source_documents.document_key"], name="compliance_rules_document_fkey"
        ),
        sa.CheckConstraint("outcome IN ('block', 'warn')", name="compliance_rules_outcome_known"),
        sa.CheckConstraint("cardinality(broken_if) > 0", name="compliance_rules_can_be_broken"),
        sa.CheckConstraint("ends_on > starts_on", name="compliance_rules_period"),
        comment="What is checked at every sale, as data. Read by cloud/compliance/rules.py",
    )


def create_approvals() -> None:
    """Create the approvals and link bills to them."""
    op.create_table(
        "sale_approvals",
        identifier("tenant_id"),
        identifier("approval_id", "Chosen by the program"),
        identifier("shop_id"),
        text("content_sha256", "Fingerprint of the medicines and the prescription that were approved"),
        identifier("approved_by", "The pharmacist; filled in by the database"),
        identifier("shift_id", "The time on duty; filled in by the database"),
        created_at("approved_at"),
        sa.PrimaryKeyConstraint("tenant_id", "approval_id", name="sale_approvals_pkey"),
        to_shop("sale_approvals"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shift_id"],
            ["duty_shifts.tenant_id", "duty_shifts.shift_id"],
            name="sale_approvals_shift_fkey",
        ),
        comment="A pharmacist on duty approved a sale. Good for one bill and 15 minutes",
    )
    op.add_column(
        "bills", identifier("approval_id", "For prescription medicines: the pharmacist's approval", True)
    )
    op.create_unique_constraint("bills_approval_used_once", "bills", ["tenant_id", "approval_id"])
    op.create_foreign_key(
        "bills_approval_fkey",
        "bills",
        "sale_approvals",
        ["tenant_id", "approval_id"],
        ["tenant_id", "approval_id"],
    )


def create_registers() -> None:
    """Create prescriptions, registers and the findings of the rules."""
    not_blank = ("prescriber_name", "prescriber_address", "prescriber_registration", "patient_name")
    op.create_table(
        "prescriptions",
        identifier("tenant_id"),
        identifier("bill_id", "The sale; one bill holds the medicines of one prescription"),
        identifier("shop_id", "Filled in by the database"),
        sa.Column(
            "serial",
            sa.Integer,
            nullable=False,
            comment="Number in the prescription register of the shop; the law wants it written on the prescription",
        ),
        text("prescriber_name"),
        text("prescriber_address"),
        text("prescriber_registration", "Registration number of the doctor"),
        text("patient_name"),
        text("patient_address"),
        text("reference", "Number of the prescription, or the name of its scan"),
        sa.Column("prescribed_on", sa.Date, nullable=False, comment="Date on the prescription"),
        sa.Column(
            "repeats_allowed",
            sa.SmallInteger,
            nullable=False,
            server_default="0",
            comment="How often the doctor allowed it to be used again; 0: only once",
        ),
        sa.Column(
            "copy_kept",
            sa.Boolean,
            nullable=False,
            server_default=sa.false(),
            comment="Schedule X: the shop keeps the second copy",
        ),
        text("same_prescription", "Doctor, number and date in one text; finds the same prescription again"),
        created_at("recorded_at"),
        sa.PrimaryKeyConstraint("tenant_id", "bill_id", name="prescriptions_pkey"),
        sa.UniqueConstraint("tenant_id", "shop_id", "serial", name="prescriptions_serial_unique"),
        to_bill("prescriptions"),
        to_shop("prescriptions"),
        *[
            sa.CheckConstraint(f"btrim({column}) <> ''", name=f"prescriptions_{column}_filled")
            for column in (*not_blank, "patient_address", "reference")
        ],
        sa.CheckConstraint("repeats_allowed BETWEEN 0 AND 50", name="prescriptions_repeats_sensible"),
        comment="The prescription register: who prescribed what to whom. Never changed",
    )
    op.create_index("prescriptions_by_same", "prescriptions", ["tenant_id", "same_prescription"])
    op.execute(
        "CREATE INDEX prescriptions_by_patient ON prescriptions "
        "(tenant_id, lower(btrim(patient_name)), lower(btrim(patient_address)))"
    )
    op.create_table(
        "register_counters",
        identifier("tenant_id"),
        identifier("shop_id"),
        text("register", "prescription, schedule_h1, schedule_x or antibiotic"),
        sa.Column("last_serial", sa.Integer, nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "shop_id", "register", name="register_counters_pkey"),
        to_shop("register_counters"),
        comment="The last number given out per shop and register",
    )
    op.create_table(
        "register_entries",
        identifier("tenant_id"),
        identifier("shop_id"),
        text("register", "schedule_h1, schedule_x or antibiotic"),
        sa.Column("serial", sa.Integer, nullable=False, comment="1, 2, 3, ... without gaps"),
        identifier("bill_id"),
        sa.Column("line_number", sa.SmallInteger, nullable=False),
        text("prescription_class", "Why a prescription was needed on that day"),
        sa.PrimaryKeyConstraint("tenant_id", "shop_id", "register", "serial", name="register_entries_pkey"),
        sa.UniqueConstraint(
            "tenant_id", "bill_id", "line_number", "register", name="register_entries_line_once"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "bill_id", "line_number"],
            ["bill_lines.tenant_id", "bill_lines.bill_id", "bill_lines.line_number"],
            name="register_entries_line_fkey",
        ),
        sa.CheckConstraint(
            "register IN ('schedule_h1', 'schedule_x', 'antibiotic')", name="register_entries_register_known"
        ),
        comment="Which sold lines stand in which register. Written only by the database itself",
    )
    op.create_table(
        "bill_findings",
        identifier("tenant_id"),
        identifier("bill_id"),
        sa.Column("line_number", sa.SmallInteger, nullable=False),
        text("rule_key"),
        text("outcome", "warn, or allow for a rule that was checked and kept"),
        text("citation"),
        text("detail", "The special case, such as the number of a notification", nullable=True),
        sa.PrimaryKeyConstraint("tenant_id", "bill_id", "line_number", "rule_key", name="bill_findings_pkey"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "bill_id", "line_number"],
            ["bill_lines.tenant_id", "bill_lines.bill_id", "bill_lines.line_number"],
            name="bill_findings_line_fkey",
        ),
        sa.CheckConstraint("outcome IN ('warn', 'allow')", name="bill_findings_outcome_known"),
        comment="What the rules said about each sold line. A blocked sale has no bill, so it stands in the audit log",
    )


def protect_tables() -> None:
    """Isolation per tenant, role rules, append-only triggers and grants, as in step 0013."""
    for table in TENANT_TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_own_tenant ON {table} USING ({OWN_TENANT}) WITH CHECK ({OWN_TENANT})"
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
    for rights, table in GRANTS:
        op.execute(f"GRANT {rights} ON {table} TO medora_app")


def upgrade() -> None:
    """Create tables, functions, triggers and permissions."""
    op.drop_constraint("schedule_rules_flag_known", "schedule_rules")
    op.create_check_constraint(
        "schedule_rules_flag_known",
        "schedule_rules",
        "flag IN ('schedule_h', 'schedule_h1', 'schedule_x', 'qr_code')",
    )
    create_rule_table()
    create_approvals()
    create_registers()
    for statement in (
        SCHEDULE_ON,
        CREATE_ANTIBIOTIC,
        CREATE_CLASS,
        CREATE_APPROVAL,
        CREATE_APPROVAL_CHECK,
        CREATE_NEXT_SERIAL,
        CREATE_PRESCRIPTION_KEY,
        CREATE_USES_LEFT,
        CREATE_PRESCRIPTION_CHECK,
        CREATE_EARLIER_SALES,
        CREATE_REGISTER_SALE,
        CREATE_MOVEMENT_CHECK,
    ):
        op.execute(statement)
    for table, name, moment, function in (
        ("sale_approvals", "signature", "BEFORE", "sign_approval"),
        ("bills", "approval", "BEFORE", "check_approval"),
        ("prescriptions", "number", "BEFORE", "number_prescription"),
        ("bill_lines", "registers", "AFTER", "register_sale"),
    ):
        op.execute(
            f"CREATE TRIGGER {table}_{name} {moment} INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION {function}()"
        )
    op.execute(
        "CREATE CONSTRAINT TRIGGER stock_movements_need_bill AFTER INSERT ON stock_movements DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW WHEN (NEW.movement_type = 'sold') EXECUTE FUNCTION require_bill_for_sale()"
    )
    for signature in DEFINER_FUNCTIONS:
        op.execute(f"REVOKE EXECUTE ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO medora_app")
    for signature in INTERNAL_FUNCTIONS:
        op.execute(f"REVOKE EXECUTE ON FUNCTION {signature} FROM PUBLIC")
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
    op.execute("DROP TRIGGER stock_movements_need_bill ON stock_movements")
    op.execute("DROP TRIGGER bill_lines_registers ON bill_lines")
    op.execute("DROP TRIGGER bills_approval ON bills")
    for table in ("bill_findings", "register_entries", "register_counters", "prescriptions"):
        op.drop_table(table)
    op.drop_constraint("bills_approval_fkey", "bills")
    op.drop_constraint("bills_approval_used_once", "bills")
    op.drop_column("bills", "approval_id")
    op.drop_table("sale_approvals")
    op.drop_table("compliance_rules")
    for function in (
        "require_bill_for_sale()",
        "register_sale()",
        "earlier_sales(uuid, text, text, timestamptz)",
        "number_prescription()",
        "prescription_uses_left(text, text, date, integer)",
        "prescription_key(text, text, date)",
        "next_register_serial(uuid, uuid, text)",
        "check_approval()",
        "sign_approval()",
        "prescription_class(uuid, date)",
        "is_systemic_antibiotic(uuid)",
    ):
        op.execute(f"DROP FUNCTION {function}")
    # The older version of the function, and only the rules that it knows. The next load of a snapshot brings them all back.
    before = importlib.import_module("cloud.database.migrations.versions.0010_master_data")
    op.execute(before.CREATE_CLASS_ON.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
    op.execute("DELETE FROM schedule_rules WHERE flag IN ('schedule_h', 'schedule_x')")
    op.drop_constraint("schedule_rules_flag_known", "schedule_rules")
    op.create_check_constraint(
        "schedule_rules_flag_known", "schedule_rules", "flag IN ('schedule_h1', 'qr_code')"
    )
