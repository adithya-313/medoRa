# ADR-011 criteria: how counter and cloud decide the same

These rules were committed before the comparison. They may not change afterwards.

## Question

Prices, taxes, choice of the batch, legal rules and pack codes exist in Python for the cloud. The counter needs them without internet, on a
Windows computer with 4 GB of memory. How do both stay equal?

## What is already there

Phases 5 and 6 needed these rules at the counter and wrote them in TypeScript, compared with Python through files of cases. So this is
not an open race: the first candidate exists and the others do not. That is part of the decision rule below, and said openly here.

## Candidates, in this order

1. **typescript**: the rules once more in TypeScript, inside the screen's own program.
2. **rust**: the rules once more in Rust, inside the core of the app.
3. **python_sidecar**: the cloud's Python itself, packed as a second program that runs next to the app.

## Hard rules (failing one disqualifies)

- **H1 same answers:** every shared case gives the same result: 200 golden bills, 1,000 random carts, 1,500 sales against the legal rules, 1,500
  pack codes, and whole sales from cart to finished bill.
- **H2 memory:** the app with it stays below 200 MB when idle, on the owner's laptop.
- **H3 speed:** deciding and pricing a bill of 20 lines takes less than 50 ms (p95) on the owner's laptop. That leaves two thirds of the
  150 ms from scan to line for scanner, database and screen.
- **H4 a difference is noticed:** if one side is changed alone, a required check on `main` turns red.

## Decision rule

The candidates are tried in the order above. The first one that passes is taken; later ones are not built. Reason: whoever comes later
costs a rewrite or a second program and must be needed, not just nice. H2 and H3 only count from the laptop; until then the decision is
preliminary.
