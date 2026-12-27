//! One kind of error for the whole core. `code` is for the program, `message` for the person who looks for the reason.

use serde::Serialize;

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CoreError {
    /// A short word that never changes, such as "not_enough". The screen decides by it what to show.
    pub code: &'static str,
    pub message: String,
}

/// The result of most functions here: a value, or a `CoreError`.
pub type Result<T> = std::result::Result<T, CoreError>;

/// Makes an error. Example: `Err(error("not_enough", "only 5 left"))`.
pub fn error(code: &'static str, message: impl Into<String>) -> CoreError {
    CoreError { code, message: message.into() }
}

impl std::fmt::Display for CoreError {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(out, "{}: {}", self.code, self.message)
    }
}

impl std::error::Error for CoreError {}

// With these, the "?" behind a call turns the errors of the libraries into ours.
impl From<rusqlite::Error> for CoreError {
    fn from(problem: rusqlite::Error) -> Self {
        error("database", problem.to_string())
    }
}

impl From<std::io::Error> for CoreError {
    fn from(problem: std::io::Error) -> Self {
        error("file", problem.to_string())
    }
}

impl From<serde_json::Error> for CoreError {
    fn from(problem: serde_json::Error) -> Self {
        error("format", problem.to_string())
    }
}
