"""Monthly goals and forgiving weekly targets. Only arithmetic, no database.

FORGIVING: a bad week is not held against anybody. What is still missing is shared by the days that are left, so the next week always has a target that can
be reached, and never a "you failed".

    Goal for a month of 30 days: ₹3,00,000. After 14 days ₹1,20,000 are sold. ₹1,80,000 are left for 16 days, so the next 7 days need ₹78,750.

"waste" is the other way round: less is better, and the target is a limit.

Read next: overview.py, which reads what was reached.
"""

from __future__ import annotations

import dataclasses
from calendar import monthrange
from datetime import date, timedelta

SALES, WASTE, COMPLETE_DAYS = "sales", "waste", "complete_days"
KINDS = (SALES, WASTE, COMPLETE_DAYS)
LIMITS = frozenset({WASTE})
DAYS_OF_WEEK = 7


@dataclasses.dataclass(frozen=True)
class Progress:
    """How far a goal is.

    Attributes:
        state: reached, on_way, behind, or missed. A limit is on_way as long as it is kept, and missed when it is broken.
        this_week: What this week should bring, or for a limit what may still be lost. 0 if the month is over or the goal is reached.
        days_left: Days of the month that are left, today included.
    """

    kind: str
    target: int
    reached: int
    state: str
    this_week: int
    days_left: int


def last_day(month: date) -> date:
    """The last day of a month."""
    return month.replace(day=monthrange(month.year, month.month)[1])


def days_left(month: date, today: date) -> int:
    """Days that are left, today included. 0 after the month, the whole month before it."""
    start = max(month, today)
    return max(0, (last_day(month) - start).days + 1)


def progress_of(kind: str, target: int, reached: int, month: date, today: date) -> Progress:
    """Compare what was reached with the goal.

    Args:
        kind: One of KINDS.
        target: The goal of the month.
        reached: Until now.
        month: The first day of the month.
        today: The day in India.
    """
    left = days_left(month, today)
    missing = max(0, target - reached)
    if kind in LIMITS:
        if reached > target:
            state = "missed"
        else:
            state = "reached" if left == 0 else "on_way"
        return Progress(kind, target, reached, state, missing if left else 0, left)
    if missing == 0:
        return Progress(kind, target, reached, "reached", 0, left)
    if left == 0:
        return Progress(kind, target, reached, "missed", 0, 0)
    # Rounded up: seven times too little would end below the goal.
    week = -(-missing * min(left, DAYS_OF_WEEK) // left)
    whole = (last_day(month) - month).days + 1
    # Compared with yesterday evening, because today is not over yet.
    expected = target * (whole - left) / whole
    return Progress(kind, target, reached, "on_way" if reached >= expected else "behind", week, left)


def month_before(month: date) -> date:
    """The first day of the month before."""
    return (month - timedelta(days=1)).replace(day=1)
