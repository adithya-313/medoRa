"""Unit tests for the Phase 5 showcase: it must not say PASS when something is missing or wrong."""

from __future__ import annotations

import dataclasses
import json

import pytest

from bench.adr008.write_adr import choose, failed_rules
from cloud.billing.pricing import price_cart
from showcase.phase0 import FAIL, NOT_RUN, PASS, CheckResult
from showcase.phase5 import GATES, SHOWN_BILLS, compare_amounts, compute_phase5_gates, read_cart
from tools.billing.write_golden_bills import GOLDEN_FILE

pytestmark = pytest.mark.unit


def make_check(check_id: str, status: str = PASS) -> CheckResult:
    """Build a finished check."""
    return CheckResult(check_id, check_id, "c", "cmd", 0, status, "", {"n": "1"}, [], [], 1.0, "how")


def test_gates_need_every_check() -> None:
    """A failed check fails its gate, and a missing one is shown as NOT RUN."""
    assert all(gate.passed for gate in compute_phase5_gates([make_check(name) for _, name, _ in GATES]))
    gates = compute_phase5_gates([make_check("race", FAIL)])
    assert [gate.status for gate in gates] == [NOT_RUN, NOT_RUN, FAIL, NOT_RUN]


def test_a_single_wrong_paisa_is_seen() -> None:
    """The comparison on the page looks at every amount of the bill."""
    stored = json.loads(GOLDEN_FILE.read_text(encoding="utf-8"))[SHOWN_BILLS[0] - 1]
    bill = price_cart(read_cart(stored["cart"]))
    pairs = compare_amounts(bill, stored["expected"])
    assert len(pairs) == 5 * len(bill.lines) + 3
    assert all(calculated == expected for _, calculated, expected in pairs)
    changed = dataclasses.replace(bill, payable_paise=bill.payable_paise + 1)
    assert [
        name
        for name, calculated, expected in compare_amounts(changed, stored["expected"])
        if calculated != expected
    ] == ["payable"]


def result(p95: float | None = None, **broken: bool) -> dict[str, object]:
    """Measured values of one candidate of ADR-008."""
    rules = {
        "H1_no_oversell": True,
        "H2_all_units_sold": True,
        "H3_no_errors": True,
        "H4_survives_a_crash": True,
    }
    return rules | broken | ({} if p95 is None else {"p95_ms": p95})


def test_the_decision_follows_the_committed_rule() -> None:
    """Hard rules first, then speed; within 20% the simpler one; without speed the first that passes."""
    broken = result(1, H4_survives_a_crash=False)
    assert failed_rules(broken) == ["H4"]
    assert choose({"row_lock": result(), "version": result(), "reservation": broken}) == ("row_lock", False)
    assert choose({"row_lock": result(120), "version": result(100), "reservation": broken}) == (
        "row_lock",
        True,
    )
    assert choose({"row_lock": result(121), "version": result(100), "reservation": broken}) == (
        "version",
        True,
    )
    with pytest.raises(ValueError):
        choose(dict.fromkeys(("row_lock", "version", "reservation"), broken))
