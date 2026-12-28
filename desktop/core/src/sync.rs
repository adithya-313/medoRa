//! What this counter has done, on its way to the cloud and to the shop's other counters; and what they tell us.
//!
//! ```text
//!            +--------------------- cloud ---------------------+
//!            |  outbox (events) ^            | changes (stock, |
//!            |                  |            v  prices, laws)  |
//!   counter A  <----- question and answer over the shop's own network ----->  shop server  <----->  counter B
//! ```
//!
//! EVENTS are never lost and never counted twice, because each has the counter's ID and a number: 1, 2, 3 ... without gaps. Whoever receives
//! them knows the last number, takes the next one, and ignores what is old. Sending again after a failure is therefore always safe.
//!
//! STOCK is never overwritten. `batches.cloud_units` is the cloud's number, and `counters.seen` says which events are inside it. What is newer
//! is added by the view `batch_stock` (schema.sql).
//!
//! When to send is decided in desktop/src/sync/worker.ts. Read next: `lan.rs`.

use std::collections::BTreeMap;

use rusqlite::{Connection, Transaction, params};
use serde::{Deserialize, Serialize};
use serde_json::Value;

use crate::error::{Result, error};
use crate::hlc;
use crate::store::{DataFile, Store, keep_setting, read_secret, setting, write_data};
use crate::vault::{Vault, new_id};

/// One message to the cloud. The same limits stand in cloud/api/sync_routes.py.
const MAX_EVENTS: usize = 100;
/// Many long bills: a slow line should carry the message within a few seconds.
const MAX_MESSAGE: usize = 400_000;
/// One message between two computers of the shop. What does not fit comes with the next one.
const MAX_LAN_EVENTS: i64 = 300;
const MAX_LAN_CONTENT: usize = 2_000_000;
/// The cloud has them, but if its database had to come back from a backup, it asks again for the newest ones.
const KEEP_SENT_DAYS: i64 = 30;
const DAY_MS: i64 = 86_400_000;

/// An event as the cloud takes it (EventRequest in cloud/api/sync_routes.py).
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
pub struct Event {
    pub counter_id: String,
    pub sequence: i64,
    pub event_id: String,
    pub kind: String,
    pub hlc: String,
    pub content: String,
}

/// What left the shelf with an event.
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
pub struct Movement {
    pub product_id: String,
    pub batch_id: String,
    pub quantity: i64,
    pub reference: String,
    pub occurred_at: String,
}

/// An event as the counters of one shop tell each other. `content` is only there for the shop server, which passes it on to the cloud.
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
pub struct LanEvent {
    pub counter_id: String,
    pub sequence: i64,
    pub event_id: String,
    pub kind: String,
    pub hlc: String,
    pub content: Option<String>,
    pub movements: Vec<Movement>,
}

/// What two counters send each other. `known`: counter -> its last event that the sender knows.
#[derive(Serialize, Deserialize, Clone, Debug)]
pub struct LanMessage {
    pub counter_id: String,
    pub hlc: String,
    pub known: BTreeMap<String, i64>,
    pub events: Vec<LanEvent>,
}

/// For the screen "This counter".
#[derive(Serialize, Debug)]
pub struct SyncState {
    pub counter_id: String,
    pub letter: Option<String>,
    /// Events of this counter that the cloud does not have yet.
    pub waiting: i64,
    pub cursor: Option<i64>,
    /// The cloud's time of the last answer.
    pub data_made_at: Option<String>,
    pub open_tasks: i64,
    pub needs_resume: bool,
}

fn now_ms() -> i64 {
    let since_1970 = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default();
    i64::try_from(since_1970.as_millis()).unwrap_or(0)
}

fn own_id(connection: &Connection) -> Result<String> {
    setting(connection, "counter_id")?.ok_or_else(|| error("not_set_up", "this counter has no ID"))
}

/// The last event of a counter that is known here: received as an event, or inside the cloud's stock.
fn last_known(connection: &Connection, counter_id: &str) -> Result<i64> {
    let query = "SELECT max(coalesce((SELECT max(sequence) FROM events WHERE counter_id = ?1), 0),
                            coalesce((SELECT seen FROM counters WHERE counter_id = ?1), 0))";
    Ok(connection.query_row(query, [counter_id], |row| row.get(0))?)
}

