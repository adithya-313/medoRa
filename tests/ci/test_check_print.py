"""The check of printed pages must notice a wrong paper and everything that is cut off."""

from __future__ import annotations

from pathlib import Path

import pytest

from tools.trial.check_print import main, problems_of

pytestmark = pytest.mark.unit

NAME = "BT /F 12 Tf 50 500 Td (Anu S, Aluva) Tj ET"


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


@pytest.mark.parametrize(("width", "height"), [(595, 842), (842, 595), (596, 841)])
def test_a_complete_page_on_a4_is_fine(tmp_path: Path, width: int, height: int) -> None:
    file = write_page(tmp_path / "page.pdf", width, height, f"{NAME} 50 400 300 50 re S")
    assert problems_of(file, ["Anu S", "Aluva"]) == []
    assert main([str(file), "Anu S"]) == 0


@pytest.mark.parametrize(
    ("width", "height", "drawing", "problem"),
    [
        (612, 792, NAME, "page 1 is 612 x 792 points, not A4"),
        (595, 842, f"{NAME} 50 400 600 50 re S", "outside of the paper"),
        (595, 842, f"{NAME} BT /F 12 Tf 580 300 Td (Thomas) Tj ET", "outside of the paper"),
        (595, 842, "BT /F 12 Tf 50 500 Td (Anu S) Tj ET", '"Aluva" is not on the paper'),
    ],
    ids=["paper of America", "table too wide", "text too wide", "word missing"],
)
def test_every_fault_is_noticed(tmp_path: Path, width: int, height: int, drawing: str, problem: str) -> None:
    file = write_page(tmp_path / "page.pdf", width, height, drawing)
    found = problems_of(file, ["Anu S", "Aluva"])
    assert len(found) == 1
    assert problem in found[0]
    assert main([str(file), "Anu S", "Aluva"]) == 1
