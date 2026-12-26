"""Unit tests for the Phase 4 showcase: it must not say PASS when something is missing or wrong."""

from __future__ import annotations

import pytest

from bench.adr007.write_adr import choose, failed_limits
from data.master.curated import read_curated
from data.master.difference import report
from showcase.phase0 import FAIL, NOT_RUN, PASS, CheckResult
from showcase.phase4 import GATES, before_the_june_ban, compute_phase4_gates

pytestmark = pytest.mark.unit


def make_check(check_id: str, status: str = PASS) -> CheckResult:
    """Build a finished check."""
    return CheckResult(check_id, check_id, "c", "cmd", 0, status, "", {"n": "1"}, [], [], 1.0, "how")


def test_gates_need_every_check() -> None:
    """A failed check fails its gate, and a missing one is shown as NOT RUN."""
    assert all(gate.passed for gate in compute_phase4_gates([make_check(name) for _, name, _ in GATES]))
    gates = compute_phase4_gates([make_check("names", FAIL)])
    assert [gate.status for gate in gates] == [NOT_RUN, FAIL, NOT_RUN, NOT_RUN]


def test_the_difference_shows_all_16_bans() -> None:
    """The page's example contains exactly what June 2026 brought."""
    tables = read_curated()
    text = report(before_the_june_ban(tables), tables)
    assert text.count("NEW BAN") == 16
    assert text.count("NEW RULE") == 1


def result(
    top1: float, top5: float = 99, wrong: float = 0, held_out: float = 95, asks: float = 96
) -> dict[str, object]:
    """Measured values of one method."""
    everything = {"top1": top1, "top5": top5, "sure_and_wrong": wrong}
    return {"all": everything, "held-out": {"top1": held_out}, "asks_when_ambiguous": asks}


def test_the_decision_follows_the_committed_rule() -> None:
    """Limits first, then the best top-1, and within one point the simpler method."""
    methods = {
        "rules": result(97.7),
        "trigram": result(99, asks=90),
        "tfidf": result(98.7),
        "embeddings": result(98.7),
    }
    assert choose(methods) == "rules"
    methods["rules"] = result(97.6)
    assert choose(methods) == "tfidf"
    with pytest.raises(ValueError):
        choose(dict.fromkeys(methods, result(50)))
    for bad in (
        result(92.9),
        result(95, 97.9),
        result(95, 99, 0.6),
        result(95, held_out=89.9),
        result(95, asks=94.9),
    ):
        assert len(failed_limits(bad)) == 1
