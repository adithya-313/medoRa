//! The local database of the counter.
//!
//! ```text
//! data file of the cloud --load--> products, batches, rules --search, sale_data--> screen --save_bill--> bills, stock
//! ```
//!
//! SQLite writes into one file. "WAL" keeps new rows in a second file first, so that searching goes on while a bill is stored. "synchronous =
//! FULL" waits until the disk really has the bill: after a power cut a printed bill is still there.
//!
//! Read next: `schema.sql`, the tables, and `sync.rs`, which brings the bills to the cloud.

use std::collections::BTreeMap;
use std::path::Path;

use rusqlite::{Connection, OptionalExtension, Transaction, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};

use crate::bill::{BillLine, NewBill, Prescription, check_bill};
use crate::error::{CoreError, Result, error};
use crate::sync::{add_event, current_pass, last_serials};
use crate::vault::{Vault, new_id};

/// Counts up with every change of schema.sql. A newer database is never opened by an older program.
const SCHEMA_VERSION: i64 = 2;
const DATA_FORMAT: i64 = 1;
/// Letters of counters. C is missing: K1C/2627/000001 is a credit note of the cloud (cloud/billing/storage.py).
const LETTERS: &str = "ABDEFGHIJKLMNOPQRSTUVWXYZ";
/// Rule 46(b) of the CGST Rules: a bill number has at most 16 characters.
const MAX_NUMBER_LENGTH: usize = 16;
/// The clock may go back a little when Windows corrects it. More would bring bills into a wrong order.
const CLOCK_TOLERANCE_MINUTES: i64 = 5;

