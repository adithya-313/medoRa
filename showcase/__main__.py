"""Command line of the showcase: re-run a phase's checks live and write one HTML page per phase.

    python -m showcase run --phase 1    one phase
    python -m showcase run --all        every phase, one after the other

The pages are written to showcase/out/phase-<number>.html. The exit code is 0 only if every gate passed.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from pathlib import Path

from showcase.phase0 import Report, exit_code_for, run_phase0
from showcase.phase1 import run_phase1
from showcase.phase2 import run_phase2
from showcase.phase3 import run_phase3
from showcase.phase4 import run_phase4
from showcase.phase5 import run_phase5
from showcase.phase6 import run_phase6
from showcase.phase8 import run_phase8
from showcase.phase9 import run_phase9
from showcase.render import render_report

# Phase 7 has none: its result is the app itself.
SUPPORTED_PHASES = [0, 1, 2, 3, 4, 5, 6, 8, 9]
OUTPUT_FOLDER = Path("showcase/out")


def runner_for(phase: int) -> Callable[[Path], Report]:
    """Return the function that runs one phase's checks. A later phase is added here and in SUPPORTED_PHASES."""
    if phase == 0:
        return run_phase0
    if phase == 1:
        return run_phase1
    if phase == 2:
        return run_phase2
    if phase == 3:
        return run_phase3
    if phase == 4:
        return run_phase4
    if phase == 5:
        return run_phase5
    if phase == 6:
        return run_phase6
    if phase == 8:
        return run_phase8
    if phase == 9:
        return run_phase9
    raise ValueError(f"phase {phase} has no showcase")


def show_phase(phase: int, repo_root: Path) -> int:
    """Run one phase, write its HTML page and print its gate table.

    Args:
        phase: A number from SUPPORTED_PHASES.
        repo_root: The medoRa repository folder.

    Returns:
        0 if every gate of the phase passed, otherwise 1.
    """
    report = runner_for(phase)(repo_root)
    OUTPUT_FOLDER.mkdir(parents=True, exist_ok=True)
    page = OUTPUT_FOLDER / f"phase-{phase}.html"
    page.write_text(render_report(report), encoding="utf-8")
    for gate in report.gates:
        print(f"{gate.gate_id} {gate.status:8} {gate.claim}")
        # The numbers behind the verdict, so a CI log is enough to judge a run without downloading the page.
        print(f"   {gate.detail}")
    verdict = "PASS" if report.passed else "FAIL"
    print(f"PHASE {phase}: {verdict} in {report.total_seconds:.0f} s; page: {page}")
    return exit_code_for(report.gates)


def main(argv: list[str]) -> int:
    """Read the command line, run the requested phase or phases and return the exit code.

    With --all, a failed phase does not stop the ones after it, so one run shows the state of every phase.

    Returns:
        0 when every gate passed, 1 when any gate failed, 2 for a request that cannot be run.
    """
    parser = argparse.ArgumentParser(
        prog="showcase", description="Re-run and show the checks of a medoRa phase."
    )
    parser.add_argument("command", choices=["run"])
    choice = parser.add_mutually_exclusive_group(required=True)
    choice.add_argument("--phase", type=int, help="run one phase")
    choice.add_argument("--all", action="store_true", help="run every phase that has a showcase")
    options = parser.parse_args(argv)

    if options.all:
        phases = SUPPORTED_PHASES
    elif options.phase in SUPPORTED_PHASES:
        phases = [options.phase]
    else:
        print(f"phase {options.phase} is not supported yet (supported: {SUPPORTED_PHASES})")
        return 2

    repo_root = Path.cwd()
    if not (repo_root / "tools" / "phase0").is_dir():
        print("run this from the medoRa repo root (tools/phase0 not found)")
        return 2

    exit_codes: list[int] = []
    for phase in phases:
        exit_codes.append(show_phase(phase, repo_root))
    return max(exit_codes)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
