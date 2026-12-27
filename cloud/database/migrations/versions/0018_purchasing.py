"""Buying: orders, suppliers' invoices, claims for expired goods, counting the shelves, and importing files.

    purchase_orders --> purchases (the supplier's invoice, with batches and free goods) --> stock_movements
                             |
    expiry_claims  <---------+--> supplier_credits (the money that comes back)

    stock_counts --> approved --> one "adjusted" row per difference
    import_jobs + import_rows: a file on its way in. What fits no product waits in the review queue.

Read next: cloud/purchasing/orders.py for the steps of an order, cloud/purchasing/invoices.py for a delivery.
"""

from __future__ import annotations

from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None

OWN_TENANT = "tenant_id = (SELECT current_tenant_id())"
SHOP_IN_SCOPE = "((SELECT sees_all_shops()) OR shop_id = (SELECT current_shop_id()))"
DESKTOP, OWNER_APP = "desktop", "owner"
ACTIONS = [
    ("purchase.read", "See orders, deliveries, suppliers and claims"),
    ("purchase.manage", "Order, enter deliveries, claim expired goods and import files"),
    ("count.record", "Count the shelves"),
    ("count.approve", "Approve the differences that a count has found"),
    ("report.read", "See sales, margins and the figures for GST"),
]
PERMISSIONS = [
    ("owner", "purchase.read", [DESKTOP, OWNER_APP]),
    ("pharmacist", "purchase.read", [DESKTOP]),
    ("auditor", "purchase.read", [OWNER_APP]),
    ("owner", "purchase.manage", [DESKTOP, OWNER_APP]),
    ("pharmacist", "purchase.manage", [DESKTOP]),
    ("owner", "count.record", [DESKTOP]),
    ("pharmacist", "count.record", [DESKTOP]),
    ("cashier", "count.record", [DESKTOP]),
    ("owner", "count.approve", [DESKTOP, OWNER_APP]),
    ("pharmacist", "count.approve", [DESKTOP]),
    ("owner", "report.read", [DESKTOP, OWNER_APP]),
    ("auditor", "report.read", [OWNER_APP]),
]
# The owner can look at the audit log on the shop's computer as well, not only on the phone.
AUDIT_APPS = "UPDATE role_permissions SET apps = {apps} WHERE role = 'owner' AND action = 'audit.read'"