/// The names are those of the data file (desktop/src/counter/data.ts).
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Product {
    pub product_id: String,
    pub name: String,
    pub gtin: Option<String>,
    pub hsn_code: String,
    pub gst_rate_basis_points: i64,
    pub base_unit: String,
    pub units_per_pack: i64,
    pub is_discreet: bool,
    pub manufacturer: Option<String>,
    pub salts: Option<String>,
    pub legal: Vec<LegalState>,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct LegalState {
    pub from_day: String,
    pub prescription_class: String,
    pub is_antibiotic: bool,
    pub banned: Option<String>,
    pub check_ban: Option<String>,
    pub price_ceilings: Option<String>,
    pub alcohol_unknown: bool,
    pub needs_pack_code: bool,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Batch {
    pub batch_id: String,
    pub product_id: String,
    pub batch_number: String,
    pub gtin: Option<String>,
    pub manufacturer: Option<String>,
    pub manufactured_on: Option<String>,
    pub expires_on: Option<String>,
    pub mrp_paise: i64,
    pub units: i64,
    pub recall: String,
    pub recall_detail: Option<String>,
    pub needs_pack_code: Option<bool>,
}

#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct Rule {
    pub rule_key: String,
    pub outcome: String,
    pub applies_to: Vec<String>,
    pub broken_if: Vec<String>,
    pub reason: String,
    pub remedy: String,
    pub citation: String,
    pub starts_on: String,
    pub ends_on: Option<String>,
}

/// The data file of the cloud (cloud/counter/data_file.py).
#[derive(Deserialize)]
pub struct DataFile {
    pub format: i64,
    pub made_at: String,
    pub shop: Value,
    pub rules: Vec<Rule>,
    pub products: Vec<Product>,
    pub batches: Vec<Batch>,
    /// False: only what has changed since `cursor` of the last answer. This and everything below comes from cloud/sync/changes.py.
    #[serde(default = "yes")]
    pub is_full: bool,
    #[serde(default)]
    pub gone: Vec<String>,
    pub cursor: Option<i64>,
    /// Counter -> how many of its events are inside the stock of this answer.
    #[serde(default)]
    pub seen: BTreeMap<String, i64>,
    /// Financial year -> this counter's last bill that the cloud knows.
    #[serde(default)]
    pub own_serials: BTreeMap<String, i64>,
    #[serde(default)]
    pub open_tasks: i64,
    pub hlc: Option<String>,
    pub lan_key: Option<String>,
}

fn yes() -> bool {
    true
}

impl DataFile {
    /// Reads the cloud's text and refuses what this program does not understand or could not sell with.
    pub(crate) fn read(json: &str) -> Result<DataFile> {
        let data: DataFile = serde_json::from_str(json)?;
        if data.format != DATA_FORMAT {
            return Err(error("format", format!("unknown format {}; update the app first", data.format)));
        }
        if data.rules.is_empty() || data.products.iter().any(|product| product.legal.is_empty()) {
            return Err(error("format", "the file has no legal rules, or a product without them"));
        }
        Ok(data)
    }
}

/// One hit of the search.
#[derive(Serialize, Debug, PartialEq)]
pub struct Hit {
    pub product_id: String,
    pub name: String,
    pub salts: Option<String>,
    pub base_unit: String,
    pub units_per_pack: i64,
    /// Units on the shelf that are neither recalled nor known to be expired.
    pub units: i64,
}

/// Everything that TypeScript needs to prepare a sale (SaleData in data.ts).
#[derive(Serialize)]
pub struct SaleData {
    pub rules: Vec<Rule>,
    pub products: Vec<Product>,
    pub batches: Vec<Batch>,
}

/// What this counter remembers about a prescription and a patient (History in facts.ts).
#[derive(Serialize, Debug, PartialEq)]
#[serde(rename_all = "camelCase")]
pub struct History {
    pub uses: i64,
    pub repeats: i64,
    pub earlier_sales: BTreeMap<String, i64>,
}

#[derive(Serialize, Debug, PartialEq, Clone)]
pub struct StoredBill {
    pub bill_id: String,
    pub number: String,
    /// True if this bill had been stored before, for example because the screen asked twice.
    pub already_stored: bool,
}

pub struct Store {
    connection: Connection,
    vault: Vault,
}

/// Turns a typed text into a search: "dol 65" finds words that begin with "dol" and "65". None: nothing to search for.
fn search_words(typed: &str) -> Option<String> {
    let words: Vec<String> = typed
        .split(|sign: char| !sign.is_alphanumeric())
        .filter(|word| !word.is_empty())
        .take(8)
        .map(|word| format!("\"{word}\"*"))
        .collect();
    if words.is_empty() { None } else { Some(words.join(" AND ")) }
}

/// The day in India. SQLite calculates it; +330 minutes are 5:30 hours.
fn indian_day(connection: &Connection, moment: &str) -> Result<String> {
    let day: Option<String> = connection.query_row("SELECT date(?1, '+330 minutes')", [moment], |row| row.get(0))?;
    day.ok_or_else(|| error("wrong_time", format!("{moment} is no moment")))
}

/// "2027-03-31" -> "2627", "2027-04-01" -> "2728": the Indian financial year begins in April.
fn financial_year(day: &str) -> Result<String> {
    let number = |range| day.get(range).and_then(|text: &str| text.parse::<i64>().ok());
    let (Some(year), Some(month)) = (number(0..4), number(5..7)) else {
        return Err(error("wrong_time", format!("{day} is no day")));
    };
    let start = if month >= 4 { year } else { year - 1 };
    Ok(format!("{:02}{:02}", start % 100, (start + 1) % 100))
}

impl Store {
    /// Opens the database file, and creates it if it does not exist.
    pub fn open(path: &Path, vault: Vault) -> Result<Store> {
        let connection = Connection::open(path)?;
        connection.execute_batch(
            "PRAGMA journal_mode = WAL; PRAGMA synchronous = FULL; PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 5000;
             PRAGMA cache_size = -8000;  -- at most 8 MB of memory",
        )?;
        let version: i64 = connection.query_row("PRAGMA user_version", [], |row| row.get(0))?;
        if version > SCHEMA_VERSION {
            return Err(error("newer_database", "this database was made by a newer version of medoRa; update the app first"));
        }
        if version > 0 && version < SCHEMA_VERSION {
            // Version 1 only existed while the app was being built. No shop has ever used it.
            return Err(error("older_database", "this database was made by a test version of medoRa and cannot be used"));
        }
        if version == 0 {
            let script = format!("BEGIN; {} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;", include_str!("schema.sql"));
            connection.execute_batch(&script)?;
            // Every new database is a new counter. The setup registers this ID in the cloud.
            connection.execute("INSERT INTO settings (name, value) VALUES ('counter_id', ?1)", [new_id()?])?;
        }
        Ok(Store { connection, vault })
    }

    /// For backup.rs and sync.rs.
    pub(crate) fn connection(&self) -> &Connection {
        &self.connection
    }

    /// For sync.rs: a change of the database, and the vault to encrypt what is written.
    pub(crate) fn change(&mut self) -> Result<(Transaction<'_>, &Vault)> {
        // "Immediate" waits for the right to write before anything is read. So two sales cannot both see the last strip.
        Ok((self.connection.transaction_with_behavior(TransactionBehavior::Immediate)?, &self.vault))
    }

    /// For sync.rs.
    pub(crate) fn vault(&self) -> &Vault {
        &self.vault
    }

    /// Reads a value that `set_setting` has kept. None: it was never set.
    pub fn setting(&self, name: &str) -> Result<Option<String>> {
        setting(&self.connection, name)
    }

    /// Keeps a value that is not secret, such as the chosen printer.
    pub fn set_setting(&self, name: &str, value: &str) -> Result<()> {
        keep_setting(&self.connection, name, value)
    }

    /// Gives this counter its letter, which stands in every bill number. It must be different for every counter of the shop.
    pub fn set_counter_letter(&self, letter: &str) -> Result<()> {
        if letter.len() != 1 || !LETTERS.contains(letter) {
            return Err(error("counter_letter", "the counter needs one letter from A to Z, but not C"));
        }
        self.set_setting("counter_letter", letter)
    }

    /// Keeps something secret, such as the offline pass of the person who is signed in. It is encrypted like patients' data.
    pub fn save_secret(&self, name: &str, text: &str) -> Result<()> {
        let sealed = self.vault.seal(&format!("secret {name}"), text)?;
        let query = "INSERT INTO secrets (name, sealed) VALUES (?1, ?2) ON CONFLICT (name) DO UPDATE SET sealed = excluded.sealed";
        self.connection.execute(query, params![name, sealed])?;
        Ok(())
    }

    /// Reads a secret again. None: nothing is kept under this name.
    pub fn secret(&self, name: &str) -> Result<Option<String>> {
        read_secret(&self.connection, &self.vault, name)
    }

    /// Loads products, stock and rules when the counter is set up. All or nothing.
    ///
    /// Refused as soon as this counter has sold something: what comes later goes through `apply_changes` (sync.rs), which leaves out what
    /// the cloud does not know yet.
    pub fn load(&mut self, json: &str) -> Result<()> {
        let data = DataFile::read(json)?;
        if self.connection.query_row("SELECT EXISTS (SELECT 1 FROM bills)", [], |row| row.get(0))? {
            return Err(error("unsent_bills", "this counter has bills that the cloud does not know yet"));
        }
        self.write_answer(&data)
    }

    /// Finds products while somebody types. Names that begin with the typed text come first, then the others in alphabetical order.
    ///
    /// Example: "dol" finds "Dolo 650" before "Indolin"; "para 650" finds everything with Paracetamol 650.
    pub fn search(&self, typed: &str, today: &str, limit: u32) -> Result<Vec<Hit>> {
        let Some(words) = search_words(typed) else {
            return Ok(Vec::new());
        };
        // Two steps: first only the hits, then the stock of those few. Adding up the stock of all hits would take far longer.
        let query = "
            WITH hits AS MATERIALIZED (
                SELECT products.* FROM product_search JOIN products ON products.rowid = product_search.rowid
                WHERE product_search MATCH ?1
                ORDER BY products.name NOT LIKE ?2 ESCAPE '\\', products.name LIMIT ?3
            )
            SELECT product_id, name, salts, base_unit, units_per_pack,
                   (SELECT coalesce(sum(max(units, 0)), 0) FROM batches JOIN batch_stock USING (batch_id)
                    WHERE batches.product_id = hits.product_id AND recall <> 'frozen'
                      AND (expires_on IS NULL OR expires_on >= ?4))
            FROM hits";
        let begins = typed.trim().replace('\\', "\\\\").replace('%', "\\%").replace('_', "\\_") + "%";
        let mut statement = self.connection.prepare_cached(query)?;
        let hits = statement.query_map(params![words, begins, limit, today], |row| {
            Ok(Hit {
                product_id: row.get(0)?,
                name: row.get(1)?,
                salts: row.get(2)?,
                base_unit: row.get(3)?,
                units_per_pack: row.get(4)?,
                units: row.get(5)?,
            })
        })?;
        Ok(hits.collect::<rusqlite::Result<_>>()?)
    }

    /// The products with a barcode number, on the product or on one of its batches.
    pub fn products_with_gtin(&self, gtin: &str) -> Result<Vec<String>> {
        let query = "SELECT product_id FROM products WHERE gtin = ?1 UNION SELECT product_id FROM batches WHERE gtin = ?1";
        let mut statement = self.connection.prepare_cached(query)?;
        let found = statement.query_map([gtin], |row| row.get(0))?;
        Ok(found.collect::<rusqlite::Result<_>>()?)
    }

    /// Everything about some products, with the stock of this moment.
    pub fn sale_data(&self, product_ids: &[String]) -> Result<SaleData> {
        let mut data = SaleData { rules: self.rules()?, products: Vec::new(), batches: Vec::new() };
        for id in product_ids {
            if data.products.iter().any(|product| product.product_id == *id) {
                continue;
            }
            if let Some(product) = self.product(id)? {
                data.products.push(product);
                data.batches.extend(self.batches_of(id)?);
            }
        }
        Ok(data)
    }

    fn rules(&self) -> Result<Vec<Rule>> {
        let query = "SELECT rule_key, outcome, applies_to, broken_if, reason, remedy, citation, starts_on, ends_on
                     FROM compliance_rules ORDER BY rule_key, starts_on";
        let mut statement = self.connection.prepare_cached(query)?;
        let mut rows = statement.query([])?;
        let mut rules = Vec::new();
        while let Some(row) = rows.next()? {
            rules.push(Rule {
                rule_key: row.get(0)?,
                outcome: row.get(1)?,
                applies_to: serde_json::from_str(&row.get::<_, String>(2)?)?,
                broken_if: serde_json::from_str(&row.get::<_, String>(3)?)?,
                reason: row.get(4)?,
                remedy: row.get(5)?,
                citation: row.get(6)?,
                starts_on: row.get(7)?,
                ends_on: row.get(8)?,
            });
        }
        Ok(rules)
    }

    fn product(&self, id: &str) -> Result<Option<Product>> {
        let query = "SELECT product_id, name, gtin, hsn_code, gst_rate_basis_points, base_unit, units_per_pack, is_discreet, manufacturer,
                            salts FROM products WHERE product_id = ?1";
        let found = self
            .connection
            .prepare_cached(query)?
            .query_row([id], |row| {
                Ok(Product {
                    product_id: row.get(0)?,
                    name: row.get(1)?,
                    gtin: row.get(2)?,
                    hsn_code: row.get(3)?,
                    gst_rate_basis_points: row.get(4)?,
                    base_unit: row.get(5)?,
                    units_per_pack: row.get(6)?,
                    is_discreet: row.get(7)?,
                    manufacturer: row.get(8)?,
                    salts: row.get(9)?,
                    legal: Vec::new(),
                })
            })
            .optional()?;
        let Some(mut product) = found else {
            return Ok(None);
        };
        let query =
            "SELECT from_day, prescription_class, is_antibiotic, banned, check_ban, price_ceilings, alcohol_unknown, needs_pack_code
                     FROM legal_states WHERE product_id = ?1 ORDER BY from_day";
        let mut statement = self.connection.prepare_cached(query)?;
        let states = statement.query_map([id], |row| {
            Ok(LegalState {
                from_day: row.get(0)?,
                prescription_class: row.get(1)?,
                is_antibiotic: row.get(2)?,
                banned: row.get(3)?,
                check_ban: row.get(4)?,
                price_ceilings: row.get(5)?,
                alcohol_unknown: row.get(6)?,
                needs_pack_code: row.get(7)?,
            })
        })?;
        product.legal = states.collect::<rusqlite::Result<_>>()?;
        Ok(Some(product))
    }

    fn batches_of(&self, product_id: &str) -> Result<Vec<Batch>> {
        let query = "SELECT batch_id, product_id, batch_number, gtin, manufacturer, manufactured_on, expires_on, mrp_paise,
                            (SELECT units FROM batch_stock WHERE batch_stock.batch_id = batches.batch_id),
                            recall, recall_detail, needs_pack_code
                     FROM batches WHERE product_id = ?1 ORDER BY batch_number, batch_id";
        let mut statement = self.connection.prepare_cached(query)?;
        let batches = statement.query_map([product_id], |row| {
            Ok(Batch {
                batch_id: row.get(0)?,
                product_id: row.get(1)?,
                batch_number: row.get(2)?,
                gtin: row.get(3)?,
                manufacturer: row.get(4)?,
                manufactured_on: row.get(5)?,
                expires_on: row.get(6)?,
                mrp_paise: row.get(7)?,
                units: row.get(8)?,
                recall: row.get(9)?,
                recall_detail: row.get(10)?,
                needs_pack_code: row.get(11)?,
            })
        })?;
        Ok(batches.collect::<rusqlite::Result<_>>()?)
    }

    /// How often this prescription was used here, and how often this patient bought the same ingredients in the 30 days before.
    ///
    /// Only this counter's own sales are known. The cloud finds out later if the same prescription was used at another counter.
    pub fn history(&self, prescription: &Prescription, product_ids: &[String], billed_at: &str) -> Result<History> {
        let mut history = History { uses: 0, repeats: 0, earlier_sales: BTreeMap::new() };
        if let Some(key) = prescription.key() {
            let query = "SELECT count(*), coalesce(max(repeats_allowed), 0) FROM prescriptions WHERE prescription_fingerprint = ?1";
            let fingerprint = self.vault.fingerprint("prescription", &key);
            (history.uses, history.repeats) = self.connection.query_row(query, [fingerprint], |row| Ok((row.get(0)?, row.get(1)?)))?;
        }
        let Some(patient) = prescription.patient() else {
            return Ok(history);
        };
        let fingerprint = self.vault.fingerprint("patient", &patient);
        // The same medicine: the same product, or another one with the same ingredients.
        let query = "
            SELECT count(DISTINCT bills.bill_id) FROM prescriptions JOIN bills USING (bill_id) JOIN bill_lines USING (bill_id)
            LEFT JOIN products sold ON sold.product_id = bill_lines.product_id
            LEFT JOIN products wanted ON wanted.product_id = ?2
            WHERE patient_fingerprint = ?1 AND julianday(billed_at) < julianday(?3) AND julianday(billed_at) > julianday(?3) - 30
              AND (bill_lines.product_id = ?2 OR sold.salts = wanted.salts)";
        for id in product_ids {
            let sales: i64 = self.connection.query_row(query, params![fingerprint, id, billed_at], |row| row.get(0))?;
            history.earlier_sales.insert(id.clone(), sales);
        }
        Ok(history)
    }

    /// Stores a finished bill and gives it its number.
    ///
    /// Steps:
    /// 1. check the bill by itself (`bill.rs`)
    /// 2. was it stored before? Then the old answer is given again
    /// 3. check time, stock, expiry, recall and prescription
    /// 4. give out the next number; numbers have no gaps, because everything happens in one transaction
    /// 5. write bill, lines, payments, prescription and stock
    /// 6. write the event that brings all this to the cloud
    ///
    /// Fails with a `CoreError`; then nothing at all was written.
    pub fn save_bill(&mut self, bill: &NewBill) -> Result<StoredBill> {
        check_bill(bill)?;
        let fingerprint: String = Sha256::digest(serde_json::to_vec(bill)?).iter().map(|byte| format!("{byte:02x}")).collect();
        let (change, vault) = self.change()?;
        if let Some(stored) = find_stored(&change, bill, &fingerprint)? {
            return Ok(stored);
        }
        if setting(&change, "needs_resume")?.is_some() {
            return Err(error("needs_resume", "this counter came back from a backup and must ask the cloud first which bills it has made"));
        }
        let rules: i64 = change.query_row("SELECT count(*) FROM compliance_rules", [], |row| row.get(0))?;
        if rules == 0 || bill.rules_asked != rules {
            return Err(error("rules_missing", format!("{} legal rules were asked, but there are {rules}", bill.rules_asked)));
        }
        let day = indian_day(&change, &bill.billed_at)?;
        check_clock(&change, &bill.billed_at)?;
        check_medicines(&change, bill, &day)?;
        let (year, serial, number) = next_number(&change, &day)?;
        change.execute(
            "INSERT INTO bills (bill_id, financial_year, serial, number, total_paise, round_off_paise, payable_paise, billed_at, actor,
                                request_sha256) VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)",
            params![
                bill.bill_id,
                year,
                serial,
                number,
                bill.total_paise,
                bill.round_off_paise,
                bill.payable_paise,
                bill.billed_at,
                bill.actor,
                fingerprint
            ],
        )?;
        let content = sale_event(&change, vault, bill, serial, &number, &fingerprint)?;
        let (counter_id, sequence) = add_event(&change, vault, "bill.sold", &content)?;
        for (line_number, line) in (1..).zip(&bill.lines) {
            insert_line(&change, bill, line_number, line)?;
            let row =
                "INSERT INTO stock_movements (counter_id, sequence, product_id, batch_id, movement_type, quantity, reference, occurred_at)
                       VALUES (?1, ?2, ?3, ?4, 'sold', ?5, ?6, ?7)";
            change.execute(row, params![counter_id, sequence, line.product_id, line.batch_id, -line.units, number, bill.billed_at])?;
        }
        for (method, amount) in &bill.payments {
            change.execute("INSERT INTO bill_payments VALUES (?1, ?2, ?3)", params![bill.bill_id, method, amount])?;
        }
        if let Some(prescription) = &bill.prescription
            && prescription.is_complete()
        {
            insert_prescription(&change, vault, &bill.bill_id, prescription)?;
        }
        change.commit()?;
        Ok(StoredBill { bill_id: bill.bill_id.clone(), number, already_stored: false })
    }

    /// Asks whether a bill was stored. The screen does this when it did not get an answer from `save_bill`, for example after a crash.
    pub fn find_bill(&self, bill_id: &str) -> Result<Option<StoredBill>> {
        let query = "SELECT number FROM bills WHERE bill_id = ?1";
        let number: Option<String> = self.connection.query_row(query, [bill_id], |row| row.get(0)).optional()?;
        Ok(number.map(|number| StoredBill { bill_id: bill_id.to_owned(), number, already_stored: true }))
    }

    /// Reads the prescription of a bill again, for a copy or an inspection. None: the bill has none.
    pub fn prescription_of(&self, bill_id: &str) -> Result<Option<Prescription>> {
        let query = "SELECT sealed FROM prescriptions WHERE bill_id = ?1";
        let sealed: Option<Vec<u8>> = self.connection.query_row(query, [bill_id], |row| row.get(0)).optional()?;
        let Some(sealed) = sealed else {
            return Ok(None);
        };
        Ok(Some(serde_json::from_str(&self.vault.unseal(&purpose_of(bill_id), &sealed)?)?))
    }
}

