"""Hybrid logical clocks: a time that never runs backwards, although the clocks of the computers are wrong.

Written as text, so that sorting the texts sorts the events:

    1798423200123-0004-3f2a91c0
    milliseconds  how many events within this time   who wrote it (the first letters of the counter's ID)

The counters calculate the same in desktop/core/src/hlc.rs. The cloud only reads clocks and limits those that are too far ahead.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta

FORMAT = re.compile(r"\d{13}-\d{4}-[0-9a-z]{1,8}")
# A counter whose clock is an hour ahead must not win against everybody else for an hour.
MAX_AHEAD = timedelta(minutes=1)
CLOUD = "cloud"


def clock_at(moment: datetime, count: int = 0, writer: str = CLOUD) -> str:
    """Write a clock. Example: clock_at(<28 December 2026, 6:00 UTC>) -> "1798437600000-0000-cloud"."""
    return f"{int(moment.timestamp() * 1000):013d}-{count:04d}-{writer}"


def is_clock(text: str) -> bool:
    """True if this is a clock in our format."""
    return FORMAT.fullmatch(text) is not None


def limited(clock: str, now: datetime) -> str:
    """Return the clock, or the latest acceptable one if it is too far ahead of the cloud's own time."""
    return min(clock, clock_at(now + MAX_AHEAD))
