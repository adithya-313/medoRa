"""Test-change gate for CI.

Inspects changes from git diff --name-status and identifies test or CI gate modifications
that need extra checking. CI (.github/workflows/ci.yml) then also runs the mutation gate, which fails if the
tests no longer notice enough deliberate bugs. "Review" in this file means that automatic check.
"""

from __future__ import annotations

import sys

# Changing any of these files could switch a safety check off, so every kind of change needs the extra check.
GUARDED_FILES = frozenset(
    {
        "pytest.ini",
        "tools/ci/test_change_gate.py",
        "tools/ci/mutation_gate.py",
        "tools/ci/mutation_baseline.json",
    }
)
WORKFLOWS_FOLDER = ".github/workflows/"
TESTS_FOLDER = "tests/"


def parse_name_status(text: str) -> list[tuple[str, str]]:
    """Parse output from `git diff --name-status`.

    Args:
        text: Raw output from git diff.

    Returns:
        A list of (status, path) pairs. For renames, both the old path and
        new path are included as separate entries with the rename status.

    Raises:
        ValueError: If any line does not conform to expected git diff name-status format, or if git
            quoted a path because the file name has unusual characters.
    """
    results: list[tuple[str, str]] = []
    for line in text.splitlines():
        # The line itself is not stripped: removing a leading or trailing tab would hide an empty field.
        if not line.strip():
            continue
        parts = line.split("\t")
        status = parts[0].strip()
        if not status:
            raise ValueError(f"Malformed line with empty status: {line!r}")
        if '"' in line:
            # Git wraps unusual file names in quotes ("tests/t\\303\\251st.py"). A quoted path no longer starts
            # with tests/, so it would slip past every rule below. Refusing it keeps the gate closed.
            raise ValueError(f"Malformed line: quoted path, rename the file to plain characters: {line!r}")

        # Rename lines have format: <status>\t<old_path>\t<new_path>
        if status.startswith("R"):
            if len(parts) != 3:
                raise ValueError(f"Malformed rename line (expected 3 fields, got {len(parts)}): {line!r}")
            old_path = parts[1].strip()
            new_path = parts[2].strip()
            if not old_path or not new_path:
                raise ValueError(f"Malformed rename line with empty path: {line!r}")
            results.append((status, old_path.replace("\\", "/")))
            results.append((status, new_path.replace("\\", "/")))
        else:
            if len(parts) != 2:
                raise ValueError(f"Malformed diff line (expected 2 fields, got {len(parts)}): {line!r}")
            path = parts[1].strip()
            if not path:
                raise ValueError(f"Malformed diff line with empty path: {line!r}")
            results.append((status, path.replace("\\", "/")))

    return results


def requires_review(status: str, path: str) -> bool:
    """Decide whether one changed file needs the extra check.

    There are two kinds of protected file:
    - Guards: the CI workflows and the files in GUARDED_FILES. They decide which checks run and how strict
      they are, so any change to them counts, including adding a new workflow.
    - Tests: anything under tests/. Adding a brand-new test (status "A") only makes checking stricter, so it
      passes. Every other status (modified, deleted, renamed, type changed) could weaken a test.

    Args:
        status: Git's status code for the file, such as "A", "M", "D" or "R100".
        path: The file's path from the repository root, written with forward slashes.

    Returns:
        True if the extra check must run, False if the change can pass on its own.
    """
    if path in GUARDED_FILES:
        return True
    if path.startswith(WORKFLOWS_FOLDER):
        return True
    if path.startswith(TESTS_FOLDER):
        return status != "A"
    return False


def decide(changes: list[tuple[str, str]]) -> list[str]:
    """List every changed path in a pull request that needs the extra check.

    Each change is judged on its own by requires_review, so the order of the files never matters. A path is
    reported once even if it appears twice.

    Args:
        changes: (status, path) pairs, as returned by parse_name_status.

    Returns:
        The paths that need review, sorted so the CI message is always in the same order.
    """
    paths_to_review: set[str] = set()
    for status, path in changes:
        if requires_review(status, path):
            paths_to_review.add(path)
    return sorted(paths_to_review)


def main() -> int:
    """Read git diff from stdin, print paths requiring review, and exit with code 0 or 3.

    Returns:
        0 if no paths require review, 3 if at least one path requires review.
    """
    text = sys.stdin.read()
    changes = parse_name_status(text)
    review_paths = decide(changes)
    if review_paths:
        for path in review_paths:
            print(path)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
