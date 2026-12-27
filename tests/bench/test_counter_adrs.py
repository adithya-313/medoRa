"""The decision rules of ADR-011 and ADR-012, with made-up numbers."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from bench.write_counter_adrs import (
    FOLDER,
    choose_framework,
    framework_text,
    shared_logic_status,
    shared_logic_text,
)

pytestmark = pytest.mark.unit


def test_shared_logic_needs_answers_memory_and_speed() -> None:
    good = {"same_answers": True, "memory_mb": 199.9, "prepare_p95_ms": 49.9}
    assert shared_logic_status(good) == "passes"
    assert shared_logic_status({"same_answers": True}) == "preliminary"
    for change in ({"same_answers": False}, {"memory_mb": 200}, {"prepare_p95_ms": 50}):
        assert shared_logic_status(good | change) == "fails"
        with pytest.raises(ValueError, match="next candidate"):
            shared_logic_text(good | change)


def measured(**changes: dict[str, Any]) -> dict[str, Any]:
    """Three candidates with the same good numbers, some of them changed."""
    good = {
        "same_behaviour": True,
        "size_kb": 1,
        "keystroke_p95_ms": 100,
        "add_line_p95_ms": 50,
        "first_screen_ms": 100,
        "memory_mb": 10,
    }
    return {name: good | changes.get(name, {}) for name in ("react", "svelte", "solid")}


def test_the_framework_follows_the_committed_rule() -> None:
    """Hard rules, then memory (5 MB count as equal), then the first screen (20 ms count as equal), then the order of the list."""
    assert choose_framework(measured()) == "react"
    assert choose_framework(measured(react={"memory_mb": 15.1})) == "svelte"
    assert choose_framework(measured(react={"memory_mb": 15.0})) == "react"
    assert choose_framework(measured(solid={"first_screen_ms": 79})) == "solid"
    assert choose_framework(measured(solid={"first_screen_ms": 80})) == "react"
    assert choose_framework(measured(react={"keystroke_p95_ms": 100.1})) == "svelte"
    assert (
        choose_framework(measured(react={"add_line_p95_ms": 51}, svelte={"same_behaviour": False})) == "solid"
    )
    slow = {"keystroke_p95_ms": 101}
    with pytest.raises(ValueError, match="hard rules"):
        choose_framework(measured(react=slow, svelte=slow, solid=slow))
    open_question = measured()
    del open_question["solid"]["memory_mb"]
    assert choose_framework(open_question) is None


def test_the_documents_are_up_to_date() -> None:
    """If this fails: python -m bench.write_counter_adrs."""
    for number, name, text in (
        ("011", "shared-logic", shared_logic_text),
        ("012", "ui-framework", framework_text),
    ):
        results = json.loads(Path(f"bench/adr{number}/results/results.json").read_text(encoding="utf-8"))
        document = (FOLDER / f"ADR-{number}-{name}.md").read_text(encoding="utf-8")
        assert document == text(results).rstrip() + "\n"
