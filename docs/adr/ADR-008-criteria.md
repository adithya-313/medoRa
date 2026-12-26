# ADR-008 criteria: how to prevent selling more than there is

These rules were committed before anything was measured. They may not change afterwards.

## Question

Two cashiers sell the last strip at the same moment. Each program looks, sees one strip, and sells it. How does medoRa prevent
that, also with many counters at once?

## Candidates

1. **row_lock**: one guard row per product and shop. A sale locks it, then looks at the stock, then sells. Others wait.
2. **version**: every product and shop has a version number. A sale reads stock and version without waiting and, at the end,
   raises the version only if it is still the same. If not, it starts again (at most 50 times).
3. **reservation**: a table holds how many units are free. A sale first takes its units with one conditional UPDATE and commits;
   a second transaction writes the bill and turns the reservation into a sale. An aborted sale gives the units back.

All candidates write the same rows into the real stock ledger with its audit chain.

## The race

50 cashiers start together and each wants 1 unit of the same product; 10 units are left. Right is: exactly 10 sales, 40 refusals,
stock 0. This is repeated in fresh shops.

- Exit gate: 1,000 races with the winner without a single oversell (test in CI, not a speed measurement).
- Mixed baskets: 50 cashiers, each with three of five products in random order, to provoke deadlocks.

## Hard rules (failing one disqualifies)

- **H1** no oversell: never more units sold than there were.
- **H2** no needless refusal: all 10 units are sold.
- **H3** no deadlock and no other database error in 200 races and 50 mixed races.
- **H4** nothing left behind: after a crash in the middle (the connection is cut), the units can be sold again at once, without a
  cleaning job.

## Measured

- M1 p95 of one sale in the race, from the start to the answer, in milliseconds.
- M2 sales per second when 8 cashiers sell different products for 10 seconds.

M1 and M2 only count from the owner's laptop. A run elsewhere can prove the hard rules, but not speed.

## Decision rule

Among the candidates that pass H1 to H4, take the lowest M1. If another one is within 20%, take the one that comes first in the
list above, because it is simpler.

Until the laptop has been measured, medoRa uses the first candidate in the list that passes H1 to H4. All sales go through one
function (`lock_stock`), so another winner changes one place.
