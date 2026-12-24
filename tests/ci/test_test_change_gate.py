"""Unit tests for the CI test change gate."""

from __future__ import annotations

import io

import pytest

from tools.ci.test_change_gate import decide, main, parse_name_status

pytestmark = pytest.mark.unit


def test_parse_name_status_empty_diff() -> None:
    """Empty diff returns an empty list of changes."""
    assert parse_name_status("") == []
    assert parse_name_status("   \n\n  ") == []


def test_parse_name_status_standard_lines() -> None:
    """Standard status lines with two fields are parsed correctly."""
    diff_text = "M\ttests/test_foo.py\nA\tcloud/app.py\nD\ttests/test_bar.py\n"
    expected = [
        ("M", "tests/test_foo.py"),
        ("A", "cloud/app.py"),
        ("D", "tests/test_bar.py"),
    ]
    assert parse_name_status(diff_text) == expected


def test_parse_name_status_rename_retains_old_path() -> None:
    """Rename lines with three fields return both the old and new paths."""
    diff_text = "R100\ttests/old_test.py\ttests/new_test.py\n"
    assert parse_name_status(diff_text) == [
        ("R100", "tests/old_test.py"),
        ("R100", "tests/new_test.py"),
    ]


def test_parse_name_status_malformed_line_raises_value_error() -> None:
    """Malformed diff lines without proper tab separation raise ValueError."""
    with pytest.raises(ValueError, match="Malformed"):
        parse_name_status("invalid line without tabs")

    with pytest.raises(ValueError, match="Malformed"):
        parse_name_status("M\tpath1\textra_field")

    with pytest.raises(ValueError, match="Malformed rename"):
        parse_name_status("R100\tonly_one_path")


def test_decide_modified_under_tests() -> None:
    """Modification of an existing test requires review."""
    changes = [("M", "tests/support/test_markers.py")]
    assert decide(changes) == ["tests/support/test_markers.py"]


def test_decide_deleted_under_tests() -> None:
    """Deletion of an existing test requires review."""
    changes = [("D", "tests/unit/test_legacy.py")]
    assert decide(changes) == ["tests/unit/test_legacy.py"]


def test_decide_renamed_under_tests() -> None:
    """Renaming a test file requires review."""
    changes = [("R100", "tests/unit/test_old.py")]
    assert decide(changes) == ["tests/unit/test_old.py"]


def test_decide_added_under_tests() -> None:
    """Adding a new test does not require review."""
    changes = [("A", "tests/unit/test_new_feature.py")]
    assert decide(changes) == []


def test_decide_code_only_change() -> None:
    """Changes to application code outside tests and CI do not require review."""
    changes = [
        ("M", "cloud/main.py"),
        ("A", "desktop/counter.ts"),
        ("D", "owner/pwa.ts"),
    ]
    assert decide(changes) == []


def test_decide_workflow_change() -> None:
    """Any change under .github/workflows/ requires review."""
    changes = [("A", ".github/workflows/ci.yml")]
    assert decide(changes) == [".github/workflows/ci.yml"]


def test_decide_gate_script_change() -> None:
    """Any change to tools/ci/test_change_gate.py requires review."""
    changes = [("M", "tools/ci/test_change_gate.py")]
    assert decide(changes) == ["tools/ci/test_change_gate.py"]


def test_decide_pytest_ini_change() -> None:
    """Any modification to pytest.ini requires review."""
    changes = [("M", "pytest.ini")]
    assert decide(changes) == ["pytest.ini"]


def test_decide_rename_out_of_tests() -> None:
    """Renaming a test file out of tests/ keeps old path and triggers review."""
    diff_text = "R100\ttests/unit/test_moved.py\tmisc/test_moved.py\n"
    parsed = parse_name_status(diff_text)
    assert parsed == [
        ("R100", "tests/unit/test_moved.py"),
        ("R100", "misc/test_moved.py"),
    ]
    assert decide(parsed) == ["tests/unit/test_moved.py"]


def test_decide_rename_into_workflows() -> None:
    """Renaming any file into .github/workflows/ flags the workflow path for review."""
    diff_text = "R100\tscripts/ci.sh\t.github/workflows/ci.yml\n"
    parsed = parse_name_status(diff_text)
    assert parsed == [
        ("R100", "scripts/ci.sh"),
        ("R100", ".github/workflows/ci.yml"),
    ]
    assert decide(parsed) == [".github/workflows/ci.yml"]


