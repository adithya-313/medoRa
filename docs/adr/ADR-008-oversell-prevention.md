# ADR-008: preventing sales of more than there is

Status: accepted, speed still to be confirmed on the laptop.
Rules: [ADR-008-criteria.md](ADR-008-criteria.md), committed before the first run.
This file is written by `bench/adr008/write_adr.py` from `bench/adr008/results/`. Do not edit it by hand.

## Decision

**row_lock**: a sale first locks one row per product and shop (table `stock_guards`), then looks at the stock, then sells. Other
sales of the same product wait until it has finished.

## Results: 50 cashiers, 10 units left

| candidate | races | units sold (right: 10 per race) | errors | fails | p95 (ms) | sales per second |
| --- | --- | --- | --- | --- | --- | --- |
| row_lock | 200 | 2000 | none | - | not measured | not measured |
| version | 200 | 2000 | none | - | not measured | not measured |
| reservation | 200 | 2000 | none | H4 | not measured | not measured |

**The speed is not measured yet**, because it only counts from the owner's laptop. Until then the first candidate that passes all hard rules is used. Command: `uv run python -m bench.adr008.run_benchmark --machine laptop`.

## Why

- All three sell exactly 10 units in every race. None sells too much.
- **reservation fails H4.** After a crash between its two transactions the units stay reserved, and somebody has to clean up.
  In a shop, the last strip would lie on the shelf and the program would say that it is sold out.
- **version** also passes. It repeats the whole sale when somebody else was faster, so the program must be written in a way that
  every step can run again. The row lock needs no repetition.
- The lock costs little here, because all sales of one pharmacy already wait for each other for a moment at the audit chain
  (ADR-005: one chain per pharmacy).

## Limits

- This protects sales made through the cloud. Counters without internet cannot ask for a lock; how they share stock is
  decided in Phase 8.
- `POST /stock-movements` from Phase 2 still records a sale without a bill and without this lock, as designed there: it stores
  what has already happened. Counters must sell through `POST /shops/{shop_id}/bills`.
