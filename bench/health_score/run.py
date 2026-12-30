"""Compares the three weightings of the Shop Health Score and writes the result.

    python -m bench.health_score.run

The rules stand in docs/owner/health-score-criteria.md and were committed before this program. Then run bench/health_score/write_doc.py.
"""

from __future__ import annotations

import itertools
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from statistics import mean

from bench.health_score.simulate import HABITS, MONTHS, SEED, SHOPS, ShopMonth, simulate
from cloud.owner.health import HIGHEST, RULES, raw_pieces

RESULTS = Path("bench/health_score/results/results.json")
LEARNING_MONTHS = 12
STEP, LEAST = 25, 100
MOST_CORRELATION, CLEARLY_BETTER = -0.10, 0.02
OUTCOMES = ("expiry_loss", "has_finding", "leaves")
Weights = dict[str, int]
FIXED: dict[str, Weights] = {
    "equal": {"law": 225, "waste": 225, "stock": 225, "money": 225},
    "drawn": {"law": 250, "waste": 225, "stock": 225, "money": 200},
}


def ranks(values: Sequence[float]) -> list[float]:
    """The place of every value in the sorted list; equal values share their average place. [30, 10, 10] -> [3.0, 1.5, 1.5]."""
    order = sorted(range(len(values)), key=lambda place: values[place])
    found = [0.0] * len(values)
    start = 0
    while start < len(order):
        end = start
        while end + 1 < len(order) and values[order[end + 1]] == values[order[start]]:
            end += 1
        for place in order[start : end + 1]:
            found[place] = (start + end) / 2 + 1
        start = end + 1
    return found


def correlation(first: Sequence[float], second: Sequence[float]) -> float:
    """Pearson's correlation. With ranks instead of values it is Spearman's."""
    middle_1, middle_2 = mean(first), mean(second)
    top = sum((one - middle_1) * (two - middle_2) for one, two in zip(first, second, strict=True))
    spread_1 = sum((one - middle_1) ** 2 for one in first)
    spread_2 = sum((two - middle_2) ** 2 for two in second)
    return float(top / (spread_1 * spread_2) ** 0.5)


def part_shares(month: ShopMonth) -> dict[str, float]:
    """How much of its points each part gets, 0.0 to 1.0. Taken from the real program, so that exactly the shown score is measured."""
    shares = dict.fromkeys(HABITS, 0.0)
    for _, part, _, _, share, most in raw_pieces(month.facts):
        shares[part] += share * most / RULES["points"][part]
    return shares


class Data:
    """Some months, prepared so that many weightings can be tried quickly."""

    def __init__(self, months: Sequence[ShopMonth]) -> None:
        self.shares = [part_shares(month) for month in months]
        self.outcomes = {name: ranks([float(getattr(month, name)) for month in months]) for name in OUTCOMES}

    def correlations(self, weights: Weights) -> dict[str, float]:
        """Between the score and each kind of trouble."""
        scores = ranks(
            [sum(weights[part] * share for part, share in shares.items()) for shares in self.shares]
        )
        return {name: correlation(scores, outcome) for name, outcome in self.outcomes.items()}


def fit(learning: Data) -> Weights:
    """Try every weighting in steps of 25 points and take the best one of the learning months."""
    free = (HIGHEST - LEAST * len(HABITS)) // STEP
    best: tuple[float, Weights] | None = None
    for law, waste, stock in itertools.product(range(free + 1), repeat=3):
        money = free - law - waste - stock
        if money < 0:
            continue
        weights = {name: LEAST + STEP * steps for name, steps in zip(HABITS, (law, waste, stock, money), strict=True)}  # fmt: skip
        result = mean(learning.correlations(weights).values())
        if best is None or result < best[0]:
            best = (result, weights)
    assert best is not None
    return best[1]


def choose(candidates: dict[str, dict[str, float]]) -> str | None:
    """The decision rule: the first one that keeps the limits, unless a later one is better by at least 0.02 on average."""
    allowed = [name for name, found in candidates.items() if all(found[outcome] <= MOST_CORRELATION for outcome in OUTCOMES)]  # fmt: skip
    chosen = None
    for name in allowed:
        now = mean(candidates[name][outcome] for outcome in OUTCOMES)
        if (
            chosen is None
            or now <= mean(candidates[chosen][outcome] for outcome in OUTCOMES) - CLEARLY_BETTER
        ):
            chosen = name
    return chosen


def main() -> int:
    """Simulate, learn, compare, and write the file."""
    months = simulate()
    learning = Data([month for month in months if month.month < LEARNING_MONTHS])
    later = Data([month for month in months if month.month >= LEARNING_MONTHS])
    weights = FIXED | {"fitted": fit(learning)}
    candidates = {
        name: {outcome: round(value, 4) for outcome, value in later.correlations(points).items()}
        for name, points in weights.items()
    }
    result = {
        "seed": SEED, "shops": SHOPS, "months": MONTHS, "compared": len(later.shares), "weights": weights, "candidates": candidates, "chosen": choose(candidates),
    }  # fmt: skip
    RESULTS.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
