//! The core with the real data file and real bills: what Python calculated and TypeScript prepared is stored here.

use std::path::Path;

use medora_core::backup;
use medora_core::bill::{NewBill, Prescription};
use medora_core::device::Protector;
use medora_core::error::{Result, error};
use medora_core::store::Store;
use medora_core::vault::{KeyFile, Vault};
use serde_json::Value;

/// Stands for Windows. "Another computer" has another number and cannot open what this one has locked.
struct Computer(u8);

impl Protector for Computer {
    fn protect(&self, secret: &[u8]) -> Result<Vec<u8>> {
        Ok([&[self.0], secret].concat())
    }

    fn unprotect(&self, locked: &[u8]) -> Result<Vec<u8>> {
        match locked.split_first() {
            Some((owner, secret)) if *owner == self.0 => Ok(secret.to_vec()),
            _ => Err(error("device_key", "another computer")),
        }
    }
}

struct Counter {
    folder: tempfile::TempDir,
    store: Store,
    key_file: KeyFile,
    code: String,
}

fn fixture(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tests/fixtures").join(name);
    std::fs::read_to_string(path).expect("the fixture is in the repository")
}

/// The data file inside counter_cases.json, with more stock, because there every sale is undone and here not.
fn data_file() -> String {
    let mut cases: Value = serde_json::from_str(&fixture("counter_cases.json")).expect("JSON");
    for batch in cases["data"]["batches"].as_array_mut().expect("a list") {
        batch["units"] = 100_000.into();
    }
    cases["data"].to_string()
}

fn bills() -> Vec<NewBill> {
    let mut bills: Vec<NewBill> = serde_json::from_str(&fixture("counter_bills.json")).expect("bills");
    bills.sort_by(|left, right| left.billed_at.cmp(&right.billed_at));
    bills
}

fn counter() -> Counter {
    let folder = tempfile::tempdir().expect("a folder");
    let (vault, key_file, code) = Vault::create(&Computer(1)).expect("a vault");
    let mut store = Store::open(&folder.path().join("counter.db"), vault).expect("a store");
    store.load(&data_file()).expect("the data file");
    store.set_counter_letter("A").expect("a letter");
    Counter { folder, store, key_file, code }
}

/// The first bill that needs a prescription, or the first that needs none.
fn bill_with_prescription(wanted: bool) -> NewBill {
    bills().into_iter().find(|bill| bill.prescription.is_some() == wanted).expect("such a bill")
}

fn units_left(counter: &Counter, bill: &NewBill) -> i64 {
    let line = &bill.lines[0];
    let data = counter.store.sale_data(std::slice::from_ref(&line.product_id)).expect("data");
    data.batches.iter().find(|batch| batch.batch_id == line.batch_id).expect("the batch").units
}

fn code_of<T>(result: Result<T>) -> &'static str {
    result.err().expect("an error").code
}

#[test]
fn all_bills_are_stored_with_numbers_without_gaps() {
    let mut counter = counter();
    let bills = bills();
    assert!(bills.len() > 100);
    let numbers: Vec<String> = bills.iter().map(|bill| counter.store.save_bill(bill).expect("stored").number).collect();
    let mut wanted = std::collections::BTreeMap::new();
    for number in &numbers {
        let (year, serial) = number.strip_prefix("K1A/").expect("prefix").split_once('/').expect("two parts");
        let next = wanted.entry(year.to_owned()).or_insert(0);
        *next += 1;
        assert_eq!(serial, format!("{next:06}"));
    }
    // The sales go from December 2026 to July 2028, so three financial years, each beginning with 1.
    assert_eq!(wanted.keys().collect::<Vec<_>>(), ["2627", "2728", "2829"]);
}