/// The purpose of a sealed prescription. With the bill's ID in it, nobody can move it to another bill unnoticed.
fn purpose_of(bill_id: &str) -> String {
    format!("prescription of bill {bill_id}")
}

/// Reads a setting. None: it was never set.
pub(crate) fn setting(connection: &Connection, name: &str) -> Result<Option<String>> {
    let query = "SELECT value FROM settings WHERE name = ?1";
    Ok(connection.query_row(query, [name], |row| row.get(0)).optional()?)
}

pub(crate) fn keep_setting(connection: &Connection, name: &str, value: &str) -> Result<()> {
    let query = "INSERT INTO settings (name, value) VALUES (?1, ?2) ON CONFLICT (name) DO UPDATE SET value = excluded.value";
    connection.execute(query, [name, value])?;
    Ok(())
}

pub(crate) fn read_secret(connection: &Connection, vault: &Vault, name: &str) -> Result<Option<String>> {
    let query = "SELECT sealed FROM secrets WHERE name = ?1";
    let sealed: Option<Vec<u8>> = connection.query_row(query, [name], |row| row.get(0)).optional()?;
    sealed.map(|sealed| vault.unseal(&format!("secret {name}"), &sealed)).transpose()
}

/// Forgets a product, before its new version is written.
fn remove_product(change: &Transaction, product_id: &str) -> Result<()> {
    let query = "SELECT rowid, name, salts FROM products WHERE product_id = ?1";
    let old: Option<(i64, String, Option<String>)> =
        change.query_row(query, [product_id], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?))).optional()?;
    if let Some((row, name, salts)) = old {
        // The search keeps no texts. To take words out of it, SQLite must be told the old ones exactly.
        let forget = "INSERT INTO product_search (product_search, rowid, name, salts) VALUES ('delete', ?1, ?2, ?3)";
        change.execute(forget, params![row, name, salts])?;
        change.execute("DELETE FROM legal_states WHERE product_id = ?1", [product_id])?;
        change.execute("DELETE FROM products WHERE product_id = ?1", [product_id])?;
    }
    Ok(())
}

