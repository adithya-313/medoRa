//! The window of the counter app. It opens the database and hands the commands of the screen to the core (`medora-core`).
//!
//! There is no logic here. Every command locks the store, calls one function of the core, and returns its answer or its error.
//! The screen calls them through `desktop/src/shell.ts`.

// Without this line Windows would open a black console window next to the app.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard};

use medora_core::backup::{self, BackupReport};
use medora_core::bill::{NewBill, Prescription};
use medora_core::cloud::{self, Addresses, Answer, Request};
use medora_core::device::SystemProtector;
use medora_core::error::{Result, error};
use medora_core::lan::{self, LAN_PORT, Lan};
use medora_core::printer::{self, Printer};
use medora_core::store::{History, Hit, SaleData, Store, StoredBill};
use medora_core::sync::{Event, SyncState};
use medora_core::vault::{KeyFile, Vault};
use serde_json::Value;
use tauri::{AppHandle, Manager, State, WebviewUrl, WebviewWindowBuilder};

const HITS: u32 = 20;

/// What is open while the app runs. `store` is None until the counter is set up.
struct Counter {
    folder: PathBuf,
    /// medoRa's server and its login page. None until the setup has found them.
    addresses: Mutex<Option<Addresses>>,
    open: Mutex<Option<Store>>,
    /// A second connection to the same database, for everything that runs beside the selling. A long answer of the cloud is written there,
    /// and meanwhile the search goes on.
    background: Mutex<Option<Arc<Mutex<Store>>>>,
    /// Counts up when this computer's part in the shop's network changes. A shop server with an older number stops.
    lan_choice: Arc<AtomicU64>,
}

/// The store, locked for one command. A second command waits.
struct Opened<'a>(MutexGuard<'a, Option<Store>>);

impl Opened<'_> {
    fn store(&mut self) -> Result<&mut Store> {
        self.0.as_mut().ok_or_else(|| error("not_set_up", "this counter is not set up yet"))
    }
}

impl Counter {
    fn lock(&self) -> Opened<'_> {
        // "Poisoned" means that a command crashed while it held the lock. The database undoes unfinished work by itself, so going on is safe.
        Opened(self.open.lock().unwrap_or_else(std::sync::PoisonError::into_inner))
    }

    fn addresses(&self) -> Result<Addresses> {
        let known = self.addresses.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        known.clone().ok_or_else(|| error("not_connected", "the address of the server is not known yet"))
    }

    fn remember(&self, found: Option<Addresses>) {
        *self.addresses.lock().unwrap_or_else(std::sync::PoisonError::into_inner) = found;
    }

    fn background(&self) -> Result<Arc<Mutex<Store>>> {
        let mut background = self.background.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
        if background.is_none() {
            let (store, _) = open_existing(&self.folder)?.ok_or_else(|| error("not_set_up", "this counter is not set up yet"))?;
            *background = Some(Arc::new(Mutex::new(store)));
        }
        background.clone().ok_or_else(|| error("not_set_up", "this counter is not set up yet"))
    }

    /// Runs something with the second connection.
    fn in_background<T>(&self, work: impl FnOnce(&mut Store) -> Result<T>) -> Result<T> {
        work(&mut self.background()?.lock().unwrap_or_else(std::sync::PoisonError::into_inner))
    }

    /// Starts the shop server if this computer was chosen for it, and stops one that runs from before.
    fn start_lan(&self) -> Result<()> {
        let mine = self.lan_choice.fetch_add(1, Ordering::SeqCst) + 1;
        if self.in_background(|store| Lan::read(store))? != Lan::Server {
            return Ok(());
        }
        let (store, choice) = (self.background()?, Arc::clone(&self.lan_choice));
        let listener = listen_patiently()?;
        std::thread::spawn(move || lan::serve(&listener, &store, || choice.load(Ordering::SeqCst) == mine));
        Ok(())
    }

    fn database(&self) -> PathBuf {
        self.folder.join("counter.db")
    }

    fn key_path(&self) -> PathBuf {
        self.folder.join("counter.key")
    }
}

