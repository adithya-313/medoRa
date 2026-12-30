# medoRa: project rules

One page. The session prompt's hard rules stay above this file.

## Purpose
Software for Kerala medical stores: a counter app that also works without internet, an owner app, and an admin app for
medoRa's staff. Built in 26 phases (`docs/plan/phase-map.yaml`). Phases 0 to 9 are built. Open: the tests of Phase 7 with real
devices and cashiers, and Phase 9 with real invoices and a real Marg export. Nothing is live yet.

## Parts and data flow
```
desktop / owner / admin app -> cloud/ (FastAPI) -> PostgreSQL 17
             |                    |
          Keycloak (login)     append-only stock ledger + one audit chain per tenant
```
- `cloud/identity` who may do what, `cloud/stock` ledger, `cloud/audit` chain, `cloud/database/migrations` all tables.
- `desktop/`, `owner/`, `admin/` TypeScript. The counter's screens are in `desktop/app` (React, ADR-012), from the owner's design.
- `desktop/core` + `desktop/src-tauri` Rust: the counter's database, encryption, backup and printing. `cloud/counter` makes its data file.
- `data/synthetic` made-up stores with a fixed seed. `data/master` official medicine lists, with the source of every row.
  `cloud/catalogue` reads product names and pack codes.
- `cloud/billing` prices, tax, bills, returns and customer credit; `desktop/src/billing` the same sums for the counter.
- `cloud/compliance` legal rules, approvals, registers; `cloud/recalls` alerts and frozen batches; `desktop/src/compliance` the same
  rules for the counter.
- `cloud/sync` + `desktop/core/src/sync.rs`, `lan.rs` + `desktop/src/sync`: selling without internet and becoming one again. What happens when
  copies differ is written in `docs/sync/conflict-rules.md`.
- `cloud/purchasing` orders, deliveries, claims and supplier scores; `cloud/stock/counts.py` counting; `cloud/importing` files; `cloud/reports` sales
  and GST. Decisions: `docs/purchasing/README.md`. The counter's screens for it share `desktop/app/parts/WorkScreen.tsx`.
- `tools/trial` a complete medoRa on one computer with an invented shop. `tools/chaos` + `desktop/chaos` three counters on bad lines, and a judge.
- `showcase/` one live proof page per phase. `bench/` + `docs/adr/` decisions.

## Commands
```
uv sync --frozen && npm ci
uv run ruff check . && uv run ruff format --check . && uv run mypy
npm run typecheck && npm run lint && npm run test:ts
npm run demo          # the counter's screens with invented data; npm run test:screens tests them
# The real app on Windows: the job "real-app" (.github/workflows/counter.yml) signs in, sells, prints and opens every screen by itself.
uv run pytest -p no:cacheprovider -m unit            # seconds
uv run pytest -p no:cacheprovider -m integration     # needs Docker, or MEDORA_TEST_POSTGRES_URL (not for Keycloak)
npm run build:screens && cd desktop && cargo clippy --all-targets && cargo test   # the counter's core
uv run --group mutation python -m tools.ci.mutation_gate   # Linux only
uv run python -m showcase run --phase 9
cd desktop && cargo build --release -p medora-core --bin drive   # needed by the next line and by tests/integration/test_chaos.py
uv run python -m tools.chaos.run                     # 600 operations; --operations 10000 is the exit gate
uv run python -m tools.trial.server                  # to try the counter app
```
Required on `main`: lint, unit, integration, gitleaks, test-change-gate. The nightly workflow runs mutation tests and showcases.

## Must never break
1. One pharmacy never sees another one's rows, through the API or with SQL.
2. The stock ledger and the audit log only grow. A mistake gets a correcting row.
3. Every change of stock, staff or support access has its audit entry in the same transaction.
4. Permissions live in `role_permissions`. Every route names its action with `Allow(...)`. The hand-written matrix in
   `tests/support/permission_matrix.py` changes only on purpose, together with a migration.
