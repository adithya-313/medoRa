//! Several counters of one shop with a pretended cloud: whatever is sent twice, late or not at all, stock and numbers stay right.

use std::collections::BTreeMap;
use std::path::Path;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};

use medora_core::bill::NewBill;
use medora_core::device::Protector;
use medora_core::error::Result;
use medora_core::lan;
use medora_core::store::Store;
use medora_core::sync::{Event, LanMessage};
use medora_core::vault::Vault;
use serde_json::{Value, json};

struct NoLock;

impl Protector for NoLock {
    fn protect(&self, secret: &[u8]) -> Result<Vec<u8>> {
        Ok(secret.to_vec())
    }

    fn unprotect(&self, locked: &[u8]) -> Result<Vec<u8>> {
        Ok(locked.to_vec())
    }
}

const KEY: &str = "0101010101010101010101010101010101010101010101010101010101010101";
const NOBODY: BTreeMap<String, i64> = BTreeMap::new();

fn fixture(name: &str) -> Value {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../tests/fixtures").join(name);
    serde_json::from_str(&std::fs::read_to_string(path).expect("the fixture")).expect("JSON")
}

/// What the cloud says at the beginning: 100 units of everything.
fn answer(cursor: i64) -> Value {
    let mut data = fixture("counter_cases.json")["data"].clone();
    for batch in data["batches"].as_array_mut().expect("a list") {
        batch["units"] = 100.into();
    }
    data["cursor"] = cursor.into();
    data["lan_key"] = KEY.into();
    data
}

/// A bill of December 2026 without prescription, for one line and some units.
fn bill(id: &str, units: i64) -> NewBill {
    let mut bills: Vec<NewBill> = serde_json::from_value(fixture("counter_bills.json")).expect("bills");
    bills.sort_by(|left, right| left.billed_at.cmp(&right.billed_at));
    let mut bill = bills.into_iter().find(|bill| bill.prescription.is_none()).expect("such a bill");
    bill.bill_id = id.into();
    let line = &mut bill.lines[0];
    line.units = units;
    line.findings.clear();
    (line.gross_paise, line.discount_paise, line.taxable_paise) = (units * 100, 0, units * 100);
    (line.cgst_paise, line.sgst_paise, line.igst_paise, line.total_paise) = (0, 0, 0, units * 100);
    bill.lines.truncate(1);
    (bill.total_paise, bill.round_off_paise, bill.payable_paise) = (units * 100, 0, units * 100);
    bill.payments = BTreeMap::from([("cash".to_owned(), units * 100)]);
    bill
}

struct Counter {
    _folder: tempfile::TempDir,
    store: Store,
    id: String,
}

