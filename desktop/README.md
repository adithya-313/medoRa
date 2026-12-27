# Desktop: the counter app

Sells without internet on an old Windows computer. **Everything except the screens is ready.** The owner designs the screens; until then
`ui/index.html` is a placeholder.

```
screens (not built yet)
   | show session.state, call its functions
src/counter/session.ts     one sale step by step: scan, calculate, pay, print
   |                 \
src/counter/sale.ts   src/shell.ts ---- Tauri ----> src-tauri/src/main.rs (window, commands)
   | batches, rules, prices                                |
src/billing, src/compliance                          core/ (Rust): database, encryption, backup, printer
```

| folder | what it does |
| --- | --- |
| `src/billing` | prices, tax, choice of the batch |
| `src/compliance` | legal rules, codes on packs |
| `src/counter` | a whole sale, the receipt, the customer screen |
| `src/hardware` | barcode scanners, the language of receipt printers |
| `src/identity` | who may work here while the internet is gone |
| `core` | everything that touches the disk, the printer or a secret; tested without a window |
| `src-tauri` | the thin shell with the window |

## Who decides what

- **TypeScript decides**: what may be sold, for how much, from which batch. The same as the cloud, compared through shared cases (ADR-011).
- **Rust does not trust it**: a bill with a wrong sum, a blocked rule, too many units, an expired or recalled batch, or without a needed
  prescription is refused (`core/src/bill.rs`, `store.rs`).

## Commands

```
npm run test:ts                                   the logic
cd desktop && cargo test                          the core
cd desktop && cargo build --release               the app; on Windows (on Linux it needs libwebkit2gtk-4.1-dev)
desktop/target/release/measure                    speed of the core; only numbers from the owner's laptop count
```

After a change of a rule or price, write the shared files again, in this order:

```
uv run python -m tools.compliance.write_shared_cases
uv run python -m tools.counter.write_counter_cases       needs PostgreSQL, see tools/testing/postgres.py
node desktop/tools/write_counter_bills.ts
```

## For whoever builds the screens

- Create one `CounterSession(core, seller, draw)` with `core` from `src/shell.ts`. Show `session.state`; never calculate in a screen.
- Give every key to a `ScanDetector`. If `press` returns a text, call `session.scan(text)`; if that returns a text, put it into the search box.
- While `isScanning` is true, keep the characters out of the search box.
- The recovery code from `setup.setUp` is shown once. Make sure that the owner writes it down.
- The customer screen shows only what `forCustomerScreen` returns.
- `State.prepared.lines[].decisions` hold reason, remedy and paragraph of every legal rule. Show those with `block` first, then `warn`.

## Decisions

- **Patients' data is encrypted**, everything else is not. The key is locked by Windows, and by a recovery code on the owner's paper.
- **Every counter has a letter** in its bill numbers, such as K1**A**/2627/000001. So two counters without internet never give out the same number.
- **The bill always names every medicine**, because the law wants it (Drugs Rules 1945, rule 65(4)(3)(i)). Customers who want discretion get an
  additional payment slip without products.
- **No sale on account without internet**: only the cloud knows the customer's limit.
- The clock may not go back behind the last bill.

## Not there yet

- Screens, animations and the tests of them in a browser. They come with the owner's design.
- Fetching the data file and sending bills to the cloud (Phase 8). Until then a counter gets its file once, when it is set up, and
  `load` refuses a new file as soon as there are bills.
- Registers of the sales made offline are printed by the cloud, after the bills have been sent.
- Offline, only the pharmacist on duty can sell prescription medicines at their own login. An approval from another login needs the cloud.
- Malayalam on receipts: printers have no such letters. `rasterImage` prints pictures, and the screen has to draw them.
- Tried with pretended devices only: two real scanners, two real printers and three cashiers are part of the phase's exit gate.
- The icon is a placeholder.
