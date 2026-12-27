//! The app only talks to its own server, and receives the answer of the login page. Small pretended servers stand for both.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::time::Duration;

use medora_core::cloud::{Addresses, Request, check_address, find_addresses, request, sign_in, wait_for_answer};

/// Reads one whole request. Its beginning and its content can arrive one after the other, so one single read is not always enough.
fn read_question(caller: &mut TcpStream) -> String {
    let mut text = String::new();
    let mut bytes = [0; 4096];
    loop {
        let length = caller.read(&mut bytes).expect("a question");
        text.push_str(&String::from_utf8_lossy(&bytes[..length]));
        let Some((head, content)) = text.split_once("\r\n\r\n") else {
            assert!(length > 0, "the caller stopped in the middle");
            continue;
        };
        let expected = head.lines().find_map(|line| line.to_lowercase().strip_prefix("content-length:")?.trim().parse().ok());
        if length == 0 || content.len() >= expected.unwrap_or(0) {
            return text;
        }
    }
}

/// A server that gives the same answer to every call and remembers what it was asked. Returns its address.
fn server(answer: impl Fn(&str) -> String + Send + 'static) -> (String, std::sync::mpsc::Receiver<String>) {
    let listener = TcpListener::bind("127.0.0.1:0").expect("a port");
    let address = format!("http://{}", listener.local_addr().expect("an address"));
    let (asked, questions) = std::sync::mpsc::channel();
    let own = address.clone();
    std::thread::spawn(move || {
        for caller in listener.incoming() {
            let mut caller = caller.expect("a caller");
            let _ = asked.send(read_question(&mut caller));
            caller.write_all(answer(&own).as_bytes()).expect("answered");
        }
    });
    (address, questions)
}

fn page(status: &str, body: &str) -> String {
    format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len())
}

fn ask(url: String) -> Request {
    Request { method: "POST".into(), url, headers: vec![("X-Test".into(), "yes".into())], body: Some("{\"a\":1}".into()) }
}

#[test]
fn only_encrypted_addresses_are_accepted() {
    for good in
        ["https://api.medora.in", " https://api.medora.in/ ", "https://medora.in/api", "http://127.0.0.1:8000", "http://localhost:8000"]
    {
        check_address(good).expect(good);
    }
    for bad in ["http://api.medora.in", "medora.in", "", "ftp://x", "https://", "https://me:secret@medora.in", "https://medora.in?x=1"] {
        assert_eq!(check_address(bad).expect_err(bad).code, "server_address");
    }
}

#[test]
fn a_request_reaches_our_server_and_nobody_else() {
    let (api, questions) = server(|_| page("404 Not Found", "{\"detail\":\"no\"}"));
    let addresses = Addresses { api: api.clone(), issuer: "https://login.medora.in/realms/medora".into() };
    let answer = request(&ask(format!("{api}/bills/1")), &addresses).expect("an answer");
    assert_eq!((answer.status, answer.body.as_str()), (404, "{\"detail\":\"no\"}"));
    let question = questions.recv().expect("asked");
    assert!(question.starts_with("POST /bills/1 "));
    assert!(question.to_lowercase().contains("x-test: yes"));
    assert!(question.ends_with("{\"a\":1}"));

    for foreign in [
        "https://evil.example/".to_owned(),
        format!("{api}.evil.example/x"),
        format!("{api}@evil.example/x"),
        api.clone(),
        "https://login.medora.in/realms/medora/../other/token".into(),
        "https://login.medora.in/realms/other/token".into(),
    ] {
        assert_eq!(request(&ask(foreign.clone()), &addresses).expect_err(&foreign).code, "foreign_address");
    }
}

#[test]
fn it_does_not_follow_the_server_to_another_address() {
    let (thief, stolen) = server(|_| page("200 OK", ""));
    let (api, _) = server(move |_| format!("HTTP/1.1 302 Found\r\nLocation: {thief}/x\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"));
    let addresses = Addresses { api: api.clone(), issuer: api.clone() };
    let answer = request(&ask(format!("{api}/me")), &addresses);
    assert!(answer.is_err() || answer.is_ok_and(|answer| answer.status == 302));
    assert!(stolen.recv_timeout(Duration::from_millis(200)).is_err());
}

#[test]
fn the_setup_finds_the_login_page() {
    let (address, _) = server(|own| page("200 OK", &format!("{{\"api\":\"{own}\",\"issuer\":\"https://login.medora.in/realms/medora\"}}")));
    let found = find_addresses(&format!("{address}/")).expect("found");
    assert_eq!(found, Addresses { api: address, issuer: "https://login.medora.in/realms/medora".into() });
    let (other, _) = server(|_| page("200 OK", "<html>a shop for shoes</html>"));
    assert_eq!(find_addresses(&other).expect_err("no medoRa").code, "no_medora_server");
    let (wrong, _) = server(|_| page("200 OK", "{\"api\":\"https://x.in\",\"issuer\":\"https://y.in\"}"));
    assert_eq!(find_addresses(&wrong).expect_err("another name").code, "no_medora_server");
    let (unsafe_login, _) = server(|own| page("200 OK", &format!("{{\"api\":\"{own}\",\"issuer\":\"http://login.medora.in\"}}")));
    assert_eq!(find_addresses(&unsafe_login).expect_err("not encrypted").code, "server_address");
    assert_eq!(find_addresses("http://127.0.0.1:1").expect_err("nobody there").code, "offline");
}

fn call(address: std::net::SocketAddr, line: &str) -> String {
    let mut browser = TcpStream::connect(address).expect("connected");
    browser.write_all(format!("{line} HTTP/1.1\r\nHost: x\r\n\r\n").as_bytes()).expect("sent");
    let mut answer = String::new();
    let _ = browser.read_to_string(&mut answer);
    answer
}

#[test]
fn the_answer_of_the_login_page_is_received() {
    let listener = TcpListener::bind("127.0.0.1:0").expect("a port");
    let address = listener.local_addr().expect("an address");
    let browser = std::thread::spawn(move || {
        let icon = call(address, "GET /favicon.ico");
        TcpStream::connect(address).expect("somebody who says nothing");
        (icon, call(address, "GET /callback?code=abc&state=xyz"))
    });
    let answer = wait_for_answer(&listener, Duration::from_secs(10), || true).expect("an answer");
    assert_eq!(answer, "code=abc&state=xyz");
    let (icon, page) = browser.join().expect("finished");
    assert!(icon.starts_with("HTTP/1.1 404"));
    assert!(page.contains("You are signed in"));
}

#[test]
fn waiting_ends_by_itself_and_on_request() {
    let listener = TcpListener::bind("127.0.0.1:0").expect("a port");
    let slow = wait_for_answer(&listener, Duration::from_millis(100), || true).expect_err("nobody came");
    assert_eq!(slow.code, "sign_in_too_slow");
    let stopped = wait_for_answer(&listener, Duration::from_secs(10), || false).expect_err("stopped");
    assert_eq!(stopped.code, "sign_in_stopped");
}

#[test]
fn only_the_login_page_is_opened_in_the_browser() {
    let addresses = Addresses { api: "https://api.medora.in".into(), issuer: "https://login.medora.in/realms/medora".into() };
    for foreign in ["https://evil.example/", "https://api.medora.in/x", "file:///c:/windows/system32/calc.exe"] {
        assert_eq!(sign_in(foreign, &addresses).expect_err(foreign).code, "foreign_address");
    }
}
