# Desktop

Counter app (Tauri).
First built in Phase 7: Design system and counter app.

Before that, Phase 3 added the part that must exist before real data does: `src/identity/offline_pass.ts` decides without a
server whether this counter may go on working when the internet is gone.

Later phases added more logic that works without internet. Every part is compared with the cloud's Python through a shared file of cases:

| folder | what it does | shared cases |
| --- | --- | --- |
| `src/billing` | prices, tax, choice of the batch | `tests/fixtures/golden_bills.json`, `random_carts.json` |
| `src/compliance` | legal rules, codes on packs | `tests/fixtures/compliance_cases.json` |
