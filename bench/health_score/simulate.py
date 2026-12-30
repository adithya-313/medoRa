"""Invents pharmacies for the weights of the Shop Health Score. The rules stand in docs/owner/health-score-criteria.md.

    habits (hidden, change slowly) --> facts of this month  --> score
             |
             +--------------------> what goes wrong next month

Score and trouble never see each other: both come from the habits, each with its own noise. No weight of any candidate stands in this file.
"""

from __future__ import annotations

import dataclasses
import random
from math import exp

from cloud.owner.health import HealthFacts

SEED, SHOPS, MONTHS = 10, 300, 18
HABITS = ("law", "waste", "stock", "money")
# How much of a habit stays from month to month, and how much of it is the owner's care in general, which all four share.
STAYS, SHARED = 0.9, 0.5


@dataclasses.dataclass(frozen=True)
class ShopMonth:
    """One shop in one month.

    Attributes:
        month: 0 to 16. The last month only serves as "next month".
        facts: What medoRa can see.
        expiry_loss: Next month, as a share of the sales.
        has_finding: Next month, an inspection would find something.
        leaves: Next month, the shop stops using medoRa.
    """

    month: int
    facts: HealthFacts
    expiry_loss: float
    has_finding: bool
    leaves: bool


def chance_from(value: float) -> float:
    """Turn any number into a probability: 0 -> 0.5, -3 -> 0.05, 3 -> 0.95 (the logistic curve)."""
    return 1 / (1 + exp(-value))


def make_facts(habit: dict[str, float], size: float, chance: random.Random) -> HealthFacts:
    """What such a shop looks like in medoRa. A habit of 0 is an average shop, +1 a good and -1 a bad one."""

    def noisy(name: str, noise: float) -> float:
        return habit[name] + chance.gauss(0, noise)

    sales = int(size * 100_000_00)
    shelf = int(sales * chance.uniform(0.6, 1.1))
    prescriptions = max(1, int(size * chance.uniform(150, 260)))
    incomplete = sum(
        chance.random() < chance_from(-3.5 - 0.9 * noisy("law", 0.4)) for _ in range(prescriptions)
    )
    wanted = int(30 * size * 120)
    return HealthFacts(
        days_with_sales=26,
        prescription_sales=prescriptions,
        incomplete_sales=incomplete,
        late_recalls=int(chance.random() < chance_from(-3.2 - 0.8 * habit["law"])),
        lost_paise=int(3 * sales * 0.011 * exp(-0.6 * noisy("waste", 0.5))),
        waste_sales_paise=3 * sales,
        risk_paise=int(shelf * 0.035 * exp(-0.6 * noisy("waste", 0.6))),
        shelf_paise=shelf,
        wanted_days=wanted,
        stocked_days=int(wanted * (1 - 0.07 * exp(-0.5 * noisy("stock", 0.4)))),
        sales_paise=sales,
        margin_paise=int(sales * (0.115 + 0.025 * noisy("money", 0.4))),
        empty_now=0,
    )


def simulate(seed: int = SEED) -> list[ShopMonth]:
    """All shops and months."""
    chance = random.Random(seed)  # noqa: S311  # Only made-up shops.
    found = []
    for _ in range(SHOPS):
        size = chance.uniform(0.4, 3)
        care = chance.gauss(0, 1)
        habit = {name: SHARED * care + (1 - SHARED**2) ** 0.5 * chance.gauss(0, 1) for name in HABITS}
        middle = dict(habit)
        for month in range(MONTHS - 1):
            facts = make_facts(habit, size, chance)
            # Slowly back to the own middle, with a push from outside.
            habit = {name: middle[name] + STAYS * (habit[name] - middle[name]) + chance.gauss(0, 0.3) for name in HABITS}  # fmt: skip
            unhappy = (
                -0.35 * habit["money"] - 0.35 * habit["stock"] - 0.2 * habit["waste"] - 0.1 * habit["law"]
            )
            found.append(
                ShopMonth(
                    month=month,
                    facts=facts,
                    expiry_loss=0.011
                    * exp(-0.6 * habit["waste"] - 0.15 * habit["stock"] + chance.gauss(0, 0.6)),
                    has_finding=chance.random()
                    < chance_from(-1.2 - 1.0 * habit["law"] - 0.2 * habit["waste"]),
                    # Many shops leave for reasons that medoRa cannot see, such as a sold shop. Hence the high share of chance.
                    leaves=chance.random() < chance_from(-2.8 + 1.2 * unhappy),
                )
            )
    return found
