# ADR-014: how a supplier is scored

Status: accepted as a first choice, on **simulated** deliveries. Rules: [ADR-014-criteria.md](ADR-014-criteria.md), committed before anything was
measured. This file is written by `bench/adr014/write_adr.py`. Do not edit it by hand.

## Decision

**our score with shrinkage**, by the decision rule of the criteria.

## Results

60 invented suppliers, 40 pharmacies, 24 months. Predicted were 2,922 deliveries of
the last six months, of which 24% were bad. AUC: how often a bad delivery had a higher number than a good one; 0.5 is guessing.

| candidate | AUC | AUC, suppliers with few orders | calibration error | lines | more packages | hard rules broken |
| --- | --- | --- | --- | --- | --- | --- |
| v1: 100 minus 15 per failure | 0.529 | 0.450 | 0.038 | about 40 | 0 | H1 (not better than v1), H4 (no orders count as perfect) |
| our score with shrinkage | 0.630 | 0.548 | 0.039 | 133 | 0 | none |
| gradient-boosted model | 0.630 | 0.494 | 0.066 | 237 | 4 | H2 (calibration error 0.066), H3 (no reason in one sentence) |

## How to read this

- **v1 is nearly guessing.** A large supplier collects failures over the years until it has 0 points, however good it is.
- **All numbers are modest.** Whether one single delivery goes wrong is mostly chance; a supplier has only tendencies. A score says which of two suppliers
  is the better choice, not what will happen tomorrow. The screen therefore always shows the reason and the number of orders beside it.
- **With few orders, nobody can say much.** Only 135 deliveries belong to such suppliers, so these numbers are rough. Our score
  stays near the average then and says "few orders" instead of pretending.
- The model learns from the same facts and finds nothing more in them. Its promises are also less honest: that is the calibration error.
- **Clarification.** The criteria did not say how our score becomes a probability. It gets the same kind of curve as v1, learned on the same months.

## What has to be done again

The world of this measurement is invented (`bench/adr014/simulate.py`). As soon as there are six months of real orders from ten pharmacies, the same
program has to run on them, and this decision has to be taken again.