/// Writes what the cloud has sent: everything, or only what has changed.
///
/// Stock is not touched here. `cloud_units` is only one part of it; the view batch_stock adds what the cloud does not know yet.
pub(crate) fn write_data(change: &Transaction, data: &DataFile) -> Result<()> {
    // Batches belong to products, and a product is replaced as a whole. Until the end of the change they may stand alone.
    change.execute_batch("PRAGMA defer_foreign_keys = ON")?;
    if data.is_full {
        change.execute_batch(
            "DELETE FROM batches; DELETE FROM legal_states; DELETE FROM products;
             INSERT INTO product_search (product_search) VALUES ('delete-all');",
        )?;
    }
    for batch_id in data.gone.iter().chain(data.batches.iter().map(|batch| &batch.batch_id)) {
        change.execute("DELETE FROM batches WHERE batch_id = ?1", [batch_id])?;
    }
    if !data.is_full {
        for product in &data.products {
            remove_product(change, &product.product_id)?;
        }
    }
    insert_products(change, &data.products)?;
    insert_batches(change, &data.batches)?;
    change.execute("DELETE FROM compliance_rules", [])?;
    insert_rules(change, &data.rules)
}

fn insert_products(change: &Transaction, products: &[Product]) -> Result<()> {
    let mut product_row = change.prepare("INSERT INTO products VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10)")?;
    let mut search_row = change.prepare("INSERT INTO product_search (rowid, name, salts) VALUES (?1, ?2, ?3)")?;
    let mut legal_row = change.prepare("INSERT INTO legal_states VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)")?;
    for item in products {
        product_row.execute(params![
            item.product_id,
            item.name,
            item.gtin,
            item.hsn_code,
            item.gst_rate_basis_points,
            item.base_unit,
            item.units_per_pack,
            item.is_discreet,
            item.manufacturer,
            item.salts
        ])?;
        search_row.execute(params![change.last_insert_rowid(), item.name, item.salts])?;
        for state in &item.legal {
            legal_row.execute(params![
                item.product_id,
                state.from_day,
                state.prescription_class,
                state.is_antibiotic,
                state.banned,
                state.check_ban,
                state.price_ceilings,
                state.alcohol_unknown,
                state.needs_pack_code
            ])?;
        }
    }
    Ok(())
}

