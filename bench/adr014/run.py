"""Compare three ways to score suppliers (ADR-014).

    uv run --group adr014 python -m bench.adr014.run --write

For every month the candidates see only the months before it. v1 and our score give no probability, so their numbers are turned into one by a
curve with one variable, learned on the first 18 months. The curve cannot change the order of the suppliers, so it has no influence on the AUC.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

from bench.adr014.simulate import MONTHS, SEED, SHOPS, SUPPLIERS, is_bad, month_start, simulate
from cloud.purchasing.scores import (
    IMPORTANCE,
    Delivery,
    average_rates,
    recent_failures,
    severities,
    shrunken_rates,
)

RESULTS = Path("bench/adr014/results/scores.json")
LEARNING_MONTHS, GROUPS, FEW = 18, 10, 10
# The first months have too little history to learn anything from them.
FIRST_LEARNED = 3
type Histories = dict[UUID, list[Delivery]]
type Numbers = np.ndarray[Any, np.dtype[np.float64]]


def v1_number(history: Sequence[Delivery], month: int, histories: Histories) -> list[float]:
    """v1: 100 minus 15 for every failure ever, not below 0. A failure is any late or incomplete order (Phase 0, flaws F1 to F8)."""
    failures = sum(
        one.received_units < one.ordered_units
        or (one.delivered_on is not None and one.delivered_on > one.expected_on)
        for one in history
    )
    return [-float(max(0, 100 - 15 * failures))]


def our_number(history: Sequence[Delivery], month: int, histories: Histories) -> list[float]:
    """The lost points of cloud/purchasing/scores.py, before rounding."""
    today = month_start(month)
    rates = shrunken_rates(history, today, average_rates(histories, today))
    return [sum(IMPORTANCE[part] * rate for part, rate in rates.items())]


def facts(history: Sequence[Delivery], month: int, histories: Histories) -> list[float]:
    """What the model learns from: the same facts as our score, over several spans of time, plus the month and the amount of history."""
    today = month_start(month)
    rates = shrunken_rates(history, today, average_rates(histories, today))
    found = [*rates.values(), float(len(history)), float(recent_failures(history, today)), float(month % 12)]
    for days in (60, 180, 10_000):
        span = [one for one in history if (today - one.expected_on).days <= days]
        bad = [is_bad(one) for one in span]
        found += [float(len(span)), sum(bad) / len(bad) if bad else np.nan]
        for part in IMPORTANCE:
            found.append(float(np.mean([severities(one, today)[part] for one in span])) if span else np.nan)
    return found


def table(world: list[list[list[Delivery]]], number: Callable[..., list[float]]) -> tuple[Numbers, Numbers, Numbers, Numbers]:  # fmt: skip
    """One row per delivery: what the candidate knew before its month, the month, whether it was bad, and how many earlier orders there were."""
    ids = [UUID(int=place) for place in range(SUPPLIERS)]
    histories: Histories = {supplier: [] for supplier in ids}
    known, months, bad, earlier = [], [], [], []
    for month, row in enumerate(world):
        for supplier, deliveries in zip(ids, row, strict=True):
            if deliveries:
                values = number(histories[supplier], month, histories)
                for delivery in deliveries:
                    known.append(values)
                    months.append(month)
                    bad.append(is_bad(delivery))
                    earlier.append(len(histories[supplier]))
        for supplier, deliveries in zip(ids, row, strict=True):
            histories[supplier] += deliveries
    return np.array(known, float), np.array(months, float), np.array(bad, float), np.array(earlier, float)


def calibration_error(chance: Numbers, bad: Numbers) -> float:
    """Ten groups of equal size, sorted by what was promised: the average distance between promise and reality."""
    order = np.argsort(chance, kind="stable")
    distances = [abs(chance[group].mean() - bad[group].mean()) for group in np.array_split(order, GROUPS)]
    return float(np.mean(distances))


def judge(name: str, number: Callable[..., list[float]], model: Any, world: list[list[list[Delivery]]]) -> dict[str, float]:  # fmt: skip
    """Learn on the first 18 months, then predict the last 6."""
    known, months, bad, earlier = table(world, number)
    learned = (months >= FIRST_LEARNED) & (months < LEARNING_MONTHS)
    asked = months >= LEARNING_MONTHS
    model.fit(known[learned], bad[learned])
    chance = model.predict_proba(known[asked])[:, 1]
    new = earlier[asked] < FEW
    return {
        "auc": round(float(roc_auc_score(bad[asked], chance)), 4),
        "auc_new_suppliers": round(float(roc_auc_score(bad[asked][new], chance[new])), 4),
        "calibration_error": round(calibration_error(chance, bad[asked]), 4),
        "deliveries": int(asked.sum()),
        "deliveries_new_suppliers": int(new.sum()),
        "share_bad": round(float(bad[asked].mean()), 4),
    }


def measure(seed: int = SEED) -> dict[str, Any]:
    """All three candidates in the same world."""
    world = simulate(seed)
    boosted = HistGradientBoostingClassifier(random_state=0)
    return {
        "seed": seed, "suppliers": SUPPLIERS, "shops": SHOPS, "months": MONTHS,
        "candidates": {
            "v1": judge("v1", v1_number, LogisticRegression(alpha=1e-6), world),
            "bayes": judge("bayes", our_number, LogisticRegression(alpha=1e-6), world),
            "boosted": judge("boosted", facts, boosted, world),
        },
    }  # fmt: skip


def main() -> None:
    """Print the result, and keep it with --write."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else "")
    parser.add_argument("--write", action="store_true")
    options = parser.parse_args()
    result = measure()
    text = json.dumps(result, indent=2) + "\n"
    print(text)
    if options.write:
        RESULTS.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
