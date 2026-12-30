"""Who will probably need a medicine again soon: an estimate from earlier purchases. Only arithmetic, no database.

medoRa does not know yet when a patient's strip is empty (that is Phase 18). But customers with a name who buy the same medicine again and again have a rhythm:

    Telma 40 on 3 October, 2 November, 3 December    gaps of 30 and 31 days, the middle one is 30.5 -> 30
    expected again on 2 January

So the app always says "estimate". Anonymous customers, who are the most, are not in it.

TO CHANGE the limits: numbers.yaml, "refills".
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from statistics import median
from typing import Any

from cloud.owner.numbers import NUMBERS

RULES: dict[str, Any] = NUMBERS["refills"]


def next_day(days: Sequence[date]) -> date | None:
    """When the next purchase is expected.

    Args:
        days: The days of all earlier purchases, sorted, each day once.

    Returns:
        The day, or None if there is no rhythm: too few purchases, or gaps that are too short or too long for a regular medicine.
    """
    if len(days) < RULES["least_purchases"]:
        return None
    gaps = [(later - earlier).days for earlier, later in zip(days, days[1:], strict=False)]
    # The middle gap, not the average: one long holiday must not move the day.
    gap = int(median(gaps))
    if not RULES["shortest_gap_days"] <= gap <= RULES["longest_gap_days"]:
        return None
    return days[-1] + timedelta(days=gap)


def is_due(expected: date, first: date, last: date) -> bool:
    """True if the expected day lies between two days, both included."""
    return first <= expected <= last


def returned_in_time(days: Sequence[date], place: int) -> bool:
    """True if the purchase number `place` (0 is the first) came when the ones before it let us expect it."""
    expected = next_day(days[:place])
    if expected is None:
        return False
    return -int(RULES["days_early"]) <= (days[place] - expected).days <= int(RULES["days_late"])
