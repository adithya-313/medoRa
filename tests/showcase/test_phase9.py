"""Unit tests for the Phase 9 showcase: a missed target must turn its gate red."""

from __future__ import annotations

import dataclasses

import pytest

from showcase.phase0 import FAIL, NOT_RUN, PASS, CommandResult
from showcase.phase9 import (
    GATES,
    check_files,
    check_suppliers,
    compute_phase9_gates,
    example_suppliers,
    history,
)
from tools.importing.match_rate import MatchRate, measure

pytestmark = pytest.mark.unit
GOOD = MatchRate(1_000, 569, (), 1_000, (("dolo", None),))


def runner(arguments: list[str], timeout_seconds: int) -> CommandResult:
    """Pretends that all tests have passed."""
    return CommandResult(
        arguments=arguments, exit_code=0, output="3 passed", seconds=0.1, timed_out=False, error=""
    )


def test_nothing_ran_means_not_run() -> None:
    assert [gate.status for gate in compute_phase9_gates([])] == [NOT_RUN] * len(GATES)


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({}, PASS),
        ({"alone": 499}, FAIL),
        ({"alone_next_time": 999}, FAIL),
        ({"wrong": tuple((str(number), "x") for number in range(6))}, FAIL),
    ],
)
def test_a_missed_target_is_shown(change: dict[str, object], status: str) -> None:
    rate = dataclasses.replace(GOOD, **change)  # type: ignore[arg-type]
    assert check_files(runner, rate).status == status


def test_the_measured_match_rate_keeps_its_targets() -> None:
    """The real measurement: 1,000 names, and not one of them finds a wrong medicine without a question."""
    rate = measure()
    assert rate.is_good and rate.wrong == ()


def test_the_leaderboard_uses_what_it_says() -> None:
    """The invented suppliers have exactly the numbers in their names."""
    for name, (orders, bad, days) in example_suppliers().items():
        deliveries = history(name, orders, bad, days)
        assert len(deliveries) == orders
        assert sum(one.delivered_on != one.expected_on for one in deliveries) == bad
    assert check_suppliers(runner).status == PASS