PRICE = "bigint NOT NULL CHECK ({name} >= 0)"
# Table -> (what it is, columns with type and meaning, constraints). A column whose name says everything has no explanation.
TABLES: dict[str, tuple[str, list[tuple[str, str, str]], list[str]]] = {
    "purchase_orders": (
        "What a shop has ordered from a supplier",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("order_id", "uuid NOT NULL", ""),
            ("shop_id", "uuid NOT NULL", ""),
            ("supplier_id", "uuid NOT NULL", ""),
            ("number", "bigint NOT NULL", "1, 2, 3 ... for every shop"),
            ("state", "text NOT NULL DEFAULT 'draft'", "The steps stand in cloud/purchasing/orders.py"),
            (
                "expected_on",
                "date",
                "The day that was agreed. Needed before sending, because lateness is counted from it",
            ),
            ("sent_at", "timestamptz", ""),
            ("sent_through", "text", "How it went out: printed, file, or the name of a distributor system"),
            ("closed_at", "timestamptz", ""),
            ("close_reason", "text", "Why nothing more is expected, if goods were still missing"),
            ("created_at", "timestamptz NOT NULL DEFAULT now()", ""),
            ("actor", "text NOT NULL", "Who wrote it"),
        ],
        [
            "PRIMARY KEY (tenant_id, order_id)",
            "UNIQUE (tenant_id, shop_id, number)",
            "FOREIGN KEY (tenant_id, shop_id) REFERENCES shops (tenant_id, shop_id)",
            "FOREIGN KEY (tenant_id, supplier_id) REFERENCES suppliers (tenant_id, supplier_id)",
            "CHECK (state IN ('draft', 'sent', 'part_received', 'received', 'closed'))",
            "CHECK (state = 'draft' OR state = 'closed' OR (sent_at IS NOT NULL AND expected_on IS NOT NULL))",
            "CHECK ((state = 'closed') = (closed_at IS NOT NULL))",
        ],
    ),
    "purchase_order_lines": (
        "The products of an order",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("order_id", "uuid NOT NULL", ""),
            ("line_number", "integer NOT NULL CHECK (line_number > 0)", ""),
            ("product_id", "uuid NOT NULL REFERENCES products", ""),
            ("units", "integer NOT NULL CHECK (units > 0)", "Tablets, not strips"),
            (
                "pack_price_paise",
                "bigint CHECK (pack_price_paise >= 0)",
                "Agreed price without GST. NULL: not agreed",
            ),
        ],
        [
            "PRIMARY KEY (tenant_id, order_id, line_number)",
            "UNIQUE (tenant_id, order_id, product_id)",
            "FOREIGN KEY (tenant_id, order_id) REFERENCES purchase_orders (tenant_id, order_id)",
        ],
    ),
    "purchases": (
        "Suppliers' invoices whose goods have arrived. Never changed; a mistake is corrected by a return or a count",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("purchase_id", "uuid NOT NULL", ""),
            ("shop_id", "uuid NOT NULL", ""),
            ("supplier_id", "uuid NOT NULL", ""),
            ("order_id", "uuid", "The order that it answers. NULL: nobody had ordered with medoRa"),
            (
                "invoice_number",
                "text NOT NULL CHECK (btrim(invoice_number) <> '')",
                "As printed by the supplier",
            ),
            ("invoice_date", "date NOT NULL", ""),
            ("financial_year", "text NOT NULL", "Invoice numbers begin again every April"),
            ("received_on", "date NOT NULL", "The day in India on which the goods came"),
            ("irn", "text CHECK (irn ~ '^[0-9a-f]{64}$')", "Reference number of an e-invoice"),
            ("source", "text NOT NULL CHECK (source IN ('typed', 'e_invoice', 'file'))", ""),
            ("is_inter_state", "boolean NOT NULL", "True: IGST instead of CGST and SGST"),
            ("taxable_paise", PRICE.format(name="taxable_paise"), ""),
            ("cgst_paise", PRICE.format(name="cgst_paise"), ""),
            ("sgst_paise", PRICE.format(name="sgst_paise"), ""),
            ("igst_paise", PRICE.format(name="igst_paise"), ""),
            (
                "other_paise",
                "bigint NOT NULL DEFAULT 0",
                "Freight and similar, and the rounding of the supplier",
            ),
            ("total_paise", PRICE.format(name="total_paise"), "What the supplier wants to be paid"),
            ("actor", "text NOT NULL", ""),
            ("idempotency_key", "uuid NOT NULL", "The same request again does not book the goods twice"),
            ("request_sha256", "text NOT NULL", ""),
            ("created_at", "timestamptz NOT NULL DEFAULT now()", ""),
        ],
        [
            "PRIMARY KEY (tenant_id, purchase_id)",
            "UNIQUE (tenant_id, idempotency_key)",
            "UNIQUE (tenant_id, irn)",
            "FOREIGN KEY (tenant_id, shop_id) REFERENCES shops (tenant_id, shop_id)",
            "FOREIGN KEY (tenant_id, supplier_id) REFERENCES suppliers (tenant_id, supplier_id)",
            "FOREIGN KEY (tenant_id, order_id) REFERENCES purchase_orders (tenant_id, order_id)",
            "CHECK (total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise + other_paise)",
            "CHECK (CASE WHEN is_inter_state THEN cgst_paise + sgst_paise = 0 ELSE igst_paise = 0 END)",
        ],
    ),
    "purchase_lines": (
        "The lines of a supplier's invoice, each with its batch",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("purchase_id", "uuid NOT NULL", ""),
            ("line_number", "integer NOT NULL CHECK (line_number > 0)", ""),
            ("product_id", "uuid NOT NULL", ""),
            ("batch_id", "uuid NOT NULL", ""),
            ("units_per_pack", "integer NOT NULL CHECK (units_per_pack > 0)", "At the time of the invoice"),
            ("packs", "integer NOT NULL CHECK (packs >= 0)", "Packs that have to be paid"),
            ("free_packs", "integer NOT NULL CHECK (free_packs >= 0)", "Goods from a scheme such as 10 + 1"),
            (
                "received_units",
                "integer NOT NULL CHECK (received_units >= 0)",
                "What really was in the box, with the free goods",
            ),
            ("pack_price_paise", PRICE.format(name="pack_price_paise"), "Without GST, before the discount"),
            ("discount_paise", PRICE.format(name="discount_paise"), "On the whole line"),
            ("hsn_code", "text NOT NULL", ""),
            (
                "gst_rate_basis_points",
                "integer NOT NULL CHECK (gst_rate_basis_points BETWEEN 0 AND 10000)",
                "500 is 5%",
            ),
            ("taxable_paise", PRICE.format(name="taxable_paise"), ""),
            ("cgst_paise", PRICE.format(name="cgst_paise"), ""),
            ("sgst_paise", PRICE.format(name="sgst_paise"), ""),
            ("igst_paise", PRICE.format(name="igst_paise"), ""),
            ("mismatch", "text", "What did not fit the order or the box. NULL: everything was right"),
        ],
        [
            "PRIMARY KEY (tenant_id, purchase_id, line_number)",
            "FOREIGN KEY (tenant_id, purchase_id) REFERENCES purchases (tenant_id, purchase_id)",
            "FOREIGN KEY (tenant_id, batch_id, product_id) REFERENCES batches (tenant_id, batch_id, product_id)",
            "CHECK (packs + free_packs > 0)",
            "CHECK (received_units = (packs + free_packs) * units_per_pack OR mismatch IS NOT NULL)",
        ],
    ),
    "supplier_products": (
        "How a supplier calls a product. Learned when a person has matched a line once",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("supplier_id", "uuid NOT NULL", ""),
            (
                "supplier_text",
                "text NOT NULL CHECK (btrim(supplier_text) <> '')",
                "In small letters, single spaces",
            ),
            ("product_id", "uuid NOT NULL REFERENCES products", ""),
            ("actor", "text NOT NULL", ""),
        ],
        [
            "PRIMARY KEY (tenant_id, supplier_id, supplier_text)",
            "FOREIGN KEY (tenant_id, supplier_id) REFERENCES suppliers (tenant_id, supplier_id)",
        ],
    ),
    "import_jobs": (
        "A file that is being imported",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("job_id", "uuid NOT NULL", ""),
            ("shop_id", "uuid NOT NULL", ""),
            (
                "kind",
                "text NOT NULL CHECK (kind IN ('e_invoice', 'supplier_file', 'opening_stock', 'products'))",
                "",
            ),
            ("file_name", "text NOT NULL", ""),
            ("file_sha256", "text NOT NULL", "Recognises a file that was imported before"),
            ("header", "jsonb NOT NULL", "What belongs to the whole file, such as the number of the invoice"),
            ("state", "text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'done', 'cancelled'))", ""),
            ("purchase_id", "uuid", "The delivery that came out of it"),
            ("created_at", "timestamptz NOT NULL DEFAULT now()", ""),
            ("actor", "text NOT NULL", ""),
        ],
        [
            "PRIMARY KEY (tenant_id, job_id)",
            "FOREIGN KEY (tenant_id, shop_id) REFERENCES shops (tenant_id, shop_id)",
            "FOREIGN KEY (tenant_id, purchase_id) REFERENCES purchases (tenant_id, purchase_id)",
        ],
    ),
    "import_rows": (
        "One line of such a file. Those in state review form the queue for a person",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("job_id", "uuid NOT NULL", ""),
            ("row_number", "integer NOT NULL CHECK (row_number > 0)", ""),
            ("content", "jsonb NOT NULL", "The values as they were read"),
            ("state", "text NOT NULL CHECK (state IN ('matched', 'review', 'left_out', 'done'))", ""),
            ("product_id", "uuid REFERENCES products", ""),
            ("matched_by", "text", "learned, code, name or person"),
            (
                "suggestions",
                "jsonb NOT NULL DEFAULT '[]'",
                "Products that could be meant, the best one first",
            ),
            ("problem", "text", "Why a person has to look"),
        ],
        [
            "PRIMARY KEY (tenant_id, job_id, row_number)",
            "FOREIGN KEY (tenant_id, job_id) REFERENCES import_jobs (tenant_id, job_id)",
            "CHECK (state NOT IN ('matched', 'done') OR product_id IS NOT NULL)",
        ],
    ),
    "expiry_claims": (
        "Goods that go back to a supplier because they expire, and the money for them",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("claim_id", "uuid NOT NULL", ""),
            ("shop_id", "uuid NOT NULL", ""),
            ("supplier_id", "uuid NOT NULL", ""),
            ("number", "bigint NOT NULL", "1, 2, 3 ... for every shop"),
            ("state", "text NOT NULL DEFAULT 'draft'", "The steps stand in cloud/purchasing/claims.py"),
            (
                "claimed_paise",
                "bigint NOT NULL DEFAULT 0 CHECK (claimed_paise >= 0)",
                "Purchase price with GST. Fixed when the goods leave",
            ),
            ("sent_at", "timestamptz", "When the goods left the shop"),
            ("closed_at", "timestamptz", ""),
            ("close_reason", "text", "Why less money was accepted"),
            ("created_at", "timestamptz NOT NULL DEFAULT now()", ""),
            ("actor", "text NOT NULL", ""),
        ],
        [
            "PRIMARY KEY (tenant_id, claim_id)",
            "UNIQUE (tenant_id, shop_id, number)",
            "FOREIGN KEY (tenant_id, shop_id) REFERENCES shops (tenant_id, shop_id)",
            "FOREIGN KEY (tenant_id, supplier_id) REFERENCES suppliers (tenant_id, supplier_id)",
            "CHECK (state IN ('draft', 'sent', 'part_credited', 'credited', 'closed'))",
            "CHECK (state IN ('draft', 'closed') OR sent_at IS NOT NULL)",
        ],
    ),
    "claim_lines": (
        "The batches of a claim",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("claim_id", "uuid NOT NULL", ""),
            ("line_number", "integer NOT NULL CHECK (line_number > 0)", ""),
            ("product_id", "uuid NOT NULL", ""),
            ("batch_id", "uuid NOT NULL", ""),
            ("units", "integer NOT NULL CHECK (units > 0)", ""),
            ("value_paise", PRICE.format(name="value_paise"), "Purchase price of these units, with GST"),
        ],
        [
            "PRIMARY KEY (tenant_id, claim_id, line_number)",
            "UNIQUE (tenant_id, claim_id, batch_id)",
            "FOREIGN KEY (tenant_id, claim_id) REFERENCES expiry_claims (tenant_id, claim_id)",
            "FOREIGN KEY (tenant_id, batch_id, product_id) REFERENCES batches (tenant_id, batch_id, product_id)",
        ],
    ),
    "supplier_credits": (
        "Credit notes of suppliers",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("credit_id", "uuid NOT NULL", ""),
            ("shop_id", "uuid NOT NULL", ""),
            ("supplier_id", "uuid NOT NULL", ""),
            ("note_number", "text NOT NULL CHECK (btrim(note_number) <> '')", "As printed by the supplier"),
            ("credited_on", "date NOT NULL", ""),
            ("amount_paise", "bigint NOT NULL CHECK (amount_paise > 0)", ""),
            ("claim_id", "uuid", "The claim that it pays. NULL: not matched yet"),
            ("created_at", "timestamptz NOT NULL DEFAULT now()", ""),
            ("actor", "text NOT NULL", ""),
        ],
        [
            "PRIMARY KEY (tenant_id, credit_id)",
            "UNIQUE (tenant_id, supplier_id, note_number, credited_on)",
            "FOREIGN KEY (tenant_id, shop_id) REFERENCES shops (tenant_id, shop_id)",
            "FOREIGN KEY (tenant_id, supplier_id) REFERENCES suppliers (tenant_id, supplier_id)",
            "FOREIGN KEY (tenant_id, claim_id) REFERENCES expiry_claims (tenant_id, claim_id)",
        ],
    ),
    "stock_counts": (
        "Counting the shelves",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("count_id", "uuid NOT NULL", ""),
            ("shop_id", "uuid NOT NULL", ""),
            (
                "state",
                "text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'submitted', 'approved', 'rejected'))",
                "",
            ),
            ("counted_by", "uuid NOT NULL", "This person cannot approve it"),
            ("actor", "text NOT NULL", "The same person in words"),
            ("created_at", "timestamptz NOT NULL DEFAULT now()", ""),
            ("submitted_at", "timestamptz", ""),
            ("decided_at", "timestamptz", ""),
            ("decided_by", "text", ""),
        ],
        [
            "PRIMARY KEY (tenant_id, count_id)",
            "FOREIGN KEY (tenant_id, shop_id) REFERENCES shops (tenant_id, shop_id)",
            "CHECK ((state IN ('approved', 'rejected')) = (decided_at IS NOT NULL))",
        ],
    ),
    "stock_count_lines": (
        "What was found on the shelf",
        [
            ("tenant_id", "uuid NOT NULL", ""),
            ("count_id", "uuid NOT NULL", ""),
            ("batch_id", "uuid NOT NULL", ""),
            ("product_id", "uuid NOT NULL", ""),
            ("expected_units", "integer NOT NULL", "The ledger at the moment of counting"),
            ("counted_units", "integer NOT NULL CHECK (counted_units >= 0)", ""),
            ("reason", "text", "Needed if both differ"),
            ("counted_at", "timestamptz NOT NULL DEFAULT now()", ""),
        ],
        [
            "PRIMARY KEY (tenant_id, count_id, batch_id)",
            "FOREIGN KEY (tenant_id, count_id) REFERENCES stock_counts (tenant_id, count_id)",
            "FOREIGN KEY (tenant_id, batch_id, product_id) REFERENCES batches (tenant_id, batch_id, product_id)",
            "CHECK (counted_units = expected_units OR btrim(coalesce(reason, '')) <> '')",
        ],
    ),
}
INDEXES = [
    # The same invoice cannot be booked twice, also not with other capital letters or a space more.
    "CREATE UNIQUE INDEX purchases_invoice_once ON purchases "
    "(tenant_id, supplier_id, financial_year, upper(regexp_replace(invoice_number, '\\s', '', 'g')))",
    "CREATE INDEX purchases_by_day ON purchases (tenant_id, shop_id, received_on)",
    "CREATE INDEX purchases_by_order ON purchases (tenant_id, order_id)",
    "CREATE INDEX purchase_lines_by_batch ON purchase_lines (tenant_id, batch_id)",
    "CREATE INDEX purchase_lines_by_product ON purchase_lines (tenant_id, product_id)",
    "CREATE INDEX purchase_orders_open ON purchase_orders (tenant_id, shop_id, expected_on) WHERE state IN ('sent', 'part_received')",
    "CREATE UNIQUE INDEX import_jobs_file_once ON import_jobs (tenant_id, shop_id, file_sha256) WHERE state <> 'cancelled'",
    "CREATE INDEX import_rows_queue ON import_rows (tenant_id, job_id) WHERE state = 'review'",
    "CREATE INDEX supplier_credits_by_claim ON supplier_credits (tenant_id, claim_id)",
]
# The steps of cloud/purchasing/orders.py and claims.py once more, for everything that does not go through them. A test compares both.
CHECK_STEP = """
CREATE FUNCTION {table}_check_step() RETURNS trigger
LANGUAGE plpgsql SET search_path = public, pg_temp AS $$
BEGIN
    IF NEW.state <> OLD.state AND NOT (OLD.state || ' ' || NEW.state) = ANY (ARRAY[{steps}]) THEN
        RAISE EXCEPTION 'the step from % to % does not exist', OLD.state, NEW.state
            USING ERRCODE = 'check_violation', CONSTRAINT = '{table}_step';
    END IF;
    RETURN NEW;
END $$
"""
STEPS = {
    "purchase_orders": [
        "draft sent", "draft closed", "sent part_received", "sent received", "sent closed",
        "part_received received", "part_received closed", "received closed",
    ],
    "expiry_claims": [
        "draft sent", "draft closed", "sent part_credited", "sent credited", "sent closed",
        "part_credited credited", "part_credited closed",
    ],
    "stock_counts": ["open submitted", "submitted approved", "submitted rejected", "submitted open"],
}  # fmt: skip
# Numbers without gaps for orders and claims. The lock on the shop's row makes two people wait for each other.
NEXT_NUMBER = """
CREATE FUNCTION {table}_give_number() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM shops WHERE tenant_id = NEW.tenant_id AND shop_id = NEW.shop_id FOR NO KEY UPDATE;
    SELECT coalesce(max(number), 0) + 1 INTO NEW.number FROM {table} WHERE tenant_id = NEW.tenant_id AND shop_id = NEW.shop_id;
    RETURN NEW;
END $$
"""
NUMBERED = ["purchase_orders", "expiry_claims"]
# How a distributor (known by GSTIN) delivers to all pharmacies together. Nobody can find out which pharmacy it was: below five
# pharmacies the function returns nothing, and it never returns a name, a day or a product.
NETWORK_VIEW = """
CREATE FUNCTION network_supplier_rates(wanted_gstins text[], since date)
RETURNS TABLE (gstin text, pharmacies bigint, orders bigint, late_share numeric, days_late numeric, fill_rate numeric)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
    WITH delivered AS (
        SELECT suppliers.gstin::text AS gstin, purchase_orders.tenant_id, order_id,
               (SELECT min(received_on) FROM purchases WHERE purchases.tenant_id = purchase_orders.tenant_id
                AND purchases.order_id = purchase_orders.order_id) - expected_on AS days,
               (SELECT sum(units) FROM purchase_order_lines lines WHERE lines.tenant_id = purchase_orders.tenant_id
                AND lines.order_id = purchase_orders.order_id) AS wanted,
               (SELECT coalesce(sum(received_units - free_packs * units_per_pack), 0) FROM purchase_lines lines
                JOIN purchases USING (tenant_id, purchase_id)
                WHERE lines.tenant_id = purchase_orders.tenant_id AND purchases.order_id = purchase_orders.order_id) AS came
        FROM purchase_orders JOIN suppliers USING (tenant_id, supplier_id)
        WHERE suppliers.gstin = ANY (wanted_gstins) AND expected_on >= since
          AND state IN ('received', 'closed') AND sent_at IS NOT NULL
    )
    SELECT gstin, count(DISTINCT tenant_id), count(*), round(avg((coalesce(days, 60) > 0)::integer), 3),
           round(avg(greatest(coalesce(days, 60), 0)), 1), round(avg(least(came / wanted, 1)), 3)
    FROM delivered GROUP BY gstin HAVING count(DISTINCT tenant_id) >= 5
$$
"""


