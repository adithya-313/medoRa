# ADR-007 criteria: matching messy product names, and reading tables from PDF files

These rules were committed before anything was measured. They may not change afterwards.

## Part 1: name matching

### Question

People and distributors write "PAN40", "pan-40 tab" or "augmentin duo 625" for products that the catalogue calls
"Pan 40 Tablet" and "Augmentin 625 Duo Tablet". Which method finds the right product best?

### Candidates

1. **rules**: same words after cleaning; a word may differ by one letter
2. **trigram**: share of common groups of three letters (the method of PostgreSQL's pg_trgm)
3. **tfidf**: character groups of 2 to 4 letters, where rare groups count more
4. **embeddings**: sentence-transformers/all-MiniLM-L6-v2, a small language model that turns text into numbers

All four get the same cleaned text and the same strength check afterwards (a 650 never matches a 500 only because the brand is
the same). So the comparison is only about finding similar words. Results without the strength check are reported as well.

### Test data

1,000 messy entries in `bench/adr007/labelled_entries.txt`, each with its right product. They were **written by hand by the
engineer (Claude) who also writes the matcher**, not collected in a shop. No real shop data exists yet. To reduce the danger
of tuning to the test, products are split by the fingerprint of their name into two halves: rules may only be improved by
looking at mistakes in the *tuning* half; the *held-out* half is only scored. The catalogue also contains about 2,000 made-up
generic products that are not the answer to any entry.

A second list holds entries that fit several products, such as "Augmentin" without a strength. There the right behaviour is to
ask, not to choose.

### Measured

- top-1: how often the first answer is right. top-5: how often the right product is among the first five.
- sure and wrong: how often the matcher says "sure" and is wrong. This is the dangerous case.
- p95 latency of one search. Only from the owner's laptop.

### Threshold and decision rule

- A candidate must reach on all 1,000 entries: top-1 at least 93%, top-5 at least 98%, sure and wrong at most 0.5%; and on the
  held-out half: top-1 at least 90%.
- It must ask for at least 95% of the ambiguous entries.
- Among those that pass, take the highest top-1. If another candidate is within 1.0 percentage point, take the one that comes
  first in the list above, because it is simpler to run and explain.
- On the laptop its p95 must be at most 50 ms, otherwise the next one is taken.
- If none passes, stop and report.

## Part 2: PDF tables

### Question

Which library reads the government's price list (a PDF with ruled tables) correctly: **pdfplumber** or **camelot** (lattice)?

### Test data and measure

Rows 16 to 115 of the list "NPPA updated price list as on 27-05-2026", checked by hand against the text that a third program
(pdftotext) prints. A row counts as right if medicine, strength, unit and price are all right; spaces and line breaks are
ignored. Rows that the library invents or misses count as wrong.

### Decision rule

The library must read all 100 prices right. Among those that do, take the one with more right rows; on equality pdfplumber,
because it needs no other programs.