#[test]
fn the_same_bill_twice_is_one_bill() {
    let mut counter = counter();
    let bill = bill_with_prescription(false);
    let before = units_left(&counter, &bill);
    let first = counter.store.save_bill(&bill).expect("stored");
    let second = counter.store.save_bill(&bill).expect("known");
    assert_eq!((first.already_stored, second.already_stored), (false, true));
    assert_eq!(first.number, second.number);
    let sold: i64 = bill.lines.iter().filter(|line| line.batch_id == bill.lines[0].batch_id).map(|line| line.units).sum();
    assert_eq!(units_left(&counter, &bill), before - sold);
    assert_eq!(counter.store.find_bill(&bill.bill_id).expect("readable").as_ref(), Some(&second));
    assert_eq!(counter.store.find_bill("never stored").expect("readable"), None);
    let mut other = bill;
    other.actor = "Somebody else".into();
    assert_eq!(code_of(counter.store.save_bill(&other)), "other_bill");
}

/// Changes one thing on a good bill, and names the reason with which the core must refuse it.
type Damage = (&'static str, fn(&mut NewBill));

#[test]
fn a_wrong_bill_is_refused_and_leaves_nothing() {
    let damages: [Damage; 15] = [
        ("wrong_sum", |bill| bill.lines[0].taxable_paise += 1),
        ("wrong_sum", |bill| bill.total_paise += 1),
        ("wrong_sum", |bill| {
            bill.round_off_paise += 100;
            bill.payable_paise += 100;
            *bill.payments.get_mut("cash").expect("cash") += 100;
        }),
        ("wrong_payment", |bill| *bill.payments.get_mut("cash").expect("cash") -= 1),
        ("payment_method", |bill| {
            let amount = bill.payments.remove("cash").expect("cash");
            bill.payments.insert("credit".into(), amount);
        }),
        ("wrong_amount", |bill| bill.lines[0].units = 0),
        ("wrong_amount", |bill| bill.lines[0].mrp_paise += 1),
        ("rules_missing", |bill| bill.rules_asked -= 1),
        ("sale_blocked", |bill| bill.lines[0].findings[0].outcome = "block".into()),
        ("prescription_missing", |bill| bill.prescription = None),
        ("prescription_missing", |bill| bill.prescription.as_mut().expect("one").patient_address = Some("  ".into())),
        ("not_enough", |bill| bill.lines[0].units = 100_001),
        ("unknown_batch", |bill| bill.lines[0].batch_id = "another".into()),
        ("wrong_time", |bill| bill.billed_at = "soon".into()),
        ("lines", |bill| bill.lines.clear()),
    ];
    let mut counter = counter();
    let good = bill_with_prescription(true);
    let before = units_left(&counter, &good);
    for (reason, damage) in damages {
        let mut bill = good.clone();
        damage(&mut bill);
        assert_eq!(code_of(counter.store.save_bill(&bill)), reason);
        assert_eq!(units_left(&counter, &good), before);
    }
    // No number was lost by all these attempts.
    assert!(counter.store.save_bill(&good).expect("stored").number.ends_with("/000001"));
}

#[test]
fn expired_and_recalled_batches_are_refused_by_the_core_too() {
    let mut counter = counter();
    let mut data: Value = serde_json::from_str(&data_file()).expect("JSON");
    let good = bill_with_prescription(false);
    for (change, reason) in [(("recall", "frozen"), "recalled"), (("expires_on", "2026-12-27"), "expired")] {
        let old = data.clone();
        for batch in data["batches"].as_array_mut().expect("a list") {
            batch[change.0] = change.1.into();
        }
        counter.store.load(&data.to_string()).expect("loaded");
        assert_eq!(code_of(counter.store.save_bill(&good)), reason);
        data = old;
    }
    // On its last day a batch is still good. The sale is on 28 December in India.
    for batch in data["batches"].as_array_mut().expect("a list") {
        batch["expires_on"] = "2026-12-28".into();
    }
    counter.store.load(&data.to_string()).expect("loaded");
    let today = NewBill { billed_at: "2026-12-28T18:29:59+00:00".into(), ..good.clone() };
    let tomorrow = NewBill { billed_at: "2026-12-28T18:30:00+00:00".into(), bill_id: "late".into(), ..good };
    counter.store.save_bill(&today).expect("the last day");
    assert_eq!(code_of(counter.store.save_bill(&tomorrow)), "expired");
}

#[test]
fn a_prescription_is_used_only_as_often_as_allowed() {
    let mut counter = counter();
    let mut bill = bill_with_prescription(true);
    let repeats = bill.prescription.as_ref().expect("one").repeats_allowed;
    for use_number in 0..=repeats {
        bill.bill_id = format!("use {use_number}");
        counter.store.save_bill(&bill).expect("allowed");
    }
    bill.bill_id = "once too often".into();
    // Written a little differently, it is still the same prescription.
    let given = bill.prescription.as_mut().expect("one");
    given.reference = given.reference.as_ref().map(|text| text.to_lowercase().replace(' ', "-"));
    assert_eq!(code_of(counter.store.save_bill(&bill)), "prescription_used_up");
    let given = bill.prescription.clone().expect("one");
    let ids: Vec<String> = bill.lines.iter().map(|line| line.product_id.clone()).collect();
    let history = counter.store.history(&given, &ids, "2027-01-05T06:00:00Z").expect("history");
    assert_eq!((history.uses, history.repeats), (repeats + 1, repeats));
    assert_eq!(history.earlier_sales[&ids[0]], repeats + 1);
    let later = counter.store.history(&given, &ids, "2029-01-05T06:00:00Z").expect("history");
    assert_eq!(later.earlier_sales[&ids[0]], 0);
}

#[test]
fn a_clock_that_was_turned_back_is_noticed() {
    let mut counter = counter();
    let mut bill = bill_with_prescription(false);
    bill.billed_at = "2026-12-28T10:00:00Z".into();
    counter.store.save_bill(&bill).expect("stored");
    for (time, is_allowed) in [("2026-12-28T09:56:00Z", true), ("2026-12-28T09:54:00Z", false), ("2026-12-28T10:01:00Z", true)] {
        bill.bill_id = format!("at {time}");
        bill.billed_at = time.into();
        assert_eq!(counter.store.save_bill(&bill).is_ok(), is_allowed, "{time}");
    }
}

#[test]
fn the_search_finds_beginnings_of_words() {
    let counter = counter();
    let names = |typed: &str| -> Vec<String> {
        counter.store.search(typed, "2026-12-28", 10).expect("hits").into_iter().map(|hit| hit.name).collect()
    };
    assert_eq!(names("dol"), ["Dolo 650"]);
    assert_eq!(names("DOLO 65"), ["Dolo 650"]);
    assert_eq!(names("azee"), ["Azee 500", "Azee cream"]);
    assert_eq!(names("cefix"), ["Taxim-O 200"]); // by its ingredient
    assert_eq!(names("tonic"), ["Tonic without label", "Strong tonic"]); // names that begin with it come first
    assert!(names("olo").is_empty());
    for harmless in ["", "  ", "\"", "' OR 1=1 --", "NEAR(", "dol*", "%", "a AND"] {
        counter.store.search(harmless, "2026-12-28", 10).expect("no error");
    }
}

#[test]
fn the_search_shows_only_stock_that_can_be_sold() {
    let counter = counter();
    let units = |day: &str| counter.store.search("dolo", day, 1).expect("hits")[0].units;
    // Three batches: one is frozen, one ends on 17 January 2027.
    assert_eq!(units("2026-12-28"), 200_000);
    assert_eq!(units("2027-01-17"), 200_000);
    assert_eq!(units("2027-01-18"), 100_000);
}

#[test]
fn a_new_data_file_is_refused_when_there_are_bills() {
    let mut counter = counter();
    counter.store.load(&data_file()).expect("a second time is fine");
    counter.store.save_bill(&bill_with_prescription(false)).expect("stored");
    assert_eq!(code_of(counter.store.load(&data_file())), "unsent_bills");
    let newer = data_file().replacen("\"format\":1", "\"format\":2", 1);
    assert_eq!(code_of(counter.store.load(&newer)), "format");
}

#[test]
fn a_counter_without_its_letter_cannot_sell() {
    let folder = tempfile::tempdir().expect("a folder");
    let (vault, _, _) = Vault::create(&Computer(1)).expect("a vault");
    let mut store = Store::open(&folder.path().join("counter.db"), vault).expect("a store");
    store.load(&data_file()).expect("the data file");
    for wrong in ["", "a", "AB", "1", "É"] {
        assert_eq!(code_of(store.set_counter_letter(wrong)), "counter_letter");
    }
    assert_eq!(code_of(store.save_bill(&bill_with_prescription(false))), "not_set_up");
}

#[test]
fn a_banned_medicine_is_refused_from_the_day_of_the_ban() {
    let mut counter = counter();
    let mut data: Value = serde_json::from_str(&data_file()).expect("JSON");
    let bill = bill_with_prescription(false);
    for product in data["products"].as_array_mut().expect("a list") {
        let states = product["legal"].as_array_mut().expect("a list");
        states.truncate(1);
        let mut ban = states[0].clone();
        (ban["from_day"], ban["banned"]) = ("2026-12-29".into(), "S.O. 1".into());
        states.push(ban);
    }
    counter.store.load(&data.to_string()).expect("loaded");
    let on = |time: &str| NewBill { bill_id: time.into(), billed_at: time.into(), ..bill.clone() };
    counter.store.save_bill(&on("2026-12-28T18:29:59Z")).expect("the day before");
    assert_eq!(code_of(counter.store.save_bill(&on("2026-12-28T18:30:00Z"))), "banned");
}

#[test]
fn patients_are_nowhere_readable_in_the_files() {
    let mut counter = counter();
    let bill = bill_with_prescription(true);
    counter.store.save_bill(&bill).expect("stored");
    let given = bill.prescription.expect("one");
    let secrets = [given.patient_name, given.patient_address, given.prescriber_name, given.reference].map(|text| text.expect("filled"));
    for entry in std::fs::read_dir(counter.folder.path()).expect("the folder") {
        let content = std::fs::read(entry.expect("a file").path()).expect("its content");
        let text = String::from_utf8_lossy(&content);
        assert!(secrets.iter().all(|secret| !text.contains(secret.as_str())));
    }
    let read: Prescription = counter.store.prescription_of(&bill.bill_id).expect("open").expect("there");
    assert_eq!(read.patient_name.as_deref(), Some(secrets[0].as_str()));
}

#[test]
fn what_was_sold_cannot_be_changed() {
    let mut counter = counter();
    counter.store.save_bill(&bill_with_prescription(true)).expect("stored");
    let direct = rusqlite::Connection::open(counter.folder.path().join("counter.db")).expect("open");
    for table in ["bills", "bill_lines", "prescriptions", "stock_movements"] {
        let column = if table == "stock_movements" { "reference" } else { "bill_id" };
        assert!(direct.execute(&format!("UPDATE {table} SET {column} = 'x'"), []).is_err(), "{table}");
        assert!(direct.execute(&format!("DELETE FROM {table}"), []).is_err(), "{table}");
    }
}

#[test]
fn a_backup_comes_back_on_a_new_computer_with_the_code() {
    let mut counter = counter();
    let bill = bill_with_prescription(true);
    counter.store.save_bill(&bill).expect("stored");
    let stick = tempfile::tempdir().expect("a stick");
    let report = backup::create(&counter.store, &counter.key_file, stick.path(), "20261228-183000").expect("a backup");
    assert_eq!((report.bills, report.removed), (1, 0));

    // The thief of the stick has no code; the key file alone does not open anything.
    let stolen: KeyFile = serde_json::from_slice(&std::fs::read(report.database.with_extension("key")).expect("the key")).expect("JSON");
    assert_eq!(code_of(Vault::open(&stolen, &Computer(1)).map(|_| ())), "needs_recovery_code");
    let target = counter.folder.path().join("new.db");
    let other_code = Vault::create(&Computer(1)).expect("another").2;
    assert_eq!(code_of(backup::restore(&report.database, &other_code, &target, &Computer(2)).map(|_| ())), "recovery_code");
    assert!(!target.exists());

    // The owner types the code a little carelessly.
    let typed = counter.code.to_lowercase().replace('-', " ").replace('0', "o").replace('1', "l");
    let (mut store, key_file) = backup::restore(&report.database, &typed, &target, &Computer(2)).expect("restored");
    let read = store.prescription_of(&bill.bill_id).expect("open").expect("there");
    assert_eq!(read.patient_name, bill.prescription.as_ref().expect("one").patient_name);
    let next = NewBill { prescription: None, bill_id: "next".into(), billed_at: bill.billed_at, ..bill_with_prescription(false) };
    // Perhaps more bills were made after the backup. The cloud knows their numbers, so nothing is sold before it was asked.
    assert_eq!(code_of(store.save_bill(&next)), "needs_resume");
    let mut answer: Value = serde_json::from_str(&data_file()).expect("JSON");
    answer["own_serials"] = serde_json::json!({"2627": 4});
    store.apply_changes(&answer.to_string(), None).expect("the cloud's answer");
    assert!(store.save_bill(&next).expect("stored").number.ends_with("/000005"));
    drop(store);
    // From now on the new computer opens it by itself, and the old computer does not.
    Vault::open(&key_file, &Computer(2)).expect("opens");
    assert!(Vault::open(&key_file, &Computer(1)).is_err());
    assert_eq!(code_of(backup::restore(&report.database, &counter.code, &target, &Computer(2)).map(|_| ())), "already_there");
}

#[test]
fn old_backups_go_and_other_files_stay() {
    let counter = counter();
    let stick = tempfile::tempdir().expect("a stick");
    for name in ["medora-photos.db", "medora-20261228-1830001.db", "holiday.jpg", "medora-20261201-000000.db.unfinished"] {
        std::fs::write(stick.path().join(name), "mine").expect("written");
    }
    for day in 1..=backup::KEPT + 2 {
        let stamp = format!("202612{day:02}-000000");
        backup::create(&counter.store, &counter.key_file, stick.path(), &stamp).expect("a backup");
    }
    let left = backup::list(stick.path()).expect("a list");
    assert_eq!(left.len(), backup::KEPT);
    assert!(left[0].ends_with("medora-20261203-000000.db"));
    assert!(!stick.path().join("medora-20261201-000000.key").exists());
    for name in ["medora-photos.db", "medora-20261228-1830001.db", "holiday.jpg"] {
        assert_eq!(std::fs::read_to_string(stick.path().join(name)).expect("still there"), "mine");
    }
    assert_eq!(code_of(backup::create(&counter.store, &counter.key_file, stick.path(), "../x")), "wrong_time");
}

#[test]
fn a_damaged_backup_is_not_restored() {
    let counter = counter();
    let stick = tempfile::tempdir().expect("a stick");
    let report = backup::create(&counter.store, &counter.key_file, stick.path(), "20261228-183000").expect("a backup");
    let mut content = std::fs::read(&report.database).expect("the file");
    for byte in content.iter_mut().skip(4096).step_by(97) {
        *byte ^= 0xff;
    }
    std::fs::write(&report.database, content).expect("written");
    let target = counter.folder.path().join("new.db");
    assert!(backup::restore(&report.database, &counter.code, &target, &Computer(2)).is_err());
    assert!(!target.exists());
}

#[test]
fn sealed_texts_cannot_be_moved_or_changed() {
    let (vault, _, code) = Vault::create(&Computer(1)).expect("a vault");
    assert_eq!(code.len(), 29);
    let sealed = vault.seal("bill 1", "Ravi").expect("sealed");
    assert_ne!(sealed, vault.seal("bill 1", "Ravi").expect("sealed"), "the same text must look different every time");
    assert_eq!(vault.unseal("bill 1", &sealed).expect("open"), "Ravi");
    assert_eq!(code_of(vault.unseal("bill 2", &sealed)), "wrong_key");
    for place in 0..sealed.len() {
        let mut changed = sealed.clone();
        changed[place] ^= 1;
        assert!(vault.unseal("bill 1", &changed).is_err());
    }
    assert!(vault.unseal("bill 1", &[1, 2, 3]).is_err());
    assert_ne!(vault.fingerprint("patient", "a"), vault.fingerprint("prescription", "a"));
}

#[test]
fn two_programs_never_sell_the_last_strip_twice() {
    // Two windows of the app on one computer, with 10 units left and 8 sales of 5 units.
    let folder = tempfile::tempdir().expect("a folder");
    let path = folder.path().join("counter.db");
    let (vault, key_file, _) = Vault::create(&Computer(1)).expect("a vault");
    let mut first = Store::open(&path, vault).expect("a store");
    let mut data: Value = serde_json::from_str(&data_file()).expect("JSON");
    for batch in data["batches"].as_array_mut().expect("a list") {
        batch["units"] = 10.into();
    }
    first.load(&data.to_string()).expect("loaded");
    first.set_counter_letter("A").expect("a letter");
    let mut bill = bill_with_prescription(false);
    bill.lines.truncate(1);
    bill.lines[0].units = 5;
    (bill.total_paise, bill.round_off_paise, bill.payable_paise) = (bill.lines[0].total_paise, 0, bill.lines[0].total_paise);
    bill.payments = [("cash".to_owned(), bill.payable_paise)].into();
    let start = std::sync::Barrier::new(8);
    let results: Vec<&str> = std::thread::scope(|scope| {
        let threads: Vec<_> = (0..8)
            .map(|number| {
                let bill = NewBill { bill_id: format!("sale {number}"), ..bill.clone() };
                let vault = Vault::open(&key_file, &Computer(1)).expect("the vault");
                let (path, start) = (&path, &start);
                scope.spawn(move || {
                    let mut store = Store::open(path, vault).expect("a store");
                    start.wait(); // all begin at the same moment
                    store.save_bill(&bill).map_or_else(|problem| problem.code, |_| "sold")
                })
            })
            .collect();
        threads.into_iter().map(|thread| thread.join().expect("finished")).collect()
    });
    // The others get a clear answer and not an error of the database.
    assert_eq!(results.iter().filter(|result| **result == "sold").count(), 2, "{results:?}");
    assert_eq!(results.iter().filter(|result| **result == "not_enough").count(), 6, "{results:?}");
}

#[test]
fn the_financial_year_begins_in_april_in_india() {
    let mut counter = counter();
    // Hot water bottles never expire, and no law about them changes.
    let only_bottles = |bill: &NewBill| bill.lines.iter().all(|line| line.product_id == "product-011");
    let mut bill = bills().into_iter().find(only_bottles).expect("such a bill");
    for (time, year) in [("2027-01-10T06:00:00Z", "2627"), ("2027-03-31T18:29:59Z", "2627"), ("2027-03-31T18:30:00Z", "2728")] {
        bill.bill_id = time.into();
        bill.billed_at = time.into();
        assert!(counter.store.save_bill(&bill).expect("stored").number.starts_with(&format!("K1A/{year}/")), "{time}");
    }
}

#[test]
fn secrets_are_kept_encrypted() {
    let counter = counter();
    assert_eq!(counter.store.secret("offline_pass").expect("readable"), None);
    counter.store.save_secret("offline_pass", "first pass").expect("saved");
    counter.store.save_secret("offline_pass", "second pass").expect("replaced");
    assert_eq!(counter.store.secret("offline_pass").expect("readable").as_deref(), Some("second pass"));
    for entry in std::fs::read_dir(counter.folder.path()).expect("the folder") {
        let content = std::fs::read(entry.expect("a file").path()).expect("its content");
        assert!(!String::from_utf8_lossy(&content).contains("second pass"));
    }
}
