"""Bills, credit notes, customers and their credit (udhaar).

THE IDEAS

1. NOTHING IS EVER CHANGED. A bill is written once. A return is a second document, a credit note, whose lines have negative
   numbers. Adding up both gives zero, and both stay visible for the tax office. The database refuses UPDATE and DELETE.

2. THE DATABASE GIVES OUT THE NUMBER, in the same step in which the bill is stored. If anything goes wrong afterwards, both
   disappear together. Therefore no number is ever missing or used twice. (A PostgreSQL "sequence" would be faster, but it
   does not go back after an error and leaves gaps.)

3. THE DATABASE CHECKS THE ARITHMETIC AGAIN. When a transaction ends, the lines must add up to the bill, and the payments to the
   amount to pay. A wrong program version can then not store a wrong bill.

4. STOCK IS LOCKED PER PRODUCT AND SHOP. stock_guards has one row for each; whoever wants to sell locks it first and only then
   looks how much is left (ADR-008). Two cashiers can so never sell the same last strip.

THE ORDER OF LOCKS is always: stock guards (sorted by product), customer, bill counter, audit chain. If two transactions
locked in different orders, each could wait for the other forever (a deadlock). The customer must be locked explicitly before
the bill is stored: storing it takes a weak lock on the customer (because the bill points at it), and two bills that both hold
the weak lock could then never get the strong one.
"""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

OWN_TENANT = "tenant_id = (SELECT current_tenant_id())"
SHOP_IN_SCOPE = "((SELECT sees_all_shops()) OR shop_id = (SELECT current_shop_id()))"
TENANT_TABLES = [
    "customers",
    "bill_counters",
    "bills",
    "bill_lines",
    "bill_payments",
    "credit_entries",
    "stock_guards",
]
APPEND_ONLY = ["bills", "bill_lines", "bill_payments", "credit_entries"]

ACTIONS = [
    ("bill.read", "See bills and credit notes"),
    ("sale.return", "Take goods back and write a credit note"),
    ("batch.override", "Sell another batch than the one that expires first"),
    ("customer.read", "See customers and what they owe"),
    ("customer.write", "Add customers and change their details"),
    ("credit.collect", "Record that a customer has paid"),
    ("credit.set_limit", "Decide how much credit a customer gets, and correct the account"),
    ("shop.manage", "Change the tax details and address of a shop"),
]
DESKTOP, OWNER_APP = "desktop", "owner"
# role, action, apps in which it is allowed. None of these works without internet yet (Phase 8) or for medoRa's staff: bills
# and customers are the pharmacy's own business.
PERMISSIONS = [
    ("owner", "bill.read", [DESKTOP, OWNER_APP]),
    ("owner", "sale.return", [DESKTOP]),
    ("owner", "customer.read", [DESKTOP, OWNER_APP]),
    ("owner", "customer.write", [DESKTOP, OWNER_APP]),
    ("owner", "credit.collect", [DESKTOP, OWNER_APP]),
    ("owner", "credit.set_limit", [DESKTOP, OWNER_APP]),
    ("owner", "shop.manage", [OWNER_APP]),
    ("pharmacist", "bill.read", [DESKTOP]),
    ("pharmacist", "sale.return", [DESKTOP]),
    ("pharmacist", "batch.override", [DESKTOP]),
    ("pharmacist", "customer.read", [DESKTOP]),
    ("pharmacist", "customer.write", [DESKTOP]),
    ("pharmacist", "credit.collect", [DESKTOP]),
    ("cashier", "bill.read", [DESKTOP]),
    ("cashier", "customer.read", [DESKTOP]),
    ("cashier", "customer.write", [DESKTOP]),
    ("cashier", "credit.collect", [DESKTOP]),
    ("auditor", "bill.read", [OWNER_APP]),
]

