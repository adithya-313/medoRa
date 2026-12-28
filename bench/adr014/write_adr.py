"""Write docs/adr/ADR-014-supplier-scores.md from the measured numbers.

    python -m bench.adr014.write_adr

The decision follows the rule in docs/adr/ADR-014-criteria.md.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bench.adr013.write_adr import count_lines

RESULTS = Path("bench/adr014/results/scores.json")
DOCUMENT = Path("docs/adr/ADR-014-supplier-scores.md")
AT_LEAST_ABOVE_V1, MOST_CALIBRATION_ERROR, NEARLY_AS_GOOD = 0.02, 0.05, 0.02
# files: what has to be kept in the program. packages: what the server would need in addition. has_reason, knows_unknown: hard rules H3 and H4.
ABOUT: dict[str, dict[str, Any]] = {
    "v1": {"name": "v1: 100 minus 15 per failure", "files": [], "packages": 0, "has_reason": True, "knows_unknown": False},
    "bayes": {
        "name": "our score with shrinkage", "files": ["cloud/purchasing/scores.py"], "packages": 0, "has_reason": True, "knows_unknown": True,
    },
    "boosted": {
        "name": "gradient-boosted model", "files": ["cloud/purchasing/scores.py", "bench/adr014/run.py"], "packages": 4, "has_reason": False,
        "knows_unknown": True,
    },
}  # fmt: skip


def failed_rules(name: str, candidates: dict[str, dict[str, float]]) -> list[str]:
    """The hard rules that a candidate breaks."""
    result, failed = candidates[name], []
    if result["auc"] < candidates["v1"]["auc"] + AT_LEAST_ABOVE_V1:
        failed.append("H1 (not better than v1)")
    if result["calibration_error"] > MOST_CALIBRATION_ERROR:
        failed.append(f"H2 (calibration error {result['calibration_error']:.3f})")
    if not ABOUT[name]["has_reason"]:
        failed.append("H3 (no reason in one sentence)")
    if not ABOUT[name]["knows_unknown"]:
        failed.append("H4 (no orders count as perfect)")
    return failed


def choose(candidates: dict[str, dict[str, float]]) -> str | None:
    """The simplest one that keeps all rules and is at most 0.02 below the best of them. None: no score at all."""
    allowed = [name for name in ABOUT if not failed_rules(name, candidates)]
    if not allowed:
        return None
    best = max(candidates[name]["auc"] for name in allowed)
    near = [name for name in allowed if candidates[name]["auc"] >= best - NEARLY_AS_GOOD]
    return min(near, key=lambda name: (ABOUT[name]["packages"], count_lines(ABOUT[name]["files"])))


def text(result: dict[str, Any]) -> str:
    """The whole document."""
    candidates = result["candidates"]
    rows = []
    for name, about in ABOUT.items():
        one = candidates[name]
        rows.append(
            f"| {about['name']} | {one['auc']:.3f} | {one['auc_new_suppliers']:.3f} | {one['calibration_error']:.3f} | "
            f"{count_lines(about['files']) or 'about 40'} | {about['packages']} | {', '.join(failed_rules(name, candidates)) or 'none'} |"
        )
    chosen = choose(candidates)
    decision = "no score is shown" if chosen is None else ABOUT[chosen]["name"]
    asked = candidates["v1"]
    return f"""# ADR-014: how a supplier is scored

Status: accepted as a first choice, on **simulated** deliveries. Rules: [ADR-014-criteria.md](ADR-014-criteria.md), committed before anything was
measured. This file is written by `bench/adr014/write_adr.py`. Do not edit it by hand.

## Decision

**{decision}**, by the decision rule of the criteria.

## Results

{result["suppliers"]} invented suppliers, {result["shops"]} pharmacies, {result["months"]} months. Predicted were {asked["deliveries"]:,.0f} deliveries of
the last six months, of which {asked["share_bad"]:.0%} were bad. AUC: how often a bad delivery had a higher number than a good one; 0.5 is guessing.

| candidate | AUC | AUC, suppliers with few orders | calibration error | lines | more packages | hard rules broken |
| --- | --- | --- | --- | --- | --- | --- |
{chr(10).join(rows)}

## How to read this

- **v1 is nearly guessing.** A large supplier collects failures over the years until it has 0 points, however good it is.
- **All numbers are modest.** Whether one single delivery goes wrong is mostly chance; a supplier has only tendencies. A score says which of two suppliers
  is the better choice, not what will happen tomorrow. The screen therefore always shows the reason and the number of orders beside it.
- **With few orders, nobody can say much.** Only {asked["deliveries_new_suppliers"]} deliveries belong to such suppliers, so these numbers are rough. Our score
  stays near the average then and says "few orders" instead of pretending.
- The model learns from the same facts and finds nothing more in them. Its promises are also less honest: that is the calibration error.
- **Clarification.** The criteria did not say how our score becomes a probability. It gets the same kind of curve as v1, learned on the same months.

## What has to be done again

The world of this measurement is invented (`bench/adr014/simulate.py`). As soon as there are six months of real orders from ten pharmacies, the same
program has to run on them, and this decision has to be taken again.
"""


def main() -> None:
    """Write the document."""
    DOCUMENT.write_text(text(json.loads(RESULTS.read_text(encoding="utf-8"))), encoding="utf-8")
    print(f"Wrote {DOCUMENT}")


if __name__ == "__main__":
    main()
