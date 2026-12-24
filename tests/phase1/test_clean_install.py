"""Unit tests for reading install logs and comparing two clean installs."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from tools.phase1.clean_install import (
    EVIDENCE_FOLDER,
    NODE_LOCK,
    PYTHON_LOCK,
    CleanInstall,
    find_differences,
    parse_node_package_count,
    parse_python_packages,
    read_evidence,
)

pytestmark = pytest.mark.unit

FIRST_DAY = CleanInstall(
    date="2026-11-12",
    commit="abc",
    source="first",
    lock_hashes={PYTHON_LOCK: "p1", NODE_LOCK: "n1"},
    python_packages=["fastapi==1.0", "ruff==2.0"],
    node_package_count=96,
)
SECOND_DAY = dataclasses.replace(FIRST_DAY, date="2026-12-24", source="second")


def test_python_packages_are_read_from_plain_and_github_logs() -> None:
    """GitHub puts a timestamp before each line. Removed ("-") packages and other lines are not installs."""
    log = (
        "Installed 2 packages in 31ms\n"
        "2026-11-12T14:31:39.3874685Z  + ruff==2.0\n"
        " + fastapi==1.0\n"
        " - old-package==0.1\n"
    )
    assert parse_python_packages(log) == ["fastapi==1.0", "ruff==2.0"]


def test_an_install_that_installed_nothing_is_refused() -> None:
    """ "Audited 46 packages" means everything was already there, so the install was not clean."""
    with pytest.raises(ValueError, match="no installed Python packages"):
        parse_python_packages("Audited 46 packages in 1ms\n")
    with pytest.raises(ValueError, match="added N packages"):
        parse_node_package_count("npm error code E404\n")


def test_node_package_count_is_read_from_the_summary_line() -> None:
    """npm words the line slightly differently depending on whether it also ran its audit."""
    assert parse_node_package_count("added 96 packages in 2s") == 96
    assert parse_node_package_count("added 7 packages, and audited 8 packages in 2s") == 7


def test_same_result_on_another_day_has_no_differences() -> None:
    """The date and the source may differ; everything that was installed is equal."""
    assert find_differences(FIRST_DAY, SECOND_DAY) == []


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        (FIRST_DAY, "both installs happened on 2026-11-12, the gate needs different days"),
        (dataclasses.replace(SECOND_DAY, commit="def"), "different commits: abc and def"),
        (
            dataclasses.replace(SECOND_DAY, lock_hashes={PYTHON_LOCK: "p2", NODE_LOCK: "n1"}),
            "uv.lock has different SHA-256 values",
        ),
        (
            dataclasses.replace(SECOND_DAY, lock_hashes={PYTHON_LOCK: "p1", NODE_LOCK: "n2"}),
            "package-lock.json has different SHA-256 values",
        ),
        (
            dataclasses.replace(SECOND_DAY, python_packages=["fastapi==1.1", "ruff==2.0"]),
            "Python packages differ: fastapi==1.0, fastapi==1.1",
        ),
        (dataclasses.replace(SECOND_DAY, node_package_count=97), "npm installed 96 and 97 packages"),
    ],
)
def test_every_kind_of_difference_is_reported(second: CleanInstall, expected: str) -> None:
    """Each field is changed on its own, so every comparison is proven to work by itself."""
    assert find_differences(FIRST_DAY, second) == [expected]


def test_the_committed_evidence_can_be_read(tmp_path: Path) -> None:
    """The recorded day-one install loads, and a written copy of it loads as the same value."""
    evidence = read_evidence(EVIDENCE_FOLDER / "2026-11-12.json")
    assert evidence.date == "2026-11-12"
    assert len(evidence.python_packages) == 46
    copy = tmp_path / "copy.json"
    copy.write_text(json.dumps(dataclasses.asdict(evidence)), encoding="utf-8")
    assert read_evidence(copy) == evidence
