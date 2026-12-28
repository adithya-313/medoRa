# ADR-013: how counters and the cloud exchange their data

Status: accepted. Rules: [ADR-013-criteria.md](ADR-013-criteria.md), committed before anything was measured.
This file is written by `bench/adr013/write_adr.py` from `bench/adr013/results/`. Do not edit it by hand.

## Decision

**our outbox**, by the decision rule of the criteria.

## Results

10,000 sales on three counters. The lines lose, double and delay messages and are cut again and again. All candidates ran on the same
machine of GitHub.

| candidate | hard rules broken | bills lost / too many | seconds until all copies agree | lines we have to keep | more programs on the server | licence |
| --- | --- | --- | --- | --- | --- | --- |
| our outbox | none | 0 / 0 | 105 | 804 | none | our own |
| Electric | none | 0 / 0 | 2 | 146 | Electric | Apache 2.0 |
| PowerSync | none | 0 / 0 | 58 | 145 | PowerSync service, its own database | service: FSL (not for a competing product), library: Apache 2.0 |
| cr-sqlite | H4 (a changed bill was believed) | 0 / 0 | 1 | 96 | a SQLite node beside PostgreSQL | MIT or Apache 2.0, last release January 2024 |

## Our own outbox needed three attempts

The criteria were never changed, but our program was. That has to be known when reading the table.

| attempt | seconds until all copies agree (120 are allowed) | what was wrong |
| --- | --- | --- |
| 1 | 162, **failed H3** | every sale held the lock of the pharmacy's audit log for its whole duration, so three counters waited in one line |
| 2 | 138, **failed H3** | after a broken line, a counter sent its hundred bills again while the first request still worked. Both took turns, bill by bill |
| 3 | 105, passed | a repeated request now waits for the first one, and stock is locked only for the end of a sale |

In none of the attempts was a bill lost or stored twice. Both causes would also have hurt a real shop after a long day without internet, so the
comparison was worth its price.

**The margin is small, and the others are faster.** Electric and PowerSync only carry finished rows. Our cloud checks every bill again on the way in:
who sold it, the registers, the recalls, the sums, the audit chain. The write API of the other candidates does none of that. The test is also far
harder than a shop: 10,000 bills wait at once, while the target of this phase is 100 per counter (95% within ten seconds).

## Hard rules that were not measured by the run

- **H5** (licence): read from the licence files. PowerSync's service may not be used for a competing product; ours is none.
- **H6** (4 GB computer): **open.** Our part on the counter is a few files inside the program that runs anyway, but its memory was not measured on such
  a computer. The same is true for the others. The services of Electric and PowerSync run on the server; there they needed 259 MB and 439 MB.
- **M3** (memory on the counter): not measured, for the same reason.

## What was compared

Electric `electricsql/electric` (image digest sha256:efb6fa43...), PowerSync `journeyapps/powersync-service` (sha256:4b6ea04c...), and cr-sqlite in its
last release. Its npm package could not be installed as described with Node 22 or newer, because its install script stops; the extension was
taken from the release file.

cr-sqlite is by far the fastest and still not possible for us: every copy believes every other copy. In the test, counter A changed a bill of
counter B, and the cloud took it over.

## What would change this decision

- A pharmacy with so many counters that 100 waiting bills per counter need more than ten seconds. Then Electric could carry the way down
  (catalogue, prices, stock), and our outbox would keep the way up.
- A licence or a price is no argument at the moment: all four are free for us.