fn all_known(connection: &Connection) -> Result<BTreeMap<String, i64>> {
    let mut statement = connection.prepare_cached("SELECT counter_id FROM counters")?;
    let ids = statement.query_map([], |row| row.get(0))?.collect::<rusqlite::Result<Vec<String>>>()?;
    ids.into_iter().map(|id| last_known(connection, &id).map(|last| (id, last))).collect()
}

/// Remembers a clock that somebody else has sent, so that our next event is later than everything we have seen.
fn see_clock(change: &Transaction, clock: &str) -> Result<()> {
    if let Some(newest) = hlc::newest(setting(change, "hlc")?, clock, now_ms()) {
        keep_setting(change, "hlc", &newest)?;
    }
    Ok(())
}

/// The signed pass of the person who works here now (desktop/src/identity/offline_pass.ts). None: nobody has signed in.
pub(crate) fn current_pass(connection: &Connection, vault: &Vault) -> Result<Option<String>> {
    let Some(kept) = read_secret(connection, vault, "offline_pass")? else {
        return Ok(None);
    };
    let cached: Value = serde_json::from_str(&kept)?;
    Ok(cached["pass"].as_str().map(str::to_owned))
}

/// Financial year -> the last bill of this counter that the cloud or the shop server knows.
pub(crate) fn last_serials(connection: &Connection) -> Result<BTreeMap<String, i64>> {
    Ok(setting(connection, "last_serials")?.map(|text| serde_json::from_str(&text)).transpose()?.unwrap_or_default())
}

fn raise_serials(change: &Transaction, found: &BTreeMap<String, i64>) -> Result<()> {
    let mut serials = last_serials(change)?;
    for (year, serial) in found {
        let last = serials.entry(year.clone()).or_default();
        *last = (*last).max(*serial);
    }
    keep_setting(change, "last_serials", &serde_json::to_string(&serials)?)
}

/// Writes an event of this counter, inside the change that it tells about. So there is never a bill without its event.
///
/// Returns the counter's ID and the event's number.
pub(crate) fn add_event(change: &Transaction, vault: &Vault, kind: &str, content: &Value) -> Result<(String, i64)> {
    let (counter_id, event_id) = (own_id(change)?, new_id()?);
    let clock = hlc::next(setting(change, "hlc")?.as_deref(), now_ms(), &counter_id);
    keep_setting(change, "hlc", &clock)?;
    let sequence = last_known(change, &counter_id)? + 1;
    change.execute("INSERT OR IGNORE INTO counters (counter_id) VALUES (?1)", [&counter_id])?;
    let sealed = vault.seal(&purpose_of(&event_id), &content.to_string())?;
    change.execute("INSERT INTO events VALUES (?1, ?2, ?3, ?4, ?5, ?6)", params![counter_id, sequence, event_id, kind, clock, sealed])?;
    Ok((counter_id, sequence))
}

fn purpose_of(event_id: &str) -> String {
    format!("event {event_id}")
}

impl Store {
    /// Takes over the ID that the setup has registered in the cloud.
    pub fn set_counter_id(&self, counter_id: &str) -> Result<()> {
        self.set_setting("counter_id", counter_id)
    }

    /// Notes a changed or new customer. The cloud decides whose change was the last one (cloud/sync/contacts.py).
    ///
    /// `contact`: customer_id, name, phone, gstin, address, place, pin_code.
    pub fn edit_contact(&mut self, mut contact: Value) -> Result<()> {
        if !contact["customer_id"].is_string() || contact["name"].as_str().is_none_or(|name| name.trim().is_empty()) {
            return Err(error("incomplete", "a customer needs an ID and a name"));
        }
        let (change, vault) = self.change()?;
        contact["pass"] = current_pass(&change, vault)?.into();
        add_event(&change, vault, "contact.edited", &contact)?;
        change.commit()?;
        Ok(())
    }

