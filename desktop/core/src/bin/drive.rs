//! The core of a counter without its window, for tests: one command per line on the input, one answer per line on the output.
//!
//! ```text
//! {"id": 7, "command": "search", "typed": "dolo", "today": "2026-12-28"}
//! {"id": 7, "ok": [{"product_id": "...", "name": "Dolo 650", ...}]}      or      {"id": 7, "error": {"code": "not_enough", ...}}
//! ```
//!
//! Answers can come in another order: as in the real app, selling goes on while the shop server is asked.
//!
//! The chaos run (desktop/chaos) starts one of these per counter. It has the same commands as the real app (src-tauri/src/main.rs), and the
//! shop's network with the real encryption. Only the key is not locked by Windows, because these databases are thrown away afterwards.
//!
//! Start: `drive <folder> [address of its own shop server, such as 127.0.0.1:43111]`

use std::collections::BTreeMap;
use std::io::{BufRead, Write};
use std::path::Path;
use std::sync::{Arc, Mutex, PoisonError};

use medora_core::bill::{NewBill, Prescription};
use medora_core::device::Protector;
use medora_core::error::{Result, error};
use medora_core::lan;
use medora_core::store::Store;
use medora_core::vault::{KeyFile, Vault};
use serde::Deserialize;
use serde_json::{Value, json};

struct NotLocked;

impl Protector for NotLocked {
    fn protect(&self, secret: &[u8]) -> Result<Vec<u8>> {
        Ok(secret.to_vec())
    }

    fn unprotect(&self, locked: &[u8]) -> Result<Vec<u8>> {
        Ok(locked.to_vec())
    }
}

#[derive(Deserialize)]
#[serde(tag = "command", rename_all = "snake_case")]
enum Command {
    SetUp { letter: String, counter_id: String, data: String },
    Search { typed: String, today: String },
    ProductsWithGtin { gtin: String },
    SaleData { product_ids: Vec<String> },
    History { prescription: Prescription, product_ids: Vec<String>, billed_at: String },
    SaveBill { bill: Box<NewBill> },
    FindBill { bill_id: String },
    Shop,
    SaveSecret { name: String, text: String },
    Secret { name: String },
    SyncState,
    Outbox,
    Acknowledge { last: BTreeMap<String, i64> },
    ApplyChanges { data: String, asked_from: Option<i64> },
    EditContact { contact: Value },
    TalkToShop { address: String },
    LedgerLines,
}

/// Opens the database in a folder. A new folder gets a new one.
fn open(folder: &Path) -> Result<Store> {
    std::fs::create_dir_all(folder)?;
    let key_path = folder.join("counter.key");
    let vault = if key_path.exists() {
        Vault::open(&serde_json::from_slice::<KeyFile>(&std::fs::read(&key_path)?)?, &NotLocked)?
    } else {
        let (vault, key_file, _) = Vault::create(&NotLocked)?;
        std::fs::write(&key_path, serde_json::to_vec(&key_file)?)?;
        vault
    };
    Store::open(&folder.join("counter.db"), vault)
}

fn run(command: Command, store: &Mutex<Store>) -> Result<Value> {
    if let Command::TalkToShop { address } = command {
        lan::exchange(&address, store)?;
        return Ok(true.into());
    }
    let mut store = store.lock().unwrap_or_else(PoisonError::into_inner);
    let answer = match command {
        Command::SetUp { letter, counter_id, data } => {
            store.load(&data)?;
            store.set_counter_letter(&letter)?;
            json!(store.set_counter_id(&counter_id)?)
        }
        Command::Search { typed, today } => json!(store.search(&typed, &today, 20)?),
        Command::ProductsWithGtin { gtin } => json!(store.products_with_gtin(&gtin)?),
        Command::SaleData { product_ids } => json!(store.sale_data(&product_ids)?),
        Command::History { prescription, product_ids, billed_at } => json!(store.history(&prescription, &product_ids, &billed_at)?),
        Command::SaveBill { bill } => json!(store.save_bill(&bill)?),
        Command::FindBill { bill_id } => json!(store.find_bill(&bill_id)?),
        Command::Shop => serde_json::from_str(&store.setting("shop")?.unwrap_or_else(|| "null".into()))?,
        Command::SaveSecret { name, text } => json!(store.save_secret(&name, &text)?),
        Command::Secret { name } => json!(store.secret(&name)?),
        Command::SyncState => json!(store.sync_state()?),
        Command::Outbox => json!(store.outbox()?),
        Command::Acknowledge { last } => json!(store.acknowledge(&last)?),
        Command::ApplyChanges { data, asked_from } => json!(store.apply_changes(&data, asked_from)?),
        Command::EditContact { contact } => json!(store.edit_contact(contact)?),
        Command::LedgerLines => json!(store.ledger_lines()?),
        Command::TalkToShop { .. } => Value::Null, // answered above, without holding the lock
    };
    Ok(answer)
}

/// Writes one line. The lock keeps two answers from mixing.
fn answer(id: &Value, result: Result<Value>) -> Result<()> {
    let text = match result {
        Ok(value) => json!({"id": id, "ok": value}),
        Err(problem) => json!({"id": id, "error": problem}),
    };
    let mut output = std::io::stdout().lock();
    writeln!(output, "{text}")?;
    output.flush()?;
    Ok(())
}

fn main() -> Result<()> {
    let mut arguments = std::env::args().skip(1);
    let folder = arguments.next().ok_or_else(|| error("usage", "drive <folder> [address of the shop server]"))?;
    let store = Arc::new(Mutex::new(open(Path::new(&folder))?));
    if let Some(address) = arguments.next() {
        let (listener, store) = (lan::listen(&address)?, Arc::clone(&store));
        std::thread::spawn(move || lan::serve(&listener, &store, || true));
    }
    for line in std::io::stdin().lock().lines() {
        let mut request: Value = serde_json::from_str(&line?)?;
        let id = request.as_object_mut().and_then(|fields| fields.remove("id")).unwrap_or_default();
        let command = serde_json::from_value(request)?;
        if matches!(command, Command::TalkToShop { .. }) {
            let store = Arc::clone(&store);
            std::thread::spawn(move || answer(&id, run(command, &store)));
        } else {
            answer(&id, run(command, &store))?;
        }
    }
    Ok(())
}
