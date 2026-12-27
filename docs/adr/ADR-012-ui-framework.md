# ADR-012: the UI framework of the counter app

Status: open, waits for the laptop. Rules: [ADR-012-criteria.md](ADR-012-criteria.md), committed before anything was measured.
This file is written by `bench/write_counter_adrs.py` from `bench/adr012/results/`. Do not edit it by hand.

## Decision

**Not decided yet.** Time and memory only count from the owner's laptop. No screen is built before that.

## Results

| candidate | same behaviour | size (KB, gzip) | keystroke p95 (ms) | add a line p95 (ms) | first screen (ms) | memory (MB) |
| --- | --- | --- | --- | --- | --- | --- |
| react | yes | 66.5 | not measured | not measured | not measured | not measured |
| svelte | yes | 15.9 | not measured | not measured | not measured | not measured |
| solid | yes | 5.5 | not measured | not measured | not measured | not measured |



## Limits

- The laptop has 16 GB of memory. The numbers compare the candidates; the budgets have to be checked again on a computer with 4 GB.
- The test screen has no design and no animations. A heavy design can cost more than any difference between these three.
- Whatever is chosen, the screens only draw. All steps of a sale are in `desktop/src/counter/session.ts`, which knows no framework.
