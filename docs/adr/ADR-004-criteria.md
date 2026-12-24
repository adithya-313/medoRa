# ADR-004 criteria: how current stock is read

These rules were committed before anything was measured. They may not change afterwards.

## Question

Stock is stored as a ledger: one row per movement, never edited. "How many strips are on the shelf?" is
therefore a sum. Which way of getting that sum should medoRa use?

## Candidates

1. **derived**: a plain view that adds up the ledger every time it is asked.
2. **materialised**: a balance table. A database trigger updates it in the same transaction as each movement.
3. **snapshot**: a saved balance per batch up to some movement, plus the sum of the movements after it.

## Data

- 1,000,000 and 10,000,000 movements, made by the harness with a fixed seed.
- One "big shop" owns 10% of all rows. At 10M rows that is 1,000,000 movements, roughly five years of a busy
  store (about 550 lines a day). The rest is spread over 45 other shops.
- Every shop stocks 4,000 batches. Row-Level Security is on, and every read uses the low-privilege app role.
- For the snapshot candidate, the snapshot is taken when 99% of the rows are loaded.

## Hard rules (failing one disqualifies)

- **H1 correct:** after 8 connections have written movements at the same time, the candidate's stock equals an
  independent sum over the ledger, for every batch.
- **H2 fast at the counter:** reading one product's stock in the big shop has p95 of at most 10 ms at 10M rows.
  A barcode scan must feel instant, and this read is only one part of it.
- **H3 fast stock list:** reading the whole stock list of the big shop has p95 of at most 200 ms at 10M rows.
- **H4 fast writes:** 8 connections together reach at least 500 movements per second at 10M rows. A busy store
  makes about 600 lines a day, so this leaves room for thousands of stores and for offline tills catching up.

## Measured

- M1 one-product read, p50 and p95 of 200 reads (ms).
- M2 whole-list read, p50 and p95 of 20 reads (ms).
- M3 write throughput with 8 connections for 10 seconds (movements per second), one movement per transaction.
- M4 time to rebuild the read model from the ledger alone (s). The derived view needs no rebuild: 0.

## Decision rule

Among the candidates that pass H1 to H4 at 10M rows, take the one with the fewest moving parts:
derived, then materialised, then snapshot. If none passes, stop and report; do not relax a rule.