/// Opens the port of the shop server. The one before may need a moment to close it.
fn listen_patiently() -> Result<std::net::TcpListener> {
    let address = format!("0.0.0.0:{LAN_PORT}");
    for _ in 0..10 {
        if let Ok(listener) = lan::listen(&address) {
            return Ok(listener);
        }
        std::thread::sleep(std::time::Duration::from_millis(50));
    }
    lan::listen(&address)
}

/// Writes a file so that there is always either the old or the new one, also after a power cut.
fn write_safely(path: &Path, content: &[u8]) -> Result<()> {
    let unfinished = path.with_extension("unfinished");
    fs::write(&unfinished, content)?;
    fs::File::options().write(true).open(&unfinished)?.sync_all()?;
    fs::rename(&unfinished, path)?;
    Ok(())
}

/// Opens what an earlier start has set up. None: this is the first start.
fn open_existing(folder: &Path) -> Result<Option<(Store, KeyFile)>> {
    let key_path = folder.join("counter.key");
    if !key_path.exists() {
        return Ok(None);
    }
    let key_file: KeyFile = serde_json::from_slice(&fs::read(key_path)?)?;
    let vault = Vault::open(&key_file, &SystemProtector)?;
    Ok(Some((Store::open(&folder.join("counter.db"), vault)?, key_file)))
}

/// Removes a database that a failed command made a moment ago, so that the next attempt can start again. Nothing was sold with it.
fn remove_new_database(folder: &Path) {
    for ending in ["db", "db-wal", "db-shm"] {
        let _ = fs::remove_file(folder.join(format!("counter.{ending}"))); // Not all of them always exist.
    }
}

#[tauri::command]
fn is_set_up(counter: State<'_, Counter>) -> bool {
    counter.lock().0.is_some()
}

/// First start: makes key and database and loads the shop's data. Returns the recovery code, which is shown once and never again.
#[tauri::command]
fn set_up(counter: State<'_, Counter>, letter: String, counter_id: String, data: String) -> Result<String> {
    let mut opened = counter.lock();
    if opened.0.is_some() || counter.key_path().exists() {
        return Err(error("already_there", "this counter is already set up"));
    }
    // Without its key file a database cannot be opened any more. It is moved aside, never deleted.
    if counter.database().exists() {
        return Err(error("already_there", "there is a database without its key; move it away or restore a backup"));
    }
    let (vault, key_file, code) = Vault::create(&SystemProtector)?;
    let prepared = Store::open(&counter.database(), vault).and_then(|mut store| {
        store.load(&data)?;
        store.set_counter_letter(&letter)?;
        store.set_counter_id(&counter_id)?;
        store.set_setting("addresses", &serde_json::to_string(&counter.addresses()?)?)?;
        write_safely(&counter.key_path(), &serde_json::to_vec(&key_file)?)?;
        Ok(store)
    });
    match prepared {
        Ok(store) => {
            *opened.0 = Some(store);
            Ok(code)
        }
        Err(problem) => {
            remove_new_database(&counter.folder);
            Err(problem)
        }
    }
}

/// First start on a new computer: brings a backup back.
#[tauri::command]
fn restore(counter: State<'_, Counter>, backup: PathBuf, code: String) -> Result<()> {
    let mut opened = counter.lock();
    if opened.0.is_some() {
        return Err(error("already_there", "this counter is already set up"));
    }
    let (store, key_file) = backup::restore(&backup, &code, &counter.database(), &SystemProtector)?;
    let written = serde_json::to_vec(&key_file).map_err(Into::into).and_then(|key| write_safely(&counter.key_path(), &key));
    if let Err(problem) = written {
        drop(store);
        remove_new_database(&counter.folder); // The backup still has everything.
        return Err(problem);
    }
    // The backup also knows the server. Without it, nobody could sign in before the next start of the app.
    counter.remember(kept_addresses(&store)?);
    *opened.0 = Some(store);
    Ok(())
}

/// The addresses that were stored when the counter was set up.
fn kept_addresses(store: &Store) -> Result<Option<Addresses>> {
    Ok(store.setting("addresses")?.map(|text| serde_json::from_str(&text)).transpose()?)
}

/// Finds the server that the owner typed in, and its login page. The setup keeps both when it is finished.
#[tauri::command(async)]
fn connect(counter: State<'_, Counter>, server: String) -> Result<Addresses> {
    let found = cloud::find_addresses(&server)?;
    counter.remember(Some(found.clone()));
    Ok(found)
}

