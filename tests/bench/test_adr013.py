"""The document of ADR-013 says what was measured, and the decision follows the rule that was written before."""

from __future__ import annotations

from typing import Any

import pytest

from bench.adr013.write_adr import DOCUMENT, RESULTS, choose, failed_rules, read_results, text

pytestmark = pytest.mark.unit
FINE: dict[str, Any] = {
    "h1_lost": 0,
    "h2_foreign_or_doubled": 0,
    "h3_all_equal": True,
    "h4_forged_bill_was_believed": False,
}
BROKEN: list[dict[str, Any]] = [
    {"h1_lost": 1},
    {"h2_foreign_or_doubled": 1},
    {"h3_all_equal": False},
    {"h4_forged_bill_was_believed": True},
]


def test_the_document_is_up_to_date() -> None:
    """Results, notes and document belong together."""
    notes = (RESULTS / "notes.md").read_text(encoding="utf-8")
    assert text(read_results(), notes) == DOCUMENT.read_text(encoding="utf-8")


@pytest.mark.parametrize("change", BROKEN)
def test_one_broken_rule_is_enough(change: dict[str, Any]) -> None:
    """Our own outbox gets no second chance. Then the fewest programs count: Electric needs one, PowerSync two."""
    assert len(failed_rules(FINE | change)) == 1
    results = {"outbox": FINE | change, "powersync": FINE, "electric": FINE}
    assert choose(results) == "electric"


def test_ours_stays_only_if_it_passes() -> None:
    """The rule of the criteria."""
    assert choose(dict.fromkeys(("outbox", "electric", "powersync"), FINE)) == "outbox"
    with pytest.raises(SystemExit):
        choose({"outbox": FINE | BROKEN[0]})


def test_all_four_ran_the_large_run() -> None:
    """10,000 operations with the same seed."""
    assert {(name, result["operations"], result["seed"]) for name, result in read_results().items()} == {
        (name, 10_000, 20261228) for name in ("outbox", "electric", "powersync", "crsqlite")
    }
