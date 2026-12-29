"""The check of printed pages must notice a wrong paper and everything that is missing on it."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.trial.check_print import main, problems_of

pytestmark = pytest.mark.unit

NAME = "BT /F 12 Tf 50 500 Td (Anu S, Aluva) Tj ET"
DOCTOR = "BT /F 12 Tf 480 500 Td (Leela Thomas) Tj ET"
TABLE = "40 480 515 40 re S"
WORDS = ["Anu S", "Aluva", "Leela Thomas"]


def write_page(file: Path, width: int, height: int, drawing: str) -> Path:
    """Write the smallest PDF there is: one page with a drawing. "BT ... Tj ET" writes a text, "re S" draws a rectangle."""
    parts = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {width} {height}] /Contents 4 0 R "
        "/Resources << /Font << /F 5 0 R >> >> >>",
        f"<< /Length {len(drawing)} >>\nstream\n{drawing}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    objects = "".join(f"{number} 0 obj\n{part}\nendobj\n" for number, part in enumerate(parts, start=1))
    file.write_bytes(f"%PDF-1.4\n{objects}trailer\n<< /Root 1 0 R /Size 6 >>\n%%EOF\n".encode("ascii"))
    return file


@pytest.fixture
def complete(tmp_path: Path) -> Path:
    return write_page(tmp_path / "complete.pdf", 595, 842, f"{NAME} {DOCTOR} {TABLE}")


@pytest.mark.parametrize(
    ("width", "height", "moved"), [(595, 842, ""), (596, 841, ""), (595, 842, "1 0 0 1 3 -3 cm")]
)
def test_a_complete_page_on_a4_is_fine(
    tmp_path: Path, complete: Path, width: int, height: int, moved: str
) -> None:
    """Also if the printer has moved everything by a millimetre."""
    printed = write_page(tmp_path / "printed.pdf", width, height, f"{moved} {NAME} {DOCTOR} {TABLE}")
    assert problems_of(printed, complete, WORDS) == []
    assert main([str(printed), str(complete), *WORDS]) == 0


@pytest.mark.parametrize(("turn", "is_fine"), [("0 1 -1 0 595 0", True), ("0 -1 1 0 0 842", False)])
def test_a_wide_page_lies_on_its_left_side(tmp_path: Path, turn: str, is_fine: bool) -> None:
    """That is how Windows prints it. The six numbers turn the drawing by 90 degrees, first to the left and then to the right."""
    complete = write_page(tmp_path / "complete.pdf", 842, 595, f"{NAME} {DOCTOR} {TABLE}")
    printed = write_page(tmp_path / "printed.pdf", 595, 842, f"{turn} cm {NAME} {DOCTOR} {TABLE}")
    assert (problems_of(printed, complete, WORDS) == []) is is_fine


@pytest.mark.parametrize(
    ("width", "height", "drawing", "problem"),
    [
        (612, 792, f"{NAME} {DOCTOR} {TABLE}", "page 1 is 612 x 792 points, not A4"),
        (595, 842, "", "spots are missing"),
        (595, 842, f"{NAME} {TABLE}", "spots are missing, columns 8"),
        (595, 842, f"0 0 500 842 re W n {NAME} {DOCTOR} {TABLE}", "spots are missing, columns 8"),
        (595, 842, f"1.2 0 0 1.2 0 0 cm {NAME} {DOCTOR} {TABLE}", "spots are missing"),
    ],
    ids=["paper of America", "empty paper", "a word missing", "cut off at the right", "too large"],
)
def test_every_fault_is_noticed(
    tmp_path: Path, complete: Path, width: int, height: int, drawing: str, problem: str
) -> None:
    printed = write_page(tmp_path / "printed.pdf", width, height, drawing)
    assert problem in problems_of(printed, complete, WORDS)[0]
    assert main([str(printed), str(complete), *WORDS]) == 1


def test_comparing_with_the_wrong_page_is_noticed(complete: Path) -> None:
    assert problems_of(complete, complete, ["Anu S", "Manu"]) == ['"Manu" is not on the complete page']
