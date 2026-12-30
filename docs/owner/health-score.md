# The Shop Health Score

Rules: [health-score-criteria.md](health-score-criteria.md), committed before anything was measured. This file is written by `bench/health_score/write_doc.py`. Do not edit
it by hand.

## Decision

**learned from the data: law 325, waste 375, stock 100, money 100.** Provisional: measured with **invented** shops.

## Results

300 invented shops, 18 months, 1,500 pairs of "score of this month" and "trouble of the next month" that the learned weights had never
seen. The numbers are rank correlations: -1 means that a higher score always goes with less trouble, 0 that the score says nothing.

| weights | law / waste / stock / money | expiry loss | inspection | leaving | average |
| --- | --- | --- | --- | --- | --- |
| equal | 225 / 225 / 225 / 225 | -0.578 | -0.176 | -0.193 | -0.316 |
| as first drawn | 250 / 225 / 225 / 200 | -0.590 | -0.181 | -0.195 | -0.322 |
| learned from the data | 325 / 375 / 100 / 100 | -0.702 | -0.201 | -0.172 | -0.358 |

## What this proves, and what not

- It proves that the calculation can find such a connection, and that these weights find it better than equal ones **in the invented shops**.
- It does not prove that a real shop with a higher score has less trouble. The invented shops contain what we believe about shops; if that is wrong, so are the weights.
- Inspection and leaving are predicted weakly. Most of both is chance, in the invented shops and probably in real ones.
- To do: measure again with 6 months of 10 real shops. Then change `points` in `cloud/owner/numbers.yaml`; a test says if both do not fit.

## How a point is made

| part | made from | no points at | all points at |
| --- | --- | --- | --- |
| law, 80% of it | prescription sales of 30 days that are complete | 0% | 100% |
| law, 20% of it | recalled batches that are still there after their time to go back | one | none |
| waste, 70% of it | purchase value of what expired in 90 days, compared with the sales | 3.0% | 0.0% |
| waste, 30% of it | value that will probably expire within 8 weeks, compared with the shelf | 10.0% | 0.0% |
| stock | evenings on which regular products were on the shelf | 85.0% | 98.0% |
| money | profit compared with the sales, both without GST | 5.0% | 16.0% |

In between it goes in a straight line. The limits are chosen by hand and not measured. The app shows for every piece the numbers it is made from; `tests/owner/test_owner_rules.py`
calculates 3,000 scores again from nothing but these.