fn insert_batches(change: &Transaction, batches: &[Batch]) -> Result<()> {
    let mut batch_row = change.prepare("INSERT INTO batches VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)")?;
    for batch in batches {
        batch_row.execute(params![
            batch.batch_id,
            batch.product_id,
            batch.batch_number,
            batch.gtin,
            batch.manufacturer,
            batch.manufactured_on,
            batch.expires_on,
            batch.mrp_paise,
            batch.recall,
            batch.recall_detail,
            batch.needs_pack_code,
            batch.units
        ])?;
    }
    Ok(())
}

fn insert_rules(change: &Transaction, rules: &[Rule]) -> Result<()> {
    let mut row = change.prepare("INSERT INTO compliance_rules VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)")?;
    for rule in rules {
        let (applies_to, broken_if) = (serde_json::to_string(&rule.applies_to)?, serde_json::to_string(&rule.broken_if)?);
        row.execute(params![
            rule.rule_key,
            rule.outcome,
            applies_to,
            broken_if,
            rule.reason,
            rule.remedy,
            rule.citation,
            rule.starts_on,
            rule.ends_on
        ])?;
    }
    Ok(())
}

/// Step 2. The same ID with another content is a mistake of the program and must not look like a stored bill.
fn find_stored(change: &Transaction, bill: &NewBill, fingerprint: &str) -> Result<Option<StoredBill>> {
    let query = "SELECT number, request_sha256 FROM bills WHERE bill_id = ?1";
    let found: Option<(String, String)> = change.query_row(query, [&bill.bill_id], |row| Ok((row.get(0)?, row.get(1)?))).optional()?;
    match found {
        None => Ok(None),
        Some((number, old)) if old == fingerprint => Ok(Some(StoredBill { bill_id: bill.bill_id.clone(), number, already_stored: true })),
        Some(_) => Err(error("other_bill", "this ID belongs to another bill")),
    }
}