def test_decide_rename_from_src_into_tests() -> None:
    """Renaming a file into tests/ flags the new test path for review."""
    diff_text = "R100\tsrc/helpers.py\ttests/test_helpers.py\n"
    parsed = parse_name_status(diff_text)
    assert parsed == [
        ("R100", "src/helpers.py"),
        ("R100", "tests/test_helpers.py"),
    ]
    assert decide(parsed) == ["tests/test_helpers.py"]


def test_main_exit_0_on_clean_diff(monkeypatch: pytest.MonkeyPatch) -> None:
    """main() exits 0 when no changes require review."""
    clean_diff = "A\ttests/test_brand_new.py\nM\tcloud/app.py\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(clean_diff))
    assert main() == 0


def test_main_exit_3_on_reviewed_diff(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """main() prints required paths and exits 3 when changes need review."""
    review_diff = "M\ttests/test_existing.py\nM\t.github/workflows/ci.yml\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(review_diff))
    assert main() == 3
    captured = capsys.readouterr()
    assert ".github/workflows/ci.yml\ntests/test_existing.py" in captured.out


@pytest.mark.parametrize(
    "guard_path",
    [
        ".github/workflows/nightly.yml",
        "pytest.ini",
        "tools/ci/test_change_gate.py",
        "tools/ci/mutation_gate.py",
        "tools/ci/mutation_baseline.json",
    ],
)
@pytest.mark.parametrize("status", ["A", "M", "D"])
def test_every_guard_file_needs_review_whatever_the_change(status: str, guard_path: str) -> None:
    """Adding, editing or deleting a file that controls the checks always needs a human."""
    assert decide([(status, guard_path)]) == [guard_path]


def test_a_guarded_or_new_file_does_not_hide_the_files_after_it() -> None:
    """Every file is judged, not just the ones before the first match.

    Mutation testing found this gap: replacing `continue` with `break` in the old loop broke no test, so a
    pull request could have listed one workflow first and hidden an edited test behind it.
    """
    changes = [
        ("M", ".github/workflows/ci.yml"),
        ("M", "tools/ci/test_change_gate.py"),
        ("M", "pytest.ini"),
        ("A", "tests/new_test.py"),
        ("M", "tests/edited_test.py"),
    ]
    assert decide(changes) == [
        ".github/workflows/ci.yml",
        "pytest.ini",
        "tests/edited_test.py",
        "tools/ci/test_change_gate.py",
    ]


def test_type_change_of_a_test_needs_review() -> None:
    """Status T (for example a test file turned into a link) is not an addition, so it needs review."""
    assert decide([("T", "tests/test_foo.py")]) == ["tests/test_foo.py"]


def test_blank_line_does_not_hide_the_lines_after_it() -> None:
    """A blank line in the middle of the diff is skipped; the lines after it are still read."""
    diff_text = "M\tcloud/app.py\n\nD\ttests/test_foo.py\n"
    assert parse_name_status(diff_text) == [("M", "cloud/app.py"), ("D", "tests/test_foo.py")]


def test_path_with_spaces_is_kept_whole() -> None:
    """Fields are separated by tabs only, so a space inside a file name does not split it."""
    assert parse_name_status("M\ttests/my test.py\n") == [("M", "tests/my test.py")]


def test_windows_separators_become_forward_slashes() -> None:
    """Backslashes are converted in all three places a path is read, so the folder rules still match."""
    assert parse_name_status("M\ttests\\a.py\n") == [("M", "tests/a.py")]
    assert parse_name_status("R090\ttests\\a.py\ttests\\b.py\n") == [
        ("R090", "tests/a.py"),
        ("R090", "tests/b.py"),
    ]


@pytest.mark.parametrize(
    ("diff_text", "message"),
    [
        ("\tcloud/b.py", "Malformed line with empty status"),
        ("R100\t \ttests/new.py", "Malformed rename line with empty path"),
        ("R100\ttests/old.py\t", "Malformed rename line with empty path"),
        ("M\t", "Malformed diff line with empty path"),
        ('M\t"tests/t\\303\\251st.py"', "quoted path"),
    ],
)
def test_suspicious_lines_are_refused(diff_text: str, message: str) -> None:
    """A line the gate cannot read safely stops it with an error; it is never skipped."""
    with pytest.raises(ValueError, match=message):
        parse_name_status(diff_text)