# Every shop needs a prefix that no other shop of the business has, because all shops of a business in one state share one tax
# registration. A new shop gets S1, S2, ... by itself. The lock makes two shops that are created at the same time wait.
CREATE_PREFIX = """
CREATE FUNCTION give_bill_prefix() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.bill_prefix IS NULL THEN
        PERFORM pg_advisory_xact_lock(hashtextextended('bill prefix ' || NEW.tenant_id, 0));
        SELECT 'S' || candidate INTO NEW.bill_prefix FROM generate_series(1, 99) AS candidate
        WHERE NOT EXISTS (SELECT 1 FROM shops WHERE tenant_id = NEW.tenant_id AND bill_prefix = 'S' || candidate)
        ORDER BY candidate LIMIT 1;
    END IF;
    RETURN NEW;
END $$
"""

# The financial year of a moment in Indian time: 31 March 2027 23:59 in Kerala is 2627, one minute later 2728.
# Subtracting three months moves April to January, so the year changes at the right moment.
CREATE_FINANCIAL_YEAR = """
CREATE FUNCTION financial_year(moment timestamptz) RETURNS text LANGUAGE sql STABLE PARALLEL SAFE
AS $$ SELECT to_char(shifted, 'YY') || to_char(shifted + interval '1 year', 'YY')
      FROM (SELECT (moment AT TIME ZONE 'Asia/Kolkata') - interval '3 months' AS shifted) AS year_start $$
"""

# Runs before a bill is stored and fills in its number. The counter's row stays locked until the transaction ends, so the next
# bill of this shop waits and gets the following number, or the same one if this bill fails.
# SECURITY DEFINER: the API's login has no right to touch the counters itself.
CREATE_NUMBERING = """
CREATE FUNCTION number_bill() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    prefix text;
BEGIN
    -- This function runs with its owner's rights and before the isolation rules, so it checks the tenant itself.
    IF NEW.tenant_id IS NULL OR NEW.tenant_id IS DISTINCT FROM current_tenant_id() THEN
        RAISE EXCEPTION 'a bill belongs to the tenant of the transaction' USING ERRCODE = 'insufficient_privilege';
    END IF;
    NEW.financial_year := financial_year(NEW.billed_at);
    INSERT INTO bill_counters AS counter (tenant_id, shop_id, kind, financial_year, last_serial)
    VALUES (NEW.tenant_id, NEW.shop_id, NEW.kind, NEW.financial_year, 1)
    ON CONFLICT (tenant_id, shop_id, kind, financial_year) DO UPDATE SET last_serial = counter.last_serial + 1
    RETURNING last_serial INTO NEW.serial;
    SELECT bill_prefix INTO prefix FROM shops WHERE tenant_id = NEW.tenant_id AND shop_id = NEW.shop_id;
    NEW.number := prefix || CASE NEW.kind WHEN 'return' THEN 'C' ELSE '' END || '/' || NEW.financial_year || '/'
                  || lpad(NEW.serial::text, 6, '0');
    RETURN NEW;
END $$
"""

# Runs at the end of the transaction, when all lines and payments are there.
CREATE_BILL_CHECK = """
CREATE FUNCTION check_bill() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    line_sum bigint;
    line_count integer;
    paid_sum bigint;
BEGIN
    SELECT coalesce(sum(total_paise), 0), count(*) INTO line_sum, line_count
    FROM bill_lines WHERE tenant_id = NEW.tenant_id AND bill_id = NEW.bill_id;
    SELECT coalesce(sum(amount_paise), 0) INTO paid_sum
    FROM bill_payments WHERE tenant_id = NEW.tenant_id AND bill_id = NEW.bill_id;
    IF line_count = 0 OR line_sum <> NEW.total_paise THEN
        RAISE EXCEPTION 'the lines of bill % do not add up', NEW.number
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bills_lines_add_up';
    END IF;
    IF paid_sum <> NEW.payable_paise THEN
        RAISE EXCEPTION 'the payments of bill % do not add up', NEW.number
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bills_payments_add_up';
    END IF;
    RETURN NULL;
END $$
"""

