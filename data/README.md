# Data

No data file is added without a provenance row (ADR-000 found none of v1's data allowed for production).

## Master data (`data/master/`)

Laws, bans, prices, tax rates and ingredients, each with the document it comes from.

```
curated/*.yaml  --\
                   >-- quality.py --> snapshot (CSV files + fingerprint) --> difference.py --> loader.py --> PostgreSQL
official PDFs  ---/     (pandera)        (DVC)                              (a person reads it)
```

| file | what it does |
| --- | --- |
| `curated/` | hand-checked facts, one YAML file per subject; `licences.yaml` is the licence register |
| `official.py` | reads the price list (NPPA), the national list (NLEM) and the Jan Aushadhi list |
| `quality.py` | the rules that data must pass; one broken rule stops everything |
| `snapshot.py`, `difference.py` | same facts give the same fingerprint; what changed between two snapshots |
| `loader.py` | puts a snapshot into force, completely or not at all |

```bash
uv run python -m data.master build --out new --download          # new snapshot with the official lists
uv run python -m data.master compare old new                     # read this before loading
uv run python -m data.master load new postgresql://user:password@localhost/medora
```

**A law changes:** add the document to `documents.yaml` and one line to `schedule_rules.yaml` or `banned_combinations.yaml`, with its
first day. No program changes. Then run the three commands above, and
`uv run python -m data.master build --out data/master/snapshots/curated && uv run dvc add data/master/snapshots/curated`.

**What may be public.** The repository is public, so it holds only the hand-checked facts. Full official lists are read when needed
and never committed, because their publishers have not allowed copies (`curated/licences.yaml`).

### Not there yet

- **Medicine brands.** Both official lists of brands need the owner: the ABDM Drug Registry needs access from the National Health
  Authority, and the drug codes of C-DAC need somebody to accept their licence. Until then there is no list of brands.
- **Older bans.** Only the 16 bans of June 2026 are in. The 156 of August 2024 and earlier ones are missing, so "not flagged" does
  not mean "allowed".
- **Narcotic and psychotropic medicines** as a class for Schedule H2: no official list of members was read yet.
- **Schedule H and X.** Only H1 is entered as dated rules.
- **Facts read on other websites** have `is_official_copy: false` in `documents.yaml` and must be compared with the gazette.

## Synthetic stores (`data/synthetic/`)

A simulated year of three made-up medical stores in Kerala, used by tests and benchmarks. Nothing in it comes from a
real product, shop or person. **GST rates, HSN codes, drug schedules and prices are placeholders** that nobody checked
against the law; Phase 4 provides the real ones.

| file | what it does |
| --- | --- |
| `catalogue.py` | the products, and why customers come in which month |
| `generator.py` | simulates every day: deliveries, sales, returns, expiry, stock counts, transfers |
| `loader.py` | writes the result into a database |

The same settings always give the same data. A test compares its fingerprint, so a change cannot go unnoticed.

```bash
uv run python -m cloud.database.migrate upgrade postgresql://user:password@localhost/medora
uv run python -m data.synthetic.loader postgresql://user:password@localhost/medora
```

The seasons (more fever and stomach infections in the monsoon) are an assumption about the shape of a year in Kerala,
not measured sales figures.
