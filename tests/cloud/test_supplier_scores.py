"""The supplier score: v1's eight flaws are gone, and the new rules do what their descriptions say."""

from __future__ import annotations

import importlib.util
import sys
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from types import ModuleType
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cloud.purchasing.scores import (
    FEW,
    KNOWN,
    UNKNOWN,
    USUAL_RATES,
    Delivery,
    average_rates,
    late_severity,
    lead_times,
    level,
    lost_margin_paise,
    quantile,
    score_supplier,
    shrunken_rates,
)
from tests.support import scorecard_v2

pytestmark = pytest.mark.unit
FLAWS = Path(__file__).parents[1] / "v1_flaws" / "test_scorecard_flaws.py"
TODAY = date(2026, 12, 28)


def load_flaw_tests() -> ModuleType:
    """Load the unchanged file of Phase 0, but with our score behind its adapter."""
    spec = importlib.util.spec_from_file_location("flaws_against_v2", FLAWS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    before = sys.modules.get("scorecard_adapter")
    sys.modules["scorecard_adapter"] = scorecard_v2
    try:
        spec.loader.exec_module(module)
    finally:
        if before is None:
            del sys.modules["scorecard_adapter"]
        else:
            sys.modules["scorecard_adapter"] = before
    return module


FLAW_TESTS: dict[str, Callable[[], None]] = {
    name: test for name, test in vars(load_flaw_tests()).items() if name.startswith("test_")
}


def test_all_nine_tests_of_phase_0_are_here() -> None:
    """Eight flaws and one control. If the file loses one, we notice."""
    assert len(FLAW_TESTS) == 9


@pytest.mark.parametrize("name", FLAW_TESTS)
def test_v1_flaw_is_gone(name: str) -> None:
    """These tests fail on v1 (Phase 0) and pass now, without a changed letter."""
    FLAW_TESTS[name]()


def order(
    days_ago: int = 10, late: int | None = 0, received: int = 100, months: float | None = 24
) -> Delivery:
    """An order of 100 tablets that was promised some days ago."""
    expected = TODAY - timedelta(days=days_ago)
    delivered = None if late is None else expected + timedelta(days=late)
    return Delivery(expected - timedelta(days=3), expected, delivered, 100, received, months)


def test_one_day_is_not_a_month() -> None:
    """The example of the file's description."""
    assert late_severity(0) == late_severity(-2) == 0
    assert late_severity(1) == pytest.approx(0.094, abs=0.001)
    assert late_severity(7) == 0.5
    assert late_severity(30) == pytest.approx(0.949, abs=0.001)
    one_day, one_month = ([order(late=days) for _ in range(5)] for days in (1, 30))
    assert (score_supplier(one_day, TODAY).score or 0) > (score_supplier(one_month, TODAY).score or 0) + 10


def test_few_orders_are_uncertain_and_many_are_not() -> None:
    """One bad order moves the rate a little, forty move it to the truth. The numbers are those of the description."""
    average = dict(USUAL_RATES) | {"late": 0.10}
    one = shrunken_rates([order(0, late=30)], TODAY, average)["late"]
    forty = shrunken_rates([order(0, late=30)] * 40, TODAY, average)["late"]
    assert (round(one, 2), round(forty, 2)) == (0.19, 0.81)
    assert score_supplier([], TODAY).basis == UNKNOWN
    assert score_supplier([order()], TODAY).basis == FEW
    assert score_supplier([order()] * 8, TODAY).basis == KNOWN


def test_an_order_that_is_not_due_says_nothing_and_one_that_never_came_does() -> None:
    """Waiting is no failure before the agreed day, and gets worse every day after it."""
    waiting = order(-3, late=None, received=0, months=None)
    assert score_supplier([waiting], TODAY).score is None
    week, month = (score_supplier([order(days, late=None, received=0)], TODAY).score or 0 for days in (7, 30))
    assert month < week < 91


def test_reason_names_the_worst_part() -> None:
    """The pharmacist reads one sentence."""
    assert score_supplier([order(late=9)] * 6, TODAY).reason == "6 of 6 orders came late"
    assert score_supplier([order(received=40)] * 6, TODAY).reason == "6 of 6 orders were incomplete"
    assert score_supplier([order(months=1)] * 6, TODAY).reason == "goods often come with a short expiry"
    assert score_supplier([order()] * 6, TODAY).reason == "6 orders, better than usual in everything"
    assert [level(score) for score in (None, 84, 85, 69)] == ["unknown", "watch", "good", "poor"]


def test_lead_times_for_the_reorder_point() -> None:
    """P50 and P90 of 1 to 10 days are 5 and 9. With fewer than five deliveries there is no answer."""
    deliveries = [order(late=days - 3) for days in range(1, 11)]
    assert lead_times(deliveries) == (5, 9)
    assert lead_times(deliveries[:4]) is None
    assert quantile([2, 3, 9], 0.5) == 3


def test_the_average_counts_every_supplier_once() -> None:
    """With fewer than five suppliers the usual rates are used."""
    good, bad = [order()] * 50, [order(late=30)] * 50
    assert average_rates({uuid4(): good, uuid4(): bad}, TODAY) == USUAL_RATES
    many = {uuid4(): good for _ in range(5)} | {uuid4(): bad for _ in range(5)}
    assert 0.35 < average_rates(many, TODAY)["late"] < 0.55


def test_lost_margin() -> None:
    """The example of the description; too much or too dear gives zero, never a gain."""
    assert lost_margin_paise(100, 80, 10, 1500, 1000) == 1000
    assert lost_margin_paise(100, 120, 10, 1500, 1000) == 0
    assert lost_margin_paise(100, 80, 10, 1000, 1500) == 0


deliveries_of_anybody = st.lists(
    st.builds(order, st.integers(0, 900), st.none() | st.integers(-5, 200), st.integers(0, 150), st.none() | st.floats(-2, 40)),
    max_size=30,
)  # fmt: skip


@given(deliveries_of_anybody, st.integers(0, 60))
def test_a_score_stays_in_its_limits_and_a_better_delivery_never_hurts(
    deliveries: list[Delivery], late: int
) -> None:
    """Always 0 to 100. The same history plus a punctual order is never worse than plus a late one."""
    good = score_supplier([*deliveries, order(late=0)], TODAY).score
    bad = score_supplier([*deliveries, order(late=late)], TODAY).score
    assert good is not None and bad is not None and 0 <= bad <= good <= 100
