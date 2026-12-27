# medoRa: project rules

One page. The session prompt's hard rules stay above this file.

## Purpose
Software for Kerala medical stores: a counter app that also works without internet, an owner app, and an admin app for
medoRa's staff. Built in 26 phases (`docs/plan/phase-map.yaml`). Phases 0 to 5 are built; nothing
is live yet.

## Parts and data flow
```
desktop / owner / admin app -> cloud/ (FastAPI) -> PostgreSQL 17
             |                    |
          Keycloak (login)     append-only stock ledger + one audit chain per tenant
```
- `cloud/identity` who may do what, `cloud/stock` ledger, `cloud/audit` chain, `cloud/database/migrations` all tables.
- `desktop/`, `owner/`, `admin/` TypeScript. No UI framework before Phase 7 (ADR-011, ADR-012 decide it).
- `data/synthetic` made-up stores with a fixed seed. `data/master` official medicine lists, with the source of every row.
  `cloud/catalogue` reads product names and pack codes.
- `cloud/billing` prices, tax, bills, returns and customer credit; `desktop/src/billing` the same sums for the counter.
- `showcase/` one live proof page per phase. `bench/` + `docs/adr/` decisions.

## Commands
```
uv sync --frozen && npm ci
uv run ruff check . && uv run ruff format --check . && uv run mypy
npm run typecheck && npm run lint && npm run test:ts
uv run pytest -p no:cacheprovider -m unit            # seconds
uv run pytest -p no:cacheprovider -m integration     # needs Docker, or MEDORA_TEST_POSTGRES_URL (not for Keycloak)
uv run --group mutation python -m tools.ci.mutation_gate   # Linux only
uv run python -m showcase run --phase 5
```
Required on `main`: lint, unit, integration, gitleaks, test-change-gate. The nightly workflow runs mutation tests and showcases.

## Must never break
1. One pharmacy never sees another one's rows, through the API or with SQL.
2. The stock ledger and the audit log only grow. A mistake gets a correcting row.
3. Every change of stock, staff or support access has its audit entry in the same transaction.
4. Permissions live in `role_permissions`. Every route names its action with `Allow(...)`. The hand-written matrix in
   `tests/support/permission_matrix.py` changes only on purpose, together with a migration.
5. The API connects only with a login of the role `medora_app`, never as superuser.
6. Money is whole paise. Times have a time zone. Tables are created only by migrations.
7. Bill numbers have no gaps, a repeated request never makes a second bill, and nothing is sold that is not there.
8. No real shop uses billing before a pharmacist or accountant has checked `docs/billing/bills-to-check.md`. The owner decided
   on 27 December 2026 to merge Phase 5 without that check, because no shop uses medoRa yet.
9. Safety warnings about medicines are shown; the pharmacist decides (owner's ruling). They never lock the checkout.

## Budgets
- Stock at 10 million rows: one product 10 ms, whole list 200 ms, 500 writes/s (ADR-004).
- Finding a medicine by its printed name: p95 50 ms (ADR-007).
- Mutation score at least 80% (ADR-003). No new survivors compared with the baseline.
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
- Generated files: `docs/database-schema.md`, ADR-004 to ADR-008, `docs/billing/bills-to-check.md`, `tests/fixtures/*`. Run their writer, do not edit them.

## The owner's computer
Windows, Ryzen 7 7445HS, RTX 4050 (6 GB), 16 GB RAM, Docker and WSL2. Internet often through a phone.

## Not confirmed
- Where medoRa will be hosted in India, and with how much memory (Keycloak alone used about 720 MiB on the laptop).
- The format of Kerala council numbers and HPR IDs. They are stored as entered.
