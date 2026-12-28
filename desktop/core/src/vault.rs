//! Encrypts what belongs to patients: names, addresses and prescriptions.
//!
//! There is one random key, the data key. It is never written down as it is, only locked in two ways, in a small key file:
//!
//! ```text
//! data key --locked by Windows for this user of this computer--> opens by itself when the app starts
//!          --locked by the recovery code-----------------------> opens on a new computer, if this one breaks
//! ```
//!
//! The recovery code is shown once, when the counter is set up, and the owner keeps it on paper. Without the computer and without the paper
//! nobody can read the patients' data any more, also not medoRa. A stolen backup drive is therefore worthless.
//!
//! The method is XChaCha20-Poly1305: it hides the text and notices every change of it. Its random number is long enough (24 bytes) to be
//! chosen freshly every time without ever repeating.

use chacha20poly1305::aead::{Aead, Payload};
use chacha20poly1305::{KeyInit, XChaCha20Poly1305, XNonce};
use hmac::{Hmac, Mac};
use serde::{Deserialize, Serialize};
use sha2::Sha256;

use crate::device::Protector;
use crate::error::{Result, error};

pub(crate) const KEY_LENGTH: usize = 32;
const NONCE_LENGTH: usize = 24;
/// 25 signs with 5 bits each are 125 random bits: far too many to try out, even with all computers of the world.
const CODE_LENGTH: usize = 25;
/// No I, L, O and U, because they look like other signs or make words.
const CODE_SIGNS: &[u8; 32] = b"0123456789ABCDEFGHJKMNPQRSTVWXYZ";

/// The open vault. It lives only in memory.
pub struct Vault {
    data_key: [u8; KEY_LENGTH],
}

/// What is written into the key file. Both values are locked.
#[derive(Serialize, Deserialize, Clone)]
pub struct KeyFile {
    pub format: u32,
    /// Locked by the operating system. `None` in a backup, where it would be useless.
    pub device: Option<Vec<u8>>,
    /// Locked by the recovery code.
    pub recovery: Vec<u8>,
}

pub(crate) fn random_bytes<const LENGTH: usize>() -> Result<[u8; LENGTH]> {
    let mut bytes = [0; LENGTH];
    getrandom::fill(&mut bytes).map_err(|problem| error("random", problem.to_string()))?;
    Ok(bytes)
}

/// Makes a random ID in the usual form (UUID version 4), such as "3f2a91c0-55aa-4d10-9c3e-0f6b7a1c2d3e".
pub fn new_id() -> Result<String> {
    let mut bytes = random_bytes::<16>()?;
    bytes[6] = bytes[6] & 0x0f | 0x40; // these bits say "version 4"
    bytes[8] = bytes[8] & 0x3f | 0x80; // and these "in the usual order"
    let hex: String = bytes.iter().map(|byte| format!("{byte:02x}")).collect();
    Ok([&hex[..8], &hex[8..12], &hex[12..16], &hex[16..20], &hex[20..]].join("-"))
}

/// Locks a text with a key. `purpose` is not secret, but it must be the same when opening: a sealed name cannot be moved to another bill.
pub(crate) fn seal_with(key: &[u8; KEY_LENGTH], purpose: &str, plain: &[u8]) -> Result<Vec<u8>> {
    let nonce = random_bytes::<NONCE_LENGTH>()?;
    let sealed = XChaCha20Poly1305::new(key.into())
        .encrypt(XNonce::from_slice(&nonce), Payload { msg: plain, aad: purpose.as_bytes() })
        .map_err(|_| error("seal", "the text could not be encrypted"))?;
    Ok([nonce.as_slice(), &sealed].concat())
}

/// Opens what `seal_with` has locked. Fails if one bit was changed, or the key or the purpose is another one.
pub(crate) fn open_with(key: &[u8; KEY_LENGTH], purpose: &str, sealed: &[u8]) -> Result<Vec<u8>> {
    let refused = || error("wrong_key", "the key does not fit, or the data was changed");
    if sealed.len() < NONCE_LENGTH {
        return Err(refused());
    }
    let (nonce, text) = sealed.split_at(NONCE_LENGTH);
    XChaCha20Poly1305::new(key.into())
        .decrypt(XNonce::from_slice(nonce), Payload { msg: text, aad: purpose.as_bytes() })
        .map_err(|_| refused())
}

