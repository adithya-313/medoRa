"""Unit tests for the mutation gate: reading mutmut's results, the four rules, and the exit codes.

mutmut itself is never started here. It needs Linux and takes much longer than a unit test should, so these
tests hand the gate the text mutmut would have printed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from tools.ci import mutation_gate
from tools.ci.mutation_gate import (
    FunctionResult,
    UntrustworthyRunError,
    find_problems,
    mutation_score,
    parse_results,
    read_baseline,
    read_minimum_score,
    run_command,
    write_baseline,
)

pytestmark = pytest.mark.unit


def test_parse_results_groups_mutants_by_function() -> None:
    """Killed and timeout both count as caught; survived and untested are counted separately."""
    text = (
        "some progress text without a result\n"
        "    pkg.mod.x_first__mutmut_1: killed\n"
        "    pkg.mod.x_first__mutmut_2: timeout\n"
        "    pkg.mod.x_first__mutmut_12: survived\n"
        "    pkg.mod.x_second__mutmut_1: no tests\n"
    )
    assert parse_results(text) == {
        "pkg.mod.x_first": FunctionResult(caught=2, survived=1, untested=0),
        "pkg.mod.x_second": FunctionResult(caught=0, survived=0, untested=1),
    }


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "no mutants at all"),
        ("Stopping early, because we could not find any test case", "no mutants at all"),
        ("    pkg.x_f__mutmut_1: killed\n    pkg.x_f__mutmut_2: not checked\n", "'not checked'"),
        ("    pkg.x_f__mutmut_1: check was interrupted by user\n", "interrupted"),
        ("    pkg.x_f__mutmut_1: segfault\n", "'segfault'"),
    ],
)
def test_incomplete_runs_are_refused_instead_of_scored(text: str, message: str) -> None:
    """No mutants, or a status that is not a real verdict, must never turn into a score."""
    with pytest.raises(UntrustworthyRunError, match=message):
        parse_results(text)


def test_untested_mutants_lower_the_score() -> None:
    """6 caught out of 10 is 60%, even though only 8 of the 10 were run by a test (6 of 8 would be 75%)."""
    results = {"pkg.x_a": FunctionResult(caught=6, survived=2), "pkg.x_b": FunctionResult(untested=2)}
    assert mutation_score(results) == 60.0


def test_no_problems_when_the_run_matches_the_baseline() -> None:
    """A score exactly on the minimum passes, and survivors that were accepted before are not reported."""
    results = {"pkg.x_a": FunctionResult(caught=8, survived=2)}
    assert find_problems(results, minimum_score=80.0, accepted_survivors={"pkg.x_a": 2}) == []


def test_score_below_the_minimum_is_a_problem() -> None:
    """Rule 1. Accepting the survivors in the baseline cannot be used to get around the minimum score."""
    results = {"pkg.x_a": FunctionResult(caught=7, survived=3)}
    assert find_problems(results, minimum_score=80.0, accepted_survivors={"pkg.x_a": 3}) == [
        "score 70.00% is below the minimum 80.00%"
    ]


def test_one_extra_survivor_is_a_problem_even_with_a_high_score() -> None:
    """Rule 2: how a single weakened assertion is caught. The score is still 99%, far above the minimum."""
    results = {"pkg.x_a": FunctionResult(caught=99, survived=1)}
    assert find_problems(results, minimum_score=80.0, accepted_survivors={"pkg.x_a": 0}) == [
        "pkg.x_a: 1 survivors, baseline accepts 0"
    ]


def test_a_new_function_starts_with_no_accepted_survivors() -> None:
    """Code that is not in the baseline yet has to be fully tested or reviewed."""
    results = {"pkg.x_new": FunctionResult(caught=99, survived=1)}
    assert find_problems(results, minimum_score=80.0, accepted_survivors={}) == [
        "pkg.x_new: 1 survivors, baseline accepts 0"
    ]


def test_untested_code_is_a_problem() -> None:
    """Rule 3: a deleted or deselected test file leaves mutants that nothing runs."""
    results = {"pkg.x_a": FunctionResult(caught=99, untested=1)}
    assert find_problems(results, minimum_score=80.0, accepted_survivors={"pkg.x_a": 0}) == [
        "pkg.x_a: 1 mutants are not run by any test"
    ]


def test_a_function_that_is_no_longer_mutated_is_a_problem() -> None:
    """Rule 4: removing a weak file from the mutation list must not make the gate pass."""
    results = {"pkg.x_a": FunctionResult(caught=10)}
    accepted = {"pkg.x_a": 0, "pkg.x_gone": 5}
    assert find_problems(results, minimum_score=80.0, accepted_survivors=accepted) == [
        "pkg.x_gone: in the baseline but no longer mutated"
    ]


def test_baseline_survives_being_written_and_read(tmp_path: Path) -> None:
    """Functions with 0 survivors are kept too; rule 4 needs to know they exist."""
    path = tmp_path / "baseline.json"
    write_baseline(path, {"pkg.x_b": FunctionResult(caught=1), "pkg.x_a": FunctionResult(survived=3)})
    assert read_baseline(path) == {"pkg.x_a": 3, "pkg.x_b": 0}


def test_minimum_score_comes_from_the_adr_and_must_be_set(tmp_path: Path) -> None:
    """A "stop" decision in ADR-003 means there is no agreed minimum, so nothing can be judged."""
    path = tmp_path / "results.json"
    path.write_text(json.dumps({"decision": {"unit_threshold": {"action": "set", "score": 85.0}}}))
    assert read_minimum_score(path) == 85.0
    path.write_text(json.dumps({"decision": {"unit_threshold": {"action": "stop", "score": None}}}))
    with pytest.raises(UntrustworthyRunError, match="no unit threshold"):
        read_minimum_score(path)


def test_a_failing_command_shows_its_output(tmp_path: Path) -> None:
    """When mutmut crashes, the reason has to reach the CI log."""
    with pytest.raises(UntrustworthyRunError, match="(?s)exited 3.*real reason"):
        run_command([sys.executable, "-c", "print('real reason'); raise SystemExit(3)"], tmp_path)


def test_old_results_are_deleted_before_every_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """mutmut would reuse old results after a test was weakened, so they must be gone before it starts."""
    old_result = tmp_path / "mutants" / "old.meta"
    old_result.parent.mkdir()
    old_result.touch()
    commands: list[str] = []

    def fake_run_command(arguments: list[str], folder: Path) -> str:
        """Check that the old file is gone, remember the command, and answer like mutmut."""
        assert not old_result.exists()
        commands.append(arguments[3])
        return "    pkg.x_a__mutmut_1: killed\n"

    monkeypatch.setattr(mutation_gate, "run_command", fake_run_command)
    assert mutation_gate.run_mutation_tests(tmp_path) == {"pkg.x_a": FunctionResult(caught=1)}
    assert commands == ["run", "results"]


@pytest.mark.parametrize(
    ("results", "expected_exit", "expected_text"),
    [
        ({"pkg.x_a": FunctionResult(caught=9, survived=1)}, 0, "MUTATION GATE: PASS"),
        ({"pkg.x_a": FunctionResult(caught=8, survived=2)}, 1, "MUTATION GATE: FAIL"),
        (UntrustworthyRunError("no mutants"), 2, "INVALID RUN - no mutants"),
    ],
)
def test_exit_code_tells_ci_the_verdict(
    results: dict[str, FunctionResult] | UntrustworthyRunError,
    expected_exit: int,
    expected_text: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """0 = pass, 1 = tests too weak, 2 = the run itself failed. CI treats 1 and 2 as red."""

    def fake_run(project: Path) -> dict[str, FunctionResult]:
        """Return the prepared results, or fail like a broken mutmut run."""
        if isinstance(results, UntrustworthyRunError):
            raise results
        return results

    baseline = tmp_path / "baseline.json"
    write_baseline(baseline, {"pkg.x_a": FunctionResult(survived=1)})
    adr_results = tmp_path / "results.json"
    adr_results.write_text(json.dumps({"decision": {"unit_threshold": {"action": "set", "score": 80.0}}}))
    monkeypatch.setattr(mutation_gate, "ADR_RESULTS_PATH", adr_results)
    monkeypatch.setattr(mutation_gate, "run_mutation_tests", fake_run)
    monkeypatch.setattr(mutation_gate, "BASELINE_PATH", baseline)
    assert mutation_gate.main([]) == expected_exit
    assert expected_text in capsys.readouterr().out


def test_a_successful_command_runs_in_the_given_folder(tmp_path: Path) -> None:
    """The showcase runs the gate on a temporary copy of the project, so the folder must be respected."""
    output = run_command([sys.executable, "-c", "import os; print(os.getcwd())"], tmp_path)
    assert Path(output.strip()).resolve() == tmp_path.resolve()


def test_write_baseline_option_records_the_survivors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--write-baseline accepts today's survivors, so the very same run passes afterwards."""
    adr_results = tmp_path / "results.json"
    adr_results.write_text(json.dumps({"decision": {"unit_threshold": {"action": "set", "score": 80.0}}}))
    results = {"pkg.x_a": FunctionResult(caught=9, survived=1)}

    def fake_run(project: Path) -> dict[str, FunctionResult]:
        """Return the prepared results without starting mutmut."""
        return results

    monkeypatch.setattr(mutation_gate, "ADR_RESULTS_PATH", adr_results)
    monkeypatch.setattr(mutation_gate, "BASELINE_PATH", tmp_path / "baseline.json")
    monkeypatch.setattr(mutation_gate, "run_mutation_tests", fake_run)
    assert mutation_gate.main(["--write-baseline"]) == 0
    assert read_baseline(tmp_path / "baseline.json") == {"pkg.x_a": 1}
    assert mutation_gate.main([]) == 0
