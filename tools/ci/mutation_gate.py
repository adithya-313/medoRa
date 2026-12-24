"""Mutation gate: checks that our tests would notice if the code were broken.

What mutation testing is:
    mutmut makes hundreds of small deliberate bugs in the code, one at a time ("mutants"): `<` becomes `<=`,
    `+` becomes `-`, a value becomes None. It runs the tests against each one. If a test fails, the mutant is
    "killed", which is good: the tests noticed the bug. If every test still passes, the mutant "survived",
    which means nobody would notice that bug in real life either.

What this file adds on top of mutmut:
    mutmut only reports numbers. This file turns them into a pass or fail answer for CI. The tool and the
    minimum score were chosen in docs/adr/ADR-003-mutation-tool.md.

Usage (Linux only, because mutmut needs an operating system feature called fork; on Windows, use CI or WSL):
    python -m tools.ci.mutation_gate                   run mutmut from scratch, then judge the result
    python -m tools.ci.mutation_gate --write-baseline  run mutmut and record today's survivors as accepted

Exit codes: 0 = passed, 1 = the tests are too weak, 2 = the run itself is not trustworthy.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ADR_RESULTS_PATH = Path("bench/adr003/results/results.json")
BASELINE_PATH = Path("tools/ci/mutation_baseline.json")
MUTANTS_FOLDER = "mutants"
RUN_TIMEOUT_SECONDS = 1800

EXIT_PASSED = 0
EXIT_TESTS_TOO_WEAK = 1
EXIT_RUN_NOT_TRUSTWORTHY = 2

# mutmut's own words for each outcome. A timeout counts as caught (ADR-003): the bug made the code hang, and
# a hanging test run cannot go unnoticed.
CAUGHT_STATUSES = frozenset({"killed", "timeout"})
UNTESTED_STATUS = "no tests"
SURVIVED_STATUS = "survived"

# One result line looks like "    cloud.experiments.analysis.x_srm_p_value__mutmut_8: survived".
RESULT_LINE = re.compile(r"^\s*(?P<function>\S+)__mutmut_\d+: (?P<status>.+?)\s*$")


class UntrustworthyRunError(Exception):
    """The mutation run produced nothing we can judge, for example no mutants or an unknown status."""


@dataclasses.dataclass(frozen=True)
class FunctionResult:
    """What happened to the mutants of one function.

    Attributes:
        caught: Mutants that made at least one test fail or hang.
        survived: Mutants that no test noticed although tests do run this function.
        untested: Mutants in code that no selected test runs at all.
    """

    caught: int = 0
    survived: int = 0
    untested: int = 0

    @property
    def total(self) -> int:
        """All mutants made in this function."""
        return self.caught + self.survived + self.untested


def parse_results(text: str) -> dict[str, FunctionResult]:
    """Count mutant outcomes per function from the output of `mutmut results --all true`.

    Results are grouped by function because a mutant's number changes whenever the function is edited, while
    the function's name stays the same. That makes the counts comparable from one day to the next.

    Args:
        text: The complete command output, one mutant per line.

    Returns:
        One FunctionResult per mutated function, keyed by mutmut's function name.

    Raises:
        UntrustworthyRunError: If there are no mutants, or a mutant has a status other than caught, survived
            or untested (for example "not checked", which means the run stopped early).
    """
    results: dict[str, FunctionResult] = {}
    for line in text.splitlines():
        match = RESULT_LINE.match(line)
        if match is None:
            continue
        function = match["function"]
        status = match["status"]
        so_far = results.get(function, FunctionResult())
        if status in CAUGHT_STATUSES:
            results[function] = dataclasses.replace(so_far, caught=so_far.caught + 1)
        elif status == SURVIVED_STATUS:
            results[function] = dataclasses.replace(so_far, survived=so_far.survived + 1)
        elif status == UNTESTED_STATUS:
            results[function] = dataclasses.replace(so_far, untested=so_far.untested + 1)
        else:
            raise UntrustworthyRunError(
                f"mutant in {function} has status {status!r}, so the run is incomplete"
            )
    if not results:
        raise UntrustworthyRunError("mutmut reported no mutants at all")
    return results


def mutation_score(results: dict[str, FunctionResult]) -> float:
    """Return the percentage of mutants the tests caught.

    Untested mutants count against the score. Leaving them out is how the first ADR-003 run reported 73% while
    260 of its 375 mutants had never been tested.

    Args:
        results: Counts per function; must hold at least one mutant (parse_results guarantees that).

    Returns:
        A number from 0 to 100, not rounded, so 79.99 is never shown as passing a minimum of 80.
    """
    caught = sum(result.caught for result in results.values())
    total = sum(result.total for result in results.values())
    return caught / total * 100


def find_problems(
    results: dict[str, FunctionResult],
    minimum_score: float,
    accepted_survivors: dict[str, int],
) -> list[str]:
    """Compare a run with the rules and describe everything that is wrong.

    Four rules, because each one catches something the others miss:
    1. The overall score must reach the ADR-003 minimum. This catches broadly weak tests.
    2. No function may have more survivors than recorded in the baseline. One weakened assertion in a large
       code base barely moves the overall score, but it does add survivors to one function.
    3. No mutant may be untested. This catches a deleted or deselected test file.
    4. Every function in the baseline must still be there. This catches someone shrinking the list of files to
       mutate instead of fixing the tests.

    Args:
        results: Counts per function from this run.
        minimum_score: Lowest acceptable score, in percent.
        accepted_survivors: Baseline: survivors already reviewed and accepted, per function.

    Returns:
        One sentence per broken rule, sorted by function within each rule. An empty list means the gate passes.
    """
    problems: list[str] = []
    score = mutation_score(results)
    if score < minimum_score:
        problems.append(f"score {score:.2f}% is below the minimum {minimum_score:.2f}%")

    for function, result in sorted(results.items()):
        # A function missing from the baseline is new, so nothing has been accepted for it yet.
        accepted = accepted_survivors.get(function, 0)
        if result.survived > accepted:
            problems.append(f"{function}: {result.survived} survivors, baseline accepts {accepted}")
        if result.untested > 0:
            problems.append(f"{function}: {result.untested} mutants are not run by any test")

    for function in sorted(accepted_survivors):
        if function not in results:
            problems.append(f"{function}: in the baseline but no longer mutated")
    return problems


def read_minimum_score(path: Path) -> float:
    """Read the unit-tier minimum score that ADR-003 decided.

    It is read from the benchmark's results file so the number exists in exactly one place.

    Raises:
        UntrustworthyRunError: If ADR-003 did not set a threshold.
    """
    threshold = json.loads(path.read_text(encoding="utf-8"))["decision"]["unit_threshold"]
    if threshold["action"] != "set":
        raise UntrustworthyRunError(f"{path} has no unit threshold (action={threshold['action']!r})")
    return float(threshold["score"])


def read_baseline(path: Path) -> dict[str, int]:
    """Read the accepted number of survivors for every known function."""
    baseline: dict[str, int] = json.loads(path.read_text(encoding="utf-8"))["survivors_by_function"]
    return baseline


def write_baseline(path: Path, results: dict[str, FunctionResult]) -> None:
    """Record this run's survivors as the accepted ones.

    Every mutated function is listed, including those with 0 survivors, so that a function that later
    disappears from the run is noticed. The file is a guarded file (see tools/ci/test_change_gate.py), so
    changing it in a pull request always needs human review.
    """
    survivors = {function: result.survived for function, result in sorted(results.items())}
    document = {
        "about": "Accepted surviving mutants per function. Written by tools.ci.mutation_gate --write-baseline.",
        "survivors_by_function": survivors,
    }
    path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")


def run_command(arguments: list[str], folder: Path) -> str:
    """Run one command in a folder and return everything it printed to standard output.

    Raises:
        UntrustworthyRunError: If the command fails, showing the end of its output.
        subprocess.TimeoutExpired: If it runs longer than RUN_TIMEOUT_SECONDS.
    """
    completed = subprocess.run(
        arguments,
        cwd=folder,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
        timeout=RUN_TIMEOUT_SECONDS,
        check=False,
    )
    if completed.returncode != 0:
        tail = completed.stdout[-1500:]
        raise UntrustworthyRunError(f"{' '.join(arguments)} exited {completed.returncode}:\n{tail}")
    return completed.stdout


def run_mutation_tests(project: Path) -> dict[str, FunctionResult]:
    """Run mutmut on a project folder from a clean start and return the counts per function.

    The mutants folder is deleted first. mutmut keeps old results there and reuses them when the source code
    has not changed, even if the tests have. Without the delete, a weakened test would be judged by yesterday's
    good results.

    Args:
        project: Folder holding the pyproject.toml with the [tool.mutmut] section.

    Raises:
        UntrustworthyRunError: If mutmut fails or its results cannot be judged.
    """
    mutants_folder = project / MUTANTS_FOLDER
    if mutants_folder.exists():
        shutil.rmtree(mutants_folder)
    # Started through this Python so that the mutmut of the active environment is used, not another one on PATH.
    mutmut = [sys.executable, "-m", "mutmut"]
    run_command([*mutmut, "run"], project)
    return parse_results(run_command([*mutmut, "results", "--all", "true"], project))


def main(arguments: list[str]) -> int:
    """Run the mutation tests in the current folder and report the verdict.

    Returns:
        0 if every rule holds, 1 if the tests are too weak, 2 if the run cannot be trusted.
    """
    parser = argparse.ArgumentParser(
        description="Judge the strength of the unit tests with mutation testing."
    )
    parser.add_argument(
        "--write-baseline", action="store_true", help="accept today's survivors instead of judging them"
    )
    options = parser.parse_args(arguments)
    try:
        results = run_mutation_tests(Path.cwd())
        minimum_score = read_minimum_score(ADR_RESULTS_PATH)
    except (UntrustworthyRunError, subprocess.TimeoutExpired) as error:
        print(f"MUTATION GATE: INVALID RUN - {error}")
        return EXIT_RUN_NOT_TRUSTWORTHY

    if options.write_baseline:
        write_baseline(BASELINE_PATH, results)
        print(f"Wrote {BASELINE_PATH}")
        return EXIT_PASSED

    problems = find_problems(results, minimum_score, read_baseline(BASELINE_PATH))
    survived = sum(result.survived for result in results.values())
    total = sum(result.total for result in results.values())
    print(
        f"mutants={total} survived={survived} score={mutation_score(results):.2f}% minimum={minimum_score:.2f}%"
    )
    for problem in problems:
        print(f"PROBLEM {problem}")
    if problems:
        print("MUTATION GATE: FAIL")
        return EXIT_TESTS_TOO_WEAK
    print("MUTATION GATE: PASS")
    return EXIT_PASSED


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