/// Step 3a. A wrong clock would put bills into a wrong day, or even year.
fn check_clock(change: &Transaction, billed_at: &str) -> Result<()> {
    let is_early: bool = change.query_row(
        "SELECT EXISTS (SELECT 1 FROM bills WHERE julianday(billed_at) > julianday(?1) + ?2 / 1440.0)",
        params![billed_at, CLOCK_TOLERANCE_MINUTES],
        |row| row.get(0),
    )?;
    if is_early {
        return Err(error("clock_moved_back", "the computer's clock is before the last bill; correct the clock"));
    }
    Ok(())
}

/// Step 3b: expiry, recall, stock and prescription for every line.
fn check_medicines(change: &Transaction, bill: &NewBill, day: &str) -> Result<()> {
    let has_prescription = bill.prescription.as_ref().is_some_and(Prescription::is_complete);
    let mut wanted: BTreeMap<&str, i64> = BTreeMap::new();
    for line in &bill.lines {
        // A pack in the seller's hand is there, whatever the stock says. The cloud writes a task for the pharmacist to count the shelf.
        if !line.is_in_hand {
            *wanted.entry(&line.batch_id).or_default() += line.units;
        }
        let query = "SELECT recall, expires_on IS NOT NULL AND expires_on < ?3, mrp_paise,
                            law.prescription_class, law.banned IS NOT NULL
                     FROM batches
                     LEFT JOIN legal_states law ON law.product_id = batches.product_id AND law.from_day =
                         (SELECT max(from_day) FROM legal_states WHERE product_id = ?2 AND from_day <= ?3)
                     WHERE batch_id = ?1 AND batches.product_id = ?2";
        let found = change
            .query_row(query, params![line.batch_id, line.product_id, day], |row| {
                Ok((
                    row.get::<_, String>(0)?,
                    row.get::<_, bool>(1)?,
                    row.get::<_, i64>(2)?,
                    row.get::<_, Option<String>>(3)?,
                    row.get::<_, bool>(4)?,
                ))
            })
            .optional()?;
        let (recall, is_expired, mrp, class, is_banned) = found.ok_or_else(|| error("unknown_batch", "no such batch of this product"))?;
        if recall == "frozen" {
            return Err(error("recalled", "this batch is recalled and must not be sold"));
        }
        if is_banned {
            return Err(error("banned", "this combination of medicines is banned"));
        }
        if is_expired {
            return Err(error("expired", "an expired batch is never sold"));
        }
        if mrp != line.mrp_paise {
            return Err(error("wrong_amount", "the printed price of the batch is another one"));
        }
        // No legal state for this day: the data is newer than the sale. Asking for a prescription is the safe side.
        if class.as_deref() != Some("none") && !has_prescription {
            return Err(error("prescription_missing", "this medicine needs a complete prescription"));
        }
    }
    for (batch_id, units) in wanted {
        let query = "SELECT units FROM batch_stock WHERE batch_id = ?1";
        let left: i64 = change.query_row(query, [batch_id], |row| row.get(0))?;
        if left < units {
            return Err(error("not_enough", format!("only {left} are left of this batch")));
        }
    }
    Ok(())
}

