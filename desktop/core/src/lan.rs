//! Carries the events between the computers of one shop, without internet.
//!
//! One computer is the shop server: it listens. The others call it every few seconds and after every bill:
//!
//! ```text
//! counter: "I know A up to 7, B up to 3. Here are my events 8 and 9."
//! server:  "I know A up to 9, B up to 5. Here are B's events 4 and 5."
//! ```
//!
//! If the server does not answer, a counter goes on alone. Later both sides compare what they know, and only what is missing is sent.
//!
//! Every message is encrypted with a key that all counters of the shop have got from the cloud (shop_secrets). A guest in the shop's WiFi can
//! neither read it nor invent one. Each answer is tied to its question, so an old recorded answer cannot be used again.
//!
//! On the line: 4 bytes with the length, 16 random bytes that name the question, and the encrypted message.

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream, ToSocketAddrs, UdpSocket};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use serde::{Deserialize, Serialize};

use crate::error::{Result, error};
use crate::store::Store;
use crate::sync::LanMessage;
use crate::vault::{KEY_LENGTH, open_with, random_bytes, seal_with};

pub const LAN_PORT: u16 = 43111;
/// In the same building an answer needs milliseconds. Longer means that the server is off.
const CONNECT_PATIENCE: Duration = Duration::from_secs(1);
const TALK_PATIENCE: Duration = Duration::from_secs(5);
const NAME_LENGTH: usize = 16;
const MAX_LENGTH: usize = 10_000_000;
/// A shop has a handful of counters. More callers at once are no counters.
const MAX_CALLERS: usize = 32;
/// 300 events each: enough for a month alone. The rest would follow with the next call.
const MAX_ROUNDS: usize = 50;

/// This computer's part in the shop's network, chosen on the screen "This counter".
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq, Default)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Lan {
    /// The only counter, or every counter has its own way to the cloud.
    #[default]
    Alone,
    /// The others call this computer.
    Server,
    /// This computer calls the shop server.
    Client { address: String },
}

impl Lan {
    pub fn read(store: &Store) -> Result<Lan> {
        Ok(store.setting("lan")?.map(|text| serde_json::from_str(&text)).transpose()?.unwrap_or_default())
    }

    /// Keeps the choice. An address that cannot be understood is refused at once.
    pub fn keep(&self, store: &Store) -> Result<()> {
        if let Lan::Client { address } = self {
            find(address)?;
        }
        store.set_setting("lan", &serde_json::to_string(self)?)
    }
}

type Name = [u8; NAME_LENGTH];
type Key = [u8; KEY_LENGTH];

/// The key that the cloud has given to all counters of this shop.
fn shop_key(store: &Store) -> Result<Key> {
    let text = store.secret("lan_key")?.ok_or_else(|| error("not_connected", "this counter has no key of the shop yet"))?;
    let wrong = || error("wrong_key", "the shop's key is damaged");
    if text.len() != 2 * KEY_LENGTH || !text.is_ascii() {
        return Err(wrong());
    }
    let mut key = [0; KEY_LENGTH];
    for (index, byte) in key.iter_mut().enumerate() {
        // Two letters are one byte: "3f" -> 63.
        *byte = u8::from_str_radix(&text[index * 2..index * 2 + 2], 16).map_err(|_| wrong())?;
    }
    Ok(key)
}

/// The purpose of a message. A question cannot be sent back as an answer, and an answer only fits its own question.
fn purpose(direction: &str, name: &Name) -> String {
    let name: String = name.iter().map(|byte| format!("{byte:02x}")).collect();
    format!("medora lan {direction} {name}")
}

fn write_message(line: &mut impl Write, key: &Key, direction: &str, name: &Name, message: &LanMessage) -> Result<()> {
    let sealed = seal_with(key, &purpose(direction, name), &serde_json::to_vec(message)?)?;
    let length = u32::try_from(NAME_LENGTH + sealed.len()).map_err(|_| error("lan", "the message is too long"))?;
    line.write_all(&[&length.to_be_bytes(), name.as_slice(), &sealed].concat())?;
    line.flush()?;
    Ok(())
}

fn read_message(line: &mut impl Read, key: &Key, direction: &str) -> Result<(Name, LanMessage)> {
    let mut length = [0; 4];
    line.read_exact(&mut length)?;
    let length = u32::from_be_bytes(length) as usize;
    if !(NAME_LENGTH..=MAX_LENGTH).contains(&length) {
        return Err(error("lan", "this is no message of a counter"));
    }
    let mut name = [0; NAME_LENGTH];
    line.read_exact(&mut name)?;
    // "take" reads only what is announced, and memory grows only with what really arrives.
    let mut sealed = Vec::new();
    line.take((length - NAME_LENGTH) as u64).read_to_end(&mut sealed)?;
    let plain = open_with(key, &purpose(direction, &name), &sealed)?;
    Ok((name, serde_json::from_slice(&plain)?))
}

