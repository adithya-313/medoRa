//! What only works on Windows. On other systems this file is empty; CI runs it on a real Windows.
#![cfg(windows)]

use medora_core::device::{Protector, SystemProtector};
use medora_core::printer::{Printer, print};
use medora_core::vault::Vault;

#[test]
fn windows_locks_the_key_and_opens_it_again() {
    let locked = SystemProtector.protect(b"the data key").expect("locked");
    assert!(!locked.windows(12).any(|part| part == b"the data key"));
    assert_eq!(SystemProtector.unprotect(&locked).expect("opened"), b"the data key");
    let mut changed = locked.clone();
    *changed.last_mut().expect("not empty") ^= 1;
    assert_eq!(SystemProtector.unprotect(&changed).expect_err("refused").code, "device_key");

    let (vault, key_file, _) = Vault::create(&SystemProtector).expect("a vault");
    let sealed = vault.seal("test", "Ravi").expect("sealed");
    let again = Vault::open(&key_file, &SystemProtector).expect("opens by itself");
    assert_eq!(again.unseal("test", &sealed).expect("the same key"), "Ravi");
}

#[test]
fn a_printer_that_is_not_installed_is_reported() {
    let printer = Printer::Installed { name: "no such printer in this shop".into() };
    assert_eq!(print(&printer, b"x").expect_err("refused").code, "printer_offline");
}
