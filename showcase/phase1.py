"""Phase 1 showcase: prove, live, that the project's safety net works.

Phase 1 built tooling, not product features. The honest way to show that a safety net works is to jump into it,
so most checks here make a mistake on purpose and require the tooling to notice:

    G1  a failing test            must turn CI red, and GitHub must refuse the merge
    G2  a fake password           must be found by the secret scanner
    G3  a weakened test           must be found by mutation testing
    G4  two identical variants    must show no difference (the A/A test)
    G5  a clean install today     must equal the clean install of another day
    G6  medoRa's own tests        must pass in a fresh environment

Everything runs in a temporary clone of the current commit with its own new virtual environment. Uncommitted
changes and leftovers on this computer therefore cannot influence the result, and the mistakes made on purpose
never touch the real working folder.

Needs: Linux (mutmut cannot run on Windows), Docker, uv, npm and an internet connection. On GitHub it runs every
night, see .github/workflows/nightly.yml.
"""

from __future__ import annotations

import dataclasses
import json
import os
import random
import re
import string
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from showcase import github_evidence
from showcase.phase0 import (
    FAIL,
    NOT_RUN,
    PASS,
    CheckResult,
    CommandResult,
    Gate,
    Grid,
    Report,
    Runner,
    SubprocessRunner,
    collect_facts,
)
from tools.phase0.run_v1_suite import JunitParseError, parse_junit, summarise
from tools.phase1.clean_install import (
    EVIDENCE_FOLDER,
    NODE_LOCK,
    PYTHON_LOCK,
    CleanInstall,
    file_at_commit,
    find_differences,
    parse_node_package_count,
    parse_python_packages,
    read_evidence,
    sha256_of,
)

SHORT_TIMEOUT_SECONDS = 120
LONG_TIMEOUT_SECONDS = 1800

# Runs a program inside the fresh environment. --frozen means: use uv.lock exactly as committed.
IN_FRESH_ENVIRONMENT = ["uv", "run", "--frozen", "--group", "mutation"]
UNIT_TEST_COMMAND = [*IN_FRESH_ENVIRONMENT, "pytest", "-p", "no:cacheprovider", "-q", "-m", "unit"]

RULESET_ID = 27075345
PROOF_PULL_REQUEST = 16

GITLEAKS_IMAGE = "ghcr.io/gitleaks/gitleaks:v8.30.1"
# gitleaks normally exits 1 both for "found a secret" and for "something went wrong". A code of our own keeps
# the two apart, so a crash can never look like a successful detection.
SECRET_FOUND_EXIT_CODE = 42

WEAKENED_TEST_FILE = Path("tests/cloud/test_experiment_analysis.py")
STRONG_ASSERTION = "    assert math.isclose(p_val_05, 0.05, rel_tol=1e-5)\n"
WEAK_ASSERTION = "    assert p_val_05 is not None\n"
WEAKENED_FUNCTION = "x_welch_p_value"

AA_RESULTS = Path("ml/experiments/results/aa_test.json")
AA_SHOPS_REQUIRED = 10_000

RunnerFactory = Callable[[Path], Runner]


@dataclasses.dataclass
class Workspace:
    """Where one showcase run happens.

    Attributes:
        repo_root: The real repository. Only read from.
        clone: Temporary clone of the current commit, with its own environment.
        scratch: Temporary folder for everything else.
        make_runner: Creates a command runner for a folder. Tests replace it to avoid real commands.
    """

    repo_root: Path
    clone: Path
    scratch: Path
    make_runner: RunnerFactory