# The last barrier against selling something expired. The program has already chosen a good batch (cloud/billing/fefo.py).
CREATE_EXPIRY_CHECK = """
CREATE FUNCTION refuse_expired_batch() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.kind = 'sale' AND EXISTS (
        SELECT 1 FROM batches JOIN bills USING (tenant_id)
        WHERE batches.tenant_id = NEW.tenant_id AND batches.batch_id = NEW.batch_id AND bills.bill_id = NEW.bill_id
          AND batches.expires_on < (bills.billed_at AT TIME ZONE 'Asia/Kolkata')::date
    ) THEN
        RAISE EXCEPTION 'an expired batch is never sold'
            USING ERRCODE = 'check_violation', CONSTRAINT = 'bill_lines_not_expired';
    END IF;
    RETURN NEW;
END $$
"""

# Udhaar with a limit. The customer's row is locked first, so two counters cannot both use the last ₹500 of the limit.
CREATE_CREDIT_CHECK = """
CREATE FUNCTION check_credit_limit() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    allowed bigint;
    owed bigint;
BEGIN
    SELECT credit_limit_paise INTO allowed FROM customers
    WHERE tenant_id = NEW.tenant_id AND customer_id = NEW.customer_id FOR UPDATE;
    IF NEW.kind = 'sale' THEN
        SELECT coalesce(sum(amount_paise), 0) INTO owed FROM credit_entries
        WHERE tenant_id = NEW.tenant_id AND customer_id = NEW.customer_id;
        IF owed + NEW.amount_paise > allowed THEN
            RAISE EXCEPTION 'the credit limit would be exceeded'
                USING ERRCODE = 'check_violation', CONSTRAINT = 'credit_entries_within_limit';
        END IF;
    END IF;
    RETURN NEW;
END $$
"""

CREATE_SET_LIMIT = """
CREATE FUNCTION set_credit_limit(wanted_customer uuid, new_limit bigint) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF NOT current_role_may('credit.set_limit') THEN
        RAISE EXCEPTION 'your role does not allow credit.set_limit' USING ERRCODE = 'insufficient_privilege';
    END IF;
    UPDATE customers SET credit_limit_paise = new_limit
    WHERE tenant_id = current_tenant_id() AND customer_id = wanted_customer;
    RETURN FOUND;
END $$
"""

# Locks the stock of some products in one shop until the transaction ends. Missing guard rows are created first. ORDER BY makes
# every transaction lock in the same order, so two bills with the same two products cannot block each other.
CREATE_LOCK_STOCK = """
CREATE FUNCTION lock_stock(wanted_shop uuid, wanted_products uuid[]) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    INSERT INTO stock_guards (tenant_id, shop_id, product_id)
    SELECT current_tenant_id(), wanted_shop, product_id FROM unnest(wanted_products) AS product_id
    GROUP BY product_id ORDER BY product_id
    ON CONFLICT DO NOTHING;
    PERFORM 1 FROM stock_guards
    WHERE tenant_id = current_tenant_id() AND shop_id = wanted_shop AND product_id = ANY (wanted_products)
    ORDER BY product_id FOR UPDATE;
END $$
"""

CREATE_LOCK_CUSTOMER = """
CREATE FUNCTION lock_customer(wanted_customer uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM customers WHERE tenant_id = current_tenant_id() AND customer_id = wanted_customer FOR UPDATE;
    RETURN FOUND;
END $$
"""
DEFINER_FUNCTIONS = ["set_credit_limit(uuid, bigint)", "lock_stock(uuid, uuid[])", "lock_customer(uuid)"]


def may(action: str) -> str:
    """SQL that is true if the acting role may do this (see step 0009)."""
    return f"(SELECT current_role_may('{action}'))"