/// Step 4. Example: shop K1, counter A, 28 December 2026 -> ("2627", 124, "K1A/2627/000124").
///
/// Every counter has its own letter and its own row of numbers. Two counters without internet can therefore never give out the same number.
fn next_number(change: &Transaction, day: &str) -> Result<(String, i64, String)> {
    let needed = |name: &str| -> Result<String> {
        setting(change, name)?.ok_or_else(|| error("not_set_up", format!("the setting {name} is missing; finish the setup first")))
    };
    let shop: Value = serde_json::from_str(&needed("shop")?)?;
    let prefix = shop["bill_prefix"].as_str().ok_or_else(|| error("not_set_up", "the shop has no bill prefix"))?.to_owned();
    let counter = needed("counter_letter")?;
    let year = financial_year(day)?;
    let query = "SELECT coalesce(max(serial), 0) FROM bills WHERE financial_year = ?1";
    let here: i64 = change.query_row(query, [&year], |row| row.get(0))?;
    // After a backup came back, the cloud knows newer bills of this counter than the database.
    let serial = here.max(last_serials(change)?.get(&year).copied().unwrap_or(0)) + 1;
    let number = format!("{prefix}{counter}/{year}/{serial:06}");
    if number.chars().count() > MAX_NUMBER_LENGTH {
        return Err(error("number_too_long", format!("{number} has more than {MAX_NUMBER_LENGTH} characters")));
    }
    Ok((year, serial, number))
}

