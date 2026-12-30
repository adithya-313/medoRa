"""When is something at the counter unusual? Only arithmetic, no database.

A fair alert compares people with themselves and says why it is there. It is a question and never an accusation.

RETURNS: how probable is it that so many come by chance? If somebody has 1 return on a usual day, then 4 or more come by chance on 2 of 100 days, and 5 or more on
less than 1 of 100. So 5 are an alert and 4 are not. For this, statistics has the Poisson distribution: it describes how often rare things happen that do not
depend on each other.

TO CHANGE the limits: numbers.yaml, "team".
"""

from __future__ import annotations

from math import exp
from typing import Any

from cloud.owner.numbers import NUMBERS

RULES: dict[str, Any] = NUMBERS["team"]
# Somebody without any return would otherwise get an alert for the first one: nothing is infinitely surprising compared with 0.
LEAST_USUAL = 0.25


def chance_of_at_least(count: int, usual: float) -> float:
    """The probability (0.0 to 1.0) of `count` or more if `usual` is the average.

    1 minus the probabilities of 0, 1, 2 ... count-1. Example: 4 or more at an average of 1 -> 0.019.
    """
    one, below = exp(-usual), 0.0
    for number in range(count):
        below += one
        # The probability of the next number follows from this one: times the average, divided by the number.
        one = one * usual / (number + 1)
    return max(0.0, 1.0 - below)


def returns_are_unusual(count: int, earlier: int, earlier_days: int) -> bool:
    """Are the returned bills of one person on one day unusual?

    Args:
        count: Returns on this day.
        earlier: Returns of this person in the weeks before.
        earlier_days: Days on which this person worked in these weeks.
    """
    if count < RULES["least_returns"] or earlier_days < RULES["least_days"]:
        return False
    usual = max(LEAST_USUAL, earlier / earlier_days)
    return chance_of_at_least(count, usual) < float(RULES["chance_percent"]) / 100


def discount_is_unusual(discount: int, gross: int, usual_discount: int, usual_gross: int) -> bool:
    """Is the discount that one person gave on one day unusual, compared with the whole shop in the weeks before? All in paise.

    Compared with the shop and not with the person, because somebody who always gives too much would otherwise never be noticed.
    """
    if discount < RULES["least_discount_paise"] or gross <= 0 or usual_gross <= 0:
        return False
    now, usual = 100 * discount / gross, 100 * usual_discount / usual_gross
    return now >= float(RULES["discount_times"]) * usual and now >= usual + float(RULES["discount_points"])
