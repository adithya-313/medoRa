"""How good is a supplier? A number from 0 to 100, with the reasons.

v1 gave 100 points minus 15 for every failure ever. A supplier without any order had 100, one late day weighed as much as a month, and a mistake was
never forgotten. Here is what happens instead:

SEVERITY     1 day late costs about a tenth of the points for lateness, 7 days half, 30 days nearly all. The same way, half a delivery is worse
             than one missing strip.
RECENCY      An order counts half after 180 days, a quarter after 360.
FEW ORDERS   Every supplier begins with the average of all suppliers, as if there had been 8 average orders. Real orders push this aside.

    late rate = (8 x average + sum of weight x severity) / (8 + sum of weights)

    Example, average 0.10: one order, 30 days late (0.95): (0.8 + 0.95) / 9 = 0.19. After 40 such orders: (0.8 + 38) / 48 = 0.81.

This is Bayesian shrinkage with a Beta prior, written as plain arithmetic. Which formula is used was decided by measuring (ADR-014).

Read next: facts.py, where the deliveries come from.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from datetime import date
from types import MappingProxyType
from uuid import UUID

HALF_LIFE_DAYS = 180
PRIOR_ORDERS = 8.0
DAYS_LATE_FOR_HALF = 7
GOOD_MONTHS = 12  # An expiry a year away has no disadvantage at the counter.
# How much each part counts. Late and incomplete deliveries empty the shelf; the rest costs only money or work.
IMPORTANCE: Mapping[str, float] = MappingProxyType(
    {"late": 0.40, "short": 0.35, "short_dated": 0.15, "mismatch": 0.10}
)
# Used until enough suppliers are known: the average habits of the simulation in ADR-014, rounded.
USUAL_RATES: Mapping[str, float] = MappingProxyType(
    {"late": 0.10, "short": 0.07, "short_dated": 0.10, "mismatch": 0.05}
)
FEW_ORDERS = 5
LEAST_FOR_LEAD_TIME = 5
UNKNOWN, FEW, KNOWN = "unknown", "few orders", "known"
# An average supplier has about 91 points, and one that is a week late with every order about 80.
GOOD, WATCH, POOR = "good", "watch", "poor"
GOOD_FROM, WATCH_FROM = 85, 70


@dataclasses.dataclass(frozen=True)
class Delivery:
    """What became of one order.

    Attributes:
        sent_on, expected_on: The day of the order and the day that was agreed.
        delivered_on: The first goods. None: nothing came.
        ordered_units, received_units: Without free goods.
        months_left: Months until the first expiry at the moment of delivery. None: nothing with an expiry came.
        has_mismatch: Box, invoice and order did not agree.
    """

    sent_on: date
    expected_on: date
    delivered_on: date | None
    ordered_units: int
    received_units: int
    months_left: float | None = None
    has_mismatch: bool = False


@dataclasses.dataclass(frozen=True)
class SupplierScore:
    """The answer.

    Attributes:
        score: 0 to 100; None without any order that is due. Unknown is not the same as good.
        basis: unknown, few orders or known.
        orders: Orders that are due.
        rates: Part -> 0 (never) to 1 (always and badly).
        lead_time_days: (P50, P90): half of the orders come within the first number of days, 9 of 10 within the second. None: too few.
        reason: One sentence for the pharmacist.
    """

    score: int | None
    basis: str
    orders: int
    rates: Mapping[str, float]
    lead_time_days: tuple[int, int] | None
    reason: str


def late_severity(days: int) -> float:
    """0 for in time, 0.09 for 1 day, 0.5 for 7 days, 0.95 for 30 days."""
    return 0.0 if days <= 0 else 1 - 0.5 ** (days / DAYS_LATE_FOR_HALF)


def severities(delivery: Delivery, today: date) -> dict[str, float]:
    """How bad every part of a delivery was, each from 0 to 1."""
    until = delivery.delivered_on or today
    missing = 1 - min(1.0, delivery.received_units / delivery.ordered_units)
    months = delivery.months_left
    return {
        "late": late_severity((until - delivery.expected_on).days),
        "short": missing,
        "short_dated": 0.0 if months is None else max(0.0, 1 - max(months, 0.0) / GOOD_MONTHS),
        "mismatch": float(delivery.has_mismatch),
    }


def is_due(delivery: Delivery, today: date) -> bool:
    """An order whose day has not come yet says nothing about the supplier."""
    return delivery.delivered_on is not None or delivery.expected_on < today


def weight_of(delivery: Delivery, today: date) -> float:
    """1 for today, 0.5 after 180 days."""
    age = max(0, (today - delivery.expected_on).days)
    return float(0.5 ** (age / HALF_LIFE_DAYS))


def shrunken_rates(
    deliveries: Sequence[Delivery], today: date, average: Mapping[str, float] = USUAL_RATES
) -> dict[str, float]:
    """The rates of a supplier, pulled towards the average as long as there are few orders."""
    sums = {part: average[part] * PRIOR_ORDERS for part in IMPORTANCE}
    weights = PRIOR_ORDERS
    for delivery in deliveries:
        weight = weight_of(delivery, today)
        weights += weight
        for part, severity in severities(delivery, today).items():
            sums[part] += weight * severity
    return {part: total / weights for part, total in sums.items()}


def average_rates(by_supplier: Mapping[UUID, Sequence[Delivery]], today: date) -> Mapping[str, float]:
    """The average over all suppliers. Each supplier counts once, so that a large one does not decide alone."""
    known = [deliveries for deliveries in by_supplier.values() if deliveries]
    if len(known) < FEW_ORDERS:
        return USUAL_RATES
    all_rates = [shrunken_rates(deliveries, today) for deliveries in known]
    return {part: sum(rates[part] for rates in all_rates) / len(all_rates) for part in IMPORTANCE}


def quantile(values: Sequence[int], share: float) -> int:
    """The smallest number that at least this share of the values does not exceed. quantile([2, 3, 9], 0.5) -> 3."""
    ordered = sorted(values)
    return ordered[max(0, -(-int(share * 1000) * len(ordered) // 1000) - 1)]


def lead_times(deliveries: Sequence[Delivery]) -> tuple[int, int] | None:
    """Days from ordering to the first goods: P50 and P90. The reorder point needs the P90: with the average, every second order comes too late."""
    days = [(one.delivered_on - one.sent_on).days for one in deliveries if one.delivered_on is not None]
    if len(days) < LEAST_FOR_LEAD_TIME:
        return None
    return quantile(days, 0.5), quantile(days, 0.9)


def explain(
    rates: Mapping[str, float], average: Mapping[str, float], due: Sequence[Delivery], today: date
) -> str:
    """One sentence with the part that costs most compared to the average."""
    late = [(one.delivered_on or today) > one.expected_on for one in due]
    short = [one.received_units < one.ordered_units for one in due]
    texts = {
        "late": f"{sum(late)} of {len(due)} orders came late",
        "short": f"{sum(short)} of {len(due)} orders were incomplete",
        "short_dated": "goods often come with a short expiry",
        "mismatch": "box, invoice and order often do not agree",
    }
    worst = max(IMPORTANCE, key=lambda part: IMPORTANCE[part] * (rates[part] - average[part]))
    if rates[worst] <= average[worst]:
        return f"{len(due)} orders, better than usual in everything"
    return texts[worst]


def score_supplier(
    deliveries: Sequence[Delivery], today: date, average: Mapping[str, float] = USUAL_RATES
) -> SupplierScore:
    """Score one supplier for one pharmacy.

    Args:
        deliveries: Its orders, in any order. Orders that are not due yet are left out here.
        today: The day of the score.
        average: From average_rates.
    """
    due = [one for one in deliveries if is_due(one, today)]
    rates = shrunken_rates(due, today, average)
    if not due:
        return SupplierScore(None, UNKNOWN, 0, rates, None, "no order yet, so nothing is known")
    loss = sum(IMPORTANCE[part] * rate for part, rate in rates.items())
    basis = FEW if sum(weight_of(one, today) for one in due) < FEW_ORDERS else KNOWN
    return SupplierScore(
        round(100 * (1 - loss)), basis, len(due), rates, lead_times(due), explain(rates, average, due, today)
    )


def level(score: int | None) -> str:
    """One word for the screen. None -> unknown: a supplier without orders is not a good one."""
    if score is None:
        return UNKNOWN
    if score >= GOOD_FROM:
        return GOOD
    return WATCH if score >= WATCH_FROM else POOR


def has_failed(delivery: Delivery, today: date) -> bool:
    """Late or incomplete, however little."""
    found = severities(delivery, today)
    return found["late"] > 0 or found["short"] > 0


def recent_failures(deliveries: Sequence[Delivery], today: date) -> int:
    """How many orders of the last 180 days came late or incomplete."""
    return sum(
        has_failed(one, today)
        for one in deliveries
        if is_due(one, today) and (today - one.expected_on).days <= HALF_LIFE_DAYS
    )


def success_percent(deliveries: Sequence[Delivery], today: date) -> int | None:
    """The share of orders without a failure in whole percent, rounded half up. 199 of 200 -> 100."""
    due = [one for one in deliveries if is_due(one, today)]
    if not due:
        return None
    fine = sum(not has_failed(one, today) for one in due)
    return (200 * fine + len(due)) // (2 * len(due))


def lost_margin_paise(
    ordered_units: int, received_units: int, units_per_pack: int, mrp_paise: int, price_paise: int
) -> int:
    """What the shop could not earn because goods were missing: whole paise, never negative.

    Example: 20 of 100 tablets are missing, 10 in a strip, MRP ₹15, price ₹10: 2 strips x ₹5 = 1000 paise.
    """
    missing = max(0, ordered_units - received_units)
    return max(0, mrp_paise - price_paise) * missing // units_per_pack