fn prepare(line: &TcpStream) -> Result<()> {
    line.set_nonblocking(false)?;
    line.set_read_timeout(Some(TALK_PATIENCE))?;
    line.set_write_timeout(Some(TALK_PATIENCE))?;
    line.set_nodelay(true)?;
    Ok(())
}

/// The shop server's side of one call: takes what the counter has sent and answers with what it does not know.
fn answer(mut line: TcpStream, store: &Mutex<Store>) -> Result<()> {
    prepare(&line)?;
    let lock = || store.lock().unwrap_or_else(PoisonError::into_inner);
    let key = shop_key(&lock())?;
    let (name, question) = read_message(&mut line, &key, "question")?;
    let answer = {
        let mut store = lock();
        store.take_lan_message(&question)?;
        store.lan_message(&question.known, false)?
    };
    write_message(&mut line, &key, "answer", &name, &answer)
}

/// Opens the door of the shop server. Example: `listen("0.0.0.0:43111")`; "0.0.0.0" means: reachable from the shop's network.
pub fn listen(address: &str) -> Result<TcpListener> {
    TcpListener::bind(address).map_err(|problem| error("lan_busy", format!("another program uses {address}: {problem}")))
}

/// Answers the counters as long as `is_wanted` says so. Runs in its own thread.
pub fn serve(listener: &TcpListener, store: &Arc<Mutex<Store>>, is_wanted: impl Fn() -> bool) -> Result<()> {
    listener.set_nonblocking(true)?;
    let callers = Arc::new(AtomicUsize::new(0));
    while is_wanted() {
        let Ok((line, _)) = listener.accept() else {
            std::thread::sleep(Duration::from_millis(20)); // nobody has called yet
            continue;
        };
        if callers.fetch_add(1, Ordering::SeqCst) >= MAX_CALLERS {
            callers.fetch_sub(1, Ordering::SeqCst);
            continue; // The line is closed, and the counter tries again later.
        }
        let (store, callers) = (Arc::clone(store), Arc::clone(&callers));
        std::thread::spawn(move || {
            // A stranger or a broken line is the caller's problem. The counter calls again.
            let _ = answer(line, &store);
            callers.fetch_sub(1, Ordering::SeqCst);
        });
    }
    Ok(())
}

fn find(address: &str) -> Result<SocketAddr> {
    let with_port = if address.contains(':') { address.to_owned() } else { format!("{address}:{LAN_PORT}") };
    let wrong = || error("lan_address", "the address must look like 192.168.1.10");
    with_port.to_socket_addrs().map_err(|_| wrong())?.next().ok_or_else(wrong)
}

fn ask(address: SocketAddr, key: &Key, question: &LanMessage) -> Result<LanMessage> {
    let unreachable = |problem: std::io::Error| error("lan_unreachable", format!("the shop server does not answer: {problem}"));
    let mut line = TcpStream::connect_timeout(&address, CONNECT_PATIENCE).map_err(unreachable)?;
    prepare(&line)?;
    let name = random_bytes()?;
    write_message(&mut line, key, "question", &name, question)?;
    let (answered, answer) = read_message(&mut line, key, "answer")?;
    if answered != name {
        return Err(error("lan", "this answer belongs to another question"));
    }
    Ok(answer)
}

/// A counter's side: compares everything with the shop server until both know the same.
///
/// The store is only locked while something is read or written, never while waiting for the line. Returns how many events were new here.
pub fn exchange(address: &str, store: &Mutex<Store>) -> Result<usize> {
    let lock = || store.lock().unwrap_or_else(PoisonError::into_inner);
    let (address, key) = (find(address)?, shop_key(&lock())?);
    // The first question sends no events. Its answer says what the server knows.
    let mut question = {
        let store = lock();
        let everything = store.known()?;
        store.lan_message(&everything, true)?
    };
    let (mut taken, mut server_known) = (0, None);
    for _ in 0..MAX_ROUNDS {
        let answer = ask(address, &key, &question)?;
        let mut store = lock();
        let new = store.take_lan_message(&answer)?;
        taken += new;
        question = store.lan_message(&answer.known, true)?;
        // Finished: nobody has anything new. Or nothing moves, for example because an event in between is missing on both sides.
        let stands_still = new == 0 && server_known.as_ref() == Some(&answer.known);
        if (question.events.is_empty() && answer.events.is_empty()) || stands_still {
            break;
        }
        server_known = Some(answer.known);
    }
    Ok(taken)
}

/// The address of this computer in the shop's network, to be typed in at the other counters. None: there is no network.
pub fn own_address() -> Option<String> {
    // Nothing is sent. The system only chooses which of its addresses it would use for a way out of the building.
    let socket = UdpSocket::bind("0.0.0.0:0").ok()?;
    socket.connect("192.0.2.1:9").ok()?;
    Some(socket.local_addr().ok()?.ip().to_string())
}