class CheckRecorder:
    """Collects what one check did and turns it into the CheckResult the report shows.

    A check often runs several commands, while the report shows one block of output per check. This class keeps
    the commands, their output and their total time together. A check has passed only if it recorded no
    problem, so there is no separate "passed" switch that could be set by mistake.
    """

    def __init__(self, check_id: str, title: str, claim: str, how_verified: str) -> None:
        """Start recording. The four texts appear in the report as they are."""
        self.check_id = check_id
        self.title = title
        self.claim = claim
        self.how_verified = how_verified
        self.numbers: dict[str, str] = {}
        self.links: dict[str, str] = {}
        self.grid: Grid | None = None
        self.problems: list[str] = []
        self.commands: list[str] = []
        self.output_parts: list[str] = []
        self.last_exit_code: int | None = None
        self.seconds = 0.0

    def run(self, runner: Runner, arguments: list[str], timeout_seconds: int) -> CommandResult:
        """Run one command, remember it for the report and return its result. Does not judge the exit code."""
        result = runner(arguments, timeout_seconds)
        self.commands.append(" ".join(arguments))
        self.output_parts.append(f"$ {' '.join(arguments)}\n{result.output}{result.error}")
        self.last_exit_code = result.exit_code
        self.seconds += result.seconds
        return result

    def expect_exit(self, result: CommandResult, expected: int, meaning: str) -> bool:
        """Record a problem unless the command ended with the expected exit code; return whether it did."""
        if result.exit_code == expected:
            return True
        self.problems.append(
            f"{meaning}: expected exit code {expected}, got {result.exit_code} {result.error}"
        )
        # The mutation gate prints one PROBLEM line for each function whose bugs went unnoticed. Without these lines
        # the CI log says only that the gate failed, not where.
        for line in result.output.splitlines():
            if line.startswith("PROBLEM "):
                self.problems.append(f"{meaning}: {line}")
        return False

    def finish(self) -> CheckResult:
        """Build the CheckResult: PASS if no problem was recorded, otherwise FAIL with the problems as notes."""
        return CheckResult(
            check_id=self.check_id,
            title=self.title,
            claim=self.claim,
            command=" ; ".join(self.commands),
            exit_code=self.last_exit_code,
            status=FAIL if self.problems else PASS,
            output="\n".join(self.output_parts),
            numbers=self.numbers,
            notes=self.problems,
            drifts=[],
            seconds=self.seconds,
            how_verified=self.how_verified,
            links=self.links,
            grid=self.grid,
        )


def check_fresh_environment(workspace: Workspace) -> CheckResult:
    """Clone the current commit into the temporary folder and build its environment from the lock file.

    Every other check depends on this one, so run_phase1 stops early if it fails.
    """
    record = CheckRecorder(
        "environment",
        "Fresh environment",
        "The committed code and its lock file are enough to build a working environment from nothing.",
        "The current commit is cloned into a new temporary folder and uv creates a new virtual environment there. "
        "All checks below run in that clone, so uncommitted files on this computer cannot help them pass.",
    )
    in_repository = workspace.make_runner(workspace.repo_root)
    clone_command = ["git", "clone", "--quiet", str(workspace.repo_root), str(workspace.clone)]
    cloned = record.run(in_repository, clone_command, SHORT_TIMEOUT_SECONDS)
    if record.expect_exit(cloned, 0, "cloning the commit"):
        in_clone = workspace.make_runner(workspace.clone)
        installed = record.run(
            in_clone, ["uv", "sync", "--frozen", "--group", "mutation"], LONG_TIMEOUT_SECONDS
        )
        record.expect_exit(installed, 0, "installing from the lock file")
        version = record.run(in_clone, [*IN_FRESH_ENVIRONMENT, "python", "--version"], SHORT_TIMEOUT_SECONDS)
        # uv may print a warning in the same output, so only the line with the version is shown.
        for line in version.output.splitlines():
            if line.startswith("Python "):
                record.numbers["Python"] = line
    return record.finish()


def check_own_tests(workspace: Workspace) -> CheckResult:
    """Run medoRa's unit and integration tests in the fresh environment and count them from the JUnit file."""
    record = CheckRecorder(
        "suite",
        "medoRa's own tests",
        "All unit and integration tests pass in the fresh environment.",
        "The counts come from the JUnit file pytest wrote during this run, read by a parser that refuses a file "
        "whose totals do not add up. The integration tests start a real PostgreSQL in Docker.",
    )
    junit_path = workspace.scratch / "suite-junit.xml"
    command = [
        *IN_FRESH_ENVIRONMENT,
        "pytest",
        "-p",
        "no:cacheprovider",
        "-q",
        "-m",
        "unit or integration",
        f"--junitxml={junit_path}",
    ]
    result = record.run(workspace.make_runner(workspace.clone), command, LONG_TIMEOUT_SECONDS)
    record.expect_exit(result, 0, "running the tests")
    try:
        summary = summarise(parse_junit(junit_path))
    except (JunitParseError, OSError) as error:
        record.problems.append(f"the JUnit file cannot be used: {error}")
        return record.finish()
    record.numbers["passed"] = str(summary.passed)
    record.numbers["failed"] = str(summary.failed)
    record.numbers["error"] = str(summary.error)
    record.numbers["skipped"] = str(summary.skipped)
    if summary.passed == 0:
        record.problems.append("no test ran")
    if summary.skipped > 0:
        record.problems.append("tests were skipped; a skipped test proves nothing")
    return record.finish()