    /// The next events for the cloud: those of this counter, and those that other counters have left here.
    ///
    /// Only events that follow each other without a gap. If one is missing, its own counter has it and will send it.
    pub fn outbox(&self) -> Result<Vec<Event>> {
        let own = own_id(self.connection())?;
        let query = "SELECT counter_id, sequence, event_id, kind, hlc, sealed, acknowledged FROM events JOIN counters USING (counter_id)
                     WHERE sequence > acknowledged AND sealed IS NOT NULL ORDER BY counter_id <> ?1, counter_id, sequence LIMIT ?2";
        let mut statement = self.connection().prepare_cached(query)?;
        let mut rows = statement.query(params![own, MAX_EVENTS as i64])?;
        let (mut found, mut size) = (Vec::<Event>::new(), 0);
        while let Some(row) = rows.next()? {
            let (counter_id, sequence, event_id): (String, i64, String) = (row.get(0)?, row.get(1)?, row.get(2)?);
            let before = match found.last() {
                Some(last) if last.counter_id == counter_id => last.sequence,
                _ => row.get(6)?,
            };
            if sequence != before + 1 {
                continue;
            }
            let content = self.vault().unseal(&purpose_of(&event_id), &row.get::<_, Vec<u8>>(5)?)?;
            size += content.len();
            if size > MAX_MESSAGE && !found.is_empty() {
                break;
            }
            found.push(Event { counter_id, sequence, event_id, kind: row.get(3)?, hlc: row.get(4)?, content });
        }
        Ok(found)
    }

    /// Notes how many events of each counter the cloud has. The number may also go down, after the cloud came back from a backup.
    pub fn acknowledge(&mut self, last: &BTreeMap<String, i64>) -> Result<()> {
        let (change, _) = self.change()?;
        for (counter_id, sequence) in last {
            let row = "INSERT INTO counters (counter_id, acknowledged) VALUES (?1, ?2)
                       ON CONFLICT (counter_id) DO UPDATE SET acknowledged = excluded.acknowledged";
            change.execute(row, params![counter_id, sequence])?;
        }
        change.commit()?;
        Ok(())
    }

    /// Writes the cloud's answer to "what has changed since `asked_from`?" (cloud/sync/changes.py). All or nothing.
    pub fn apply_changes(&mut self, json: &str, asked_from: Option<i64>) -> Result<()> {
        let data = DataFile::read(json)?;
        let cursor = self.setting("cursor")?;
        // An answer that was overtaken by another one does not fit any more.
        if !data.is_full && (asked_from.is_none() || cursor != asked_from.map(|number| number.to_string())) {
            return Err(error("outdated", "this answer belongs to an earlier question"));
        }
        self.write_answer(&data)
    }

    pub(crate) fn write_answer(&mut self, data: &DataFile) -> Result<()> {
        let (change, vault) = self.change()?;
        write_data(&change, data)?;
        for (counter_id, seen) in &data.seen {
            change.execute(
                "INSERT OR REPLACE INTO counters (counter_id, seen, acknowledged) VALUES (?1, ?2, ?2)",
                params![counter_id, seen],
            )?;
        }
        raise_serials(&change, &data.own_serials)?;
        keep_setting(&change, "shop", &data.shop.to_string())?;
        keep_setting(&change, "data_made_at", &data.made_at)?;
        keep_setting(&change, "open_tasks", &data.open_tasks.to_string())?;
        if let Some(cursor) = data.cursor {
            keep_setting(&change, "cursor", &cursor.to_string())?;
        }
        if let Some(clock) = &data.hlc {
            see_clock(&change, clock)?;
        }
        if let Some(key) = &data.lan_key {
            let row = "INSERT OR REPLACE INTO secrets (name, sealed) VALUES ('lan_key', ?1)";
            change.execute(row, [vault.seal("secret lan_key", key)?])?;
        }
        change.execute("DELETE FROM settings WHERE name = 'needs_resume'", [])?;
        forget_old_events(&change, &own_id(&change)?)?;
        change.commit()?;
        Ok(())
    }

