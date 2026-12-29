"""Checks a page that Windows has printed into a PDF file: is it A4, and is nothing cut off?

Used by desktop/e2e-app/whole-app.spec.ts. By hand: uv run python -m tools.trial.check_print page.pdf "Anu S" "Aluva"
"""

from __future__ import annotations

import sys
from pathlib import Path

import pdfplumber

# In points: 72 points are one inch. A4 is 210 x 297 mm.
A4 = (595.3, 841.9)
# A printer rounds the size to its own dots.
TOLERANCE = 3


def problems_of(file: Path, words: list[str]) -> list[str]:
    """Say what is wrong with a printed file. An empty list: everything is right.

    Args:
        file: The PDF.
        words: What must be readable in it. Take words from every column: if the page is cut off at the right, the last ones are missing.
    """
    found: list[str] = []
    everything = ""
    with pdfplumber.open(file) as document:
        for number, page in enumerate(document.pages, start=1):
            size = sorted((float(page.width), float(page.height)))
            if any(abs(side - wanted) > TOLERANCE for side, wanted in zip(size, A4, strict=True)):
                found.append(f"page {number} is {size[0]:.0f} x {size[1]:.0f} points, not A4")
            # Letters, and the lines of the table. A table that is too wide ends outside of the page.
            for thing in [*page.chars, *page.rects, *page.lines]:
                if (
                    thing["x0"] < -TOLERANCE
                    or thing["x1"] > page.width + TOLERANCE
                    or thing["top"] < -TOLERANCE
                    or thing["bottom"] > page.height + TOLERANCE
                ):
                    found.append(
                        f"page {number}: something stands outside of the paper: {thing.get('text', 'a line')}"
                    )
                    break
            everything += (page.extract_text() or "") + "\n"
    # In a narrow column, "Leela Thomas" may stand in two lines. So the blanks do not count.
    readable = "".join(everything.split())
    found += [f'"{word}" is not on the paper' for word in words if "".join(word.split()) not in readable]
    return found


def main(arguments: list[str]) -> int:
    """Print the problems. The exit code is 1 if there are any."""
    file, *words = arguments
    found = problems_of(Path(file), words)
    print("\n".join(found) or "A4, and nothing is cut off")
    if found:
        # Nobody can look at the paper of a test computer, so the message has to show what stands on it.
        with pdfplumber.open(file) as document:
            print("What can be read:", *(page.extract_text() for page in document.pages), sep="\n")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
