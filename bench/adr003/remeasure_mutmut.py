"""Re-measure only mutmut for ADR-003 and update results.json.

Why this exists:
    The first ADR-003 run tested mutants in only one of the three target files (see the Correction section of
    docs/adr/ADR-003-mutation-tool.md). Repeating the whole benchmark would take about two hours, mostly for
    cosmic-ray, whose results were not affected. This script repeats the faulty part with the same functions,
    then applies the unchanged decision rule and threshold rule to the combined results.

Usage (on the owner's laptop, in Linux, with the adr003 dependency group installed):
    python -m bench.adr003.remeasure_mutmut "description of the machine"
"""

from __future__ import annotations

import json
import sys
import time
from typing import Any

from bench.adr003.run_benchmark import (
    RESULTS_FILE,
    STATUS_OK,
    decide_winner,
    measure_mutmut,
    unit_threshold,
    write_results,
)


def merge_remeasurement(results: dict[str, Any], measured: dict[str, Any], environment: str) -> None:
    """Replace the mutmut entry in the results and work out the decision again.

    Args:
        results: Contents of results.json. Changed in place.
        measured: New mutmut entry from measure_mutmut.
        environment: Where the new measurement ran, in words, for the ADR.

    Side effects:
        Keeps the first re-measured entry's predecessor under "mutmut_correction", so the wrong numbers stay
        visible as history. The Windows answer (M4) is carried over because this script runs on Linux.
    """
    candidates = results["candidates"]
    previous = candidates["mutmut"]
    # Running this script twice must not overwrite the original wrong numbers with corrected ones.
    correction = results.get("mutmut_correction", {})
    superseded = correction.get("superseded", {key: previous[key] for key in ("M1", "M2", "M3", "timings")})

    measured["M4"] = previous["M4"]
    candidates["mutmut"] = measured

    winner, detail = decide_winner(candidates)
    winner_score = candidates[winner]["M3"] if winner else None
    results["decision"] = {
        "winner": winner,
        "decision_detail": detail,
        "unit_threshold": unit_threshold(winner_score),
    }
    other_timings = [entry["M1"] for name, entry in candidates.items() if name != "mutmut"]
    results["mutmut_correction"] = {
        "date": time.strftime("%Y-%m-%d"),
        "environment": environment,
        "superseded": superseded,
        "next_fastest_ratio": min(other_timings) / measured["M1"],
    }


def main(arguments: list[str]) -> int:
    """Measure mutmut, merge it into results.json and return 0, or return 1 without writing if it failed."""
    if len(arguments) != 1:
        print('Usage: python -m bench.adr003.remeasure_mutmut "description of the machine"')
        return 2
    measured = measure_mutmut()
    if measured["status"] != STATUS_OK:
        print(f"RUN INVALID, results.json not changed: {measured['harness_error_reason']}")
        return 1
    results = json.loads(RESULTS_FILE.read_text(encoding="utf-8"))
    merge_remeasurement(results, measured, arguments[0])
    write_results(results)
    print(
        f"M1={measured['M1']:.2f}s M2={measured['M2']} M3={measured['M3']}% no_tests={measured['no_tests']}"
    )
    print(f"decision: {json.dumps(results['decision'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
