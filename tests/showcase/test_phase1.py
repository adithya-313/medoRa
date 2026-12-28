"""Unit tests for the Phase 1 showcase: the checks must fail when the safety net has a hole.

The showcase itself starts Docker, uv and npm. Here a fake runner answers instead, so each test can pretend
that one tool misbehaved and require the check to notice.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

import pytest

import showcase.__main__ as showcase_main
from showcase import github_evidence, phase1
from showcase.github_evidence import find_merge_block_problems, required_checks
from showcase.phase0 import FAIL, NOT_RUN, PASS, CheckResult, CommandResult, Gate, Report
from showcase.phase1 import (
    GATES,
    SECRET_FOUND_EXIT_CODE,
    STRONG_ASSERTION,
    WEAK_ASSERTION,
    WEAKENED_TEST_FILE,
    CheckRecorder,
    Workspace,
    compute_phase1_gates,
    make_fake_token,
)
from showcase.render import render_link, render_report

pytestmark = pytest.mark.unit

RULESET: dict[str, Any] = {
    "enforcement": "active",
    "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"]}},
    "rules": [
        {"type": "deletion"},
        {
            "type": "required_status_checks",
            "parameters": {"required_status_checks": [{"context": "lint"}, {"context": "unit"}]},
        },
    ],
}
BLOCKED_PULL_REQUEST: dict[str, Any] = {
    "merged": False,
    "head": {"sha": "abc"},
    "html_url": "https://github.com/adithya-313/medoRa/pull/16",
}
RED_UNIT_CHECK = [{"name": "unit", "conclusion": "failure"}, {"name": "lint", "conclusion": "success"}]


class FakeRunner:
    """Answers commands from a prepared list instead of running them, and remembers what was asked.

    Attributes:
        answers: (text, exit code, output). The first entry whose text occurs in the command is used and
            removed, so the same command can be given different answers in order. Other commands exit 0.
        commands: Every command received, as one string each.
    """

    def __init__(self, answers: list[tuple[str, int, str]]) -> None:
        """Store the prepared answers."""
        self.answers = answers
        self.commands: list[str] = []

    def __call__(self, arguments: list[str], timeout_seconds: int) -> CommandResult:
        """Return the next matching answer."""
        command = " ".join(arguments)
        self.commands.append(command)
        for index, (text, exit_code, output) in enumerate(self.answers):
            if text in command:
                del self.answers[index]
                return CommandResult(arguments, exit_code, output, 0.1, False, "")
        return CommandResult(arguments, 0, "", 0.1, False, "")


def make_workspace(tmp_path: Path, runner: FakeRunner) -> Workspace:
    """Build a workspace whose clone holds only the real test file that the showcase weakens."""
    clone = tmp_path / "clone"
    test_file = clone / WEAKENED_TEST_FILE
    test_file.parent.mkdir(parents=True)
    test_file.write_text(WEAKENED_TEST_FILE.read_text(encoding="utf-8"), encoding="utf-8")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    return Workspace(tmp_path, clone, scratch, lambda folder: runner)


def make_check(check_id: str, status: str = PASS) -> CheckResult:
    """Build a finished check with the given status."""
    return CheckResult(check_id, check_id, "claim", "cmd", 0, status, "ok", {"n": "1"}, [], [], 1.0, "how")


def answer_like_github(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the GitHub requests with the answers of a repository where the block works."""
    answers: dict[str, Any] = {
        f"rulesets/{phase1.RULESET_ID}": RULESET,
        f"pulls/{phase1.PROOF_PULL_REQUEST}": BLOCKED_PULL_REQUEST,
        "commits/abc/check-runs?per_page=100": {"check_runs": RED_UNIT_CHECK},
    }
    monkeypatch.setattr(github_evidence, "fetch", answers.__getitem__)


# --- G1: a failing test blocks a pull request -------------------------------------------------------------


def test_merge_block_is_proven_only_when_every_part_holds() -> None:
    """The rule must require the unit check, the pull request must be unmerged, and unit must have been red."""
    assert find_merge_block_problems(RULESET, BLOCKED_PULL_REQUEST, RED_UNIT_CHECK) == []
    merged = BLOCKED_PULL_REQUEST | {"merged": True}
    assert find_merge_block_problems(RULESET, merged, RED_UNIT_CHECK) == ["the proof pull request was merged"]
    green = [{"name": "unit", "conclusion": "success"}]
    assert find_merge_block_problems(RULESET, BLOCKED_PULL_REQUEST, green) == [
        "the unit check on the proof pull request ended as ['success']"
    ]
    assert find_merge_block_problems(RULESET, BLOCKED_PULL_REQUEST, []) == [
        "the unit check on the proof pull request ended as []"
    ]


