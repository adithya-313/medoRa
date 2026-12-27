# ADR-009: how the legal rules are evaluated

Status: accepted.
Rules: [ADR-009-criteria.md](ADR-009-criteria.md), committed before the first run.
This file is written by `bench/adr009/write_adr.py` from `bench/adr009/results/`. Do not edit it by hand.

## Decision

**table**: our own evaluator, `cloud/compliance/rules.py`, and the same in TypeScript for the counter. The rules are rows of the table
`compliance_rules`.

## Results

| candidate | bills answered right | fails | p95 for 20 lines (ms) | to install |
| --- | --- | --- | --- | --- |
| table | 2000 of 2000 | - | 0.88 | 0 / 0 MB |
| zen | 2000 of 2000 | H5 | not measured | 1 / 26 MB |
| opa | 2000 of 2000 | H4, H5 | not measured | 1 / 46 MB |

Measured on the owner's laptop (machine: laptop, system: Windows-11-10.0.26300-SP0, processor: AMD64 Family 25 Model 124 Stepping 0, AuthenticAMD, python: 3.12.10). The budget is 5 ms. Candidates that already failed a hard rule are not timed: the decision rule does not look at their speed.

## Why

- All three can express our rules and answer every generated bill like the hand-written reference, with reason and paragraph.
- **zen fails H5.** A rule that names an unknown fact, for example because of a typing mistake, is loaded without complaint and then
  never applies. For a legal rule that is the worst case: it looks as if the sale were allowed.
- **opa fails H5** in the same way, and **H4**: it is a second program that would have to run next to medoRa on every counter.
- Both could be made safe with a checker in front of them. That checker would be about as long as our whole evaluator.
- Our own table needs nothing installed. The price: we have to keep two versions, Python and TypeScript, equal. A test compares them
  with 1,500 generated sales (`tests/fixtures/compliance_cases.json`).

## Limits

- The language of the table is small on purpose: comparisons joined by "and". "Or" needs a second rule, calculations need a new fact.
- H4 of zen was judged from its Node version reading one small table, not from a run on a counter computer.
- The reference (`bench/adr009/reference.py`) covers the rules of 27 December 2026. Later rules are covered by the rule matrix in
  `tests/support/rule_matrix.py`.
