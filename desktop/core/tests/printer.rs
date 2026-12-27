//! Printing over the network, with a pretended printer.

use std::io::Read;
use std::net::TcpListener;

use medora_core::printer::{Printer, print, send};

#[test]
fn the_printer_gets_exactly_the_bytes() {
    let printer = TcpListener::bind("127.0.0.1:0").expect("a free port");
    let address = printer.local_addr().expect("its address");
    let receipt: Vec<u8> = (0..=255).cycle().take(100_000).collect();
    let received = std::thread::spawn(move || {
        let mut bytes = Vec::new();
        printer.accept().expect("a connection").0.read_to_end(&mut bytes).expect("all bytes");
        bytes
    });
    send(address, &receipt).expect("sent");
    assert_eq!(received.join().expect("finished"), receipt);
}

#[test]
fn a_bill_never_leaves_the_shop() {
    let outside = Printer::Network { address: "8.8.8.8".parse().expect("an address") };
    assert_eq!(print(&outside, b"x").expect_err("refused").code, "printer_address");
    let nothing_there = Printer::Network { address: "127.0.0.1".parse().expect("an address") };
    assert_eq!(print(&nothing_there, b"x").expect_err("nobody answers").code, "printer_offline");
    assert_eq!(print(&nothing_there, b"").expect_err("empty").code, "print");
}

#[test]
fn settings_are_readable() {
    let text = r#"{"kind":"network","address":"192.168.1.50"}"#;
    let printer: Printer = serde_json::from_str(text).expect("a printer");
    assert_eq!(serde_json::to_string(&printer).expect("JSON"), text);
}
