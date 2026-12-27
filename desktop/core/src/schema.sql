-- The counter's own database (SQLite). Tables and columns have the names of the cloud's database (docs/database-schema.md), so that a
-- bill made here can be sent there later without translating. A test compares the names (tests/integration/test_counter_schema.py).
--
-- Differences: one shop only, so tenant_id and shop_id are missing. What belongs to a patient is encrypted (sealed, *_fingerprint).

CREATE TABLE settings (name TEXT PRIMARY KEY, value TEXT NOT NULL) STRICT, WITHOUT ROWID;
CREATE TABLE secrets (name TEXT PRIMARY KEY, sealed BLOB NOT NULL) STRICT, WITHOUT ROWID;

CREATE TABLE products (
    product_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    gtin TEXT,
    hsn_code TEXT NOT NULL,
    gst_rate_basis_points INTEGER NOT NULL,
    base_unit TEXT NOT NULL,
    units_per_pack INTEGER NOT NULL CHECK (units_per_pack > 0),
    is_discreet INTEGER NOT NULL,
    manufacturer TEXT,
    salts TEXT
) STRICT;
CREATE INDEX products_by_gtin ON products (gtin) WHERE gtin IS NOT NULL;
-- The search. "prefix" prepares beginnings of words with 1, 2 and 3 letters, so that the first keystrokes are as fast as the later ones.
CREATE VIRTUAL TABLE product_search USING fts5 (name, salts, content = '', prefix = '1 2 3', tokenize = 'unicode61 remove_diacritics 2');

-- What the law says about a product from a day on. Calculated by the cloud (cloud/counter/data_file.py).
CREATE TABLE legal_states (
    product_id TEXT NOT NULL REFERENCES products,
    from_day TEXT NOT NULL,
    prescription_class TEXT NOT NULL,
    is_antibiotic INTEGER NOT NULL,
    banned TEXT,
    check_ban TEXT,
    price_ceilings TEXT,
    alcohol_unknown INTEGER NOT NULL,
    needs_pack_code INTEGER NOT NULL,
    PRIMARY KEY (product_id, from_day)
) STRICT, WITHOUT ROWID;

CREATE TABLE compliance_rules (
    rule_key TEXT NOT NULL,
    outcome TEXT NOT NULL,
    applies_to TEXT NOT NULL,  -- a list, written as JSON
    broken_if TEXT NOT NULL,
    reason TEXT NOT NULL,
    remedy TEXT NOT NULL,
    citation TEXT NOT NULL,
    starts_on TEXT NOT NULL,
    ends_on TEXT,
    PRIMARY KEY (rule_key, starts_on)
) STRICT, WITHOUT ROWID;

CREATE TABLE batches (
    batch_id TEXT PRIMARY KEY,
    product_id TEXT NOT NULL REFERENCES products,
    batch_number TEXT NOT NULL,
    gtin TEXT,
    manufacturer TEXT,
    manufactured_on TEXT,
    expires_on TEXT,
    mrp_paise INTEGER NOT NULL CHECK (mrp_paise >= 0),
    recall TEXT NOT NULL CHECK (recall IN ('none', 'possible', 'frozen')),
    recall_detail TEXT,
    needs_pack_code INTEGER
) STRICT;
CREATE INDEX batches_by_product ON batches (product_id);

CREATE TABLE bills (
    bill_id TEXT PRIMARY KEY,
    financial_year TEXT NOT NULL,
    serial INTEGER NOT NULL,
    number TEXT NOT NULL UNIQUE,
    total_paise INTEGER NOT NULL,
    round_off_paise INTEGER NOT NULL,
    payable_paise INTEGER NOT NULL CHECK (payable_paise = total_paise + round_off_paise),
    billed_at TEXT NOT NULL,
    actor TEXT NOT NULL,
    request_sha256 TEXT NOT NULL,
    UNIQUE (financial_year, serial)
) STRICT;

