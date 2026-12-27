# ADR-011: how counter and cloud decide the same

Status: accepted, memory and speed still to be confirmed on the laptop.
Rules: [ADR-011-criteria.md](ADR-011-criteria.md), committed before the comparison.
This file is written by `bench/write_counter_adrs.py` from `bench/adr011/results/`. Do not edit it by hand.

## Decision

**typescript**: the rules exist twice, in Python for the cloud and in TypeScript for the counter. Files of shared cases keep them equal.

## Results

| rule | result | limit |
| --- | --- | --- |
| H1 same answers | yes | every shared case |
| H2 memory of the idle app | not measured MB | below 200 MB |
| H3 a bill of 20 lines, p95 | not measured ms | below 50 ms |
| H4 a difference is noticed | yes | required checks lint, unit and integration |

**Memory and speed only count from the owner's laptop** and are missing.

## How the two stay equal

Python writes the cases, TypeScript has to give the same answers:

| part | cases | file |
|---|---|---|
| prices and taxes | 200 golden bills, 1,000 random carts | `golden_bills.json`, `random_carts.json` |
| legal rules, pack codes | 1,500 sales, 1,500 codes | `compliance_cases.json` |
| whole sales, from cart to bill | 400, sold through the cloud's real database functions | `counter_cases.json` |

If only Python changes, a Python test says that the file is old. If only TypeScript changes, `npm run test:ts` finds the difference. Both are
required on `main`. The finished bills go on into the tests of the Rust core (`counter_bills.json`), so one chain covers all three languages.

## Why not the others

They were not built, as the criteria say. **rust** would mean writing all rules a third time. **python_sidecar** would never need a second
version, but it is a second program with its own memory on a computer with 4 GB, and it has to be started, watched and updated.

## Limits

- Equal on the shared cases does not mean equal always. Every bug that is found later becomes a new case.
- The core in Rust checks each bill once more (`desktop/core/src/bill.rs`), but only sums, stock and what must never be sold.
