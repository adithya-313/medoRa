"""Unit tests for the Phase 8 showcase: it must not say PASS when the judge has found something."""

from __future__ import annotations

import re
from typing import Any

import pytest

from showcase import phase8
from showcase.phase0 import FAIL, NOT_RUN, PASS
from showcase.phase8 import GATES, RULES, checks_of, compute_phase8_gates
from tools.chaos.judge import Verdict
from tools.chaos.run import DELAY_TARGET_MS, Result

pytestmark = pytest.mark.unit
FAULTS = {"connections": 9, "cut": 1, "lost": 1, "halfLost": 1, "doubled": 1, "late": 1}


def make_result(broken: str | None = None, delay: int = 5_000, waiting: int = 7) -> Result:
    """A finished run in which one rule may be broken."""
    journal: dict[str, Any] = {
        "sold": [{}],
        "seconds": 10,
        "healed_ms": 1_000,
        "delays_ms": [delay] * 100,
        "counts": {},
        "lines": {"internet A": FAULTS},
        "ledgers": {"A": []},
        "timeline": [{"at": 1.0, "what": "internet A is cut", "waiting": [waiting]}],
    }
    verdicts = [Verdict(rule, ["an example"] if rule == broken else []) for rule in RULES]
    return Result(verdicts, {"counter A": "ab", "cloud for A": "ab"}, journal)


def statuses(result: Result) -> list[str]:
    """The gates in order."""
    return [gate.status for gate in compute_phase8_gates(checks_of(result))]


def test_a_good_run_passes() -> None:
    assert statuses(make_result()) == [PASS] * 4
    assert [gate.status for gate in compute_phase8_gates([])] == [NOT_RUN] * len(GATES)


@pytest.mark.parametrize(
    ("result", "failed"),
    [
        *[(make_result(rule), 0) for rule in list(RULES)[:4]],
        *[(make_result(rule), 1) for rule in list(RULES)[4:]],
        (make_result(waiting=0), 2),
        (make_result(delay=DELAY_TARGET_MS + 1), 3),
    ],
)
def test_every_problem_reaches_its_gate(result: Result, failed: int) -> None:
    assert statuses(result) == [FAIL if place == failed else PASS for place in range(4)]


def test_every_run_on_windows_kept_the_promise() -> None:
    """The delay counts only on real Windows computers. The runs stand in a table: | run | CPU load | seconds | limit | data checks |."""
    text = phase8.WINDOWS_FILE.read_text(encoding="utf-8")
    seconds = [
        float(found) for found in re.findall(r"^\| \d \| [\d.]+% \| ([\d.]+) s \|", text, re.MULTILINE)
    ]
    assert len(seconds) == 3
    assert max(seconds) * 1000 <= DELAY_TARGET_MS
