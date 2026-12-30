"""Write docs/owner/health-score.md from the measured numbers.

python -m bench.health_score.write_doc
"""

from __future__ import annotations

import json
from pathlib import Path
from statistics import mean
from typing import Any

from bench.health_score.run import OUTCOMES, RESULTS, choose
from cloud.owner.health import RULES

DOCUMENT = Path("docs/owner/health-score.md")
NAMES = {"equal": "equal", "drawn": "as first drawn", "fitted": "learned from the data"}


def text(result: dict[str, Any]) -> str:
    """The whole document."""
    rows = "\n".join(
        f"| {NAMES[name]} | {' / '.join(str(result['weights'][name][part]) for part in RULES['points'])} | "
        f"{' | '.join(f'{found[outcome]:.3f}' for outcome in OUTCOMES)} | {mean(found[outcome] for outcome in OUTCOMES):.3f} |"
        for name, found in result["candidates"].items()
    )
    chosen = choose(result["candidates"])
    points = result["weights"].get(chosen, {})
    shares, days = RULES["shares"], RULES["days"]
    decision = "no score is shown" if chosen is None else f"{NAMES[chosen]}: law {points['law']}, waste {points['waste']}, stock {points['stock']}, money {points['money']}"  # fmt: skip
    return f"""# The Shop Health Score

Rules: [health-score-criteria.md](health-score-criteria.md), committed before anything was measured. This file is written by `bench/health_score/write_doc.py`. Do not edit
it by hand.

## Decision

**{decision}.** Provisional: measured with **invented** shops.

## Results

{result["shops"]} invented shops, {result["months"]} months, {result["compared"]:,} pairs of "score of this month" and "trouble of the next month" that the learned weights had never
seen. The numbers are rank correlations: -1 means that a higher score always goes with less trouble, 0 that the score says nothing.

| weights | law / waste / stock / money | expiry loss | inspection | leaving | average |
| --- | --- | --- | --- | --- | --- |
{rows}

## What this proves, and what not

- It proves that the calculation can find such a connection, and that these weights find it better than equal ones **in the invented shops**.
- It does not prove that a real shop with a higher score has less trouble. The invented shops contain what we believe about shops; if that is wrong, so are the weights.
- Inspection and leaving are predicted weakly. Most of both is chance, in the invented shops and probably in real ones.
- To do: measure again with 6 months of 10 real shops. Then change `points` in `cloud/owner/numbers.yaml`; a test says if both do not fit.

## How a point is made

| part | made from | no points at | all points at |
| --- | --- | --- | --- |
| law, {shares["complete_sales"]}% of it | prescription sales of {days} days that are complete | 0% | 100% |
| law, {shares["recalls"]}% of it | recalled batches that are still there after their time to go back | one | none |
| waste, {shares["lost"]}% of it | purchase value of what expired in {RULES["waste_days"]} days, compared with the sales | {RULES["lost_percent_of_sales"]["from"]}% | {RULES["lost_percent_of_sales"]["to"]}% |
| waste, {shares["at_risk"]}% of it | value that will probably expire within 8 weeks, compared with the shelf | {RULES["risk_percent_of_shelf"]["from"]}% | {RULES["risk_percent_of_shelf"]["to"]}% |
| stock | evenings on which regular products were on the shelf | {RULES["in_stock_percent"]["from"]}% | {RULES["in_stock_percent"]["to"]}% |
| money | profit compared with the sales, both without GST | {RULES["margin_percent"]["from"]}% | {RULES["margin_percent"]["to"]}% |

In between it goes in a straight line. The limits are chosen by hand and not measured. The app shows for every piece the numbers it is made from; `tests/owner/test_owner_rules.py`
calculates 3,000 scores again from nothing but these.
"""


if __name__ == "__main__":
    DOCUMENT.write_text(text(json.loads(RESULTS.read_text(encoding="utf-8"))), encoding="utf-8", newline="\n")
    print(f"Wrote {DOCUMENT}")
