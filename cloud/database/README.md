# Database

PostgreSQL 17. Every table is created by a migration in `migrations/versions/`, and by nothing else. All tables and
columns are described in [docs/database-schema.md](../../docs/database-schema.md).

## Words used here

- **Migration**: a numbered Python file with two functions. `upgrade` changes the database, `downgrade` undoes it. The
  database remembers which number it has reached.
- **Tenant**: one pharmacy business that uses medoRa. It can own several shops.
- **Ledger**: a list to which rows are only added. Stock is the sum of its rows; a mistake is corrected by a new row.
- **Row-Level Security**: PostgreSQL itself hides the rows of other tenants, even if the program forgets to filter.
- **Audit chain**: every audit entry contains the fingerprint (SHA-256) of the entry before it. Changing an old entry
  breaks the chain from there on.

## Migrations

| number | creates |
| --- | --- |
| 0001 | feature flags and experiments (existed in Phase 1 as a plain SQL file) |
| 0002 | tenants, shops, suppliers and the product catalogue |
| 0003 | batches, devices with serial numbers, and the stock ledger |
| 0004 | tenant isolation and the role `medora_app` with its permissions |
| 0005 | the audit log and its chain |
| 0006 | the view `current_stock` (ADR-004) |
| 0007 | people, jobs, invitations, medoRa's staff and the permission matrix |
| 0008 | pharmacists on duty, support access, used request proofs |
| 0009 | the permission matrix enforced by the database, and totals over many pharmacies |
| 0010 | official facts with their documents, dated legal rules, bans, price ceilings, tax rates (see `data/README.md`) |
| 0011 | medicine brands and their ingredients; bans for one strength or dosage form |
| 0012 | bans of a medicine alone or with anything else; Jan Aushadhi products without a price |
| 0013 | bills, credit notes, customers and their credit, stock guards (see `cloud/billing/README.md`) |
| 0014 | bans that start above an amount, such as nimesulide above 100 mg |
| 0015 | legal rules, approvals, prescriptions and registers (see `cloud/compliance/README.md`) |
| 0016 | safety alerts, held batches and the steps of a recall (see `cloud/recalls/README.md`) |

```bash
uv run python -m cloud.database.migrate upgrade postgresql://user:password@localhost/medora
uv run python -m cloud.database.migrate downgrade postgresql://user:password@localhost/medora   # deletes all data
```

## Rules for the program

- The API connects with a login that belongs to the role `medora_app`. `connect_as_app` refuses superusers and accounts
  that are allowed to skip isolation, because every pharmacy would be visible to them.
- Work for a tenant happens inside `tenant_transaction(connection, tenant_id, acting_as=...)`. Without a tenant or without a
  role, no rows are visible. Routes use `access.transaction()`, which fills in both.
- The settings that name tenant and role come from the API. The second check protects against mistakes in our program, not
  against somebody who has stolen the API's database password.
- Stock changes only through `cloud/stock/ledger.py`. It writes the movement and its audit entry together.
- Money is stored in whole paise and never as a fraction. Times are stored with a time zone and shown in UTC.

## What the audit chain can and cannot prove

It finds every edited, deleted or reordered entry, including missing ones at the end. Someone with full access to the
database could still recalculate the *whole* chain. That is only noticed if a fingerprint was noted outside the
database before. `verify_chain` accepts such notes (`checkpoints`), but nothing stores them automatically yet.
