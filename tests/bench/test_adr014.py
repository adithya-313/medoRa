"""The document of ADR-014 says what was measured, the decision follows its rule, and the invented world stays the same."""

from __future__ import annotations

import json
from typing import Any

import pytest

from bench.adr014.simulate import MONTHS, SUPPLIERS, is_bad, simulate
from bench.adr014.write_adr import DOCUMENT, RESULTS, choose, failed_rules, text

pytestmark = pytest.mark.unit


def results(**changes: dict[str, float]) -> dict[str, dict[str, float]]:
    """Three candidates of which all would keep the measured rules."""
    fine = {"auc": 0.7, "calibration_error": 0.01}
    return {"v1": fine | {"auc": 0.5}, "bayes": dict(fine), "boosted": dict(fine)} | changes


def test_the_document_is_up_to_date() -> None:
    """Numbers and text belong together."""
    assert text(json.loads(RESULTS.read_text(encoding="utf-8"))) == DOCUMENT.read_text(encoding="utf-8")


def test_the_decision_follows_the_rule() -> None:
    """Ours, unless it is hardly better than v1 or promises wrong numbers. Then nothing is shown, and never v1's formula."""
    assert choose(results()) == "bayes"
    assert choose(results(bayes={"auc": 0.519, "calibration_error": 0.01})) is None
    assert choose(results(bayes={"auc": 0.7, "calibration_error": 0.051})) is None
    assert "H4 (no orders count as perfect)" in failed_rules("v1", results())


def test_the_world_is_always_the_same_and_not_trivial() -> None:
    """The same seed gives the same deliveries; about a quarter of them are bad."""
    one, two = simulate(), simulate()
    assert one == two and len(one) == MONTHS and all(len(month) == SUPPLIERS for month in one)
    deliveries: list[Any] = [delivery for month in one for row in month for delivery in row]
    assert 0.15 < sum(map(is_bad, deliveries)) / len(deliveries) < 0.35
