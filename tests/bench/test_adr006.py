"""Unit tests for the decision rule of ADR-006 and its document."""

from __future__ import annotations

import json
from typing import Any

import pytest

from bench.adr006.run_benchmark import RESULTS_PATH, decide
from bench.adr006.write_adr import DOCUMENT, build

pytestmark = pytest.mark.unit

RULES = ("H1", "H2", "H3", "H4", "H5")


def result(memory: float, *broken: str) -> dict[str, Any]:
    """A candidate's result with some broken rules."""
    return {rule: {"passed": rule not in broken} for rule in RULES} | {"memory_mib": memory}


def test_the_smallest_candidate_that_passes_wins() -> None:
    """Memory decides only among those that break no rule."""
    everything = {"keycloak": result(600), "zitadel": result(100), "supabase": result(10, "H3")}
    assert decide(everything)["winner"] == "zitadel"
    assert decide(everything)["failed_rules"]["supabase"] == ["H3"]


@pytest.mark.parametrize("rule", RULES)
def test_every_rule_can_disqualify(rule: str) -> None:
    """If every candidate breaks a rule, there is no winner."""
    everything = {name: result(1, rule) for name in ("keycloak", "zitadel", "supabase")}
    assert decide(everything) == {"winner": None, "failed_rules": dict.fromkeys(everything, [rule])}


def test_the_document_matches_the_results() -> None:
    """The committed decision and text follow from the committed measurements."""
    results = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    assert decide(results) == results["decision"]
    assert DOCUMENT.read_text(encoding="utf-8") == build(results)
    with pytest.raises(ValueError, match="rewrite it"):
        build(results | {"decision": {"winner": "zitadel", "failed_rules": {}}})


def test_times_are_shown_only_when_all_are_there() -> None:
    """Numbers from other computers are never saved, so the document says that they are missing."""
    results = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
    times = {"login_p95_ms": 123.4, "refresh_p95_ms": 45.6}
    complete = results | {name: results[name] | times for name in ("keycloak", "zitadel", "supabase")}
    assert "| keycloak | 123 | 46 |" in build(complete)
    del complete["zitadel"]["login_p95_ms"]
    assert "not measured yet" in build(complete)
