"""Every rule blocks, warns and allows as agreed in tests/support/rule_matrix.py, and names the right paragraph."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from cloud.billing.fefo import NEAR_EXPIRY_DAYS
from cloud.compliance.rules import ALLOW, FACTS, Decision, Fact, Rule, decide, rule_from_texts
from data.master.curated import read_curated
from data.master.tables import split_list
from tests.support.rule_matrix import CASES, ORDINARY, RuleCase

pytestmark = pytest.mark.unit


def read_rules() -> list[Rule]:
    """The rules as they are loaded into the database."""
    lists = ("applies_to", "broken_if")
    rows = read_curated()["compliance_rules"]
    return [rule_from_texts(row | {name: split_list(row[name]) for name in lists}) for row in rows]


RULES = read_rules()


def answer(key: str, facts: dict[str, Fact], day: date) -> Decision | None:
    """What one rule says about a sale; None if it does not concern it."""
    found = [decision for decision in decide(RULES, ORDINARY | facts, day) if decision.rule_key == key]
    assert len(found) <= 1
    return found[0] if found else None


def variants(case: RuleCase, facts: dict[str, Fact]) -> list[dict[str, Fact]]:
    """The same sale for every prescription class that the case names."""
    return [facts | {"prescription_class": name} for name in case.classes] or [facts]


def test_the_matrix_has_every_rule_exactly_once() -> None:
    """A new rule without a case, or a case without its rule, stops here."""
    assert sorted(case.key for case in CASES) == sorted(rule.key for rule in RULES)
    assert set(ORDINARY) == set(FACTS)


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.key)
def test_a_broken_rule_blocks_or_warns_with_its_paragraph(case: RuleCase) -> None:
    for facts in variants(case, case.broken):
        decision = answer(case.key, facts, case.day)
        assert decision is not None
        assert (decision.outcome, decision.citation) == (case.outcome, case.citation)
        assert decision.reason.endswith(".")
        assert decision.remedy.endswith(".")


@pytest.mark.parametrize(
    "case", [case for case in CASES if not case.never_broken_alone], ids=lambda case: case.key
)
def test_a_rule_that_is_kept_allows(case: RuleCase) -> None:
    for facts in variants(case, case.kept):
        decision = answer(case.key, facts, case.day)
        assert decision is not None
        assert decision.outcome == ALLOW


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.key)
def test_a_rule_is_silent_about_other_sales(case: RuleCase) -> None:
    assert case.not_concerned is not None
    assert answer(case.key, case.not_concerned, case.day) is None


@pytest.mark.parametrize(
    "case", [case for case in CASES if case.day > date(2026, 12, 27)], ids=lambda case: case.key
)
def test_a_coming_rule_waits_for_its_day(case: RuleCase) -> None:
    assert answer(case.key, case.broken, case.day - timedelta(days=1)) is None


def test_an_ordinary_sale_has_no_warning() -> None:
    """Too many warnings teach people to click them away."""
    assert {decision.outcome for decision in decide(RULES, ORDINARY, date(2028, 12, 1))} == {ALLOW}


def test_near_expiry_means_the_same_everywhere() -> None:
    """The choice of a batch (Phase 5) and the warning at the counter use the same number of days."""
    (rule,) = [rule for rule in RULES if rule.key == "expiry.soon"]
    assert rule.broken_if[0].values == (str(NEAR_EXPIRY_DAYS),)


def test_warnings_never_block() -> None:
    """Rule 9 of the project: apart from what the law forbids, the pharmacist decides."""
    may_block = {rule.key.partition(".")[0] for rule in RULES if rule.outcome == "block"}
    assert may_block == {"ban", "recall", "expiry", "prescription"}