def may(action: str) -> str:
    """SQL that is true if the acting role may do this (see step 0009)."""
    return f"(SELECT current_role_may('{action}'))"


def seen_with(parent: str, key: str, table: str) -> str:
    """A line is visible exactly when its document is."""
    return f"EXISTS (SELECT 1 FROM {parent} WHERE {parent}.tenant_id = {table}.tenant_id AND {parent}.{key} = {table}.{key})"


READS, MANAGES = (
    f"{may('purchase.read')} AND {SHOP_IN_SCOPE}",
    f"{may('purchase.manage')} AND {SHOP_IN_SCOPE}",
)
COUNTS = f"({may('count.record')} OR {may('count.approve')}) AND {SHOP_IN_SCOPE}"
RULES = [
    *[
        (table, command, READS if command == "SELECT" else MANAGES)
        for table, commands in {
            "purchase_orders": ("SELECT", "INSERT", "UPDATE"),
            "purchases": ("SELECT", "INSERT"),
            "import_jobs": ("SELECT", "INSERT", "UPDATE"),
            "expiry_claims": ("SELECT", "INSERT", "UPDATE"),
            "supplier_credits": ("SELECT", "INSERT", "UPDATE"),
        }.items()
        for command in commands
    ],
    *[
        (table, command, f"{may('purchase.read' if command == 'SELECT' else 'purchase.manage')} AND {seen_with(parent, key, table)}")
        for table, parent, key, commands in (
            ("purchase_order_lines", "purchase_orders", "order_id", ("SELECT", "INSERT", "DELETE")),
            ("purchase_lines", "purchases", "purchase_id", ("SELECT", "INSERT")),
            ("import_rows", "import_jobs", "job_id", ("SELECT", "INSERT", "UPDATE")),
            ("claim_lines", "expiry_claims", "claim_id", ("SELECT", "INSERT", "DELETE")),
        )
        for command in commands
    ],
    ("supplier_products", "SELECT", may("purchase.read")),
    ("supplier_products", "INSERT", may("purchase.manage")),
    ("supplier_products", "UPDATE", may("purchase.manage")),
    ("stock_counts", "SELECT", COUNTS),
    ("stock_counts", "INSERT", f"{may('count.record')} AND {SHOP_IN_SCOPE}"),
    ("stock_counts", "UPDATE", COUNTS),
    ("stock_count_lines", "SELECT", seen_with("stock_counts", "count_id", "stock_count_lines")),
    ("stock_count_lines", "INSERT", f"{may('count.record')} AND {seen_with('stock_counts', 'count_id', 'stock_count_lines')}"),
    ("stock_count_lines", "UPDATE", f"{may('count.record')} AND {seen_with('stock_counts', 'count_id', 'stock_count_lines')}"),
]  # fmt: skip
GRANTS = [
    (
        "SELECT, INSERT, UPDATE (state, expected_on, sent_at, sent_through, closed_at, close_reason)",
        "purchase_orders",
    ),
    ("SELECT, INSERT, DELETE", "purchase_order_lines"),
    ("SELECT, INSERT", "purchases"),
    ("SELECT, INSERT", "purchase_lines"),
    ("SELECT, INSERT, UPDATE (product_id, actor)", "supplier_products"),
    ("SELECT, INSERT, UPDATE (state, purchase_id)", "import_jobs"),
    ("SELECT, INSERT, UPDATE (content, state, product_id, matched_by, problem)", "import_rows"),
    ("SELECT, INSERT, UPDATE (state, claimed_paise, sent_at, closed_at, close_reason)", "expiry_claims"),
    ("SELECT, INSERT, DELETE", "claim_lines"),
    ("SELECT, INSERT, UPDATE (claim_id)", "supplier_credits"),
    ("SELECT, INSERT, UPDATE (state, submitted_at, decided_at, decided_by)", "stock_counts"),
    ("SELECT, INSERT, UPDATE (counted_units, expected_units, reason, counted_at)", "stock_count_lines"),
]
APPEND_ONLY = ["purchases", "purchase_lines"]


