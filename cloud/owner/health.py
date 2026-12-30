"""The Shop Health Score, 0 to 900: from facts to points. Only arithmetic, no database.

    HealthFacts (facts.py) --> score() --> 4 parts --> 1 or 2 pieces each --> points
                                  |
                                  +--> next_steps(): "3 things to gain 40 points"

A PIECE is one measured number on a straight line. Example: medicines were on the shelf on 94% of the days.

    from 85% (no points) to 98% (all points):   (94 - 85) / (98 - 85) = 0.692   x 100 points = 69.2

Every piece carries its numbers and this sentence with it, so the app can show where each point comes from. The points of the pieces are whole numbers and
always add up to the score.

TO CHANGE limits or weights: numbers.yaml. The weights have to be measured again then (bench/health_score).

Read next: facts.py, which reads the numbers from bills and ledger.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from typing import Any

from cloud.owner.numbers import NUMBERS

RULES: dict[str, Any] = NUMBERS["health"]
HIGHEST = 900
STEPS_SHOWN = 3


@dataclasses.dataclass(frozen=True)
class HealthFacts:
    """Everything the score is made from. Money in paise.

    Attributes:
        days_with_sales: In the last 30 days; decides whether there is a score at all.
        prescription_sales, incomplete_sales: Lines that needed a prescription, and those of them with something missing.
        late_recalls: Frozen batches that are still in the shop although their time to go back is over.
        lost_paise: Purchase value of what expired in the last 90 days.
        waste_sales_paise: Sales of the same 90 days without GST.
        risk_paise: Purchase value of what probably will not be sold before it expires.
        shelf_paise: Purchase value of everything on the shelf.
        wanted_days, stocked_days: Days times regular products, and how many of them ended with stock.
        sales_paise, margin_paise: Of the last 30 days without GST.
        empty_now: Regular products that are out of stock today.
    """

    days_with_sales: int
    prescription_sales: int
    incomplete_sales: int
    late_recalls: int
    lost_paise: int
    waste_sales_paise: int
    risk_paise: int
    shelf_paise: int
    wanted_days: int
    stocked_days: int
    sales_paise: int
    margin_paise: int
    empty_now: int


@dataclasses.dataclass(frozen=True)
class Piece:
    """One measured number and its points.

    Attributes:
        key: Name for the program.
        part: law, waste, stock or money.
        inputs: The numbers it is made from, by the names of HealthFacts.
        measured: The percentage; None if there was nothing to measure, which gives all points.
        share: 0.0 to 1.0, how much of the points it gets.
        most: Points that are possible.
        points: Points it has.
    """

    key: str
    part: str
    inputs: dict[str, int]
    measured: float | None
    share: float
    most: int
    points: int


@dataclasses.dataclass(frozen=True)
class Step:
    """One thing the owner can do, and what it would bring."""

    key: str
    points: int


def percent(part: int, whole: int) -> float | None:
    """3 of 4 -> 75.0. Of nothing: None, because no share can be calculated."""
    return None if whole <= 0 else 100 * part / whole


def on_line(value: float | None, line: dict[str, float]) -> float:
    """Where a value stands between "from" (0.0) and "to" (1.0). Works in both directions; outside the line it stays at the end."""
    if value is None:
        return 1.0
    place = (value - line["from"]) / (line["to"] - line["from"])
    return min(1.0, max(0.0, place))


def raw_pieces(facts: HealthFacts) -> list[tuple[str, str, dict[str, int], float | None, float, float]]:
    """All pieces before rounding: key, part, inputs, percentage, share, possible points."""
    points, shares = RULES["points"], RULES["shares"]
    complete = percent(facts.prescription_sales - facts.incomplete_sales, facts.prescription_sales)
    lost = percent(facts.lost_paise, facts.waste_sales_paise)
    at_risk = percent(facts.risk_paise, facts.shelf_paise)
    in_stock = percent(facts.stocked_days, facts.wanted_days)
    margin = percent(facts.margin_paise, facts.sales_paise)

    def used(*names: str) -> dict[str, int]:
        """The named numbers out of the facts."""
        return {name: getattr(facts, name) for name in names}

    return [
        (
            "complete_sales", "law", used("prescription_sales", "incomplete_sales"), complete,
            # Straight from 0% to 100%: every incomplete sale costs the same.
            on_line(complete, {"from": 0.0, "to": 100.0}), points["law"] * shares["complete_sales"] / 100,
        ),
        (
            "recalls", "law", used("late_recalls"), None, 1.0 if facts.late_recalls == 0 else 0.0,
            points["law"] * shares["recalls"] / 100,
        ),
        (
            "lost", "waste", used("lost_paise", "waste_sales_paise"), lost, on_line(lost, RULES["lost_percent_of_sales"]),
            points["waste"] * shares["lost"] / 100,
        ),
        (
            "at_risk", "waste", used("risk_paise", "shelf_paise"), at_risk, on_line(at_risk, RULES["risk_percent_of_shelf"]),
            points["waste"] * shares["at_risk"] / 100,
        ),
        (
            "in_stock", "stock", used("stocked_days", "wanted_days"), in_stock, on_line(in_stock, RULES["in_stock_percent"]),
            float(points["stock"]),
        ),
        (
            "margin", "money", used("margin_paise", "sales_paise"), margin, on_line(margin, RULES["margin_percent"]),
            float(points["money"]),
        ),
    ]  # fmt: skip


def whole_numbers(amounts: Sequence[float]) -> list[int]:
    """Round so that the sum is right: 1.4 + 1.4 + 1.2 = 4 becomes 2, 1, 1 and not 1, 1, 1.

    Everything is rounded down first. What is missing goes to those that lost most by it; equal ones in their order.
    """
    down = [int(amount) for amount in amounts]
    missing = round(sum(amounts)) - sum(down)
    by_loss = sorted(range(len(amounts)), key=lambda place: (down[place] - amounts[place], place))
    for place in by_loss[:missing]:
        down[place] += 1
    return down


def score(facts: HealthFacts) -> list[Piece] | None:
    """The pieces with their points. The score is their sum. None: too few days with sales to say anything."""
    if facts.days_with_sales < RULES["least_days_with_sales"]:
        return None
    pieces = raw_pieces(facts)
    most = whole_numbers([piece[5] for piece in pieces])
    points = whole_numbers([share * whole for (*_, share, _), whole in zip(pieces, most, strict=True)])
    return [
        Piece(key, part, inputs, measured, share, whole, own)
        for (key, part, inputs, measured, share, _), whole, own in zip(pieces, most, points, strict=True)
    ]


def total(pieces: Sequence[Piece]) -> int:
    """The score."""
    return sum(piece.points for piece in pieces)


def next_steps(facts: HealthFacts) -> list[Step]:
    """What would bring the most points: at most three things, the best one first.

    Every number is the real difference: the score is calculated once more with this one thing put right.
    """
    now = score(facts)
    if now is None:
        return []
    better = {
        "complete_sales": {"incomplete_sales": 0},
        "recalls": {"late_recalls": 0},
        "at_risk": {"risk_paise": 0},
        "lost": {"lost_paise": 0},
        "in_stock": {"stocked_days": facts.wanted_days},
        # Enough margin for all points.
        "margin": {
            "margin_paise": max(facts.margin_paise, round(facts.sales_paise * RULES["margin_percent"]["to"] / 100 + 0.5))
        },
    }  # fmt: skip
    steps = []
    for key, change in better.items():
        gained = total(score(dataclasses.replace(facts, **change)) or []) - total(now)
        if gained > 0:
            steps.append(Step(key, gained))
    return sorted(steps, key=lambda step: -step.points)[:STEPS_SHOWN]
