//! Copies the database to a second drive, for example a USB stick, and brings it back on a new computer.
//!
//! A backup is a folder entry of two files:
//!
//! ```text
//! medora-20261228-183000.db    the database; patients' data in it is encrypted
//! medora-20261228-183000.key   the key, locked by the recovery code on the owner's paper
//! ```
//!
//! A backup counts only after it has been read again and checked. Only then are the oldest ones deleted, and only files with these names.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::Duration;

use rusqlite::{Connection, OpenFlags, backup::Backup};
use serde::Serialize;

use crate::device::Protector;
use crate::error::{Result, error};
use crate::store::Store;
use crate::vault::{KeyFile, Vault};

/// Backups that are kept. With one a day: two weeks.
pub const KEPT: usize = 14;

#[derive(Serialize, Debug)]
pub struct BackupReport {
    pub database: PathBuf,
    pub bills: i64,
    /// Old backups that were deleted.
    pub removed: usize,
}

/// Looks into a database file: is it undamaged, and how many bills are in it?
fn check_file(path: &Path) -> Result<i64> {
    let copy = Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY)?;
    let answer: String = copy.query_row("PRAGMA integrity_check", [], |row| row.get(0))?;
    if answer != "ok" {
        return Err(error("damaged_backup", format!("the copy is damaged: {answer}")));
    }
    Ok(copy.query_row("SELECT count(*) FROM bills", [], |row| row.get(0))?)
}

/// "medora-20261228-183000.db" is ours; "medora-photos.db" is not and is never touched.
fn is_backup_name(name: &str) -> bool {
    let Some(stamp) = name.strip_prefix("medora-").and_then(|rest| rest.strip_suffix(".db")) else {
        return false;
    };
    stamp.len() == 15 && stamp.bytes().enumerate().all(|(place, sign)| if place == 8 { sign == b'-' } else { sign.is_ascii_digit() })
}

/// All backups in a folder, oldest first. The names contain the time, so alphabetical order is the order in time.
pub fn list(folder: &Path) -> Result<Vec<PathBuf>> {
    let mut found = Vec::new();
    for entry in fs::read_dir(folder)? {
        let path = entry?.path();
        if path.file_name().and_then(|name| name.to_str()).is_some_and(is_backup_name) {
            found.push(path);
        }
    }
    found.sort();
    Ok(found)
}

/// Makes a backup while the app goes on working.
///
/// `stamp` is the time in the name, such as "20261228-183000".
pub fn create(store: &Store, key_file: &KeyFile, folder: &Path, stamp: &str) -> Result<BackupReport> {
    let name = format!("medora-{stamp}.db");
    if !is_backup_name(&name) {
        return Err(error("wrong_time", format!("{stamp} is no time stamp")));
    }
    let (database, unfinished) = (folder.join(&name), folder.join(format!("{name}.unfinished")));
    // Remains of a backup that was interrupted, for example because the stick was pulled out.
    if unfinished.exists() {
        fs::remove_file(&unfinished)?;
    }
    let copied = copy_and_check(store, &unfinished);
    let Ok(bills) = copied else {
        let _ = fs::remove_file(&unfinished); // The first problem is the one to report, whether or not this works.
        return Err(copied.expect_err("checked in the line above"));
    };
    // The key first: a database without its key would be worthless, and a key without database harms nobody.
    let key = KeyFile { device: None, ..key_file.clone() };
    fs::write(database.with_extension("key"), serde_json::to_vec(&key)?)?;
    fs::rename(&unfinished, &database)?;

    let backups = list(folder)?;
    let too_many = backups.len().saturating_sub(KEPT);
    for old in &backups[..too_many] {
        fs::remove_file(old)?;
        let _ = fs::remove_file(old.with_extension("key")); // A missing key file is no reason to stop.
    }
    Ok(BackupReport { database, bills, removed: too_many })
}

fn copy_and_check(store: &Store, target: &Path) -> Result<i64> {
    {
        let mut copy = Connection::open(target)?;
        // 1,000 pages at a time, with a short pause, so that a bill never waits for the backup.
        Backup::new(store.connection(), &mut copy)?.run_to_completion(1_000, Duration::from_millis(2), None)?;
        // One plain file, without the second file for new rows.
        copy.execute_batch("PRAGMA journal_mode = DELETE")?;
    }
    fs::File::options().write(true).open(target)?.sync_all()?; // Wait until the stick has everything.
    check_file(target)
}

/// Brings a backup back on a new computer. An existing database is never overwritten.
///
/// Returns the opened store and the new key file, which the caller stores.
pub fn restore(backup: &Path, code: &str, target: &Path, protector: &dyn Protector) -> Result<(Store, KeyFile)> {
    if target.exists() {
        return Err(error("already_there", "this computer already has a database; move it away first"));
    }
    let locked: KeyFile = serde_json::from_slice(&fs::read(backup.with_extension("key"))?)?;
    let (vault, key_file) = Vault::recover(&locked, code, protector)?;
    check_file(backup)?;
    fs::copy(backup, target)?;
    let store = Store::open(target, vault)?;
    // Bills that were made after the backup are missing here, but their numbers are used up. sync.rs asks the cloud before anything is sold.
    store.set_setting("needs_resume", "yes")?;
    Ok((store, key_file))
}
