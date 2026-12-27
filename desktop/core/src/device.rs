//! Keeps the key safe on this computer with the help of the operating system.
//!
//! Windows can lock a few bytes so that only the same Windows user on the same computer can open them again (Data Protection API,
//! CryptProtectData). A copy of the files on another computer cannot be opened. What this does not stop: a program that runs as the same
//! Windows user. The shop's computer needs its own password and its updates.

use crate::error::Result;

/// Something that can lock and unlock a few bytes for this computer. Tests use their own.
pub trait Protector {
    fn protect(&self, secret: &[u8]) -> Result<Vec<u8>>;
    fn unprotect(&self, locked: &[u8]) -> Result<Vec<u8>>;
}

/// The protection of the operating system.
pub struct SystemProtector;

#[cfg(windows)]
impl Protector for SystemProtector {
    fn protect(&self, secret: &[u8]) -> Result<Vec<u8>> {
        use windows::Win32::Security::Cryptography::{CRYPTPROTECT_UI_FORBIDDEN, CryptProtectData};
        windows_call(secret, |input, output| {
            // SAFETY: both pointers are valid during the call; Windows fills `output`, and `windows_call` frees it.
            unsafe { CryptProtectData(input, None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, output) }
        })
    }

    fn unprotect(&self, locked: &[u8]) -> Result<Vec<u8>> {
        use windows::Win32::Security::Cryptography::{CRYPTPROTECT_UI_FORBIDDEN, CryptUnprotectData};
        windows_call(locked, |input, output| {
            // SAFETY: as in protect.
            unsafe { CryptUnprotectData(input, None, None, None, None, CRYPTPROTECT_UI_FORBIDDEN, output) }
        })
    }
}

/// Hands bytes to one of the two Windows functions and copies the answer.
#[cfg(windows)]
fn windows_call(
    bytes: &[u8],
    call: impl FnOnce(
        *const windows::Win32::Security::Cryptography::CRYPT_INTEGER_BLOB,
        *mut windows::Win32::Security::Cryptography::CRYPT_INTEGER_BLOB,
    ) -> windows::core::Result<()>,
) -> Result<Vec<u8>> {
    use crate::error::error;
    use windows::Win32::Foundation::{HLOCAL, LocalFree};
    use windows::Win32::Security::Cryptography::CRYPT_INTEGER_BLOB;

    let mut copy = bytes.to_vec();
    let length = u32::try_from(copy.len()).map_err(|_| error("device_key", "too long"))?;
    let input = CRYPT_INTEGER_BLOB { cbData: length, pbData: copy.as_mut_ptr() };
    let mut output = CRYPT_INTEGER_BLOB::default();
    call(&input, &mut output).map_err(|problem| error("device_key", format!("Windows cannot open the key on this computer: {problem}")))?;
    // SAFETY: Windows has allocated cbData bytes at pbData. They are copied first and freed afterwards, once.
    unsafe {
        let answer = std::slice::from_raw_parts(output.pbData, output.cbData as usize).to_vec();
        LocalFree(Some(HLOCAL(output.pbData.cast())));
        Ok(answer)
    }
}

#[cfg(not(windows))]
impl Protector for SystemProtector {
    fn protect(&self, _: &[u8]) -> Result<Vec<u8>> {
        Err(crate::error::error("device_key", "the counter app only protects its key on Windows"))
    }

    fn unprotect(&self, _: &[u8]) -> Result<Vec<u8>> {
        Err(crate::error::error("device_key", "the counter app only protects its key on Windows"))
    }
}