CREATE TABLE bill_lines (
    bill_id TEXT NOT NULL REFERENCES bills,
    line_number INTEGER NOT NULL,
    product_id TEXT NOT NULL,
    batch_id TEXT NOT NULL,
    units INTEGER NOT NULL CHECK (units > 0),
    units_per_pack INTEGER NOT NULL,
    pack_price_paise INTEGER NOT NULL,
    mrp_paise INTEGER NOT NULL,
    gst_rate_basis_points INTEGER NOT NULL,
    hsn_code TEXT NOT NULL,
    gross_paise INTEGER NOT NULL,
    discount_paise INTEGER NOT NULL,
    taxable_paise INTEGER NOT NULL,
    cgst_paise INTEGER NOT NULL,
    sgst_paise INTEGER NOT NULL,
    igst_paise INTEGER NOT NULL,
    total_paise INTEGER NOT NULL CHECK (total_paise = taxable_paise + cgst_paise + sgst_paise + igst_paise),
    override_reason TEXT,
    PRIMARY KEY (bill_id, line_number)
) STRICT, WITHOUT ROWID;
CREATE INDEX bill_lines_by_product ON bill_lines (product_id);

CREATE TABLE bill_payments (
    bill_id TEXT NOT NULL REFERENCES bills,
    method TEXT NOT NULL CHECK (method IN ('cash', 'upi', 'card')),
    amount_paise INTEGER NOT NULL CHECK (amount_paise > 0),
    PRIMARY KEY (bill_id, method)
) STRICT, WITHOUT ROWID;

CREATE TABLE bill_findings (
    bill_id TEXT NOT NULL REFERENCES bills,
    line_number INTEGER NOT NULL,
    rule_key TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('warn', 'allow')),
    citation TEXT NOT NULL,
    detail TEXT,
    PRIMARY KEY (bill_id, line_number, rule_key)
) STRICT, WITHOUT ROWID;

CREATE TABLE prescriptions (
    bill_id TEXT PRIMARY KEY REFERENCES bills,
    repeats_allowed INTEGER NOT NULL CHECK (repeats_allowed BETWEEN 0 AND 50),
    sealed BLOB NOT NULL,                 -- everything that was copied from the prescription, encrypted
    prescription_fingerprint TEXT NOT NULL,  -- finds the same prescription again
    patient_fingerprint TEXT NOT NULL        -- finds the same patient again
) STRICT;
CREATE INDEX prescriptions_by_prescription ON prescriptions (prescription_fingerprint);
CREATE INDEX prescriptions_by_patient ON prescriptions (patient_fingerprint);

-- Stock is never overwritten. It is the sum of its movements, as in the cloud.
CREATE TABLE stock_movements (
    movement_id INTEGER PRIMARY KEY,
    product_id TEXT NOT NULL,
    batch_id TEXT NOT NULL REFERENCES batches,
    movement_type TEXT NOT NULL CHECK (movement_type IN ('opening', 'sold')),
    quantity INTEGER NOT NULL,
    reference TEXT,
    occurred_at TEXT NOT NULL
) STRICT;
CREATE INDEX stock_movements_by_batch ON stock_movements (batch_id, quantity);

-- What was sold is never changed or deleted, also not by a mistake in our own program.
CREATE TRIGGER bills_fixed BEFORE UPDATE ON bills BEGIN SELECT raise(ABORT, 'bills are never changed'); END;
CREATE TRIGGER bills_kept BEFORE DELETE ON bills BEGIN SELECT raise(ABORT, 'bills are never deleted'); END;
CREATE TRIGGER bill_lines_fixed BEFORE UPDATE ON bill_lines BEGIN SELECT raise(ABORT, 'bills are never changed'); END;
CREATE TRIGGER bill_lines_kept BEFORE DELETE ON bill_lines BEGIN SELECT raise(ABORT, 'bills are never deleted'); END;
CREATE TRIGGER prescriptions_fixed BEFORE UPDATE ON prescriptions BEGIN SELECT raise(ABORT, 'prescriptions are never changed'); END;
CREATE TRIGGER prescriptions_kept BEFORE DELETE ON prescriptions BEGIN SELECT raise(ABORT, 'prescriptions are never deleted'); END;
CREATE TRIGGER sold_stock_fixed BEFORE UPDATE ON stock_movements BEGIN SELECT raise(ABORT, 'movements are never changed'); END;
CREATE TRIGGER sold_stock_kept BEFORE DELETE ON stock_movements WHEN OLD.movement_type = 'sold'
    BEGIN SELECT raise(ABORT, 'sales are never deleted'); END;