def check_failing_test_blocks_merge(workspace: Workspace) -> CheckResult:
    """Add a failing test, run CI's unit command, and confirm that GitHub refuses to merge a red pull request.

    The first half is live. The second half cannot be repeated on every run without opening a new broken pull
    request each time, so it reads the current branch rules and the state of the pull request that proved them.
    """
    record = CheckRecorder(
        "failing_test",
        "A failing test blocks a pull request",
        "One failing test turns CI red, and GitHub refuses to merge while it is red.",
        "A test asserting 1 == 2 is written into the clone and CI's own unit command is run; it must fail with "
        "exactly one failed test. The branch rules are read live from GitHub, together with the pull request "
        "that was opened with a failing test and could not be merged.",
    )
    broken_test = workspace.clone / "tests" / "test_deliberate_mistake.py"
    broken_test.write_text(
        '"""Written by the Phase 1 showcase. Fails on purpose."""\n\n'
        "import pytest\n\n"
        "pytestmark = pytest.mark.unit\n\n\n"
        "def test_deliberate_mistake() -> None:\n"
        '    """One is not two."""\n'
        "    assert 1 == 2\n",
        encoding="utf-8",
    )
    try:
        result = record.run(workspace.make_runner(workspace.clone), UNIT_TEST_COMMAND, LONG_TIMEOUT_SECONDS)
    finally:
        # The checks after this one use the same clone and must see the original tests.
        broken_test.unlink()
    # pytest exits 1 for failed tests and uses other codes for its own errors, which would prove nothing here.
    record.expect_exit(result, 1, "CI's unit command with one failing test")
    if re.search(r"(?<!\d)1 failed", result.output) is None:
        record.problems.append("pytest did not report exactly one failed test")

    try:
        ruleset = github_evidence.fetch(f"rulesets/{RULESET_ID}")
        pull_request = github_evidence.fetch(f"pulls/{PROOF_PULL_REQUEST}")
        checks = github_evidence.fetch(f"commits/{pull_request['head']['sha']}/check-runs?per_page=100")
    except (OSError, ValueError) as error:
        record.problems.append(f"GitHub could not be read: {error}")
        return record.finish()
    record.problems.extend(
        github_evidence.find_merge_block_problems(ruleset, pull_request, checks["check_runs"])
    )
    record.numbers["checks required on main"] = ", ".join(github_evidence.required_checks(ruleset))
    record.numbers["proof pull request merged"] = str(pull_request["merged"])
    record.links["Proof pull request"] = pull_request["html_url"]
    return record.finish()


def make_fake_token() -> str:
    """Make up a text with the shape of a GitHub access token. It was never issued, so it opens nothing.

    It is generated here and not written in this file, because medoRa's own secret scan would find it.
    """
    letters_and_digits = string.ascii_letters + string.digits
    # A fixed seed gives the same fake token every time, so a failure can be repeated.
    generator = random.Random("medoRa phase 1 showcase")
    return "ghp_" + "".join(generator.choice(letters_and_digits) for _ in range(36))


