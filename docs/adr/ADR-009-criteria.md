# ADR-009 criteria: how the legal rules are evaluated

These rules were committed before anything was measured. They may not change afterwards.

## Question

At every sale medoRa must decide: block, warn or allow, and say why, with the paragraph of the law. The rules are data (one row per
rule, with a first and a last day). Which program reads that data and decides?

## Candidates

1. **table**: our own evaluator. A rule is a row with two lists of simple conditions: whom it concerns, and when it is broken.
2. **zen**: zen-engine 2.1.8 (GoRules), a library for decision tables, with versions for Python and Node.
3. **opa**: Open Policy Agent 1.4.2, a separate program that evaluates policies in its own language (Rego), asked through HTTP.

All three get the same rules and the same facts, and answer with the same list: rule, outcome, reason, citation.

## Hard rules (failing one disqualifies)

- **H1 right:** for 2,000 generated carts, every answer equals that of a separate, deliberately simple reference in the benchmark.
- **H2 explains itself:** the answer names every rule that was looked at, also those that allowed the sale, with its citation.
- **H3 updates without release:** a new or ended rule works after changing data only, without a new program version or a restart.
- **H4 same at the counter:** the same rule data can be evaluated without internet on the counter computer (Windows, 4 GB memory),
  without a second program running next to medoRa.
- **H5 wrong rules are refused:** a rule that names an unknown fact is refused when it is loaded, not ignored during a sale.

## Measured

- M1 p95 for a cart with 20 lines, in milliseconds. Budget: below 5 ms.
- M2 what has to be installed in addition: packages and megabytes.

M1 only counts from the owner's laptop. A run elsewhere can prove the hard rules, but not speed.

## Decision rule

Among the candidates that pass H1 to H5 and the budget of M1, take the one with the smallest M2, because every installed part has to
be kept safe and up to date on every counter. Until the laptop has been measured, medoRa uses the first candidate in the list that
passes H1 to H5.
