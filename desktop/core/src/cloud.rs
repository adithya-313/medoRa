//! Talks to medoRa's server and to the login page, and to nobody else.
//!
//! The screen itself has no access to the internet at all (see `csp` in tauri.conf.json). It hands its requests to this file, which only knows
//! two addresses: the server that the owner typed in during the setup, and the login page that this server names. So even a mistake or a
//! foreign script in the screen cannot send a patient's data anywhere else.
//!
//! SIGNING IN happens in the normal browser, where people see the real address and their password manager works:
//!
//! ```text
//! app --opens--> browser with the login page --> person signs in --> browser calls http://127.0.0.1:43110/callback?code=...
//!  ^                                                                                     |
//!  +------------------------------ this file is waiting there <--------------------------+
//! ```
//!
//! The code is worthless for others: it only works together with a secret that never leaves the app (PKCE), and with the key of this counter.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use ureq::http;

use crate::error::{Result, error};

/// The login page only answers to this address. It is registered there (cloud/identity/keycloak/medora-realm.json).
pub const CALLBACK_PORT: u16 = 43110;
const PATIENCE: Duration = Duration::from_secs(30);
/// A dead line must be noticed fast: what waits for the cloud is sent within seconds after the internet comes back.
const CONNECT_PATIENCE: Duration = Duration::from_secs(4);
/// Time for a password, a one-time code, and a customer in between.
pub const SIGN_IN_PATIENCE: Duration = Duration::from_secs(300);
/// 100,000 products need about 60 MB.
const MAX_ANSWER: u64 = 200_000_000;

/// The two addresses. Neither ends with a slash.
#[derive(Serialize, Deserialize, Clone, Debug, PartialEq)]
pub struct Addresses {
    /// medoRa's server.
    pub api: String,
    /// The login page.
    pub issuer: String,
}

#[derive(Deserialize, Debug)]
#[serde(deny_unknown_fields)]
pub struct Request {
    pub method: String,
    pub url: String,
    pub headers: Vec<(String, String)>,
    pub body: Option<String>,
}

#[derive(Serialize, Debug)]
pub struct Answer {
    pub status: u16,
    pub body: String,
}

/// Checks an address that a person typed or the server sent, and removes a slash at the end.
///
/// Everything must be encrypted (https). Only a server on the same computer may do without; developers use that.
pub fn check_address(typed: &str) -> Result<String> {
    let address = typed.trim().trim_end_matches('/');
    let wrong = || error("server_address", "the address must look like https://name.example.in");
    let parsed: http::Uri = address.parse().map_err(|_| wrong())?;
    let host = parsed.host().ok_or_else(wrong)?;
    let is_here = host == "127.0.0.1" || host == "localhost";
    let has_login = parsed.authority().is_some_and(|authority| authority.as_str().contains('@'));
    let is_encrypted = parsed.scheme_str() == Some("https");
    if has_login || parsed.query().is_some() || !(is_encrypted || (is_here && parsed.scheme_str() == Some("http"))) {
        return Err(wrong());
    }
    Ok(address.to_owned())
}

/// True if a request goes to one of the two addresses. The slash matters: https://medora.in.evil.com is not https://medora.in.
fn is_ours(url: &str, addresses: &Addresses) -> bool {
    let is_below = |base: &str| url.strip_prefix(base).is_some_and(|rest| rest.starts_with('/'));
    let has_way_back = url.contains("/../") || url.contains('\\');
    !has_way_back && (is_below(&addresses.api) || is_below(&addresses.issuer))
}

fn send(request: &Request) -> Result<Answer> {
    let offline = |problem: ureq::Error| error("offline", format!("the server cannot be reached: {problem}"));
    let mut prepared = http::Request::builder().method(request.method.as_str()).uri(&request.url);
    for (name, value) in &request.headers {
        prepared = prepared.header(name, value);
    }
    let agent: ureq::Agent = ureq::Agent::config_builder()
        .timeout_global(Some(PATIENCE))
        .timeout_connect(Some(CONNECT_PATIENCE))
        // Never follow the server to another address: it would get the token.
        .max_redirects(0)
        // 404 and the like are answers that the screen understands, not failures of the connection.
        .http_status_as_error(false)
        .build()
        .into();
    let body = request.body.clone().unwrap_or_default();
    let ready = prepared.body(body).map_err(|problem| error("request", problem.to_string()))?;
    let mut answer = agent.run(ready).map_err(offline)?;
    let status = answer.status().as_u16();
    let body = answer.body_mut().with_config().limit(MAX_ANSWER).read_to_string().map_err(offline)?;
    Ok(Answer { status, body })
}

