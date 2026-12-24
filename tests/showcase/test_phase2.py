"""Unit tests for the Phase 2 showcase: it must not say PASS when something is missing."""

from __future__ import annotations

import pytest

import showcase.__main__ as showcase_main
from showcase.phase0 import FAIL, NOT_RUN, PASS, CheckResult, CommandResult
from showcase.phase1 import CheckRecorder
from showcase.phase2 import GATES, compute_phase2_gates, run_phase2, run_tests

pytestmark = pytest.mark.unit


def make_check(check_id: str, status: str = PASS, notes: list[str] | None = None) -> CheckResult:
    """Build a finished check."""
    return CheckResult(check_id, check_id, "c", "cmd", 0, status, "", {"n": "1"}, notes or [], [], 1.0, "how")


def test_gates_need_every_check() -> None:
    """All checks passed gives all gates passed; a missing or failed one is shown and does not count."""
    checks = [make_check(check_id) for _, check_id, _ in GATES]
    assert all(gate.passed for gate in compute_phase2_gates(checks))
    gates = compute_phase2_gates([make_check("build", FAIL, ["broken"])])
    assert [gate.status for gate in gates] == [FAIL] + [NOT_RUN] * (len(GATES) - 1)
    assert gates[0].detail == "broken"
    assert not any(gate.passed for gate in gates)


@pytest.mark.parametrize(
    ("exit_code", "output", "passes"),
    [
        (0, "12 passed in 1.00s", True),
        (0, "11 passed, 1 skipped in 1.00s", False),
        (0, "no tests ran", False),
        (1, "11 passed, 1 failed in 1.00s", False),
        (5, "", False),
    ],
)
def test_only_a_complete_test_run_counts(exit_code: int, output: str, passes: bool) -> None:
    """Skipped tests or an empty selection prove nothing."""
    record = CheckRecorder("x", "x", "x", "x")
    run_tests(
        record, lambda arguments, timeout: CommandResult(arguments, exit_code, output, 1.0, False, ""), []
    )
    assert (record.finish().status == PASS) is passes


def test_phase_two_can_be_chosen_on_the_command_line() -> None:
    """The command line knows the phase."""
    assert showcase_main.runner_for(2) is run_phase2
