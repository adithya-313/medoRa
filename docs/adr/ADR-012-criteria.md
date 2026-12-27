# ADR-012 criteria: the UI framework of the counter app

These rules were committed before anything was measured. They may not change afterwards.

## Question

Which framework draws the counter's screens? The target is an old Windows computer with 4 GB of memory.

## Candidates

1. **react** 19 with react-dom
2. **svelte** 5
3. **solid** 1.9 (2.0 is brand-new; its libraries are not ready)

Each builds the same screen: a search box over 2,000 products that shows the first 50 hits, and a bill of 20 lines with plus, minus and a
total. No design, no other libraries. The same build tool (Vite) and settings.

## Hard rules (failing one disqualifies)

- **H1 same behaviour:** the same automatic test passes on all three.
- **H2 budget:** a keystroke in the search box is on the screen within 100 ms (p95), and adding a line within 50 ms.

## Measured

- M1 size of the finished files in KB, compressed with gzip. This does not depend on the computer.
- M2 time until the first screen, median of 20 starts.
- M3 memory of the page after 1,000 changes of the bill.

H2, M2 and M3 only count from the owner's laptop, in Edge, which has the same engine as the window of a Tauri app on Windows (WebView2). The
laptop has 16 GB, not 4: the numbers compare the candidates, and do not prove the budgets on a 4 GB computer.

## Decision rule

Among those that pass: the one with the smallest M3. If others are within 5 MB of it, M2 decides between them; within 20 ms of each other,
the first in the list wins, because more people know it and more finished parts exist. Until the laptop has been measured, nothing is
decided, and no screen is built with any of them.