    pub fn sync_state(&self) -> Result<SyncState> {
        let connection = self.connection();
        let counter_id = own_id(connection)?;
        let query = "SELECT count(*) FROM events WHERE counter_id = ?1 AND sealed IS NOT NULL
                       AND sequence > coalesce((SELECT acknowledged FROM counters WHERE counter_id = ?1), 0)";
        let number = |name: &str| -> Result<Option<i64>> { Ok(setting(connection, name)?.and_then(|text| text.parse().ok())) };
        Ok(SyncState {
            waiting: connection.query_row(query, [&counter_id], |row| row.get(0))?,
            counter_id,
            letter: setting(connection, "counter_letter")?,
            cursor: number("cursor")?,
            data_made_at: setting(connection, "data_made_at")?,
            open_tasks: number("open_tasks")?.unwrap_or(0),
            needs_resume: setting(connection, "needs_resume")?.is_some(),
        })
    }

    /// Counter -> its last event that is known here.
    pub fn known(&self) -> Result<BTreeMap<String, i64>> {
        all_known(self.connection())
    }

    /// Everything that another counter does not know yet. `their_known` comes from its last message.
    ///
    /// `with_content`: also the full events, so that the other one can bring them to the cloud. Only the shop server gets them.
    pub fn lan_message(&self, their_known: &BTreeMap<String, i64>, with_content: bool) -> Result<LanMessage> {
        let connection = self.connection();
        let mut events = Vec::new();
        for (counter_id, last) in all_known(connection)? {
            let theirs = their_known.get(&counter_id).copied().unwrap_or(0);
            if last > theirs {
                let room = MAX_LAN_EVENTS - i64::try_from(events.len()).unwrap_or(MAX_LAN_EVENTS);
                events.extend(self.events_after(&counter_id, theirs, room, with_content)?);
            }
        }
        Ok(LanMessage {
            counter_id: own_id(connection)?,
            hlc: setting(connection, "hlc")?.unwrap_or_default(),
            known: all_known(connection)?,
            events,
        })
    }

    fn events_after(&self, counter_id: &str, after: i64, most: i64, with_content: bool) -> Result<Vec<LanEvent>> {
        let query = "SELECT sequence, event_id, kind, hlc, sealed, sequence > coalesce(acknowledged, 0)
                     FROM events LEFT JOIN counters USING (counter_id)
                     WHERE counter_id = ?1 AND sequence > ?2 ORDER BY sequence LIMIT ?3";
        let mut statement = self.connection().prepare_cached(query)?;
        let mut rows = statement.query(params![counter_id, after, most])?;
        let (mut found, mut size) = (Vec::new(), 0);
        while size < MAX_LAN_CONTENT
            && let Some(row) = rows.next()?
        {
            let (sequence, event_id, sealed): (i64, String, Option<Vec<u8>>) = (row.get(0)?, row.get(1)?, row.get(4)?);
            let is_wanted = with_content && row.get::<_, bool>(5)?;
            let content = match sealed {
                Some(sealed) if is_wanted => Some(self.vault().unseal(&purpose_of(&event_id), &sealed)?),
                _ => None,
            };
            size += content.as_ref().map_or(0, String::len);
            let movements = self.movements_of(counter_id, sequence)?;
            let (kind, hlc) = (row.get(2)?, row.get(3)?);
            found.push(LanEvent { counter_id: counter_id.to_owned(), sequence, event_id, kind, hlc, content, movements });
        }
        Ok(found)
    }

    fn movements_of(&self, counter_id: &str, sequence: i64) -> Result<Vec<Movement>> {
        let query = "SELECT product_id, batch_id, quantity, reference, occurred_at FROM stock_movements
                     WHERE counter_id = ?1 AND sequence = ?2 ORDER BY movement_id";
        let mut statement = self.connection().prepare_cached(query)?;
        let found = statement.query_map(params![counter_id, sequence], |row| {
            Ok(Movement {
                product_id: row.get(0)?,
                batch_id: row.get(1)?,
                quantity: row.get(2)?,
                reference: row.get(3)?,
                occurred_at: row.get(4)?,
            })
        })?;
        Ok(found.collect::<rusqlite::Result<_>>()?)
    }

