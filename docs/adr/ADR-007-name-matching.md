# ADR-007: matching product names, and reading PDF tables

Status: accepted. Rules: [ADR-007-criteria.md](ADR-007-criteria.md), committed before the first measurement.
This file is written by `bench/adr007/write_adr.py` from `bench/adr007/results/`. Do not edit it by hand.

## Decision

- Product names are matched with **tfidf**: groups of 2 to 4 letters, where rare groups count more, plus a separate check of
  strength, modifiers and dosage form.
- PDF tables are read with **pdfplumber**.

## Name matching: results on 1,000 entries (percent)

| method | top-1 | top-5 | held-out top-1 | wellness top-1 | sure and wrong | asks | top-1 without strength check | misses |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| rules | 97.6 | 98.9 | 97.2 | 99.2 | 0.1 | 95.0 | 60.8 | - |
| trigram | 98.8 | 99.9 | 98.4 | 98.5 | 0.0 | 91.7 | 61.8 | asks for 95% of the ambiguous |
| tfidf | 98.7 | 99.7 | 98.0 | 100.0 | 0.0 | 95.0 | 61.5 | - |
| embeddings | 97.5 | 98.5 | 96.4 | 99.2 | 0.2 | 95.0 | 59.8 | - |

What decided:

- **The strength check matters far more than the method.** Without it every method puts the right product first in only about
  60% of the cases, because "Dolo 500" and "Dolo 650" look nearly the same to all of them.
- trigram has the highest top-1, but it misses the limit for ambiguous entries: too often it chooses instead of asking.
- tfidf leads rules by 1.1 points, just outside the
  1.0-point tie. This is a narrow win, not a clear one.
- The language model is not better at brand names. They are invented words that it has never seen.

**Search time is not measured yet.** It only counts from the owner's laptop; the limit is 50 ms.

## What was changed after the decision

The three wrong certainties of tfidf on the ambiguous list ("glycomet" without a strength, for example) and a unit test ("pan 80",
which does not exist) led to more safety rules: the program never says "sure" if the text names no strength although the brand
exists in several, if it names one that the product does not have, or if the dosage form contradicts. With it tfidf has 98.7% top-1 and asks for 98.3% of the ambiguous
entries. These rules were not given to the other methods, so they had no influence on the decision.

## How far these numbers can be trusted

- The entries were written by the engineer who wrote the matcher, not collected in a shop. Real entries will be messier.
- The catalogue had 2,569 products. A complete Indian catalogue has about 90,000 brands, so
  more names will be similar. **Expect lower numbers in practice, and measure again with real distributor files in Phase 9.**
- The held-out half was not looked at while the points were chosen. It is about one point lower than the tuning half.

## PDF tables: 100 hand-checked rows of the price list

| library | right rows | right prices |
| --- | --- | --- |
| pdfplumber | 100 | 100 |
| camelot | 98 | 100 |

camelot put a letter in the wrong place in two combination names. Both read every price.