/// Asks a server where its login page is. The first step of the setup.
pub fn find_addresses(server: &str) -> Result<Addresses> {
    let api = check_address(server)?;
    let request = Request { method: "GET".into(), url: format!("{api}/sign-in"), headers: Vec::new(), body: None };
    let answer = send(&request)?;
    let found: Addresses =
        serde_json::from_str(&answer.body).map_err(|_| error("no_medora_server", "there is no medoRa server at this address"))?;
    // The proof of every request names the address (RFC 9449). If the server calls itself differently, nothing would work.
    if answer.status != 200 || found.api != api {
        return Err(error("no_medora_server", format!("this server calls itself {}", found.api)));
    }
    Ok(Addresses { api, issuer: check_address(&found.issuer)? })
}

/// Sends a request for the screen, if it goes to one of the two addresses.
pub fn request(request: &Request, addresses: &Addresses) -> Result<Answer> {
    if !is_ours(&request.url, addresses) {
        return Err(error("foreign_address", "the app only talks to medoRa's server"));
    }
    send(request)
}

/// Counts the attempts to sign in. A new one ends the one before, so that somebody who closed the browser can simply try again.
static ATTEMPT: AtomicU64 = AtomicU64::new(0);

/// Opens the login page in the browser and waits for its answer. Returns what stands behind "?" in the answer: "code=...&state=...".
pub fn sign_in(url: &str, addresses: &Addresses) -> Result<String> {
    if !is_ours(url, addresses) || !url.starts_with(&addresses.issuer) {
        return Err(error("foreign_address", "this is not the login page"));
    }
    let mine = ATTEMPT.fetch_add(1, Ordering::SeqCst) + 1;
    let listener = listen(CALLBACK_PORT)?;
    open::that_detached(url).map_err(|problem| error("browser", format!("the browser cannot be opened: {problem}")))?;
    wait_for_answer(&listener, SIGN_IN_PATIENCE, || ATTEMPT.load(Ordering::SeqCst) == mine)
}

/// Ends an attempt to sign in, for example because the person pressed Back.
pub fn stop_sign_in() {
    ATTEMPT.fetch_add(1, Ordering::SeqCst);
}

/// Opens the door for the browser, only for programs on this computer. An attempt that is just ending gets a moment to close it.
fn listen(port: u16) -> Result<TcpListener> {
    let mut last = None;
    for _ in 0..20 {
        match TcpListener::bind(("127.0.0.1", port)) {
            Ok(listener) => return Ok(listener),
            Err(problem) => last = Some(problem),
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    let reason = last.map_or(String::new(), |problem| problem.to_string());
    Err(error("sign_in_busy", format!("another program uses port {port}: {reason}")))
}

/// Waits until the browser calls /callback. Other calls, such as for a small icon, get "not found" and do not end the waiting.
pub fn wait_for_answer(listener: &TcpListener, patience: Duration, is_wanted: impl Fn() -> bool) -> Result<String> {
    listener.set_nonblocking(true)?;
    let start = Instant::now();
    while start.elapsed() < patience {
        if !is_wanted() {
            return Err(error("sign_in_stopped", "the sign-in was stopped"));
        }
        match listener.accept() {
            Ok((browser, _)) => {
                if let Some(answer) = read_callback(browser) {
                    return Ok(answer);
                }
            }
            Err(_) => std::thread::sleep(Duration::from_millis(50)), // nobody has called yet
        }
    }
    Err(error("sign_in_too_slow", "nobody signed in for five minutes"))
}

/// Reads one call of the browser and answers it. None: it was something else.
fn read_callback(mut browser: TcpStream) -> Option<String> {
    browser.set_nonblocking(false).ok()?;
    browser.set_read_timeout(Some(Duration::from_secs(2))).ok()?;
    let mut line = String::new();
    // "GET /callback?code=abc&state=xyz HTTP/1.1". Codes are short; nobody may fill the memory.
    BufReader::new((&browser).take(8_000)).read_line(&mut line).ok()?;
    let answer = line.strip_prefix("GET /callback?").and_then(|rest| rest.split(' ').next()).map(str::to_owned);
    let (status, text) = match answer {
        Some(_) => ("200 OK", "You are signed in. You can close this page and go back to medoRa."),
        None => ("404 Not Found", ""),
    };
    let page = format!("<!doctype html><meta charset=utf-8><title>medoRa</title><p style='font:20px sans-serif;margin:3em'>{text}</p>");
    let head = format!("HTTP/1.1 {status}\r\nContent-Type: text/html\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", page.len());
    let _ = browser.write_all((head + &page).as_bytes()); // The sign-in works even if the browser does not wait for the page.
    answer
}