#[tauri::command]
fn addresses(counter: State<'_, Counter>) -> Option<Addresses> {
    counter.addresses().ok()
}

#[tauri::command(async)]
fn cloud_request(counter: State<'_, Counter>, request: Request) -> Result<Answer> {
    cloud::request(&request, &counter.addresses()?)
}

#[tauri::command(async)]
fn sign_in(counter: State<'_, Counter>, url: String) -> Result<String> {
    cloud::sign_in(&url, &counter.addresses()?)
}

#[tauri::command]
fn stop_sign_in() {
    cloud::stop_sign_in();
}

/// Saves a register for Excel in the person's Downloads folder. Returns where it is. An older file with the same name is never overwritten.
#[tauri::command(async)]
fn save_file(app: AppHandle, name: String, text: String) -> Result<PathBuf> {
    let folder = app.path().download_dir().map_err(|problem| error("file", problem.to_string()))?;
    medora_core::files::save_new(&folder, &name, &text)
}

/// Opens the window for the customers, on the second screen if there is one.
#[tauri::command(async)]
fn show_customer_screen(app: AppHandle) -> Result<()> {
    let failed = |problem: tauri::Error| error("window", problem.to_string());
    if let Some(window) = app.get_webview_window("customer") {
        return window.set_focus().map_err(failed);
    }
    let window = WebviewWindowBuilder::new(&app, "customer", WebviewUrl::App("index.html?screen=customer".into()))
        .title("medoRa, customer")
        .inner_size(1024.0, 600.0)
        .build()
        .map_err(failed)?;
    let main = app.get_webview_window("main").and_then(|main| main.current_monitor().ok().flatten());
    let screens = window.available_monitors().map_err(failed)?;
    let second = screens.iter().find(|screen| main.as_ref().is_none_or(|main| screen.position() != main.position()));
    if let Some(second) = second {
        window.set_position(*second.position()).map_err(failed)?;
        window.set_fullscreen(true).map_err(failed)?;
    }
    Ok(())
}

/// How far this counter and the cloud know each other.
#[tauri::command(async)]
fn sync_state(counter: State<'_, Counter>) -> Result<SyncState> {
    counter.in_background(|store| store.sync_state())
}

#[tauri::command(async)]
fn outbox(counter: State<'_, Counter>) -> Result<Vec<Event>> {
    counter.in_background(|store| store.outbox())
}

#[tauri::command(async)]
fn acknowledge(counter: State<'_, Counter>, last: BTreeMap<String, i64>) -> Result<()> {
    counter.in_background(|store| store.acknowledge(&last))
}

#[tauri::command(async)]
fn apply_changes(counter: State<'_, Counter>, data: String, asked_from: Option<i64>) -> Result<()> {
    counter.in_background(|store| store.apply_changes(&data, asked_from))
}

#[tauri::command(async)]
fn edit_contact(counter: State<'_, Counter>, contact: Value) -> Result<()> {
    counter.in_background(|store| store.edit_contact(contact))
}

/// Compares everything with the shop server. False: this computer calls nobody.
#[tauri::command(async)]
fn talk_to_shop(counter: State<'_, Counter>) -> Result<bool> {
    let Lan::Client { address } = counter.in_background(|store| Lan::read(store))? else {
        return Ok(false);
    };
    lan::exchange(&address, &*counter.background()?)?;
    Ok(true)
}

/// This computer's part in the shop's network, and its address for the other counters.
#[tauri::command(async)]
fn lan_choice(counter: State<'_, Counter>) -> Result<(Lan, Option<String>)> {
    Ok((counter.in_background(|store| Lan::read(store))?, lan::own_address()))
}

#[tauri::command(async)]
fn choose_lan(counter: State<'_, Counter>, choice: Lan) -> Result<()> {
    counter.in_background(|store| choice.keep(store))?;
    counter.start_lan()
}

#[tauri::command]
fn shop(counter: State<'_, Counter>) -> Result<Value> {
    let text = counter.lock().store()?.setting("shop")?.ok_or_else(|| error("not_set_up", "no shop"))?;
    Ok(serde_json::from_str(&text)?)
}

