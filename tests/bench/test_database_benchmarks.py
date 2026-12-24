"""Unit tests for the decision rules and helpers of the ADR-004 and ADR-005 benchmarks.

The rules are checked with made-up numbers. That proves the script applies the committed criteria, whatever the
real measurements turn out to be.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from bench.adr004 import run_benchmark as adr004
from bench.adr005 import run_benchmark as adr005
from bench.postgres_tools import percentile, time_repeated, update_json

pytestmark = pytest.mark.unit


def stock_result(**changes: Any) -> dict[str, Any]:
    """Numbers of a candidate that sits exactly on every ADR-004 limit, with some of them changed."""
    result: dict[str, Any] = {
        "correct_after_concurrent_writes": True,
        "one_product": {"p95_ms": 10.0},
        "whole_list": {"p95_ms": 200.0},
        "writes_per_second": 500.0,
    }
    return result | changes


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, []),
        ({"correct_after_concurrent_writes": False}, ["H1"]),
        ({"one_product": {"p95_ms": 10.1}}, ["H2"]),
        ({"whole_list": {"p95_ms": 200.1}}, ["H3"]),
        ({"writes_per_second": 499.9}, ["H4"]),
    ],
)
def test_adr004_limits_match_the_criteria(changes: dict[str, Any], expected: list[str]) -> None:
    """A value exactly on the limit passes ("at most", "at least"); one step beyond it fails."""
    assert adr004.failed_rules(stock_result(**changes)) == expected


def test_adr004_prefers_the_simplest_candidate_that_passes() -> None:
    """Speed does not matter once the limits are met: derived beats materialised beats snapshot."""
    slow, good = stock_result(whole_list={"p95_ms": 900.0}), stock_result()
    everything = {"derived": good, "materialised": good, "snapshot": good}
    assert adr004.decide(everything)["winner"] == "derived"
    assert adr004.decide(everything | {"derived": slow})["winner"] == "materialised"
    assert adr004.decide(everything | {"derived": slow, "materialised": slow})["winner"] == "snapshot"
    assert adr004.decide(dict.fromkeys(everything, slow))["winner"] is None


def chain_result(speed: float, **changes: Any) -> dict[str, Any]:
    """Numbers of an ADR-005 candidate that passes every rule, with some of them changed."""
    result: dict[str, Any] = {
        "no_forks": True,
        "tampering_detected": {"edit": 100, "delete": 100, "reorder": 100},
        "verification": {"tenant_can_verify_alone": True},
        "entries_per_second": {"different_tenants": speed},
    }
    return result | changes


def test_adr005_takes_the_faster_candidate_among_those_that_pass() -> None:
    """A broken hard rule cannot be made up for with speed."""
    assert adr005.decide({"per_tenant": chain_result(10), "global": chain_result(20)})["winner"] == "global"
    for broken in (
        {"no_forks": False},
        {"tampering_detected": {"edit": 100, "delete": 99, "reorder": 100}},
        {"verification": {"tenant_can_verify_alone": False}},
    ):
        results = {"per_tenant": chain_result(10), "global": chain_result(20, **broken)}
        assert adr005.decide(results)["winner"] == "per_tenant"


def test_percentile_uses_a_measured_value() -> None:
    """With the values 1 to 100, p95 is 95 and p50 is 50; no value in between is invented."""
    values = [float(number) for number in range(100, 0, -1)]
    assert percentile(values, 95) == 95.0
    assert percentile(values, 50) == 50.0
    assert percentile([7.0], 95) == 7.0
    with pytest.raises(ValueError, match="no values"):
        percentile([], 95)


def test_time_repeated_does_not_count_the_warm_up() -> None:
    """The first call only fills the caches: 3 repetitions mean 4 calls."""
    calls: list[int] = []
    result = time_repeated(calls.append, 3)
    assert calls == [0, 0, 1, 2]
    assert result["p50_ms"] <= result["p95_ms"]


def test_update_json_keeps_the_results_of_earlier_steps(tmp_path: Path) -> None:
    """Each benchmark step adds its part to one file."""
    path = tmp_path / "results" / "results.json"
    update_json(path, ["rows", "1000000", "derived"], 1)
    update_json(path, ["rows", "1000000", "snapshot"], 2)
    text = path.read_text(encoding="utf-8")
    assert '"derived": 1' in text
    assert '"snapshot": 2' in text