/// Step 5 for one line: the line, and what the rules said.
fn insert_line(change: &Transaction, bill: &NewBill, line_number: i64, line: &BillLine) -> Result<()> {
    change.execute(
        "INSERT INTO bill_lines VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12, ?13, ?14, ?15, ?16, ?17, ?18)",
        params![
            bill.bill_id,
            line_number,
            line.product_id,
            line.batch_id,
            line.units,
            line.units_per_pack,
            line.pack_price_paise,
            line.mrp_paise,
            line.gst_rate_basis_points,
            line.hsn_code,
            line.gross_paise,
            line.discount_paise,
            line.taxable_paise,
            line.cgst_paise,
            line.sgst_paise,
            line.igst_paise,
            line.total_paise,
            line.override_reason
        ],
    )?;
    let mut row = change.prepare_cached("INSERT INTO bill_findings VALUES (?1, ?2, ?3, ?4, ?5, ?6)")?;
    for found in &line.findings {
        row.execute(params![bill.bill_id, line_number, found.rule_key, found.outcome, found.citation, found.detail])?;
    }
    Ok(())
}

/// Step 6: the content of the event. The cloud reads it in cloud/sync/sales.py.
///
/// The offline pass goes along. It is signed by the cloud and says who was working here at the moment of the sale; the bill's own "actor" is
/// only a text that anybody could have written.
fn sale_event(change: &Transaction, vault: &Vault, bill: &NewBill, serial: i64, number: &str, fingerprint: &str) -> Result<Value> {
    let mut content = serde_json::to_value(bill)?;
    for (name, value) in [
        ("serial", Value::from(serial)),
        ("number", Value::from(number)),
        ("request_sha256", Value::from(fingerprint)),
        ("pass", Value::from(current_pass(change, vault)?)),
    ] {
        content[name] = value;
    }
    Ok(content)
}

/// Step 5 for the prescription. It may only be used as often as the doctor has allowed.
fn insert_prescription(change: &Transaction, vault: &Vault, bill_id: &str, given: &Prescription) -> Result<()> {
    let missing = || -> CoreError { error("prescription_missing", "the prescription is incomplete") };
    let key = vault.fingerprint("prescription", &given.key().ok_or_else(missing)?);
    let patient = vault.fingerprint("patient", &given.patient().ok_or_else(missing)?);
    let query = "SELECT count(*), coalesce(max(repeats_allowed), 0) FROM prescriptions WHERE prescription_fingerprint = ?1";
    let (uses, repeats): (i64, i64) = change.query_row(query, [&key], |row| Ok((row.get(0)?, row.get(1)?)))?;
    if uses > repeats.max(given.repeats_allowed) {
        return Err(error("prescription_used_up", "this prescription was used as often as the doctor has allowed"));
    }
    let sealed = vault.seal(&purpose_of(bill_id), &serde_json::to_string(given)?)?;
    change
        .execute("INSERT INTO prescriptions VALUES (?1, ?2, ?3, ?4, ?5)", params![bill_id, given.repeats_allowed, sealed, key, patient])?;
    Ok(())
}
