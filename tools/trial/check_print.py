"""Checks a page that Windows has printed into a PDF file: is it A4, and is everything on it?

Windows hands letters to a printer as shapes, not as text. So nobody can read words out of the printed file. Instead we compare two files:

    printed    what came out of the printer of Windows
    complete   the same page, made by the browser without any printer. In this one, words can be read.

First we read the wanted words in the complete page. Then every spot of the complete page that has ink must have ink on the printed one too.

Used by desktop/e2e-app/whole-app.spec.ts. By hand: uv run python -m tools.trial.check_print printed.pdf complete.pdf "Anu S" "Aluva"
"""

from __future__ import annotations

import sys
from pathlib import Path

import pdfplumber
from pdfplumber.page import Page

# In points: 72 points are one inch. A4 is 210 x 297 mm.
A4 = (595.3, 841.9)
# A printer rounds the size to its own dots.
TOLERANCE = 3
# Dots per inch of the pictures that are compared. With 72, the thin lines of a table are lost.
DOTS_PER_INCH = 216
# The pictures are compared in squares of this many dots, about 2 mm: a letter is a little higher.
SQUARE = 18
# 0 is black, 255 is white. Everything darker than this is ink.
PAPER = 200

Square = tuple[int, int]


def inked_squares(page: Page, is_turned: bool = False) -> set[Square]:
    """Find the squares of a page that have ink. Example: (0, 0) is the corner at the top left, (3, 1) the 4th square of the 2nd row.

    is_turned: the page lies on its left side and is put upright first.
    """
    picture = page.to_image(resolution=DOTS_PER_INCH).original.convert("L")
    if is_turned:
        # A negative number turns clockwise. "expand" lets the picture change its width and height with it.
        picture = picture.rotate(-90, expand=True)
    # One byte for every dot, row after row.
    dots = picture.tobytes()
    width = picture.width
    return {
        ((place % width) // SQUARE, (place // width) // SQUARE)
        for place, brightness in enumerate(dots)
        if brightness < PAPER
    }


def missing_squares(complete: set[Square], printed: set[Square]) -> set[Square]:
    """The squares that should have ink and have none, also not next to them: a printer may move everything by a millimetre."""
    return {
        (column, row)
        for column, row in complete
        if not any((column + right, row + down) in printed for right in (-1, 0, 1) for down in (-1, 0, 1))
    }


def problems_of(printed: Path, complete: Path, words: list[str]) -> list[str]:
    """Say what is wrong with a printed file. An empty list: everything is right.

    Args:
        printed: What came out of the printer.
        complete: The same page without a printer.
        words: What must be readable on the complete page. It proves that we compare with the right page.
    """
    found: list[str] = []
    with pdfplumber.open(printed) as paper, pdfplumber.open(complete) as whole:
        readable = "\n".join(page.extract_text() or "" for page in whole.pages)
        found += [f'"{word}" is not on the complete page' for word in words if word not in readable]
        if len(paper.pages) != len(whole.pages):
            return [*found, f"{len(paper.pages)} pages were printed, not {len(whole.pages)}"]
        for number, (page, wanted) in enumerate(zip(paper.pages, whole.pages, strict=True), start=1):
            size = sorted((float(page.width), float(page.height)))
            if any(abs(side - right) > TOLERANCE for side, right in zip(size, A4, strict=True)):
                found.append(f"page {number} is {size[0]:.0f} x {size[1]:.0f} points, not A4")
            expected = inked_squares(wanted)
            # A sheet always goes upright through a printer. Windows turns a wide page so that it lies on its side.
            is_turned = (page.width < page.height) != (wanted.width < wanted.height)
            missing = missing_squares(expected, inked_squares(page, is_turned))
            if missing:
                found.append(
                    f"page {number}: {len(missing)} of {len(expected)} spots are missing, "
                    f"columns {min(missing)[0]} to {max(missing)[0]} of {max(column for column, _ in expected)}"
                )
    return found


def main(arguments: list[str]) -> int:
    """Print the problems. The exit code is 1 if there are any."""
    printed, complete, *words = arguments
    found = problems_of(Path(printed), Path(complete), words)
    print("\n".join(found) or "A4, and everything is on the paper")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