def check_fake_secret_is_caught(workspace: Workspace) -> CheckResult:
    """Commit a fake access token to a throwaway repository, scan it, then scan medoRa's own history."""
    record = CheckRecorder(
        "fake_secret",
        "A committed secret is caught",
        "gitleaks finds a fake access token in a git history, and finds nothing in medoRa's history.",
        "The token is made up during the run and committed only to a temporary repository that is deleted "
        "afterwards. gitleaks is told to use exit code 42 for 'secret found', so a crash cannot look like a "
        "detection. The second scan, over medoRa, shows that it does not simply report everything.",
    )
    leaky = workspace.scratch / "leaky-repository"
    leaky.mkdir()
    (leaky / "settings.txt").write_text(f"github_token = {make_fake_token()}\n", encoding="utf-8")
    in_leaky = workspace.make_runner(leaky)
    author = ["-c", "user.name=showcase", "-c", "user.email=showcase@example.invalid"]
    for git_arguments in (["init", "--quiet"], ["add", "."], [*author, "commit", "--quiet", "-m", "oops"]):
        done = record.run(in_leaky, ["git", *git_arguments], SHORT_TIMEOUT_SECONDS)
        record.expect_exit(done, 0, "preparing the throwaway repository")

    for name, folder, expected in (
        ("repository with a fake token", leaky, SECRET_FOUND_EXIT_CODE),
        ("medoRa", workspace.clone, 0),
    ):
        command = [
            "docker",
            "run",
            "--rm",
            "--volume",
            f"{folder}:/scan:ro",
            GITLEAKS_IMAGE,
            "git",
            "--no-banner",
            "--redact",
            f"--exit-code={SECRET_FOUND_EXIT_CODE}",
            "/scan",
        ]
        scanned = record.run(in_leaky, command, LONG_TIMEOUT_SECONDS)
        record.expect_exit(scanned, expected, f"scanning {name}")
        record.numbers[f"exit code, {name}"] = str(scanned.exit_code)
    return record.finish()


def weaken_one_assertion(clone: Path) -> str:
    """Replace one precise assertion in the clone with one that is always true, and return the original file.

    This is the classic way to cheat a test suite: the test still exists, still runs and still passes, but it
    no longer checks the value.

    Raises:
        ValueError: If the assertion is not found exactly once, because then nothing would be weakened and the
            demonstration would be meaningless.
    """
    path = clone / WEAKENED_TEST_FILE
    original = path.read_text(encoding="utf-8")
    if original.count(STRONG_ASSERTION) != 1:
        raise ValueError(f"expected exactly one {STRONG_ASSERTION.strip()!r} in {WEAKENED_TEST_FILE}")
    path.write_text(original.replace(STRONG_ASSERTION, WEAK_ASSERTION), encoding="utf-8")
    return original


def check_weakened_test_is_caught(workspace: Workspace) -> CheckResult:
    """Run the mutation gate on the real tests, weaken one assertion, and require the gate to turn red."""
    record = CheckRecorder(
        "weakened_test",
        "A weakened assertion is caught",
        "Weakening one assertion keeps every test green, but the mutation gate turns red.",
        "The gate is run twice from a clean start on the same code. Between the runs exactly one assertion is "
        "replaced by one that is always true. The normal tests must still pass afterwards; that is what makes "
        "this kind of cheating dangerous. The second gate run must fail and name the affected function.",
    )
    if sys.platform == "win32":
        record.problems.append("mutmut cannot run on Windows; run this showcase in WSL or on GitHub Actions")
        result = record.finish()
        result.status = NOT_RUN
        return result

    in_clone = workspace.make_runner(workspace.clone)
    gate_command = [*IN_FRESH_ENVIRONMENT, "python", "-m", "tools.ci.mutation_gate"]
    before = record.run(in_clone, gate_command, LONG_TIMEOUT_SECONDS)
    record.expect_exit(before, 0, "mutation gate on the real tests")
    record.numbers["real tests"] = score_line(before.output)

    original = weaken_one_assertion(workspace.clone)
    try:
        tests_command = [
            *IN_FRESH_ENVIRONMENT,
            "pytest",
            "-p",
            "no:cacheprovider",
            "-q",
            str(WEAKENED_TEST_FILE),
        ]
        still_green = record.run(in_clone, tests_command, SHORT_TIMEOUT_SECONDS)
        record.expect_exit(still_green, 0, "the weakened tests, which should still pass")
        after = record.run(in_clone, gate_command, LONG_TIMEOUT_SECONDS)
    finally:
        (workspace.clone / WEAKENED_TEST_FILE).write_text(original, encoding="utf-8")
    record.expect_exit(after, 1, "mutation gate after weakening one assertion")
    record.numbers["one assertion weakened"] = score_line(after.output)
    named = [
        line for line in after.output.splitlines() if line.startswith("PROBLEM") and WEAKENED_FUNCTION in line
    ]
    if named:
        record.numbers["what the gate reported"] = "; ".join(named)
    else:
        record.problems.append(f"the gate did not name {WEAKENED_FUNCTION}")
    return record.finish()


def score_line(output: str) -> str:
    """Return the gate's summary line ("mutants=339 survived=14 score=..."), or a note that it is missing."""
    for line in output.splitlines():
        if line.startswith("mutants="):
            return line
    return "no score printed"


