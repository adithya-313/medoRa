"""Unit tests for the Phase 6 showcase: it must not say PASS when something is missing or wrong."""

from __future__ import annotations

import json
from typing import Any

import pytest

from bench.adr009.reference import expected_answers
from bench.adr009.run_benchmark import RESULTS_PATH
from bench.adr009.write_adr import DOCUMENT, choose, failed_rules, text
from cloud.compliance.rules import decide
from showcase import phase6
from showcase.phase0 import FAIL, NOT_RUN, PASS, CheckResult
from showcase.phase6 import GATES, check_matrix, compute_phase6_gates, current_rules, illegal_sales
from tests.support.rule_matrix import CASES, ORDINARY

pytestmark = pytest.mark.unit


def make_check(check_id: str, status: str = PASS) -> CheckResult:
    """Build a finished check."""
    return CheckResult(check_id, check_id, "c", "cmd", 0, status, "", {"n": "1"}, [], [], 1.0, "how")


def test_gates_need_every_check() -> None:
    assert all(gate.passed for gate in compute_phase6_gates([make_check(name) for _, name, _ in GATES]))
    gates = compute_phase6_gates([make_check("recall", FAIL)])
    assert [gate.status for gate in gates] == [NOT_RUN, NOT_RUN, NOT_RUN, FAIL, NOT_RUN]


def test_the_page_says_that_people_have_not_looked_yet() -> None:
    """The registers count as reviewed only when a person has written it down. This test changes on that day."""
    assert not phase6.PEOPLE_FILE.exists()


def test_a_missing_rule_fails_the_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    """One rule less in the table, or a rule without a case, must be seen on the page."""
    monkeypatch.setattr(phase6, "run_tests", lambda *_: None)

    class NoRunner:
        """Stands for Node: every command works."""

        def run(self, *_: Any, **__: Any) -> Any:
            """Not used, because the record's run is replaced as well."""

    monkeypatch.setattr(phase6.CheckRecorder, "run", lambda *_: None)
    monkeypatch.setattr(phase6.CheckRecorder, "expect_exit", lambda *_: True)
    assert check_matrix(NoRunner()).status == PASS  # type: ignore[arg-type]
    rules = current_rules()
    monkeypatch.setattr(phase6, "current_rules", lambda: rules[1:])
    assert check_matrix(NoRunner()).status == FAIL  # type: ignore[arg-type]
    monkeypatch.setattr(phase6, "current_rules", lambda: rules)
    monkeypatch.setattr(phase6, "CASES", CASES[1:])
    assert check_matrix(NoRunner()).status == FAIL  # type: ignore[arg-type]


def test_there_are_twenty_different_attempts() -> None:
    """19 in the list; the twentieth is the prescription that is used twice."""
    assert len({sale.name for sale in illegal_sales()}) == 19
    assert {sale.rule for sale in illegal_sales()} <= {rule.key for rule in current_rules()}


# --- ADR-009


def test_the_reference_agrees_with_the_matrix() -> None:
    """The reference of the benchmark is itself checked with the cases that were compared with the law."""
    for case in CASES:
        facts = ORDINARY | case.broken
        answers = expected_answers(facts, case.day)
        assert answers == {
            found.rule_key: found.outcome for found in decide(current_rules(), facts, case.day)
        }


def results(speeds: dict[str, float] | None = None, **broken: str) -> dict[str, Any]:
    """Measured values where every candidate passes, except for the named rules."""
    names = (
        "H1_right",
        "H2_explains_itself",
        "H3_updates_without_release",
        "H4_same_at_the_counter",
        "H5_wrong_rules_refused",
    )
    candidates = {
        candidate: {name: name[:2] != broken.get(candidate) for name in names}
        for candidate in ("table", "zen", "opa")
    }
    return {"candidates": candidates} | ({} if speeds is None else {"p95_ms": speeds})


def test_the_decision_follows_the_committed_rule() -> None:
    """Hard rules, then the budget of 5 ms, then the smallest installation; without speed the first that passes."""
    assert failed_rules(results(zen="H5")["candidates"]["zen"]) == ["H5"]
    assert choose(results()) == ("table", False)
    assert choose(results(table="H1")) == ("zen", False)
    fast = {"table": 1.0, "zen": 1.0, "opa": 1.0}
    assert choose(results(fast)) == ("table", True)
    assert choose(results(fast | {"table": 5.0})) == ("zen", True)
    with pytest.raises(ValueError, match="hard rules"):
        choose(results(table="H1", zen="H1", opa="H4"))
    with pytest.raises(ValueError, match="fast enough"):
        choose(results(dict.fromkeys(fast, 9.0)))


def test_the_document_is_up_to_date() -> None:
    """python -m bench.adr009.write_adr"""
    assert DOCUMENT.read_text(encoding="utf-8") == text(json.loads(RESULTS_PATH.read_text(encoding="utf-8")))
