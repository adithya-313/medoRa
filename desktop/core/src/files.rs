//! Saves exported files, such as a register for Excel.

use std::fs::OpenOptions;
use std::io::Write;
use std::path::{Path, PathBuf};

use crate::error::{Result, error};

/// Saves a text under a new name. "h1.csv" becomes "h1 (2).csv" if there is one already. Returns where the file is.
///
/// The name comes from the screen, so it is checked: no folders in it, and only .csv files.
pub fn save_new(folder: &Path, name: &str, text: &str) -> Result<PathBuf> {
    let is_simple = name.chars().all(|sign| sign.is_ascii_alphanumeric() || "-_.".contains(sign));
    let base = name.strip_suffix(".csv").filter(|base| is_simple && !base.is_empty() && !base.starts_with('.'));
    let base = base.ok_or_else(|| error("file_name", "the name may only have letters, digits and - _ and must end with .csv"))?;
    for number in 1..1_000 {
        let path = folder.join(if number == 1 { name.to_owned() } else { format!("{base} ({number}).csv") });
        // create_new refuses an existing file. Looking first and writing then could still overwrite one.
        match OpenOptions::new().write(true).create_new(true).open(&path) {
            Ok(mut file) => {
                file.write_all(text.as_bytes())?;
                return Ok(path);
            }
            Err(problem) if problem.kind() == std::io::ErrorKind::AlreadyExists => {}
            Err(problem) => return Err(problem.into()),
        }
    }
    Err(error("file_name", "there are already a thousand files with this name"))
}