def check_identical_variants(workspace: Workspace) -> CheckResult:
    """Run the A/A test for 10,000 simulated shops through a real PostgreSQL and read its fresh results."""
    record = CheckRecorder(
        "aa_test",
        "A/A test: identical variants show no difference",
        "10,000 simulated shops split between two identical variants show no significant difference.",
        "Shops are assigned and logged through the real store in PostgreSQL. Both variants are the same, so any "
        "'significant' result would be a fault in the assignment or the statistics. One lucky p-value would "
        "prove little, so the split is repeated for 1,000 experiments: about 5% should fall below 0.05 by "
        "chance, and the accepted range is 2.9% to 7.1%. The result file is deleted first, so an old one "
        "cannot be mistaken for this run.",
    )
    results_path = workspace.clone / AA_RESULTS
    results_path.unlink()
    command = [*IN_FRESH_ENVIRONMENT, "python", "-m", "ml.experiments.aa_test", "--database"]
    result = record.run(workspace.make_runner(workspace.clone), command, LONG_TIMEOUT_SECONDS)
    if not record.expect_exit(result, 0, "running the A/A test"):
        return record.finish()
    data = json.loads(results_path.read_text(encoding="utf-8"))
    single = data["single_run"]
    repetitions = data["repetitions"]
    record.numbers["shops"] = str(data["n_shops"])
    record.numbers["shops per variant"] = f"{single['count_a']} / {single['count_a_copy']}"
    record.numbers["p-value of the split (must be at least 0.01)"] = str(single["srm_p_value"])
    record.numbers["p-value of the difference (must be at least 0.05)"] = str(single["welch_p_value"])
    record.numbers["false alarms in 1,000 repetitions"] = f"{repetitions['welch_false_positive_rate']:.1%}"
    if data["n_shops"] != AA_SHOPS_REQUIRED:
        record.problems.append(f"the gate needs {AA_SHOPS_REQUIRED} shops")
    if data["overall_pass"] is not True:
        record.problems.append(f"pass rules: {data['pass_rules']}")
    return record.finish()


def install_from_empty(record: CheckRecorder, workspace: Workspace, commit: str) -> CleanInstall:
    """Install one commit's lock files in an empty folder, with empty download caches, and describe the result.

    Raises:
        ValueError: If an installer's output does not list what it installed.
    """
    folder = workspace.scratch / "clean-install"
    folder.mkdir()
    for file_name in (PYTHON_LOCK, NODE_LOCK, "pyproject.toml", "package.json", ".python-version"):
        (folder / file_name).write_bytes(file_at_commit(workspace.repo_root, commit, file_name))
    in_folder = workspace.make_runner(folder)
    uv_cache = workspace.scratch / "empty-uv-cache"
    npm_cache = workspace.scratch / "empty-npm-cache"
    python_install = record.run(
        in_folder, ["uv", "sync", "--frozen", "--cache-dir", str(uv_cache)], LONG_TIMEOUT_SECONDS
    )
    record.expect_exit(python_install, 0, "clean Python install")
    node_install = record.run(in_folder, ["npm", "ci", "--cache", str(npm_cache)], LONG_TIMEOUT_SECONDS)
    record.expect_exit(node_install, 0, "clean Node install")
    # The lock files are fingerprinted after the installs: an installer that quietly rewrote them is caught.
    lock_hashes: dict[str, str] = {}
    for file_name in (PYTHON_LOCK, NODE_LOCK):
        lock_hashes[file_name] = sha256_of((folder / file_name).read_bytes())
    return CleanInstall(
        date=datetime.now(UTC).strftime("%Y-%m-%d"),
        commit=commit,
        source="this showcase run",
        lock_hashes=lock_hashes,
        python_packages=parse_python_packages(python_install.output),
        node_package_count=parse_node_package_count(node_install.output),
    )