def test_rules_that_block_nothing_do_not_count() -> None:
    """A ruleset that is switched off, or protects another branch, requires no checks on main."""
    assert required_checks(RULESET) == ["lint", "unit"]
    switched_off = copy.deepcopy(RULESET) | {"enforcement": "disabled"}
    assert required_checks(switched_off) == []
    other_branch = copy.deepcopy(RULESET) | {"conditions": {"ref_name": {"include": ["refs/heads/dev"]}}}
    assert required_checks(other_branch) == []
    assert find_merge_block_problems(switched_off, BLOCKED_PULL_REQUEST, RED_UNIT_CHECK) == [
        "the ruleset on main does not require the unit check"
    ]


@pytest.mark.parametrize(
    ("exit_code", "output", "expected_status"),
    [
        (1, "1 failed, 200 passed", PASS),
        (0, "201 passed", FAIL),  # the failing test was not collected
        (2, "ERROR collecting", FAIL),  # pytest itself broke, which proves nothing
        (1, "11 failed, 190 passed", FAIL),  # something else is broken as well
    ],
)
def test_failing_test_check_needs_a_real_test_failure(
    exit_code: int, output: str, expected_status: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only pytest's exit code 1 together with one failed test counts, and the broken test is removed again."""
    answer_like_github(monkeypatch)
    workspace = make_workspace(tmp_path, FakeRunner([("pytest", exit_code, output)]))
    result = phase1.check_failing_test_blocks_merge(workspace)
    assert result.status == expected_status, result.notes
    assert not (workspace.clone / "tests" / "test_deliberate_mistake.py").exists()


# --- G2: a fake secret is caught --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exit_on_fake", "exit_on_medora", "expected_status"),
    [
        (SECRET_FOUND_EXIT_CODE, 0, PASS),
        (0, 0, FAIL),  # the scanner missed the token
        (1, 0, FAIL),  # the scanner crashed; a crash is not a detection
        (SECRET_FOUND_EXIT_CODE, SECRET_FOUND_EXIT_CODE, FAIL),  # a secret in medoRa, or it flags everything
        (125, 125, FAIL),  # Docker could not start the scanner
    ],
)
def test_secret_check_needs_a_hit_and_a_clean_repository(
    exit_on_fake: int, exit_on_medora: int, expected_status: str, tmp_path: Path
) -> None:
    """The scanner must find the fake token and must stay quiet about medoRa."""
    runner = FakeRunner([("docker run", exit_on_fake, ""), ("docker run", exit_on_medora, "")])
    assert phase1.check_fake_secret_is_caught(make_workspace(tmp_path, runner)).status == expected_status


def test_fake_token_has_the_right_shape_and_is_not_in_the_source() -> None:
    """gitleaks looks for "ghp_" plus 36 letters or digits. The value itself must never be in the repository."""
    token = make_fake_token()
    assert re.fullmatch(r"ghp_[0-9a-zA-Z]{36}", token)
    assert token not in Path(phase1.__file__).read_text(encoding="utf-8")


# --- G3: a weakened assertion is caught -------------------------------------------------------------------

GATE_PASSES = ("mutation_gate", 0, "mutants=339 survived=14 score=95.87% minimum=80.00%")
GATE_CATCHES = ("mutation_gate", 1, "mutants=339 survived=17\nPROBLEM cloud.x_welch_p_value: 3 survivors")