SEES_BILL = "EXISTS (SELECT 1 FROM bills WHERE bills.tenant_id = {table}.tenant_id AND bills.bill_id = {table}.bill_id)"
WRITES_BILL = f"CASE kind WHEN 'return' THEN {may('sale.return')} ELSE {may('sale.record')} END"
# table, command, condition. Each line becomes one restrictive policy for the API's role, as in step 0009.
RULES = [
    ("customers", "SELECT", may("customer.read")),
    ("customers", "INSERT", may("customer.write")),
    ("customers", "UPDATE", may("customer.write")),
    ("bills", "SELECT", f"{may('bill.read')} AND {SHOP_IN_SCOPE}"),
    ("bills", "INSERT", f"{WRITES_BILL} AND {SHOP_IN_SCOPE}"),
    ("bill_lines", "SELECT", SEES_BILL.format(table="bill_lines")),
    (
        "bill_lines",
        "INSERT",
        f"{WRITES_BILL} AND {SEES_BILL.format(table='bill_lines')} "
        f"AND (override_reason IS NULL OR {may('batch.override')})",
    ),
    ("bill_payments", "SELECT", SEES_BILL.format(table="bill_payments")),
    ("bill_payments", "INSERT", f"{WRITES_BILL} AND {SEES_BILL.format(table='bill_payments')}"),
    ("credit_entries", "SELECT", may("customer.read")),
    (
        "credit_entries",
        "INSERT",
        f"CASE kind WHEN 'sale' THEN {may('sale.record')} WHEN 'return' THEN {may('sale.return')} "
        f"WHEN 'payment' THEN {may('credit.collect')} ELSE {may('credit.set_limit')} END",
    ),
    ("shops", "UPDATE", f"{may('shop.manage')} AND {SHOP_IN_SCOPE}"),
]
GRANTS = [
    (
        "SELECT, INSERT (tenant_id, name, phone, gstin, address, place, pin_code), "
        "UPDATE (name, phone, gstin, address, place, pin_code)",
        "customers",
    ),
    ("SELECT, INSERT", "bills"),
    ("SELECT, INSERT", "bill_lines"),
    ("SELECT, INSERT", "bill_payments"),
    ("SELECT, INSERT", "credit_entries"),
    ("UPDATE (gstin, legal_name, address, place, pin_code, sends_e_invoices)", "shops"),
]


def text(name: str, comment: str | None = None, nullable: bool = False) -> sa.Column[object]:
    """A text column."""
    return sa.Column(name, sa.Text, nullable=nullable, comment=comment)


def money(name: str, comment: str) -> sa.Column[object]:
    """An amount in whole paise."""
    return sa.Column(name, sa.BigInteger, nullable=False, comment=comment)


def tenant_column() -> sa.Column[object]:
    """The pharmacy business a row belongs to."""
    return sa.Column("tenant_id", sa.Uuid, nullable=False)


def address_columns() -> list[sa.Column[object]]:
    """Address as an e-invoice needs it. Empty until somebody fills it in."""
    return [
        text("address", "Building and street", nullable=True),
        text("place", "Town or village", nullable=True),
        sa.Column("pin_code", sa.Integer, comment="Six digits"),
    ]


def extend_shops() -> None:
    """Add what a bill prints about the shop."""
    op.add_column(
        "shops",
        text("bill_prefix", "First part of every bill number; different for each shop", nullable=True),
    )
    op.execute(
        "UPDATE shops SET bill_prefix = 'S' || numbered.position FROM (SELECT tenant_id, shop_id, "
        "row_number() OVER (PARTITION BY tenant_id ORDER BY created_at, shop_id) AS position FROM shops) AS numbered "
        "WHERE shops.tenant_id = numbered.tenant_id AND shops.shop_id = numbered.shop_id"
    )
    op.alter_column("shops", "bill_prefix", nullable=False)
    op.add_column(
        "shops", text("legal_name", "Name of the business as in the tax registration", nullable=True)
    )
    for column in address_columns():
        op.add_column("shops", column)
    op.add_column(
        "shops",
        sa.Column(
            "sends_e_invoices",
            sa.Boolean,
            nullable=False,
            server_default=sa.false(),
            comment="True if the yearly turnover was above 5 crore rupees",
        ),
    )
    op.create_unique_constraint("shops_bill_prefix_unique", "shops", ["tenant_id", "bill_prefix"])
    # At most three characters: K1C/2627/000123 must fit into the 16 characters the law allows.
    op.create_check_constraint("shops_bill_prefix_format", "shops", "bill_prefix ~ '^[A-Z0-9]{1,3}$'")
    op.create_check_constraint("shops_pin_format", "shops", "pin_code BETWEEN 100000 AND 999999")
    op.execute(CREATE_PREFIX)
    op.execute(
        "CREATE TRIGGER shops_bill_prefix BEFORE INSERT ON shops FOR EACH ROW EXECUTE FUNCTION give_bill_prefix()"
    )


