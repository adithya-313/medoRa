# ADR-012: the UI framework of the counter app

Status: accepted. Rules: [ADR-012-criteria.md](ADR-012-criteria.md), committed before anything was measured.
This file is written by `bench/write_counter_adrs.py` from `bench/adr012/results/`. Do not edit it by hand.

## Decision

**react**, by the decision rule of the criteria.

## Results

| candidate | same behaviour | size (KB, gzip) | keystroke p95 (ms) | add a line p95 (ms) | first screen (ms) | memory (MB) |
| --- | --- | --- | --- | --- | --- | --- |
| react | yes | 66.5 | 8.3 | 7.6 | 80.9 | 3.2 |
| svelte | yes | 15.9 | 7.7 | 7.4 | 63.7 | 2.6 |
| solid | yes | 5.5 | 8.1 | 7.3 | 63.7 | 2.4 |

Measured on the owner's laptop: machine: laptop, processor: AMD Ryzen 7 7445HS w/ Radeon 740M Graphics     , system: win32 10.0.26300, browser: 159.0.4402.78.

## Limits

- The laptop has 16 GB of memory. The numbers compare the candidates; the budgets have to be checked again on a computer with 4 GB.
- The test screen has no design and no animations. A heavy design can cost more than any difference between these three.
- Whatever is chosen, the screens only draw. All steps of a sale are in `desktop/src/counter/session.ts`, which knows no framework.