fn counter(letter: &str) -> Counter {
    let folder = tempfile::tempdir().expect("a folder");
    let vault = Vault::create(&NoLock).expect("a vault").0;
    let mut store = Store::open(&folder.path().join("counter.db"), vault).expect("a store");
    store.load(&answer(1).to_string()).expect("the data");
    store.set_counter_letter(letter).expect("a letter");
    store.save_secret("offline_pass", r#"{"pass": "signed", "keys": [], "lastSeen": 0}"#).expect("a secret");
    let id = store.sync_state().expect("a state").counter_id;
    Counter { _folder: folder, store, id }
}

impl Counter {
    fn sell(&mut self, id: &str, units: i64) -> String {
        self.store.save_bill(&bill(id, units)).expect("stored").number
    }

    fn left(&self) -> i64 {
        let line = &bill("x", 1).lines[0];
        let data = self.store.sale_data(std::slice::from_ref(&line.product_id)).expect("data");
        data.batches.iter().find(|batch| batch.batch_id == line.batch_id).expect("the batch").units
    }

    fn waiting(&self) -> i64 {
        self.store.sync_state().expect("a state").waiting
    }

    fn sequences(&self) -> Vec<i64> {
        self.store.outbox().expect("events").iter().map(|event| event.sequence).collect()
    }

    /// The cloud's partial answer about the one batch: `units` left, with so many events of each counter inside.
    fn hears(&mut self, cursor: i64, units: i64, seen: &[(&str, i64)]) {
        let batch_id = bill("x", 1).lines[0].batch_id.clone();
        let mut data = answer(cursor + 1);
        let batches = data["batches"].as_array_mut().expect("a list");
        batches.retain(|batch| batch["batch_id"] == batch_id.as_str());
        batches[0]["units"] = units.into();
        let product = batches[0]["product_id"].clone();
        data["products"].as_array_mut().expect("a list").retain(|one| one["product_id"] == product);
        data["is_full"] = false.into();
        data["seen"] = seen.iter().map(|(id, last)| ((*id).to_owned(), Value::from(*last))).collect::<serde_json::Map<_, _>>().into();
        self.store.apply_changes(&data.to_string(), Some(cursor)).expect("applied");
    }
}

/// Only the shop server ("S") gets the full events; it does not hand them on to other counters.
fn talk(from: &Counter, to: &mut Counter) -> usize {
    let known = to.store.known().expect("known");
    let is_server = to.store.sync_state().expect("a state").letter.as_deref() == Some("S");
    to.store.take_lan_message(&from.store.lan_message(&known, is_server).expect("a message")).expect("taken")
}

#[test]
fn a_bill_waits_with_everything_until_the_cloud_has_it() {
    let mut a = counter("A");
    let number = a.sell("one", 3);
    a.sell("two", 4);
    a.store.save_bill(&bill("two", 4)).expect("the same bill again");
    let events = a.store.outbox().expect("events");
    assert_eq!((a.waiting(), a.sequences()), (2, vec![1, 2]));
    let content: Value = serde_json::from_str(&events[0].content).expect("JSON");
    assert_eq!((&content["number"], &content["serial"], &content["pass"]), (&json!(number), &json!(1), &json!("signed")));
    assert_eq!(content["payments"], json!({"cash": 300}));
    assert!(events[0].hlc < events[1].hlc);
    a.store.acknowledge(&BTreeMap::from([(a.id.clone(), 1)])).expect("noted");
    assert_eq!(a.sequences(), [2]);
    // The cloud lost its newest hour and asks for the first one again.
    a.store.acknowledge(&BTreeMap::from([(a.id.clone(), 0)])).expect("noted");
    assert_eq!(a.sequences(), [1, 2]);
}

#[test]
fn stock_is_the_clouds_number_and_what_it_does_not_know_yet() {
    let mut a = counter("A");
    for (id, units) in [("one", 10), ("two", 5), ("three", 1)] {
        a.sell(id, units);
    }
    assert_eq!(a.left(), 84);
    let id = a.id.clone();
    // The cloud knows our first bill, and another counter has sold 20 there.
    a.hears(1, 70, &[(&id, 1)]);
    assert_eq!((a.left(), a.sequences()), (64, vec![2, 3]));
    a.hears(2, 64, &[(&id, 3)]);
    assert_eq!((a.left(), a.waiting()), (64, 0));
    // An arrived answer does not make the arrival of events look like more knowledge about the stock.
    a.sell("four", 4);
    a.store.acknowledge(&BTreeMap::from([(id, 4)])).expect("noted");
    assert_eq!(a.left(), 60);
}

#[test]
fn an_overtaken_answer_is_refused() {
    let mut a = counter("A");
    a.hears(1, 90, &[]);
    let mut late = answer(9);
    late["is_full"] = false.into();
    assert_eq!(a.store.apply_changes(&late.to_string(), Some(1)).expect_err("refused").code, "outdated");
    assert_eq!(a.left(), 90);
}

#[test]
fn a_changed_product_is_found_under_its_new_name_only() {
    let mut a = counter("A");
    let mut data = answer(2);
    data["is_full"] = false.into();
    let gone = data["batches"][1]["batch_id"].as_str().expect("an ID").to_owned();
    let sold_out = data["batches"][1]["product_id"].as_str().expect("an ID").to_owned();
    data["gone"] = json!([gone]);
    data["batches"] = json!([data["batches"][0]]);
    // The last product: SQLite gives its place in the table to the new version. Forgotten words of the old one would then find the new one.
    let last = data["products"].as_array().expect("a list").last().expect("a product").clone();
    assert_ne!(last["product_id"], data["batches"][0]["product_id"]);
    data["products"] = json!([data["products"][0], last]);
    let old = data["products"][1]["name"].as_str().expect("a name").to_owned();
    data["products"][1]["name"] = "Quinzaflex".into();
    a.store.apply_changes(&data.to_string(), Some(1)).expect("applied");
    let names =
        |typed: &str| -> Vec<String> { a.store.search(typed, "2026-12-28", 50).expect("hits").into_iter().map(|hit| hit.name).collect() };
    assert_eq!(names("quinza"), ["Quinzaflex"]);
    assert_eq!(names(&old), Vec::<String>::new(), "{old}");
    let left = a.store.sale_data(&[sold_out]).expect("data").batches;
    assert!(left.iter().all(|batch| batch.batch_id != gone));
}

#[test]
fn counters_tell_each_other_what_they_sold() {
    let (mut server, mut a, mut b) = (counter("S"), counter("A"), counter("B"));
    a.sell("a1", 10);
    a.sell("a2", 10);
    b.sell("b1", 7);
    assert_eq!((talk(&a, &mut server), talk(&b, &mut server), talk(&server, &mut a)), (2, 1, 1));
    assert_eq!((talk(&a, &mut server), talk(&server, &mut b)), (0, 2));
    assert_eq!([server.left(), a.left(), b.left()], [73, 73, 73]);
    // The server can bring them to the cloud; counter B only knows that they exist.
    let of = |events: &[Event], id: &str| events.iter().filter(|event| event.counter_id == id).count();
    let events = server.store.outbox().expect("events");
    assert_eq!((of(&events, &a.id), of(&events, &b.id)), (2, 1));
    assert_eq!(of(&b.store.outbox().expect("events"), &a.id), 0);
    // The cloud's number has A's first bill inside. Nobody counts it twice.
    let id = a.id.clone();
    for one in [&mut server, &mut a, &mut b] {
        one.hears(1, 90, &[(&id, 1)]);
        assert_eq!(one.left(), 73);
    }
    assert_eq!(talk(&server, &mut b), 0);
}

#[test]
fn doubled_and_mixed_up_messages_change_nothing() {
    let (mut server, mut a) = (counter("S"), counter("A"));
    for number in 0..6 {
        a.sell(&format!("a{number}"), 1);
    }
    let all = a.store.lan_message(&NOBODY, true).expect("a message");
    let only = |wanted: &[i64]| -> LanMessage {
        let events = wanted.iter().map(|number| all.events[usize::try_from(number - 1).expect("small")].clone()).collect();
        LanMessage { events, ..all.clone() }
    };
    for (wanted, taken) in [(vec![2, 3], 0), (vec![1, 1], 1), (vec![3, 2], 1), (vec![6, 5, 4, 3], 1), (vec![1, 2, 3, 4, 5, 6], 3)] {
        assert_eq!(server.store.take_lan_message(&only(&wanted)).expect("taken"), taken, "{wanted:?}");
    }
    assert_eq!(server.left(), 94);
}

#[test]
fn a_pack_in_the_hand_is_sold_at_zero_but_not_when_it_is_recalled() {
    let mut a = counter("A");
    a.sell("all", 100);
    let mut more = bill("more", 3);
    assert_eq!(a.store.save_bill(&more).expect_err("refused").code, "not_enough");
    more.lines[0].is_in_hand = true;
    a.store.save_bill(&more).expect("stored");
    assert_eq!(a.left(), -3);
    let mut data = answer(2);
    for batch in data["batches"].as_array_mut().expect("a list") {
        batch["recall"] = "frozen".into();
    }
    a.store.apply_changes(&data.to_string(), None).expect("applied");
    let mut recalled = more.clone();
    recalled.bill_id = "recalled".into();
    assert_eq!(a.store.save_bill(&recalled).expect_err("refused").code, "recalled");
}

#[test]
fn a_restored_counter_goes_on_behind_everything_that_others_know() {
    let (mut server, mut a) = (counter("S"), counter("A"));
    for number in 0..3 {
        a.sell(&format!("a{number}"), 1);
    }
    talk(&a, &mut server);
    // The computer breaks. The new one starts with an empty copy of the same counter, as after a very old backup.
    let mut again = counter("A");
    again.store.set_counter_id(&a.id).expect("the same counter");
    again.store.set_setting("needs_resume", "yes").expect("noted");
    talk(&server, &mut again);
    assert_eq!(again.store.save_bill(&bill("next", 1)).expect_err("refused").code, "needs_resume");
    again.store.apply_changes(&answer(2).to_string(), None).expect("applied");
    assert!(again.sell("next", 1).ends_with("/000004"));
    // Its own lost bills travel to the cloud through the shop server. Until then, the new one waits behind them.
    assert_eq!((again.waiting(), again.sequences()), (1, vec![]));
    again.store.acknowledge(&BTreeMap::from([(a.id.clone(), 3)])).expect("noted");
    assert_eq!((again.sequences(), again.left()), (vec![4], 96));
}

#[test]
fn a_customer_is_changed_by_an_event() {
    let mut a = counter("A");
    assert_eq!(a.store.edit_contact(json!({"name": "Anu"})).expect_err("refused").code, "incomplete");
    a.store.edit_contact(json!({"customer_id": "c1", "name": "Anu", "phone": "9876543210"})).expect("noted");
    let [event] = &a.store.outbox().expect("events")[..] else { panic!("one event") };
    let content: Value = serde_json::from_str(&event.content).expect("JSON");
    assert_eq!((event.kind.as_str(), &content["pass"], &content["phone"]), ("contact.edited", &json!("signed"), &json!("9876543210")));
}

/// Starts a shop server on a free port of this computer.
fn shop_server(store: Store) -> (String, Arc<Mutex<Store>>, Arc<AtomicBool>, std::thread::JoinHandle<()>) {
    let listener = lan::listen("127.0.0.1:0").expect("a port");
    let address = listener.local_addr().expect("an address").to_string();
    let (store, is_open) = (Arc::new(Mutex::new(store)), Arc::new(AtomicBool::new(true)));
    let (for_thread, wanted) = (Arc::clone(&store), Arc::clone(&is_open));
    let thread = std::thread::spawn(move || lan::serve(&listener, &for_thread, || wanted.load(Ordering::SeqCst)).expect("serves"));
    (address, store, is_open, thread)
}

#[test]
fn the_shops_network_carries_everything_and_a_dead_server_is_noticed() {
    let (server, mut a, mut b) = (counter("S"), counter("A"), counter("B"));
    for number in 0..100 {
        a.sell(&format!("a{number}"), 1);
    }
    b.store.edit_contact(json!({"customer_id": "c1", "name": "Anu"})).expect("noted");
    let (address, server_store, is_open, thread) = shop_server(server.store);
    let (a_store, b_store) = (Mutex::new(a.store), Mutex::new(b.store));
    assert_eq!(lan::exchange(&address, &a_store).expect("talked"), 0);
    assert_eq!(lan::exchange(&address, &b_store).expect("talked"), 100);
    assert_eq!(lan::exchange(&address, &a_store).expect("talked"), 1);
    let known = |store: &Mutex<Store>| store.lock().expect("free").known().expect("known");
    let own: Vec<i64> = known(&server_store).into_values().collect();
    assert_eq!(own.iter().sum::<i64>(), 101);
    assert_eq!(known(&a_store), known(&b_store));

    // A guest without the key gets nothing.
    let stranger = counter("X");
    stranger.store.save_secret("lan_key", &KEY.replace("01", "02")).expect("a secret");
    assert!(lan::exchange(&address, &Mutex::new(stranger.store)).is_err());

    is_open.store(false, Ordering::SeqCst);
    thread.join().expect("ends");
    assert_eq!(lan::exchange(&address, &a_store).expect_err("nobody there").code, "lan_unreachable");
}

#[test]
fn nothing_readable_lies_in_the_database() {
    let mut a = counter("A");
    a.store.edit_contact(json!({"customer_id": "c1", "name": "Lakshmikutty"})).expect("noted");
    for ending in ["db", "db-wal"] {
        let bytes = std::fs::read(a._folder.path().join(format!("counter.{ending}"))).expect("readable");
        assert!(!bytes.windows(12).any(|part| part == b"Lakshmikutty"));
    }
}
