//! Sends bytes to a receipt printer. What the bytes mean is decided in desktop/src/hardware/escpos.ts.
//!
//! Two ways: through a printer that is installed in Windows (USB), or directly over the shop's network (port 9100, which receipt printers use).

use std::io::Write;
use std::net::{IpAddr, SocketAddr, TcpStream};
use std::time::Duration;

use serde::{Deserialize, Serialize};

use crate::error::{Result, error};

const PRINTER_PORT: u16 = 9100;
const PATIENCE: Duration = Duration::from_secs(3);
/// A long receipt has about 5 KB; a picture for the full width and one metre of paper about 600 KB.
const MAX_BYTES: usize = 2_000_000;

#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Printer {
    /// Name as in the Windows settings.
    Installed { name: String },
    /// Address in the shop's own network, such as 192.168.1.50.
    Network { address: IpAddr },
}

/// True for addresses inside a shop. A bill must never be sent to a computer somewhere on the internet because of a wrong setting.
fn is_in_the_shop(address: &IpAddr) -> bool {
    match address {
        IpAddr::V4(old) => old.is_private() || old.is_loopback() || old.is_link_local(),
        IpAddr::V6(new) => new.is_unique_local() || new.is_loopback() || new.is_unicast_link_local(),
    }
}

/// Prints bytes. Returns when the printer, or the queue of Windows, has taken them all.
pub fn print(printer: &Printer, bytes: &[u8]) -> Result<()> {
    if bytes.is_empty() || bytes.len() > MAX_BYTES {
        return Err(error("print", "nothing to print, or far too much"));
    }
    match printer {
        Printer::Network { address } if is_in_the_shop(address) => send(SocketAddr::new(*address, PRINTER_PORT), bytes),
        Printer::Network { .. } => Err(error("printer_address", "this address is not in the shop's own network")),
        Printer::Installed { name } => print_installed(name, bytes),
    }
}

/// Sends bytes to an address. Public for the test, which plays the printer.
pub fn send(address: SocketAddr, bytes: &[u8]) -> Result<()> {
    let offline = |problem: std::io::Error| error("printer_offline", format!("the printer does not answer: {problem}"));
    let mut line = TcpStream::connect_timeout(&address, PATIENCE).map_err(offline)?;
    line.set_write_timeout(Some(PATIENCE)).map_err(offline)?;
    line.write_all(bytes).map_err(offline)?;
    line.flush().map_err(offline)
}

/// Hands the bytes to the printer queue of Windows as "RAW", which means: do not change anything.
#[cfg(windows)]
fn print_installed(name: &str, bytes: &[u8]) -> Result<()> {
    use windows::Win32::Graphics::Printing::{
        ClosePrinter, DOC_INFO_1W, EndDocPrinter, OpenPrinterW, PRINTER_HANDLE, StartDocPrinterW, WritePrinter,
    };
    use windows::core::{HSTRING, PWSTR};

    let failed = |step: &str| error("printer_offline", format!("{step}: {}", windows::core::Error::from_thread()));
    let mut kind: Vec<u16> = "RAW\0".encode_utf16().collect();
    let mut title: Vec<u16> = "medoRa\0".encode_utf16().collect();
    let mut printer = PRINTER_HANDLE::default();
    let length = u32::try_from(bytes.len()).map_err(|_| error("print", "too long"))?;
    // SAFETY: all texts end with 0 and live until the end of the block. The printer is closed on every way out.
    unsafe {
        OpenPrinterW(&HSTRING::from(name), &mut printer, None).map_err(|_| failed("the printer cannot be opened"))?;
        let document = DOC_INFO_1W { pDocName: PWSTR(title.as_mut_ptr()), pOutputFile: PWSTR::null(), pDatatype: PWSTR(kind.as_mut_ptr()) };
        let mut written = 0;
        let result = if StartDocPrinterW(printer, 1, &document) == 0 {
            Err(failed("the document cannot be started"))
        } else if !WritePrinter(printer, bytes.as_ptr().cast(), length, &mut written).as_bool() || written != length {
            Err(failed("the printer has not taken everything"))
        } else if !EndDocPrinter(printer).as_bool() {
            Err(failed("the document cannot be finished"))
        } else {
            Ok(())
        };
        let _ = ClosePrinter(printer);
        result
    }
}

#[cfg(not(windows))]
fn print_installed(_: &str, _: &[u8]) -> Result<()> {
    Err(error("print", "installed printers are only supported on Windows"))
}
