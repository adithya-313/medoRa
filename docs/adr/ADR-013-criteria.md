# ADR-013 criteria: how counters and the cloud exchange their data

These rules were committed before anything was measured. They may not change afterwards.

## Question

Counters sell for hours without internet. Afterwards every bill must be in the cloud exactly once, and every copy must show the same stock.
Do we build that ourselves, or does a ready-made product do it better?

## Candidates

1. **outbox**: our own. Every counter numbers its events 1, 2, 3, ... and sends them until the cloud confirms them.
2. **electric**: the Electric sync service brings changes from PostgreSQL to the counters. It does not send anything back, so our own outbox sends.
3. **powersync**: the PowerSync service brings changes, and its library keeps the queue of local writes. Our own backend stores them.
4. **crsqlite**: an extension that lets SQLite databases exchange changes directly. Every node, also the one of the cloud, is SQLite.

## The chaos suite

The same for all: three counters and one cloud. A proxy between them drops, delays, repeats and swaps messages, and cuts whole counters off.
Every operation is a small sale: one bill with a number, one to three lines, and the stock that leaves. After the last operation the network is
healed and everybody gets up to two minutes.

- 10,000 operations with a fixed random seed. The smaller run in CI uses 600.
- Every candidate gets an adapter with three functions: `sell`, `exchange` and `read everything`. The adapter may contain only what its product
  leaves to the programmer. Its lines of code count as effort.

## Hard rules (failing one disqualifies)

- **H1** no bill is lost: every bill that a counter has confirmed is in the cloud.
- **H2** no bill is there twice.
- **H3** all copies agree: the hash over all stock and all money is the same on every counter and in the cloud.
- **H4** the cloud can check a bill before it is stored (signature of the seller, legal registers). A product that writes past our checks fails.
- **H5** the licence allows a paid product with closed parts, without a fee per counter.
- **H6** it runs on Windows on a computer with 4 GB, inside our Rust program or beside it with at most 100 MB of memory.

## Measured

- M1 lines of code that we have to write and keep, without tests.
- M2 programs that have to run on the server besides PostgreSQL and our API.
- M3 memory of the part on the counter, in MB.
- M4 seconds until all copies agree after the network is healed.

M3 and M4 count only from the owner's laptop for our own candidate. For the comparison between the candidates, one run on one CI machine is enough,
because only the order matters.

## Decision rule

Our outbox stays if it passes H1 to H6. (The phase says so: it is already part of the counter, and a second way to store bills would be a second
way to make mistakes.) If it fails one, take the candidate that passes all with the fewest programs (M2), then the fewest lines (M1).

If a candidate cannot be started in CI, that is written down with the exact reason, and it is judged only by its documentation.