def create_customers() -> None:
    """Create the list of customers."""
    op.create_table(
        "customers",
        tenant_column(),
        sa.Column("customer_id", sa.Uuid, nullable=False, server_default=sa.text("gen_random_uuid()")),
        text("name"),
        text("phone", nullable=True),
        sa.Column("gstin", sa.String(15), comment="Only for businesses"),
        *address_columns(),
        sa.Column(
            "credit_limit_paise",
            sa.BigInteger,
            nullable=False,
            server_default="0",
            comment="Highest amount the customer may owe; 0: no credit",
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("tenant_id", "customer_id", name="customers_pkey"),
        sa.ForeignKeyConstraint(["tenant_id"], ["tenants.tenant_id"], name="customers_tenant_fkey"),
        sa.CheckConstraint("btrim(name) <> ''", name="customers_name_not_blank"),
        sa.CheckConstraint("gstin ~ '^[0-9A-Z]{15}$'", name="customers_gstin_format"),
        sa.CheckConstraint("pin_code BETWEEN 100000 AND 999999", name="customers_pin_format"),
        sa.CheckConstraint("credit_limit_paise >= 0", name="customers_limit_not_negative"),
        comment="Customers of a pharmacy who want credit or a business bill. Everybody else stays anonymous",
    )


def create_bills() -> None:
    """Create counters, bills, their lines and payments."""
    op.create_table(
        "bill_counters",
        tenant_column(),
        sa.Column("shop_id", sa.Uuid, nullable=False),
        text("kind", "sale or return"),
        text("financial_year", "2627 for April 2026 to March 2027"),
        sa.Column("last_serial", sa.Integer, nullable=False, comment="Number of the newest bill"),
        sa.PrimaryKeyConstraint("tenant_id", "shop_id", "kind", "financial_year", name="bill_counters_pkey"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name="bill_counters_shop_fkey"
        ),
        comment="The last number given out per shop, kind of document and financial year",
    )
    op.create_table(
        "bills",
        tenant_column(),
        sa.Column("bill_id", sa.Uuid, nullable=False, server_default=sa.text("gen_random_uuid()")),
        sa.Column("shop_id", sa.Uuid, nullable=False),
        text("kind", "sale, or return for a credit note. A return has negative amounts"),
        text("financial_year", "Filled in by the database"),
        sa.Column(
            "serial",
            sa.Integer,
            nullable=False,
            comment="1, 2, 3, ... without gaps; filled in by the database",
        ),
        text("number", "What is printed, such as S1/2627/000123; filled in by the database"),
        sa.Column("original_bill_id", sa.Uuid, comment="For a return: the bill it belongs to"),
        text("reason", "For a return: why", nullable=True),
        sa.Column("customer_id", sa.Uuid, comment="Empty for an anonymous customer"),
        sa.Column(
            "buyer_gstin", sa.String(15), comment="Filled for a sale to a business, as it was on that day"
        ),
        sa.Column("price_includes_tax", sa.Boolean, nullable=False),
        sa.Column(
            "is_inter_state", sa.Boolean, nullable=False, comment="True: IGST instead of CGST and SGST"
        ),
        sa.Column("rounds_to_rupee", sa.Boolean, nullable=False),
        money("total_paise", "Sum of the lines"),
        money("round_off_paise", "Added to reach whole rupees"),
        money("payable_paise", "What is paid or, for a return, handed back (negative)"),
        sa.Column(
            "billed_at", sa.DateTime(timezone=True), nullable=False, comment="Decides day and financial year"
        ),
        text("actor", "Who made it"),
        sa.Column(
            "idempotency_key", sa.Uuid, nullable=False, comment="Chosen by the counter; one key, one bill"
        ),
        text(
            "request_sha256", "Fingerprint of the request, to recognise a key that is used for something else"
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("tenant_id", "bill_id", name="bills_pkey"),
        # Lets lines and payments point at "a bill of this kind".
        sa.UniqueConstraint("tenant_id", "bill_id", "kind", name="bills_id_kind_unique"),
        sa.UniqueConstraint(
            "tenant_id", "shop_id", "kind", "financial_year", "serial", name="bills_serial_unique"
        ),
        sa.UniqueConstraint("tenant_id", "number", name="bills_number_unique"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="bills_idempotency_unique"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name="bills_shop_fkey"
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.customer_id"],
            name="bills_customer_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "original_bill_id"],
            ["bills.tenant_id", "bills.bill_id"],
            name="bills_original_fkey",
        ),
        sa.CheckConstraint("kind IN ('sale', 'return')", name="bills_kind_known"),
        sa.CheckConstraint(
            "(kind = 'return') = (original_bill_id IS NOT NULL)", name="bills_return_has_original"
        ),
        sa.CheckConstraint(
            "kind <> 'return' OR (reason IS NOT NULL AND btrim(reason) <> '')", name="bills_return_has_reason"
        ),
        sa.CheckConstraint("payable_paise = total_paise + round_off_paise", name="bills_round_off_fits"),
        sa.CheckConstraint("abs(round_off_paise) <= 100", name="bills_round_off_small"),
        sa.CheckConstraint(
            "CASE kind WHEN 'sale' THEN total_paise >= 0 ELSE total_paise <= 0 END",
            name="bills_sign_fits_kind",
        ),
        sa.CheckConstraint("length(number) <= 16", name="bills_number_length"),
        comment="Bills and credit notes. Never changed after they were written",
    )
    op.create_table(
        "bill_lines",
        tenant_column(),
        sa.Column("bill_id", sa.Uuid, nullable=False),
        text("kind", "Same as the bill's"),
        sa.Column("line_number", sa.SmallInteger, nullable=False),
        sa.Column("product_id", sa.Uuid, nullable=False),
        sa.Column("batch_id", sa.Uuid, nullable=False),
        sa.Column("units", sa.Integer, nullable=False, comment="Base units; negative in a return"),
        sa.Column("units_per_pack", sa.Integer, nullable=False),
        money("pack_price_paise", "Price asked for one pack"),
        money("mrp_paise", "Maximum retail price of one pack on that day"),
        sa.Column(
            "gst_rate_basis_points", sa.Integer, nullable=False, comment="Rate on that day; 500 means 5%"
        ),
        sa.Column("hsn_code", sa.String(8), nullable=False),
        money("gross_paise", "Before discounts"),
        money("discount_paise", "Line discount and share of the bill's discount"),
        money("taxable_paise", "Value on which the tax is calculated"),
        money("cgst_paise", "Tax of the central government"),
        money("sgst_paise", "Tax of the state"),
        money("igst_paise", "Tax for a sale to another state"),
        money("total_paise", "taxable + cgst + sgst + igst"),
        text(
            "override_reason", "Why a pharmacist chose another batch than the first to expire", nullable=True
        ),
        sa.Column("returned_line", sa.SmallInteger, comment="For a return: line number on the original bill"),
        sa.PrimaryKeyConstraint("tenant_id", "bill_id", "line_number", name="bill_lines_pkey"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "bill_id", "kind"],
            ["bills.tenant_id", "bills.bill_id", "bills.kind"],
            name="bill_lines_bill_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "batch_id", "product_id"],
            ["batches.tenant_id", "batches.batch_id", "batches.product_id"],
            name="bill_lines_batch_fkey",
        ),
        sa.CheckConstraint(
            "taxable_paise + cgst_paise + sgst_paise + igst_paise = total_paise", name="bill_lines_add_up"
        ),
        sa.CheckConstraint("cgst_paise = sgst_paise", name="bill_lines_equal_halves"),
        sa.CheckConstraint(
            "CASE kind WHEN 'sale' THEN units > 0 AND least(cgst_paise, igst_paise, total_paise) >= 0 "
            "ELSE units < 0 AND greatest(cgst_paise, igst_paise, total_paise) <= 0 END",
            name="bill_lines_sign_fits_kind",
        ),
        # The law: never above the printed price. Multiplied out, so that nothing is lost by dividing.
        sa.CheckConstraint(
            "kind = 'return' OR total_paise * units_per_pack <= mrp_paise * units",
            name="bill_lines_not_above_mrp",
        ),
        sa.CheckConstraint("(kind = 'return') = (returned_line IS NOT NULL)", name="bill_lines_return_link"),
        sa.CheckConstraint("units_per_pack > 0", name="bill_lines_pack_positive"),
        comment="What was sold or came back, one row per product and batch",
    )
    # Finds earlier returns of a bill quickly.
    op.create_index("bills_by_original", "bills", ["tenant_id", "original_bill_id"])
    op.create_table(
        "bill_payments",
        tenant_column(),
        sa.Column("bill_id", sa.Uuid, nullable=False),
        text("kind", "Same as the bill's"),
        text("method", "cash, upi, card, or credit (udhaar)"),
        money("amount_paise", "Negative when money is handed back"),
        sa.PrimaryKeyConstraint("tenant_id", "bill_id", "method", name="bill_payments_pkey"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "bill_id", "kind"],
            ["bills.tenant_id", "bills.bill_id", "bills.kind"],
            name="bill_payments_bill_fkey",
        ),
        sa.CheckConstraint("method IN ('cash', 'upi', 'card', 'credit')", name="bill_payments_method_known"),
        sa.CheckConstraint(
            "CASE kind WHEN 'sale' THEN amount_paise > 0 ELSE amount_paise < 0 END",
            name="bill_payments_sign_fits_kind",
        ),
        comment="How a bill was paid. Several ways can be mixed",
    )


