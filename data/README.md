# Data

Master data. The real data is first built in Phase 4: Master data pipeline.
No data file is added without a provenance row (ADR-000 found none of v1's data allowed for production).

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
