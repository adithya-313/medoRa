"""The rule language itself: what it understands, what it refuses, and how it decides."""

from __future__ import annotations

import re
from datetime import date
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cloud.compliance.rules import (
    ALLOW,
    BLOCK,
    WARN,
    Decision,
    Fact,
    RuleError,
    decide,
    is_true,
    read_condition,
    rule_from_texts,
    worst,
)
from tests.support.rule_matrix import ORDINARY
from tools.compliance.write_shared_cases import FILE, make_file

pytestmark = pytest.mark.unit
DAY = date(2026, 12, 27)


def row(**changes: Any) -> dict[str, Any]:
    """A valid row of the rule table."""
    return {
        "rule_key": "test.rule",
        "outcome": "block",
        "applies_to": ["ban is not none"],
        "broken_if": ["ban is banned"],
        "reason": "Reason.",
        "remedy": "Remedy.",
        "citation": "Law 1",
        "document_key": "law",
        "starts_on": "2026-01-01",
        "ends_on": None,
    } | changes


@pytest.mark.parametrize(
    ("text", "fact", "expected"),
    [
        ("ban is banned", "banned", True),
        ("ban is banned", "check", False),
        ("ban is not none", "none", False),
        ("ban is not none", "check", True),
        ("ban in check, banned", "banned", True),
        ("ban in check,banned", "none", False),
        ("packs above 10", 10, False),
        ("packs above 10", 11, True),
        ("days_to_expiry below 0", 0, False),
        ("days_to_expiry below 0", -1, True),
        ("days_to_expiry above -5", -4, True),
        ("days_to_expiry below 0", None, False),
        ("days_to_expiry above 0", None, False),
        ("pharmacist_approval is yes", True, True),
        ("pharmacist_approval is yes", False, False),
        ("pharmacist_approval is no", False, True),
        ("pharmacist_approval is no", None, False),
        ("patient_name is missing", None, True),
        ("patient_name is missing", " \t", True),
        ("patient_name is missing", "0", False),
        ("patient_name is given", "Ravi", True),
        ("patient_name is given", "", False),
        ("packs is missing", 0, False),
        ("prescription_copy_kept is missing", False, False),
        ("  packs   above 3 ", 4, True),
    ],
)
def test_conditions(text: str, fact: Fact, expected: bool) -> None:
    condition = read_condition(text)
    assert is_true(condition, ORDINARY | {condition.fact: fact}) is expected


@pytest.mark.parametrize(
    "text",
    [
        "",
        "ban",
        "ban banned",
        "ban is",
        "ban is ",
        "ban are banned",
        "bann is banned",  # misspelt fact
        "ban above 3",  # a word cannot be above a number
        "ban is a, b",  # a list needs "in"
        "ban in a,,b",
        "packs is 3",
        "packs above three",
        "packs above 3.5",
        "packs above ٣",  # a digit of another script
        "packs above --3",
        "pharmacist_approval is true",
        "patient_name is Ravi",  # a rule never looks at the content of a free text
        "pharmacist_approval in yes, no",
    ],
)
def test_nonsense_is_refused_when_it_is_read(text: str) -> None:
    # The message repeats the condition, so that its author finds it among all others.
    with pytest.raises(RuleError, match=re.escape(repr(text))):
        read_condition(text)


@pytest.mark.parametrize(
    "changes",
    [
        {"outcome": "allow"},
        {"outcome": "stop"},
        {"broken_if": []},
        {"reason": " "},
        {"remedy": ""},
        {"citation": ""},
        {"document_key": ""},
        {"rule_key": ""},
        {"ends_on": "2026-01-01"},
        {"ends_on": "2025-12-31"},
        {"applies_to": ["ban is"]},
    ],
)
def test_a_rule_that_cannot_work_is_refused(changes: dict[str, Any]) -> None:
    with pytest.raises(RuleError):
        rule_from_texts(row(**changes))


def test_all_conditions_must_be_true() -> None:
    rule = rule_from_texts(
        row(applies_to=["ban is not none", "packs above 1"], broken_if=["packs above 5", "ban is check"])
    )
    outcomes = {
        packs: [found.outcome for found in decide([rule], ORDINARY | {"ban": "check", "packs": packs}, DAY)]
        for packs in (1, 2, 6)
    }
    assert outcomes == {1: [], 2: [ALLOW], 6: [BLOCK]}
    assert decide([rule], ORDINARY | {"ban": "banned", "packs": 6}, DAY)[0].outcome == ALLOW


def test_a_rule_without_applies_to_concerns_everybody() -> None:
    rule = rule_from_texts(row(applies_to=[]))
    assert decide([rule], ORDINARY, DAY)[0].outcome == ALLOW


def test_first_and_last_day() -> None:
    """The day in ends_on is already free of the rule, so an old and a new version of a rule never overlap."""
    rule = rule_from_texts(row(starts_on="2026-12-27", ends_on=date(2026, 12, 29), applies_to=[]))
    assert [len(decide([rule], ORDINARY, date(2026, 12, day))) for day in (26, 27, 28, 29)] == [0, 1, 1, 0]


def test_a_forgotten_fact_is_an_error_and_not_an_allowed_sale() -> None:
    rule = rule_from_texts(row())
    with pytest.raises(KeyError):
        decide([rule], {}, DAY)


def test_the_detail_explains_only_the_broken_rule() -> None:
    rules = [rule_from_texts(row()), rule_from_texts(row(rule_key="other", broken_if=["packs above 100"]))]
    details = {"ban": "S.O. 254(E)", "packs": "many"}
    found = decide(rules, ORDINARY | {"ban": "banned"}, DAY, details)
    assert [(decision.outcome, decision.detail) for decision in found] == [
        (BLOCK, "S.O. 254(E)"),
        (ALLOW, None),
    ]
    assert decide(rules, ORDINARY | {"ban": "banned"}, DAY)[0].detail is None


@given(st.lists(st.sampled_from([ALLOW, WARN, BLOCK])))
def test_the_worst_answer_counts(outcomes: list[str]) -> None:
    decisions = [Decision("r", outcome, "", "", "") for outcome in outcomes]
    order = [ALLOW, WARN, BLOCK]
    assert worst(decisions) == max(outcomes, key=order.index, default=ALLOW)


def test_the_file_for_the_counter_is_up_to_date() -> None:
    """If this fails after a change of a rule: python -m tools.compliance.write_shared_cases, then look at the difference in git."""
    assert FILE.read_text(encoding="utf-8") == make_file()


def test_several_explanations_are_joined() -> None:
    """A rule that is broken because of two facts names both."""
    rule = rule_from_texts(row(applies_to=[], broken_if=["ban is banned", "recall is frozen"]))
    facts = ORDINARY | {"ban": "banned", "recall": "frozen"}
    (found,) = decide([rule], facts, DAY, {"ban": "S.O. 1", "recall": "alert 7"})
    assert found.detail == "S.O. 1; alert 7"
