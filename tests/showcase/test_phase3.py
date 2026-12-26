"""Unit tests for the Phase 3 showcase: it must not say PASS when something is missing or wrong."""

from __future__ import annotations

import httpx
import pytest

import showcase.__main__ as showcase_main
from showcase.phase0 import FAIL, NOT_RUN, PASS, CheckResult, CommandResult, Grid, GridCell
from showcase.phase3 import (
    COLUMNS,
    GATES,
    check_offline,
    compute_phase3_gates,
    run_phase3,
    shows_nothing,
    was_unauthorised,
)
from showcase.render import render_grid
from tests.support.permission_matrix import ACTIONS, APPS, CELLS, ROLES, is_allowed

pytestmark = pytest.mark.unit


def make_check(check_id: str, status: str = PASS) -> CheckResult:
    """Build a finished check."""
    return CheckResult(check_id, check_id, "c", "cmd", 0, status, "", {"n": "1"}, [], [], 1.0, "how")


def test_gates_need_every_check() -> None:
    """A failed check fails its gate, and a missing one is shown as NOT RUN."""
    assert all(
        gate.passed for gate in compute_phase3_gates([make_check(check_id) for _, check_id, _ in GATES])
    )
    gates = compute_phase3_gates([make_check("grid", FAIL)])
    assert [gate.status for gate in gates] == [NOT_RUN, FAIL, NOT_RUN, NOT_RUN, NOT_RUN, NOT_RUN]
    assert not any(gate.passed for gate in gates)


def test_the_grid_shows_every_role() -> None:
    """No role is missing from the page."""
    assert {role for role, _, _ in COLUMNS} == set(ROLES)


def test_the_matrix_is_read_as_written() -> None:
    """The hand-written matrix has a cell for every pair, and its letters mean what the comment says."""
    assert len(CELLS) == len(ROLES) * len(ACTIONS) == 7 * 15
    assert [app for app in APPS if is_allowed("owner", "sale.record", app)] == ["desktop"]
    assert [app for app in APPS if is_allowed("owner", "stock.read", app)] == ["desktop", "owner"]
    assert not is_allowed("sentinel_admin", "stock.read", "admin")
    assert is_allowed("sentinel_admin", "stock.read", "admin", has_consent=True)
    assert not is_allowed("sentinel_admin", "stock.read", "desktop", has_consent=True)


@pytest.mark.parametrize(
    ("status", "content", "is_unknown", "is_empty"),
    [(401, {}, True, False), (403, {}, False, True), (404, {}, False, True), (200, [], False, True)],
)
def test_refusals_are_recognised(status: int, content: object, is_unknown: bool, is_empty: bool) -> None:
    """Only real refusals count as refused; data or a crash does not."""
    answer = httpx.Response(status, json=content)
    assert was_unauthorised(answer) is is_unknown
    assert shows_nothing(answer) is is_empty
    for got_through in (httpx.Response(200, json=[1]), httpx.Response(500, json={})):
        assert not was_unauthorised(got_through)
        assert not shows_nothing(got_through)


def test_a_table_is_escaped_and_must_fit() -> None:
    """Text from answers cannot become page code, and a shifted row or unknown colour is an error."""
    page = render_grid(Grid(["<a>"], [("row", [GridCell("<b>", "wrong")])]))
    assert "&lt;a&gt;" in page
    assert '<td class="wrong">&lt;b&gt;</td>' in page
    for cells in ([], [GridCell("x"), GridCell("y")], [GridCell("x", "unknown")]):
        with pytest.raises(ValueError, match="does not fit"):
            render_grid(Grid(["a"], [("row", cells)]))


@pytest.mark.parametrize(
    ("node_exit", "node_output", "passes"),
    [(0, "# pass 7", True), (0, "# pass 6", False), (1, "# pass 7", False)],
)
def test_the_offline_check_needs_both_languages(node_exit: int, node_output: str, passes: bool) -> None:
    """A failed or shortened run of the desktop's tests is not a pass."""

    def runner(arguments: list[str], timeout: int) -> CommandResult:
        """Answer like node or like pytest."""
        if arguments[0] == "node":
            return CommandResult(arguments, node_exit, node_output, 1.0, False, "")
        return CommandResult(arguments, 0, "5 passed in 1.00s", 1.0, False, "")

    assert (check_offline(runner).status == PASS) is passes


def test_phase_three_can_be_chosen_on_the_command_line() -> None:
    """The command line knows the phase."""
    assert showcase_main.runner_for(3) is run_phase3