/// A keyed fingerprint. Without the key nobody can find out by trying whether a name is behind it.
fn keyed_hash(key: &[u8], text: &str) -> [u8; KEY_LENGTH] {
    let mut hasher = <Hmac<Sha256> as Mac>::new_from_slice(key).expect("HMAC takes keys of every length");
    hasher.update(text.as_bytes());
    hasher.finalize().into_bytes().into()
}

/// Makes a recovery code such as "7K3QX-0M2VB-9TPZA-HD4ES-6WRN1".
fn new_recovery_code() -> Result<String> {
    let numbers = random_bytes::<CODE_LENGTH>()?;
    // 256 is a multiple of 32, so every sign is equally likely.
    let signs: Vec<char> = numbers.iter().map(|number| CODE_SIGNS[usize::from(number % 32)] as char).collect();
    let groups: Vec<String> = signs.chunks(5).map(|group| group.iter().collect()).collect();
    Ok(groups.join("-"))
}

/// Turns a typed code into a key. Small letters, spaces and dashes do not matter; O is read as 0, I and L as 1.
fn key_from_code(typed: &str) -> Result<[u8; KEY_LENGTH]> {
    let code: String = typed
        .to_uppercase()
        .chars()
        .filter(|sign| !sign.is_whitespace() && *sign != '-')
        .map(|sign| match sign {
            'O' => '0',
            'I' | 'L' => '1',
            other => other,
        })
        .collect();
    if code.len() != CODE_LENGTH || !code.bytes().all(|sign| CODE_SIGNS.contains(&sign)) {
        return Err(error("recovery_code", "a recovery code has 25 letters and digits"));
    }
    // One step is enough here. Slow methods such as Argon2 protect short passwords that people invent; this code is random and long.
    Ok(keyed_hash(b"medora recovery code 1", &code))
}

impl Vault {
    /// Makes a new vault for a new counter.
    ///
    /// Returns the open vault, the content of the key file, and the recovery code. The code is not stored anywhere: show it once.
    pub fn create(protector: &dyn Protector) -> Result<(Vault, KeyFile, String)> {
        let vault = Vault { data_key: random_bytes()? };
        let code = new_recovery_code()?;
        let file = KeyFile {
            format: 1,
            device: Some(protector.protect(&vault.data_key)?),
            recovery: seal_with(&key_from_code(&code)?, "recovery", &vault.data_key)?,
        };
        Ok((vault, file, code))
    }

    fn from_bytes(bytes: &[u8]) -> Result<Vault> {
        let data_key = bytes.try_into().map_err(|_| error("wrong_key", "the key has a wrong length"))?;
        Ok(Vault { data_key })
    }

    /// Opens the vault on the computer where it was made.
    pub fn open(file: &KeyFile, protector: &dyn Protector) -> Result<Vault> {
        let locked = file.device.as_ref().ok_or_else(|| error("needs_recovery_code", "this key file is from another computer"))?;
        Vault::from_bytes(&protector.unprotect(locked)?)
    }

    /// Opens the vault on a new computer with the recovery code, and locks it for this computer. Returns the new key file as well.
    pub fn recover(file: &KeyFile, code: &str, protector: &dyn Protector) -> Result<(Vault, KeyFile)> {
        let key = key_from_code(code)?;
        let opened = open_with(&key, "recovery", &file.recovery)
            .map_err(|_| error("recovery_code", "this recovery code does not belong to this backup"))?;
        let vault = Vault::from_bytes(&opened)?;
        let device = Some(protector.protect(&vault.data_key)?);
        Ok((vault, KeyFile { device, ..file.clone() }))
    }

    /// Encrypts a text. `purpose` says where it belongs, such as "prescription of bill 5f0c...".
    pub fn seal(&self, purpose: &str, plain: &str) -> Result<Vec<u8>> {
        seal_with(&self.data_key, purpose, plain.as_bytes())
    }

    /// Decrypts a text again. The purpose must be the same.
    pub fn unseal(&self, purpose: &str, sealed: &[u8]) -> Result<String> {
        let plain = open_with(&self.data_key, purpose, sealed)?;
        String::from_utf8(plain).map_err(|_| error("wrong_key", "the decrypted text is no text"))
    }

    /// A fingerprint with which the same patient or prescription is found again without storing the name. `kind` keeps the two apart.
    pub fn fingerprint(&self, kind: &str, text: &str) -> String {
        let key = keyed_hash(&self.data_key, kind);
        keyed_hash(&key, text).iter().map(|byte| format!("{byte:02x}")).collect()
    }
}
