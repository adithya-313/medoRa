"""ADR-007, part 2: how many of 100 hand-checked rows of the price list each PDF library reads right.

    python -m bench.adr007.pdf_benchmark NPPA-LIST.pdf

The checked rows are in checked_price_rows.csv. They were read by a person-like check against the text of a third program
(pdftotext), not against either library.
"""

from __future__ import annotations

import csv
import re
import sys
from collections.abc import Callable
from pathlib import Path

from bench.postgres_tools import update_json
from data.master.official import paise

FOLDER = Path(__file__).parent
RESULTS_PATH = FOLDER / "results" / "pdf.json"
PAGES = 8  # the checked rows are on the first pages


def read_with_pdfplumber(path: Path) -> list[list[str | None]]:
    """All table rows of the first pages, read with pdfplumber."""
    import pdfplumber

    rows: list[list[str | None]] = []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages[:PAGES]:
            for table in page.extract_tables():
                rows += table
    return rows


def read_with_camelot(path: Path) -> list[list[str | None]]:
    """The same with camelot, which draws the page as a picture and looks for lines in it ("lattice")."""
    import camelot

    tables = camelot.read_pdf(str(path), pages=f"1-{PAGES}", flavor="lattice")
    return [list(row) for table in tables for row in table.df.values.tolist()]


def squeeze(text: str) -> str:
    """Remove everything that does not change the meaning: spaces, line breaks, capital letters."""
    return re.sub(r"\s+", "", text).lower()


def compare(rows: list[list[str | None]]) -> dict[str, object]:
    """Compare the rows of one library with the checked ones."""
    with (FOLDER / "checked_price_rows.csv").open(encoding="utf-8", newline="") as file:
        expected = {entry["row"]: entry for entry in csv.DictReader(file)}
    found: dict[str, list[str]] = {}
    for raw in rows:
        cells = [cell for cell in raw if cell is not None]
        if len(cells) == 7 and re.fullmatch(r"\d+\.", cells[0].strip()):
            found.setdefault(cells[0].strip()[:-1], cells)
    right_rows, right_prices = 0, 0
    for number, entry in expected.items():
        cells = found.get(number, [""] * 7)
        try:
            price_fits = paise(cells[4]) == paise(entry["price_rupees"])
        except ValueError:
            price_fits = False
        text_fits = [squeeze(cell) for cell in cells[1:4]] == [
            squeeze(entry[column]) for column in ("medicine", "strength", "unit")
        ]
        right_prices += price_fits
        right_rows += price_fits and text_fits
        if not (price_fits and text_fits):
            print("  wrong:", number, cells[1:5], "expected", list(entry.values())[1:])
    return {"checked": len(expected), "right_rows": right_rows, "right_prices": right_prices}


def main() -> None:
    """Run both libraries on the file named on the command line."""
    readers: dict[str, Callable[[Path], list[list[str | None]]]] = {
        "pdfplumber": read_with_pdfplumber,
        "camelot": read_with_camelot,
    }
    for name, read in readers.items():
        print(name)
        result = compare(read(Path(sys.argv[1])))
        print(name, result)
        update_json(RESULTS_PATH, [name], result)


if __name__ == "__main__":
    main()
