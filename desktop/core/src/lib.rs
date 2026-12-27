//! The core of the counter app: everything that touches the disk, the printer or a secret.
//!
//! What may be sold, and for how much, is decided in TypeScript (desktop/src/counter), the same way as in the cloud. This program stores
//! the result, and it refuses a bill that cannot be right: more units than there are, wrong sums, a blocked rule, a missing prescription.
//!
//! | file         | what it does                                                        |
//! |--------------|---------------------------------------------------------------------|
//! | `store.rs`   | the local database: products, stock, search, bills                  |
//! | `sync.rs`    | what the cloud and the other counters get to know, and tell us      |
//! | `lan.rs`     | carries that between the computers of one shop                      |
//! | `hlc.rs`     | a time that never runs backwards                                    |
//! | `bill.rs`    | the checks before a bill is stored                                  |
//! | `vault.rs`   | encrypts what belongs to patients                                   |
//! | `device.rs`  | keeps the key safe on this computer (Windows)                       |
//! | `backup.rs`  | copies the database to a second drive, and back                     |
//! | `printer.rs` | sends bytes to a receipt printer                                    |
//! | `files.rs`   | saves an exported file without overwriting another one              |
//! | `cloud.rs`   | talks to medoRa's server, and to nobody else                        |
//!
//! Read next: `store.rs`.

pub mod backup;
pub mod bill;
pub mod cloud;
pub mod device;
pub mod error;
pub mod files;
pub mod hlc;
pub mod lan;
pub mod printer;
pub mod store;
pub mod sync;
pub mod vault;