def create_table(name: str) -> None:
    """Create one table of TABLES with its explanations."""
    comment, columns, constraints = TABLES[name]
    parts = [f"{column} {kind}" for column, kind, _ in columns] + constraints
    op.execute(f"CREATE TABLE {name} ({', '.join(parts)})")
    op.execute(f"COMMENT ON TABLE {name} IS '{comment.replace(chr(39), chr(39) * 2)}'")
    for column, _, meaning in columns:
        if meaning:
            op.execute(f"COMMENT ON COLUMN {name}.{column} IS '{meaning.replace(chr(39), chr(39) * 2)}'")


def protect(name: str) -> None:
    """Every pharmacy sees only its own rows."""
    op.execute(f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY")
    op.execute(f"CREATE POLICY {name}_own_tenant ON {name} USING ({OWN_TENANT}) WITH CHECK ({OWN_TENANT})")


def upgrade() -> None:
    """Create tables, steps, permissions and the view over all pharmacies."""
    for name in TABLES:
        create_table(name)
        protect(name)
    for statement in INDEXES:
        op.execute(statement)
    for action, description in ACTIONS:
        op.execute(f"INSERT INTO actions (action, description) VALUES ('{action}', '{description}')")
    for role, action, apps in PERMISSIONS:
        app_list = ", ".join(f"'{app}'" for app in apps)
        op.execute(
            "INSERT INTO role_permissions (role, action, apps, works_offline, needs_consent) "
            f"VALUES ('{role}', '{action}', ARRAY[{app_list}], false, false)"
        )
    op.execute(AUDIT_APPS.format(apps=f"ARRAY['{DESKTOP}', '{OWNER_APP}']"))
    for table, command, condition in RULES:
        clauses = {
            "SELECT": f"USING ({condition})",
            "INSERT": f"WITH CHECK ({condition})",
            "UPDATE": f"USING ({condition}) WITH CHECK ({condition})",
            "DELETE": f"USING ({condition})",
        }
        op.execute(
            f"CREATE POLICY {table}_role_may_{command.lower()} ON {table} AS RESTRICTIVE FOR {command} "
            f"TO medora_app {clauses[command]}"
        )
    for rights, table in GRANTS:
        op.execute(f"GRANT {rights} ON {table} TO medora_app")
    for table, steps in STEPS.items():
        step_list = ", ".join(f"'{step}'" for step in steps)
        op.execute(CHECK_STEP.format(table=table, steps=step_list))
        op.execute(
            f"CREATE TRIGGER {table}_step BEFORE UPDATE ON {table} FOR EACH ROW EXECUTE FUNCTION {table}_check_step()"
        )
    for table in NUMBERED:
        op.execute(NEXT_NUMBER.format(table=table))
        op.execute(
            f"CREATE TRIGGER {table}_number BEFORE INSERT ON {table} FOR EACH ROW EXECUTE FUNCTION {table}_give_number()"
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
    op.execute(NETWORK_VIEW)
    op.execute("REVOKE EXECUTE ON FUNCTION network_supplier_rates(text[], date) FROM PUBLIC")
    op.execute("GRANT EXECUTE ON FUNCTION network_supplier_rates(text[], date) TO medora_app")


def downgrade() -> None:
    """Remove everything in the opposite order."""
    op.execute("DROP FUNCTION network_supplier_rates(text[], date)")
    for table in reversed(list(TABLES)):
        op.execute(f"DROP TABLE {table}")
    for table in STEPS:
        op.execute(f"DROP FUNCTION {table}_check_step()")
    for table in NUMBERED:
        op.execute(f"DROP FUNCTION {table}_give_number()")
    names = ", ".join(f"'{action}'" for action, _ in ACTIONS)
    op.execute(f"DELETE FROM role_permissions WHERE action IN ({names})")
    op.execute(f"DELETE FROM actions WHERE action IN ({names})")
    op.execute(AUDIT_APPS.format(apps=f"ARRAY['{OWNER_APP}']"))
