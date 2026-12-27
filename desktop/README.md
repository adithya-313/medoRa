# Desktop: the counter app

Sells without internet on an old Windows computer. The screens follow the owner's design.

```
app/ (React)               what people see
   | Desk, Office: which step, who is here
src/counter/session.ts     one sale step by step: scan, calculate, pay, print
   |                 \
src/counter/sale.ts   src/shell.ts ---- Tauri ----> src-tauri/src/main.rs (window, commands)
   | batches, rules, prices                                |
src/billing, src/compliance                          core/ (Rust): database, encryption, backup, printer
```

| folder | what it does |
| --- | --- |
| `app` | the screens; `office.ts` knows who works here, `world.ts` is everything outside the screens |
| `app/billing` | the billing screen: `desk.ts` decides what happens, `stage.ts` moves the parts, the `.tsx` files draw |
| `app/logic` | small decisions without a screen: the typed line, similar names, prescription texts, questions |
| `app/demo` | a pretended shop and cloud for the browser tests; never part of the real app |
| `e2e` | whole customers in a real browser |
| `src/billing` | prices, tax, choice of the batch |
| `src/compliance` | legal rules, codes on packs |
| `src/counter` | a whole sale, the receipt, the customer screen |
| `src/hardware` | barcode scanners, the language of receipt printers |
| `src/identity` | who may work here while the internet is gone |
| `src/cloud` | signing in, and all requests to the cloud |
| `src/sync` | when bills are sent and changes are fetched |
| `chaos` | three counters on lines that fail all the time (`python -m tools.chaos.run`) |
| `core` | everything that touches the disk, the printer or a secret; tested without a window |
| `src-tauri` | the thin shell with the window |

## Who decides what

- **TypeScript decides**: what may be sold, for how much, from which batch. The same as the cloud, compared through shared cases (ADR-011).
- **Rust does not trust it**: a bill with a wrong sum, a blocked rule, too many units, an expired or recalled batch, or without a needed
  prescription is refused (`core/src/bill.rs`, `store.rs`).

## Without internet

```
a bill is stored --> an event with number 1, 2, 3 ... in the same moment (core/src/sync.rs)
                     |                                     |
          shop's main computer (lan.rs)        cloud (cloud/sync), as soon as it can be reached
                     |                                     |
          the other counters know what is left        stock, prices, laws and recalls come back
```

The rules for copies that differ are in `docs/sync/conflict-rules.md`. Read `src/sync/worker.ts` first, then `core/src/sync.rs`.

## Commands

```
npm run demo                                      all screens with invented data, on http://localhost:4173 (?setup, ?cashier, ?offline)
npm run test:ts                                   the logic
npm run test:screens                              the screens in Chrome, on Windows in Edge
npm run build:screens                             needed before every cargo command: Rust puts the screens into the program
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

## Rules for the screens

- A screen never calculates. Amounts, taxes, batches and legal decisions come from `CounterSession` or the cloud.
- What happens is decided in a class or function without drawing (`desk.ts`, `logic/`), so that it can be tested with every key in milliseconds.
- `State.prepared` can still belong to the cart before the last key. Wait for `session.ready()` before anything is decided with it.
- The page has no access to the internet. Every request goes through Rust, which only knows the shop's own server (`core/src/cloud.rs`).
- Colours at the edge mean the same everywhere: amber = look at this, red = the law forbids it, green = stored.
- Everything works with the keyboard: Enter = black button, Backspace in an empty line = back, 1 to 9 = answers.
- The customer screen shows only what `forCustomerScreen` returns.

## Decisions

- **Patients' data is encrypted**, everything else is not. The key is locked by Windows, and by a recovery code on the owner's paper.
- **Every counter has a letter** in its bill numbers, such as K1**A**/2627/000001. So two counters without internet never give out the same number.
- **The bill always names every medicine**, because the law wants it (Drugs Rules 1945, rule 65(4)(3)(i)). Customers who want discretion get an
  additional payment slip without products.
- **No sale on account without internet**: only the cloud knows the customer's limit.
- The clock may not go back behind the last bill.

- **Similar names** (`app/logic/lookalike.ts`): asked when at most 30% of the letters differ and the ingredients differ. It is a simple rule, not a
  list of known mix-ups, and finds nothing if the first letters or the ingredients are unknown.
- **The password is typed in the normal browser**, never in the app. The app gets a short code back (OAuth with PKCE, bound to this computer's key).

## Not there yet

- Changing a customer's name or phone at the counter: the core and the cloud can do it, also without internet, but no screen asks for it yet.
- A counter that comes back from a backup must reach the cloud once before it sells. Bills that were made after the backup, and that neither the
  cloud nor the shop's main computer had, are lost; the printed copies are the only ones.
- The shop's main computer is found by typing its address. Windows asks once whether medoRa may be reached from the network; the answer must be yes.
- Udhaar and bills to a business: only the cloud knows limit and GST details, so they cannot be made at the counter yet.
- Offline, only the pharmacist on duty can sell prescription medicines at their own login. An approval from another login needs the cloud.
- "Inform the Drugs Inspector" can be recorded only while the recall is open on the screen. After the return the batch leaves the list.
- Malayalam on receipts: printers have no such letters. `rasterImage` prints pictures, and the screen has to draw them.
- The browser tests use the engine of the app's window, but not the window itself. Printing on A4 paper, the second window and signing in through the
  browser were never tried on a real counter computer.
- Tried with pretended devices only: two real scanners, two real printers and three cashiers are part of the phase's exit gate.
- The icon is a placeholder.