def create_credit() -> None:
    """Create the udhaar ledger and the guard rows for stock."""
    op.create_table(
        "credit_entries",
        tenant_column(),
        sa.Column("entry_id", sa.BigInteger, sa.Identity(always=True), nullable=False),
        sa.Column("customer_id", sa.Uuid, nullable=False),
        text("kind", "sale: owes more; payment and return: owes less; correction: either"),
        money("amount_paise", "Positive: the customer owes more"),
        sa.Column("bill_id", sa.Uuid, comment="For sale and return"),
        text("method", "For payment: cash, upi or card", nullable=True),
        text("reason", "For correction: why", nullable=True),
        text("actor"),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("idempotency_key", sa.Uuid, nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "entry_id", name="credit_entries_pkey"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="credit_entries_idempotency_unique"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "customer_id"],
            ["customers.tenant_id", "customers.customer_id"],
            name="credit_entries_customer_fkey",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "bill_id"], ["bills.tenant_id", "bills.bill_id"], name="credit_entries_bill_fkey"
        ),
        sa.CheckConstraint(
            "CASE kind WHEN 'sale' THEN amount_paise > 0 AND bill_id IS NOT NULL "
            "WHEN 'return' THEN amount_paise < 0 AND bill_id IS NOT NULL "
            "WHEN 'payment' THEN amount_paise < 0 AND method IN ('cash', 'upi', 'card') AND method IS NOT NULL "
            "WHEN 'correction' THEN amount_paise <> 0 AND btrim(coalesce(reason, '')) <> '' ELSE false END",
            name="credit_entries_kind_fits",
        ),
        comment="Udhaar: what customers owe. The sum of a customer's rows is the debt",
    )
    op.create_index("credit_entries_by_customer", "credit_entries", ["tenant_id", "customer_id"])
    op.create_table(
        "stock_guards",
        tenant_column(),
        sa.Column("shop_id", sa.Uuid, nullable=False),
        sa.Column("product_id", sa.Uuid, nullable=False),
        sa.PrimaryKeyConstraint("tenant_id", "shop_id", "product_id", name="stock_guards_pkey"),
        sa.ForeignKeyConstraint(
            ["tenant_id", "shop_id"], ["shops.tenant_id", "shops.shop_id"], name="stock_guards_shop_fkey"
        ),
        comment="One row per product and shop that a sale locks before it looks at the stock. Holds no numbers",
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
    """Create tables, functions, permissions and policies."""
    op.execute(CREATE_FINANCIAL_YEAR)
    extend_shops()
    create_customers()
    create_bills()
    create_credit()
    for statement in (CREATE_NUMBERING, CREATE_BILL_CHECK, CREATE_EXPIRY_CHECK, CREATE_CREDIT_CHECK):
        op.execute(statement)
    op.execute(
        "CREATE TRIGGER bills_number BEFORE INSERT ON bills FOR EACH ROW EXECUTE FUNCTION number_bill()"
    )
    op.execute(
        "CREATE CONSTRAINT TRIGGER bills_add_up AFTER INSERT ON bills DEFERRABLE INITIALLY DEFERRED "
        "FOR EACH ROW EXECUTE FUNCTION check_bill()"
    )
    op.execute(
        "CREATE TRIGGER bill_lines_expiry BEFORE INSERT ON bill_lines "
        "FOR EACH ROW EXECUTE FUNCTION refuse_expired_batch()"
    )
    op.execute(
        "CREATE TRIGGER credit_entries_limit BEFORE INSERT ON credit_entries "
        "FOR EACH ROW EXECUTE FUNCTION check_credit_limit()"
    )
    op.execute(CREATE_SET_LIMIT)
    op.execute(CREATE_LOCK_STOCK)
    op.execute(CREATE_LOCK_CUSTOMER)
    for signature in DEFINER_FUNCTIONS:
        op.execute(f"REVOKE EXECUTE ON FUNCTION {signature} FROM PUBLIC")
        op.execute(f"GRANT EXECUTE ON FUNCTION {signature} TO medora_app")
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
    op.execute(
        "REVOKE UPDATE (gstin, legal_name, address, place, pin_code, sends_e_invoices) ON shops FROM medora_app"
    )
    op.execute("DROP POLICY shops_role_may_update ON shops")
    names = ", ".join(f"'{action}'" for action, _ in ACTIONS)
    op.execute(f"DELETE FROM role_permissions WHERE action IN ({names})")
    op.execute(f"DELETE FROM actions WHERE action IN ({names})")
    for signature in DEFINER_FUNCTIONS:
        op.execute(f"DROP FUNCTION {signature}")
    for table in (
        "stock_guards",
        "credit_entries",
        "bill_payments",
        "bill_lines",
        "bills",
        "bill_counters",
        "customers",
    ):
        op.drop_table(table)
    for function in ("check_credit_limit", "refuse_expired_batch", "check_bill", "number_bill"):
        op.execute(f"DROP FUNCTION {function}()")
    op.execute("DROP TRIGGER shops_bill_prefix ON shops")
    op.execute("DROP FUNCTION give_bill_prefix()")
    for column in ("sends_e_invoices", "pin_code", "place", "address", "legal_name", "bill_prefix"):
        op.drop_column("shops", column)
    op.execute("DROP FUNCTION financial_year(timestamptz)")