5. The API connects only with a login of the role `medora_app`, never as superuser.
6. Money is whole paise. Times have a time zone. Tables of the cloud are created only by migrations, those of
   the counter only by `desktop/core/src/schema.sql`.
7. Bill numbers have no gaps, and a repeated request or event never makes a second bill. Nothing is sold that is not there, with one exception:
   a pack in the seller's hand is sold by a counter although the stock says zero. Then the stock is negative and the pharmacist gets a task.
   Expired, recalled and banned medicines are never sold.
8. No real shop uses billing before a pharmacist or accountant has checked `docs/billing/bills-to-check.md`. The owner decided
   on 27 December 2026 to merge Phase 5 without that check, because no shop uses medoRa yet.
9. Safety warnings about medicines are shown; the pharmacist decides (owner's ruling). They never lock the checkout. Only what the law
   forbids is blocked: rules with `outcome: block` in `compliance_rules.yaml`, each with its paragraph, and batches frozen by a recall.
10. Every sale of a prescription medicine stands in its register, in the same transaction as the bill. Serial numbers have no gaps.
11. Python and TypeScript decide the same. After a change of a rule or price, write the shared cases again (`desktop/README.md`).
12. What a counter has done without internet is never refused by the cloud and never lost: it is stored, or kept whole as a parked event, and
    what is wrong with it becomes a task. Events are numbered per counter without gaps.
13. At the counter, patients' data is stored only encrypted, and a finished bill is never changed or deleted.

## Budgets
- Stock at 10 million rows: one product 10 ms, whole list 200 ms, 500 writes/s (ADR-004).
- Finding a medicine by its printed name: p95 50 ms (ADR-007).
- Counter, on a computer with 4 GB: start 4 s, search after a keystroke 100 ms with 100,000 products, scan to line 150 ms, bill saved and
  printed 1.5 s, idle memory 200 MB. Not proved yet: no such computer was measured.
- Mutation score at least 80% (ADR-003). No new survivors compared with the baseline.
- After the internet comes back: 95 of 100 waiting bills in the cloud within 10 s, with 100 bills per counter. Kept on the owner's laptop on
  30 December 2026: 5.2 to 6.2 s (`docs/sync/measured-on-windows.md`). Not measured with separate computers.
- Speed numbers come only from the owner's laptop.

## Frozen
- Merged migrations: write a new one instead. Committed ADR criteria. Files called golden. `docs/phase0`. v1 (repo prv3).

## Medicine data
- Every rule and every list row names its document. No document, no row. Never guess a legal rule.
- `data/master/curated/licences.yaml` decides what may be loaded. This repository is public: data whose licence limits
  sharing stays out of it, above all the list of medicine brands.
- After changing a curated file, build the snapshot again and `dvc add` it (`data/README.md`).

## Habits
- Every framework choice gets an ADR: rules committed first, then measured, then the document is generated from the results.
- Branches: `feature/p<phase>-<work>`. Commits: `feat:`, `fix:`, `test:`, `docs:`, `bench:`, `ci:`, `refactor:`.
- Every test has exactly one tier marker. Python lines up to 110 characters.
- Generated files: `docs/database-schema.md`, ADR-004 to ADR-009, `docs/billing/bills-to-check.md`, `tests/fixtures/*`. Run their writer, do not edit them.

## The owner's computer
Windows, Ryzen 7 7445HS, RTX 4050 (6 GB), 16 GB RAM, Docker and WSL2. Internet often through a phone.

## Not confirmed
- The printed registers: no pharmacist and no Assistant Drugs Controller has seen them. Needed before the first real shop. When it has
  happened, write who, when and the answer into `docs/compliance/registers-reviewed.md`.
- The official text of Operation AMRITH. The rule for antibiotics rests on reports about it (`is_official_copy: false`).
- Where medoRa will be hosted in India, and with how much memory (Keycloak alone used about 720 MiB on the laptop).
- The format of Kerala council numbers and HPR IDs. They are stored as entered.