def check_clean_installs_match(workspace: Workspace) -> CheckResult:
    """Install the lock files of an earlier recorded day again today and compare the two results."""
    record = CheckRecorder(
        "clean_install",
        "Clean installs on different days are identical",
        "Installing the same lock files on another day gives the same lock hashes and the same packages.",
        "The earlier install is a GitHub Actions run on main that had no download cache; its log lists every "
        "package it installed. Today the same commit's lock files are installed in an empty folder with empty "
        "caches. The lock hashes, every Python package version and the number of Node packages must match.",
    )
    evidence_files = sorted((workspace.repo_root / EVIDENCE_FOLDER).glob("*.json"))
    if not evidence_files:
        record.problems.append(f"no earlier install recorded in {EVIDENCE_FOLDER}")
        return record.finish()
    earlier = read_evidence(evidence_files[0])
    try:
        today = install_from_empty(record, workspace, earlier.commit)
    except ValueError as error:
        record.problems.append(str(error))
        return record.finish()
    record.problems.extend(find_differences(earlier, today))
    for install in (earlier, today):
        record.numbers[f"{install.date}: {PYTHON_LOCK}"] = install.lock_hashes[PYTHON_LOCK]
        record.numbers[f"{install.date}: {NODE_LOCK}"] = install.lock_hashes[NODE_LOCK]
        record.numbers[f"{install.date}: packages"] = (
            f"{len(install.python_packages)} Python, {install.node_package_count} Node"
        )
    record.links["Earlier install"] = earlier.source
    return record.finish()


# Which check decides each gate, and the exit-gate sentence from the plan.
GATES = [
    ("G1", "failing_test", "A deliberately failing test blocks a pull request"),
    ("G2", "fake_secret", "A fake secret is caught"),
    ("G3", "weakened_test", "A weakened assertion is caught by mutation testing"),
    ("G4", "aa_test", "A/A test over 10,000 simulated shops shows no significant difference"),
    ("G5", "clean_install", "Clean installs on different days produce identical lock hashes"),
    ("G6", "suite", "medoRa's own tests pass in a fresh environment"),
]


def compute_phase1_gates(checks: list[CheckResult]) -> list[Gate]:
    """Turn the check results into the six gates of the exit gate.

    A check that is missing, because the fresh environment could not be built, counts as NOT RUN, and NOT RUN
    is not a pass.
    """
    by_id = {check.check_id: check for check in checks}
    gates: list[Gate] = []
    for gate_id, check_id, claim in GATES:
        check = by_id.get(check_id)
        if check is None:
            gates.append(Gate(gate_id, claim, False, NOT_RUN, "the fresh environment could not be built"))
            continue
        if check.notes:
            detail = "; ".join(check.notes)
        else:
            detail = "; ".join(f"{name}: {value}" for name, value in check.numbers.items())
        gates.append(Gate(gate_id, claim, check.status == PASS, check.status, detail))
    return gates


def add_ci_link(checks: list[CheckResult]) -> None:
    """When running in GitHub Actions, link the environment section to that run's page."""
    run_id = os.environ.get("GITHUB_RUN_ID")
    if run_id:
        checks[0].links["This run on GitHub Actions"] = (
            f"{github_evidence.REPOSITORY_PAGE}/actions/runs/{run_id}"
        )


def run_phase1(repo_root: Path, make_runner: RunnerFactory = SubprocessRunner) -> Report:
    """Run every Phase 1 check live and return the report.

    Args:
        repo_root: The medoRa repository folder.
        make_runner: Creates the command runner for a folder; tests pass a fake one.

    Returns:
        The report, passed only if all six gates passed.

    Side effects:
        Starts many programs and Docker containers, and downloads packages. All files go into a temporary
        folder that is removed at the end.
    """
    clock = time.monotonic()
    started = datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S")
    facts = collect_facts(make_runner(repo_root), started)
    # ignore_cleanup_errors: files created by Docker can belong to another user and refuse to be deleted.
    with tempfile.TemporaryDirectory(prefix="showcase_phase1_", ignore_cleanup_errors=True) as folder:
        scratch = Path(folder).resolve()
        workspace = Workspace(repo_root.resolve(), scratch / "medoRa", scratch, make_runner)
        checks = [check_fresh_environment(workspace)]
        if checks[0].status == PASS:
            for check in (
                check_own_tests,
                check_failing_test_blocks_merge,
                check_fake_secret_is_caught,
                check_weakened_test_is_caught,
                check_identical_variants,
                check_clean_installs_match,
            ):
                checks.append(check(workspace))
    add_ci_link(checks)
    gates = compute_phase1_gates(checks)
    passed = all(gate.passed for gate in gates)
    return Report(facts, checks, gates, passed, started, time.monotonic() - clock, phase=1)
