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
| `brands.py` | reads the government's list of medicine brands (CDCI) and the ingredients of each brand |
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

**Medicine brands.** Download the "Flat Files Package" from https://www.nrces.in/services/national-releases (it asks only for the
letters in a picture) and add `--brands FILE.zip` to `build`. The Jan Aushadhi list works the same way with `--jan-aushadhi FILE.csv`; products whose price
is 0 on the site ("under process") are loaded without a price. The release of 15 December 2026 has 94,587 brands; for 94,454 of them
all ingredients and strengths could be read. The others are loaded too, and `brand_flags()` answers `composition_unknown` for them.

**What may be public.** The repository is public, so it holds only the hand-checked facts. Full official lists are read when needed
and never committed, because their publishers have not allowed copies (`curated/licences.yaml`).

### Not there yet

- **Prices, pack sizes and tax rates of brands.** The list of brands has none. They come from the shop's own purchases.
- **SNOMED CT licence.** The brand list contains SNOMED CT terms. Register for the affiliate licence (free in India) at
  https://mlds.ihtsdotools.org before medoRa goes live.
- **Bans that no program can check.** All official lists since 1983 are read, but some lines name a group ("vitamins with painkillers")
  or a use. They stand under `not_entered` in `banned_combinations.yaml` with the reason. So "not flagged" does not mean "allowed".
- **Slow release and size of a dose.** The nimesulide ban allows slow-release tablets, and the database does not know how a tablet is
  released, so a person is asked. For a syrup the amount printed in front of "per 5 ml" is compared, not the dose on the prescription.
- **Narcotic medicines added after 1993**, such as remifentanil. The class holds the medicines that the NDPS Act names (copy with the
  changes up to March 2021) and the list of the Central Bureau of Narcotics, which ends in 1993.
- **Later changes of Schedule H and X.** Both are entered from the Drugs Rules as amended up to 1 July 2024. Changes after that day, and
  the dates on which older entries were added, are missing. H1 is complete with its dates.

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
