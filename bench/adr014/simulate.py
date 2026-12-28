"""Invented deliveries of 60 suppliers to 40 pharmacies over 24 months, for ADR-014.

Every supplier has hidden habits that no candidate gets to see: how often it is late and by how much, how often something is missing, and how old its
goods are. The habits drift from month to month, some suppliers suddenly become worse or better, and some appear only later. Nothing here uses
a formula of one of the candidates; otherwise that candidate would win by construction.
"""

from __future__ import annotations

import dataclasses
import math
import random
from datetime import date, timedelta

from cloud.purchasing.scores import Delivery

SEED, SUPPLIERS, SHOPS, MONTHS = 20261228, 60, 40, 24
START = date(2025, 1, 1)
# In these months there are festivals or the monsoon, and everybody is a little later. Counted from January.
SLOW_MONTHS = (6, 7, 9)


@dataclasses.dataclass
class Habits:
    """The hidden truth about one supplier. The first three are on a scale where 0 means "half of the time" and -3 "one time in twenty"."""

    late: float
    short: float
    old_goods: float
    # When it is late: the usual number of days.
    days_late: float
    orders_per_month: float
    first_month: int
    lead_days: int


def chance(value: float) -> float:
    """From the scale of Habits to a probability: 0 -> 0.5, -3 -> 0.047."""
    return 1 / (1 + math.exp(-value))


def month_start(month: int) -> date:
    """Month 0 is January 2025."""
    return date(START.year + month // 12, month % 12 + 1, 1)


def new_supplier(dice: random.Random) -> Habits:
    """Draw the habits of one supplier. A third of them begins after the first year, so that there are always some with few orders."""
    return Habits(
        late=dice.gauss(-2.0, 0.9),
        short=dice.gauss(-2.6, 0.8),
        old_goods=dice.gauss(-2.8, 0.9),
        days_late=math.exp(dice.gauss(1.3, 0.5)),
        orders_per_month=math.exp(dice.gauss(1.6, 0.9)),
        first_month=0 if dice.random() < 0.67 else dice.randint(8, MONTHS - 2),
        lead_days=dice.choice([1, 2, 2, 3, 4]),
    )


def drift(habits: Habits, dice: random.Random) -> None:
    """What changes until the next month: a little always, and one time in forty a lot (a new manager, a lost truck)."""
    size = 1.5 if dice.random() < 1 / 40 else 0.12
    habits.late += dice.gauss(0, size)
    habits.short += dice.gauss(0, size)
    habits.old_goods += dice.gauss(0, 0.12)


def one_delivery(habits: Habits, month: int, shop_distance: float, dice: random.Random) -> Delivery:
    """One order and what became of it."""
    sent_on = month_start(month) + timedelta(days=dice.randint(0, 27))
    expected_on = sent_on + timedelta(days=habits.lead_days)
    slow = 0.5 if month % 12 in SLOW_MONTHS else 0.0
    is_late = dice.random() < chance(habits.late + slow + shop_distance)
    days = max(1, round(dice.expovariate(1 / habits.days_late))) if is_late else -dice.randint(0, 1)
    ordered = 10 * dice.randint(5, 60)
    missing = dice.betavariate(1.2, 3) if dice.random() < chance(habits.short) else 0.0
    months_left = dice.uniform(0.5, 7) if dice.random() < chance(habits.old_goods) else dice.uniform(7, 30)
    return Delivery(
        sent_on=sent_on,
        expected_on=expected_on,
        delivered_on=expected_on + timedelta(days=days),
        ordered_units=ordered,
        received_units=round(ordered * (1 - missing)),
        months_left=months_left,
        has_mismatch=dice.random() < 0.04,
    )


def simulate(seed: int = SEED) -> list[list[list[Delivery]]]:
    """All deliveries as [month][supplier] -> list. The same seed gives the same world."""
    dice = random.Random(seed)  # noqa: S311  # Not for secrets.
    suppliers = [new_supplier(dice) for _ in range(SUPPLIERS)]
    distances = [dice.gauss(0, 0.3) for _ in range(SHOPS)]
    world = []
    for month in range(MONTHS):
        row = []
        for habits in suppliers:
            count = 0 if month < habits.first_month else round(dice.expovariate(1 / habits.orders_per_month))
            row.append([one_delivery(habits, month, dice.choice(distances), dice) for _ in range(count)])
            drift(habits, dice)
        world.append(row)
    return world


def is_bad(delivery: Delivery) -> bool:
    """The definition of the criteria: at least 3 days late, less than 90% of the units, or less than 6 months until expiry."""
    assert (
        delivery.delivered_on is not None and delivery.months_left is not None
    )  # The simulation always delivers.
    days = (delivery.delivered_on - delivery.expected_on).days
    return days >= 3 or delivery.received_units < 0.9 * delivery.ordered_units or delivery.months_left < 6
