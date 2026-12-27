# Recalls: bad batches off the shelf

```
CDSCO's monthly lists --pull--+
saved files ---------import---+--> safety_alerts --> compared with the shelves of all pharmacies --> batch_holds --> inbox of the shop
letter of a maker ----route---+        (the database does this in the same transaction)
```

| file | what it does |
| --- | --- |
| `readers.py` | turns the rows of a list into alerts |
| `download.py` | fetches the lists from the CDSCO's server |
| `inbox.py` | stores alerts, shows held batches, notes the steps and the return to the supplier |
| `__main__.py` | the commands `pull` and `import` |

The tables and the comparison are in migration 0016, the routes in `cloud/api/compliance_routes.py`.

## Frozen or possible?

- **frozen**: same batch number, no contradicting expiry, and the name fits (or maker and expiry). It cannot be sold any more; the next good
  batch is taken by itself.
- **possible**: something does not fit, or the number was read from a scan. The counter warns, and a person compares the pack.

A person with the right to do so can release or freeze a batch. Every decision stays on record.

## Tried with real lists

27 December 2026, lists of October and November 2026: 631 rows became 627 alerts; 5 rows have no batch number and are named by the command.
20 of the listed batches were put on a test shelf together with 300 others: all 20 were frozen and none of the 300.

## Running it

`uv run python -m cloud.recalls pull --database ...` every hour, **from a computer in India**: the CDSCO's server did not answer from abroad.
Nothing starts it by itself yet; that comes with the hosting. If the page changes, the command stops with an error instead of reporting
"no alerts".

## Not there yet

- The lists of the states that only exist as scanned papers, such as Kerala's, are not read automatically. Their numbers contain reading
  errors, so they could only ever be "possible".
- The CDSCO publishes once a month. An urgent recall comes as a letter of the maker and is entered by hand (`POST /safety-alerts`).
