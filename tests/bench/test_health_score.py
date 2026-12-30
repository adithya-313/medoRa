"""The weights of the health score come from the measurement, and the document says the same."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from bench.health_score.run import RESULTS, choose, correlation, ranks
from bench.health_score.write_doc import DOCUMENT, text
from cloud.owner.health import RULES

pytestmark = pytest.mark.unit
RESULT = json.loads(RESULTS.read_text(encoding="utf-8"))


def test_the_program_uses_the_measured_weights() -> None:
    """numbers.yaml, results and document belong together."""
    assert choose(RESULT["candidates"]) == RESULT["chosen"]
    assert RULES["points"] == RESULT["weights"][RESULT["chosen"]]
    assert Path(DOCUMENT).read_text(encoding="utf-8") == text(RESULT)


def test_the_decision_rule() -> None:
    """A later candidate must be clearly better, and a candidate that breaks a limit is out."""

    def found(value: float) -> dict[str, float]:
        return {"expiry_loss": value, "has_finding": value, "leaves": value}

    assert choose({"equal": found(-0.30), "drawn": found(-0.31), "fitted": found(-0.315)}) == "equal"
    assert choose({"equal": found(-0.30), "drawn": found(-0.31), "fitted": found(-0.33)}) == "fitted"
    assert choose({"equal": found(-0.30) | {"leaves": -0.09}, "drawn": found(-0.2)}) == "drawn"
    assert choose({"equal": found(-0.05)}) is None


def test_rank_correlation() -> None:
    """Known answers, also with equal values."""
    assert ranks([30, 10, 10]) == [3.0, 1.5, 1.5]
    assert correlation(ranks([1, 2, 3]), ranks([5, 50, 500])) == pytest.approx(1)
    # 1, 2, 3, 4 against 2, 1, 4, 3: 1 - 6 * 4 / (4 * 15) = 0.6
    assert correlation(ranks([1, 2, 3, 4]), ranks([2, 1, 4, 3])) == pytest.approx(0.6)