    /// Takes the events of another counter. Old ones are ignored; one that comes too early waits until the ones before it are here.
    ///
    /// Returns how many were new.
    pub fn take_lan_message(&mut self, message: &LanMessage) -> Result<usize> {
        let (change, vault) = self.change()?;
        let own = own_id(&change)?;
        see_clock(&change, &message.hlc)?;
        let mut taken = 0;
        for event in &message.events {
            if event.sequence != last_known(&change, &event.counter_id)? + 1 {
                continue;
            }
            take_event(&change, vault, event)?;
            // Only after a backup came back: the shop server still knows bills that we have lost. Their numbers are used up.
            if event.counter_id == own {
                raise_serials(&change, &serials_in(&event.movements))?;
            }
            taken += 1;
        }
        change.commit()?;
        Ok(taken)
    }

    /// All stock and all bills of this counter as texts. The cloud makes the same texts in cloud/sync/ledger_hash.py.
    pub fn ledger_lines(&self) -> Result<Vec<String>> {
        let query = "SELECT 'stock ' || batch_id || ' ' || units AS line FROM batch_stock WHERE units <> 0
                     UNION ALL SELECT 'bill ' || number || ' ' || payable_paise FROM bills ORDER BY line";
        let mut statement = self.connection().prepare(query)?;
        let lines = statement.query_map([], |row| row.get(0))?;
        Ok(lines.collect::<rusqlite::Result<_>>()?)
    }
}

fn take_event(change: &Transaction, vault: &Vault, event: &LanEvent) -> Result<()> {
    change.execute("INSERT OR IGNORE INTO counters (counter_id) VALUES (?1)", [&event.counter_id])?;
    let sealed = event.content.as_ref().map(|content| vault.seal(&purpose_of(&event.event_id), content)).transpose()?;
    change.execute(
        "INSERT INTO events VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
        params![event.counter_id, event.sequence, event.event_id, event.kind, event.hlc, sealed],
    )?;
    for movement in &event.movements {
        change.execute(
            "INSERT INTO stock_movements (counter_id, sequence, product_id, batch_id, movement_type, quantity, reference, occurred_at)
             VALUES (?1, ?2, ?3, ?4, 'sold', ?5, ?6, ?7)",
            params![
                event.counter_id,
                event.sequence,
                movement.product_id,
                movement.batch_id,
                movement.quantity,
                movement.reference,
                movement.occurred_at
            ],
        )?;
    }
    Ok(())
}

/// Reads year and serial out of bill numbers. Example: "K1A/2627/000124" -> {"2627": 124}.
fn serials_in(movements: &[Movement]) -> BTreeMap<String, i64> {
    let mut found = BTreeMap::new();
    for movement in movements {
        let mut parts = movement.reference.rsplit('/');
        if let (Some(serial), Some(year)) = (parts.next().and_then(|text| text.parse().ok()), parts.next()) {
            found.insert(year.to_owned(), serial);
        }
    }
    found
}

/// Removes what the cloud has had for a month: the encrypted contents, and the copies of other counters' sales. Own bills stay forever.
fn forget_old_events(change: &Transaction, own: &str) -> Result<()> {
    let limit = format!("{:013}", now_ms() - KEEP_SENT_DAYS * DAY_MS);
    let is_old = "hlc < ?1 AND sequence <= (SELECT min(seen, acknowledged) FROM counters WHERE counters.counter_id = events.counter_id)";
    change.execute(&format!("UPDATE events SET sealed = NULL WHERE sealed IS NOT NULL AND {is_old}"), [&limit])?;
    change.execute(
        &format!(
            "DELETE FROM stock_movements WHERE counter_id <> ?2 AND EXISTS (
                 SELECT 1 FROM events WHERE events.counter_id = stock_movements.counter_id
                 AND events.sequence = stock_movements.sequence AND {is_old})"
        ),
        [&limit, own],
    )?;
    change.execute(&format!("DELETE FROM events WHERE counter_id <> ?2 AND {is_old}"), [&limit, own])?;
    Ok(())
}
