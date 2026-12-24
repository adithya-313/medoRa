"""Record what a clean install produced, so that installs on different days can be compared.

The Phase 1 exit gate asks for two clean installs on different days with identical lock hashes. Comparing only
the lock file would prove little, because it is just a file in git. So the evidence also lists every package
version that was really installed.

Usage, with the log of a GitHub Actions job that ran `uv sync --frozen` and `npm ci` without a cache:
    python -m tools.phase1.clean_install <log file> <commit> <YYYY-MM-DD> <run address>
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

EVIDENCE_FOLDER = Path("docs/phase1/clean-installs")
PYTHON_LOCK = "uv.lock"
NODE_LOCK = "package-lock.json"

# uv prints one line per installed package, like " + fastapi==0.162.5". GitHub puts a timestamp before it.
INSTALLED_PYTHON_PACKAGE = re.compile(r"(?:^|\s)\+ (?P<package>[A-Za-z0-9._-]+==\S+)\s*$")
# npm prints a summary like "added 96 packages in 2s" or "added 96 packages, and audited 97 packages in 2s".
INSTALLED_NODE_COUNT = re.compile(r"\badded (?P<count>\d+) packages\b")


@dataclasses.dataclass(frozen=True)
class CleanInstall:
    """The result of one clean install.

    Attributes:
        date: Day of the install, YYYY-MM-DD in UTC.
        commit: Full commit hash whose lock files were installed.
        source: Where it happened: the address of a CI run, or a description of a live run.
        lock_hashes: SHA-256 of each lock file, by file name.
        python_packages: Every installed Python package as "name==version", sorted.
        node_package_count: How many Node packages npm installed.
    """

    date: str
    commit: str
    source: str
    lock_hashes: dict[str, str]
    python_packages: list[str]
    node_package_count: int


def parse_python_packages(text: str) -> list[str]:
    """Find every "+ name==version" line in the output of `uv sync` and return them sorted.

    Raises:
        ValueError: If there are none. An install that added nothing was not a clean install.
    """
    packages: set[str] = set()
    for line in text.splitlines():
        match = INSTALLED_PYTHON_PACKAGE.search(line)
        if match is not None:
            packages.add(match["package"])
    if not packages:
        raise ValueError("no installed Python packages found in the uv output")
    return sorted(packages)


def parse_node_package_count(text: str) -> int:
    """Read how many packages `npm ci` installed.

    Raises:
        ValueError: If npm's summary line is missing, which means the install did not finish.
    """
    match = INSTALLED_NODE_COUNT.search(text)
    if match is None:
        raise ValueError("no 'added N packages' line found in the npm output")
    return int(match["count"])


def sha256_of(content: bytes) -> str:
    """Return the SHA-256 fingerprint of some bytes; one changed byte gives a completely different value."""
    return hashlib.sha256(content).hexdigest()


def file_at_commit(repository: Path, commit: str, file_name: str) -> bytes:
    """Return a file exactly as git stored it in a commit.

    Reading it from git instead of from disk avoids Windows changing the line endings, which would change
    the fingerprint of an otherwise identical file.

    Raises:
        subprocess.CalledProcessError: If the commit or the file does not exist in this clone.
    """
    completed = subprocess.run(
        ["git", "show", f"{commit}:{file_name}"], cwd=repository, capture_output=True, check=True
    )
    return completed.stdout


def find_differences(first: CleanInstall, second: CleanInstall) -> list[str]:
    """List everything that stops two installs from counting as proof of reproducibility.

    Args:
        first: One install.
        second: Another install of the same commit.

    Returns:
        One sentence per difference. Empty means: different days, same lock files, same packages.
    """
    differences: list[str] = []
    if first.date == second.date:
        differences.append(f"both installs happened on {first.date}, the gate needs different days")
    if first.commit != second.commit:
        differences.append(f"different commits: {first.commit} and {second.commit}")
    for file_name in (PYTHON_LOCK, NODE_LOCK):
        if first.lock_hashes[file_name] != second.lock_hashes[file_name]:
            differences.append(f"{file_name} has different SHA-256 values")
    changed_packages = sorted(set(first.python_packages) ^ set(second.python_packages))
    if changed_packages:
        differences.append(f"Python packages differ: {', '.join(changed_packages)}")
    if first.node_package_count != second.node_package_count:
        differences.append(
            f"npm installed {first.node_package_count} and {second.node_package_count} packages"
        )
    return differences


def read_evidence(path: Path) -> CleanInstall:
    """Load an install recorded earlier by this script."""
    return CleanInstall(**json.loads(path.read_text(encoding="utf-8")))


def main(arguments: list[str]) -> int:
    """Turn a CI log into an evidence file and return 0, or return 2 for a wrong command line."""
    if len(arguments) != 4:
        print("Usage: python -m tools.phase1.clean_install <log file> <commit> <YYYY-MM-DD> <run address>")
        return 2
    log_path, commit, date, source = arguments
    log_text = Path(log_path).read_text(encoding="utf-8", errors="replace")
    lock_hashes: dict[str, str] = {}
    for file_name in (PYTHON_LOCK, NODE_LOCK):
        lock_hashes[file_name] = sha256_of(file_at_commit(Path.cwd(), commit, file_name))
    install = CleanInstall(
        date=date,
        commit=commit,
        source=source,
        lock_hashes=lock_hashes,
        python_packages=parse_python_packages(log_text),
        node_package_count=parse_node_package_count(log_text),
    )
    EVIDENCE_FOLDER.mkdir(parents=True, exist_ok=True)
    path = EVIDENCE_FOLDER / f"{date}.json"
    path.write_text(json.dumps(dataclasses.asdict(install), indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
