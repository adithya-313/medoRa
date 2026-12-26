"""Write ADR-007 from the measured results, so that no number in it is typed by hand.

python -m bench.adr007.write_adr
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bench.adr007.name_benchmark import RESULTS_PATH as NAMES_PATH
from bench.adr007.pdf_benchmark import RESULTS_PATH as PDF_PATH
from bench.write_database_adrs import table

DOCUMENT = Path("docs/adr/ADR-007-name-matching.md")
# The candidates in the order of the criteria, which is also the order of simplicity.
ORDER = ("rules", "trigram", "tfidf", "embeddings")
TIE = 1.0


def failed_limits(result: dict[str, Any]) -> list[str]:
    """Which limits of the criteria a candidate misses."""
    everything = result["all"]
    limits = {
        "top-1 93%": everything["top1"] >= 93,
        "top-5 98%": everything["top5"] >= 98,
        "sure and wrong 0.5%": everything["sure_and_wrong"] <= 0.5,
        "held-out top-1 90%": result["held-out"]["top1"] >= 90,
        "asks for 95% of the ambiguous": result["asks_when_ambiguous"] >= 95,
    }
    return [name for name, is_met in limits.items() if not is_met]


def choose(results: dict[str, Any]) -> str:
    """Apply the decision rule.

    Raises:
        ValueError: If no candidate passes.
    """
    passing = [name for name in ORDER if not failed_limits(results[name])]
    if not passing:
        raise ValueError("no candidate reaches the limits of ADR-007; stop and report")
    highest = max(results[name]["all"]["top1"] for name in passing)
    # round() because 98.7 - 97.7 is 0.9999999999999 for a computer.
    return next(name for name in passing if round(highest - results[name]["all"]["top1"], 1) <= TIE)


def choose_library(pdf: dict[str, Any]) -> str:
    """The library with all prices right and the most right rows; pdfplumber on equality."""
    passing = [
        name for name in ("pdfplumber", "camelot") if pdf[name]["right_prices"] == pdf[name]["checked"]
    ]
    if not passing:
        raise ValueError("no PDF library reads all prices; stop and report")
    return max(passing, key=lambda name: pdf[name]["right_rows"])


def text(results: dict[str, Any], pdf: dict[str, Any]) -> str:
    """Build the document."""
    winner = choose(results)
    if winner != "tfidf" or choose_library(pdf) != "pdfplumber":
        raise ValueError("the text below explains tfidf and pdfplumber; rewrite it for other winners")
    rows = [
        [
            name,
            str(results[name]["all"]["top1"]),
            str(results[name]["all"]["top5"]),
            str(results[name]["held-out"]["top1"]),
            str(results[name]["wellness"]["top1"]),
            str(results[name]["all"]["sure_and_wrong"]),
            str(results[name]["asks_when_ambiguous"]),
            str(results[name]["without_strength_check"]["top1"]),
            ", ".join(failed_limits(results[name])) or "-",
        ]
        for name in ORDER
    ]
    header = [
        "method",
        "top-1",
        "top-5",
        "held-out top-1",
        "wellness top-1",
        "sure and wrong",
        "asks",
        "top-1 without strength check",
        "misses",
    ]
    pdf_rows = [
        [name, str(pdf[name]["right_rows"]), str(pdf[name]["right_prices"])]
        for name in ("pdfplumber", "camelot")
    ]
    final = results["tfidf_final"]
    timed = [name for name in ORDER if "p95_ms" in results[name]]
    times = (
        "Search time on the owner's laptop, p95: "
        + ", ".join(f"{name} {results[name]['p95_ms']} ms" for name in timed)
        + "."
        if timed
        else "**Search time is not measured yet.** It only counts from the owner's laptop; the limit is 50 ms."
    )
    return f"""# ADR-007: matching product names, and reading PDF tables

Status: accepted. Rules: [ADR-007-criteria.md](ADR-007-criteria.md), committed before the first measurement.
This file is written by `bench/adr007/write_adr.py` from `bench/adr007/results/`. Do not edit it by hand.

## Decision

- Product names are matched with **{winner}**: groups of 2 to 4 letters, where rare groups count more, plus a separate check of
  strength, modifiers and dosage form.
- PDF tables are read with **pdfplumber**.

## Name matching: results on 1,000 entries (percent)

{table(header, rows)}

What decided:

- **The strength check matters far more than the method.** Without it every method puts the right product first in only about
  60% of the cases, because "Dolo 500" and "Dolo 650" look nearly the same to all of them.
- trigram has the highest top-1, but it misses the limit for ambiguous entries: too often it chooses instead of asking.
- tfidf leads rules by {round(results["tfidf"]["all"]["top1"] - results["rules"]["all"]["top1"], 1)} points, just outside the
  1.0-point tie. This is a narrow win, not a clear one.
- The language model is not better at brand names. They are invented words that it has never seen.

{times}

## What was changed after the decision

The three wrong certainties of tfidf on the ambiguous list ("glycomet" without a strength, for example) and a unit test ("pan 80",
which does not exist) led to more safety rules: the program never says "sure" if the text names no strength although the brand
exists in several, if it names one that the product does not have, or if the dosage form contradicts. With it tfidf has {final["all"]["top1"]}% top-1 and asks for {final["asks_when_ambiguous"]}% of the ambiguous
entries. These rules were not given to the other methods, so they had no influence on the decision.

## How far these numbers can be trusted

- The entries were written by the engineer who wrote the matcher, not collected in a shop. Real entries will be messier.
- The catalogue had {results["tfidf"]["catalogue_size"]:,} products. A complete Indian catalogue has about 90,000 brands, so
  more names will be similar. **Expect lower numbers in practice, and measure again with real distributor files in Phase 9.**
- The held-out half was not looked at while the points were chosen. It is about one point lower than the tuning half.

## PDF tables: 100 hand-checked rows of the price list

{table(["library", "right rows", "right prices"], pdf_rows)}

camelot put a letter in the wrong place in two combination names. Both read every price.
"""


def main() -> None:
    """Read both result files and write the document."""
    results = json.loads(NAMES_PATH.read_text(encoding="utf-8"))
    pdf = json.loads(PDF_PATH.read_text(encoding="utf-8"))
    DOCUMENT.write_text(text(results, pdf), encoding="utf-8", newline="\n")
    print(f"Wrote {DOCUMENT}")


if __name__ == "__main__":
    main()
