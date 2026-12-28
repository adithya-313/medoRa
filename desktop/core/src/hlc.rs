//! Hybrid logical clocks: a time that never runs backwards, although the clocks of the computers are wrong.
//!
//! ```text
//! 1798423200123-0004-3f2a91c0
//! milliseconds  how many events within this time   who wrote it (the first letters of the counter's ID)
//! ```
//!
//! Sorting the texts sorts the events. Example: the computer's clock is set back from 18:00 to 17:00. The next event still gets 18:00, with a
//! count that is one higher, until the clock has passed 18:00 again.
//!
//! The cloud reads the same form in cloud/sync/clock.py.

/// A counter only believes in times up to one minute after its own. Otherwise one wrong clock would push all the others ahead.
const MAX_AHEAD_MS: i64 = 60_000;
const MAX_COUNT: i64 = 9_999;

/// Milliseconds and count. None: this text is no clock.
fn parse(clock: &str) -> Option<(i64, i64)> {
    let mut parts = clock.split('-');
    Some((parts.next()?.parse().ok()?, parts.next()?.parse().ok()?))
}

/// The clock of the next event. `last` is the newest clock that this counter has written or seen, `now` its own time in milliseconds.
pub fn next(last: Option<&str>, now: i64, writer: &str) -> String {
    let (milliseconds, count) = match last.and_then(parse) {
        Some((seen, count)) if seen >= now && count < MAX_COUNT => (seen, count + 1),
        Some((seen, _)) if seen >= now => (seen + 1, 0),
        _ => (now, 0),
    };
    let writer: String = writer.chars().filter(|sign| *sign != '-').take(8).collect();
    format!("{milliseconds:013}-{count:04}-{writer}")
}

/// The newer one of the own newest clock and one that somebody else has sent.
pub fn newest(last: Option<String>, seen: &str, now: i64) -> Option<String> {
    let is_usable = parse(seen).is_some_and(|(milliseconds, _)| milliseconds <= now + MAX_AHEAD_MS);
    if is_usable && last.as_deref().is_none_or(|last| last < seen) { Some(seen.to_owned()) } else { last }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_clock_never_goes_back() {
        let first = next(None, 1_798_423_200_123, "3f2a91c0-55aa");
        assert_eq!(first, "1798423200123-0000-3f2a91c0");
        let same_moment = next(Some(&first), 1_798_423_200_123, "3f2a91c0");
        let set_back = next(Some(&same_moment), 1_798_419_600_000, "3f2a91c0");
        let after = next(Some(&set_back), 1_798_423_200_124, "3f2a91c0");
        assert_eq!(set_back, "1798423200123-0002-3f2a91c0");
        assert!(first < same_moment && same_moment < set_back && set_back < after);
        assert_eq!(next(Some("1798423200123-9999-x"), 0, "x"), "1798423200124-0000-x");
    }

    #[test]
    fn a_wrong_clock_does_not_pull_the_others_along() {
        let own = Some("1798423200123-0000-a".to_owned());
        let now = 1_798_423_200_123;
        assert_eq!(newest(own.clone(), "1798423230000-0000-b", now).as_deref(), Some("1798423230000-0000-b"));
        assert_eq!(newest(own.clone(), "1798423290000-0000-b", now), own);
        assert_eq!(newest(own.clone(), "1798423200000-0000-b", now), own);
        assert_eq!(newest(own.clone(), "nonsense", now), own);
    }
}