#[tauri::command]
fn search(counter: State<'_, Counter>, typed: String, today: String) -> Result<Vec<Hit>> {
    counter.lock().store()?.search(&typed, &today, HITS)
}

#[tauri::command]
fn products_with_gtin(counter: State<'_, Counter>, gtin: String) -> Result<Vec<String>> {
    counter.lock().store()?.products_with_gtin(&gtin)
}

#[tauri::command]
fn sale_data(counter: State<'_, Counter>, product_ids: Vec<String>) -> Result<SaleData> {
    counter.lock().store()?.sale_data(&product_ids)
}

#[tauri::command]
fn history(counter: State<'_, Counter>, prescription: Prescription, product_ids: Vec<String>, billed_at: String) -> Result<History> {
    counter.lock().store()?.history(&prescription, &product_ids, &billed_at)
}

#[tauri::command]
fn save_bill(counter: State<'_, Counter>, bill: NewBill) -> Result<StoredBill> {
    counter.lock().store()?.save_bill(&bill)
}

#[tauri::command]
fn find_bill(counter: State<'_, Counter>, bill_id: String) -> Result<Option<StoredBill>> {
    counter.lock().store()?.find_bill(&bill_id)
}

#[tauri::command]
fn save_secret(counter: State<'_, Counter>, name: String, text: String) -> Result<()> {
    counter.lock().store()?.save_secret(&name, &text)
}

#[tauri::command]
fn secret(counter: State<'_, Counter>, name: String) -> Result<Option<String>> {
    counter.lock().store()?.secret(&name)
}

#[tauri::command]
fn set_printer(counter: State<'_, Counter>, printer: Printer) -> Result<()> {
    counter.lock().store()?.set_setting("printer", &serde_json::to_string(&printer)?)
}

/// Prints on the shop's printer. "async": a printer that does not answer must not freeze the window.
#[tauri::command(async)]
fn print(counter: State<'_, Counter>, bytes: Vec<u8>) -> Result<()> {
    let setting = counter.lock().store()?.setting("printer")?;
    let text = setting.ok_or_else(|| error("no_printer", "no printer is chosen yet"))?;
    printer::print(&serde_json::from_str(&text)?, &bytes)
}

/// Copies the database to another drive. It uses a second connection, so the counter goes on selling while a slow USB stick is written.
#[tauri::command(async)]
fn make_backup(counter: State<'_, Counter>, folder: PathBuf, stamp: String) -> Result<BackupReport> {
    let (store, key_file) = open_existing(&counter.folder)?.ok_or_else(|| error("not_set_up", "this counter is not set up yet"))?;
    backup::create(&store, &key_file, &folder, &stamp)
}

fn main() {
    let result = tauri::Builder::default()
        .setup(|app| {
            let folder = app.path().app_local_data_dir()?;
            fs::create_dir_all(&folder)?;
            let store = open_existing(&folder)?.map(|(store, _)| store);
            let addresses = Mutex::new(store.as_ref().map(kept_addresses).transpose()?.flatten());
            let counter = Counter {
                folder,
                addresses,
                open: Mutex::new(store),
                background: Mutex::new(None),
                lan_choice: Arc::new(AtomicU64::new(0)),
            };
            // Before the setup there is nothing to serve. A taken port must not stop the app: selling goes on without the other counters.
            if let Err(problem) = counter.start_lan() {
                eprintln!("the shop server does not run: {problem}");
            }
            app.manage(counter);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            is_set_up,
            connect,
            addresses,
            cloud_request,
            sign_in,
            stop_sign_in,
            save_file,
            show_customer_screen,
            set_up,
            restore,
            sync_state,
            outbox,
            acknowledge,
            apply_changes,
            edit_contact,
            talk_to_shop,
            lan_choice,
            choose_lan,
            shop,
            search,
            products_with_gtin,
            sale_data,
            history,
            save_bill,
            find_bill,
            save_secret,
            secret,
            set_printer,
            print,
            make_backup
        ])
        .run(tauri::generate_context!());
    if let Err(problem) = result {
        eprintln!("medoRa cannot start: {problem}");
        std::process::exit(1);
    }
}