@pytest.mark.parametrize(
    ("answers", "expected_status"),
    [
        ([GATE_PASSES, ("pytest", 0, "passed"), GATE_CATCHES], PASS),
        ([GATE_PASSES, ("pytest", 0, "passed"), GATE_PASSES], FAIL),  # the gate did not notice
        ([GATE_CATCHES, ("pytest", 0, "passed"), GATE_CATCHES], FAIL),  # it was red before, too
        ([GATE_PASSES, ("pytest", 1, "failed"), GATE_CATCHES], FAIL),  # normal tests already caught it
        (
            [GATE_PASSES, ("pytest", 0, "passed"), ("mutation_gate", 1, "PROBLEM cloud.x_other: 1")],
            FAIL,  # red for an unrelated reason
        ),
    ],
)
def test_weakened_test_check_needs_the_gate_to_turn_red_for_the_right_reason(
    answers: list[tuple[str, int, str]], expected_status: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Green before, tests still green after, gate red after, and the right function named."""
    monkeypatch.setattr(phase1.sys, "platform", "linux")
    workspace = make_workspace(tmp_path, FakeRunner(list(answers)))
    assert phase1.check_weakened_test_is_caught(workspace).status == expected_status
    # The next checks use the same clone, so the original assertion has to be back.
    assert STRONG_ASSERTION in (workspace.clone / WEAKENED_TEST_FILE).read_text(encoding="utf-8")


def test_weakening_changes_exactly_one_assertion(tmp_path: Path) -> None:
    """If the assertion is ever reworded, this fails and tells us to update the showcase."""
    workspace = make_workspace(tmp_path, FakeRunner([]))
    original = phase1.weaken_one_assertion(workspace.clone)
    weakened = (workspace.clone / WEAKENED_TEST_FILE).read_text(encoding="utf-8")
    assert weakened == original.replace(STRONG_ASSERTION, WEAK_ASSERTION) != original
    with pytest.raises(ValueError, match="expected exactly one"):
        phase1.weaken_one_assertion(workspace.clone)


def test_on_windows_the_mutation_check_is_not_run_and_the_gate_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """mutmut cannot run on Windows. That has to be visible, never counted as a pass."""
    monkeypatch.setattr(phase1.sys, "platform", "win32")
    result = phase1.check_weakened_test_is_caught(make_workspace(tmp_path, FakeRunner([])))
    assert result.status == NOT_RUN
    gate = compute_phase1_gates([result])[2]
    assert (gate.gate_id, gate.passed) == ("G3", False)
    assert "WSL" in gate.detail


# --- G4: the A/A test -------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("n_shops", "overall_pass", "expected_status"),
    [(10_000, True, PASS), (1_000, True, FAIL), (10_000, False, FAIL)],
)
def test_aa_check_needs_all_shops_and_all_rules(
    n_shops: int, overall_pass: bool, expected_status: str, tmp_path: Path
) -> None:
    """1,000 shops is the shortcut an earlier version took; it must be refused even if the statistics pass."""
    workspace = make_workspace(tmp_path, FakeRunner([]))
    results_path = workspace.clone / phase1.AA_RESULTS
    results_path.parent.mkdir(parents=True)
    results_path.write_text("an old result that must not be used", encoding="utf-8")
    fresh_results = {
        "n_shops": n_shops,
        "overall_pass": overall_pass,
        "pass_rules": {},
        "single_run": {"count_a": 1, "count_a_copy": 1, "srm_p_value": 0.9, "welch_p_value": 0.1},
        "repetitions": {"welch_false_positive_rate": 0.05},
    }

    def write_fresh_results(arguments: list[str], timeout_seconds: int) -> CommandResult:
        """Behave like the A/A program; the old file must be gone by now."""
        assert not results_path.exists()
        results_path.write_text(json.dumps(fresh_results), encoding="utf-8")
        return CommandResult(arguments, 0, "", 0.1, False, "")

    workspace.make_runner = lambda folder: write_fresh_results
    assert phase1.check_identical_variants(workspace).status == expected_status


# --- Gates, page and command line -------------------------------------------------------------------------


def test_each_gate_follows_its_own_check() -> None:
    """All pass together; when one check fails, exactly its gate fails."""
    check_ids = [check_id for _, check_id, _ in GATES]
    assert all(gate.passed for gate in compute_phase1_gates([make_check(name) for name in check_ids]))
    for broken in check_ids:
        checks = [make_check(name, FAIL if name == broken else PASS) for name in check_ids]
        failed = [gate.gate_id for gate in compute_phase1_gates(checks) if not gate.passed]
        assert failed == [gate_id for gate_id, check_id, _ in GATES if check_id == broken]


def test_no_check_runs_without_a_fresh_environment(tmp_path: Path) -> None:
    """If the environment cannot be built, the other checks are skipped and every gate is NOT RUN."""
    runner = FakeRunner([("git clone", 128, "fatal")])
    report = phase1.run_phase1(tmp_path, lambda folder: runner)
    assert not report.passed
    assert [check.check_id for check in report.checks] == ["environment"]
    assert {gate.status for gate in report.gates} == {NOT_RUN}
    assert "<h1>medoRa Phase 1 showcase</h1>" in render_report(report)


def test_a_recorded_problem_makes_the_check_fail() -> None:
    """A wrong exit code, or a program that never finished, becomes a visible problem."""
    record = CheckRecorder("id", "title", "claim", "how")
    timed_out = CommandResult(["slow"], None, "", 5.0, True, "timed out after 5 s")
    assert record.expect_exit(CommandResult(["ok"], 0, "", 1.0, False, ""), 0, "first")
    assert record.finish().status == PASS
    assert not record.expect_exit(timed_out, 0, "second")
    assert record.finish().status == FAIL
    assert record.finish().notes == ["second: expected exit code 0, got None timed out after 5 s"]


def test_a_failed_gate_names_the_function_in_the_report() -> None:
    """The PROBLEM lines of a failed command are repeated in the notes, which also appear in the CI log."""
    record = CheckRecorder("id", "title", "claim", "how")
    output = "mutants=9 survived=4\nPROBLEM cloud.x: 4 survivors, baseline accepts 1\nMUTATION GATE: FAIL"
    record.expect_exit(CommandResult(["gate"], 1, output, 1.0, False, ""), 0, "gate")
    assert record.finish().notes == [
        "gate: expected exit code 0, got 1 ",
        "gate: PROBLEM cloud.x: 4 survivors, baseline accepts 1",
    ]


def test_links_go_only_to_github() -> None:
    """A link is escaped, and an address anywhere else is refused, including one that would run code."""
    assert 'href="https://github.com/a?b=1&amp;c=2"' in render_link("CI", "https://github.com/a?b=1&c=2")
    for address in ("javascript:alert(1)", "https://example.com/", "https://github.com.evil.example/"):
        with pytest.raises(ValueError, match="must go to https://github.com/"):
            render_link("CI", address)


def test_all_runs_every_phase_and_fails_if_one_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """--all keeps going after a failed phase, writes every page, and its exit code shows the failure."""
    (tmp_path / "tools" / "phase0").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)

    def report_for(phase: int, passed: bool) -> Report:
        """Build a report with one gate and no checks."""
        return Report(
            [],
            [],
            [Gate("G1", "claim", passed, PASS if passed else FAIL, f"detail {phase}")],
            passed,
            "now",
            1.0,
            phase,
        )

    monkeypatch.setattr(showcase_main, "run_phase0", lambda repo_root: report_for(0, False))
    monkeypatch.setattr(showcase_main, "run_phase1", lambda repo_root: report_for(1, True))
    monkeypatch.setattr(showcase_main, "run_phase2", lambda repo_root: report_for(2, True))
    monkeypatch.setattr(showcase_main, "run_phase3", lambda repo_root: report_for(3, True))
    monkeypatch.setattr(showcase_main, "run_phase4", lambda repo_root: report_for(4, True))
    monkeypatch.setattr(showcase_main, "run_phase5", lambda repo_root: report_for(5, True))
    monkeypatch.setattr(showcase_main, "run_phase6", lambda repo_root: report_for(6, True))
    monkeypatch.setattr(showcase_main, "run_phase8", lambda repo_root: report_for(8, True))
    monkeypatch.setattr(showcase_main, "run_phase9", lambda repo_root: report_for(9, True))
    assert showcase_main.main(["run", "--phase", "1"]) == 0
    assert not Path("showcase/out/phase-0.html").exists()
    assert showcase_main.main(["run", "--all"]) == 1
    assert "detail 0" in capsys.readouterr().out
    assert "PHASE 0: FAIL" in Path("showcase/out/phase-0.html").read_text(encoding="utf-8")
    assert "PHASE 1: PASS" in Path("showcase/out/phase-1.html").read_text(encoding="utf-8")
    assert "PHASE 2: PASS" in Path("showcase/out/phase-2.html").read_text(encoding="utf-8")
    assert "PHASE 3: PASS" in Path("showcase/out/phase-3.html").read_text(encoding="utf-8")
    assert "PHASE 4: PASS" in Path("showcase/out/phase-4.html").read_text(encoding="utf-8")
    assert "PHASE 5: PASS" in Path("showcase/out/phase-5.html").read_text(encoding="utf-8")
    assert "PHASE 6: PASS" in Path("showcase/out/phase-6.html").read_text(encoding="utf-8")
