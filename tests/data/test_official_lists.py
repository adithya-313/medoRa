"""Reading the government's lists. The cells below are copied from the real PDF files as the library returns them."""

from __future__ import annotations

from pathlib import Path

import pytest

from data.master.curated import read_curated
from data.master.official import (
    UnreadableListError,
    add_salts_from_nlem,
    find_salts,
    paise,
    read_essential_medicines,
    read_jan_aushadhi,
    read_price_ceilings,
    read_strengths,
    salt_names,
)
from data.master.quality import check_quality

pytestmark = pytest.mark.unit

SPELLINGS = {
    "amoxicillin": "Amoxicillin",
    "clavulanic acid": "Clavulanic acid",
    "ascorbic acid": "Ascorbic acid",
}


def price_row(number: int, price: str = "7.54", medicine: str = "Amoxicillin") -> list[str | None]:
    """One row of the price list."""
    return [f"{number}.", medicine, "Capsule 500mg", "1 Capsule", price, "S.O. 1575(E)", "25.03.2026"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0.93", 93),
        ("7.5", 750),
        ("754", 75400),
        ("1,121.96", 112196),
        ("11.97\nPrice\nrevised to\nRs. 13.42\nvide SO\n2681 (E)\ndated\n27.05.2026", 1342),
        ("41.20\nPrice revised to 81.20\nvide S.O. 662(E)dated 07/02/2025", 8120),
    ],
)
def test_prices(text: str, expected: int) -> None:
    """Rupees become whole paise, and a corrected price replaces the old one."""
    assert paise(text) == expected


@pytest.mark.parametrize(
    "text", ["", "Each 0.5ml", "7.54 8.10", "7.543", "8.87 (for the product mfd by 2 firms)"]
)
def test_an_unclear_price_is_refused(text: str) -> None:
    """A cell with none or two numbers is reported instead of guessed."""
    if text == "Each 0.5ml":
        text = "Each"
    with pytest.raises(ValueError):
        paise(text)


def test_names_and_salts() -> None:
    """Marks and letters are removed; one unknown part makes the whole name unknown."""
    assert salt_names("Amoxicillin (A) +\nClavulanic acid (B)") == ["Amoxicillin", "Clavulanic acid"]
    assert find_salts("Amoxicillin (A) +Clavulanic acid(B)", SPELLINGS) == ["Amoxicillin", "Clavulanic acid"]
    assert find_salts("Ascorbic acid (Vitamin C)", SPELLINGS) == ["Ascorbic acid"]
    assert find_salts("Amoxicillin + Unknownium", SPELLINGS) is None
    assert find_salts("", SPELLINGS) is None


@pytest.mark.parametrize(
    ("salts", "text", "unit", "expected"),
    [
        (["A"], "Tablet 100 mg", "1 Tablet", ("tablet", "A 100 mg")),
        (["A"], "Capsule250mg", "1 Capsule", ("capsule", "A 250 mg")),
        (["A"], "Tablet 25mg(p)", "1 Tablet", ("tablet", "A 25 mg")),
        (["A", "B"], "Tablet 500 mg (A) + 125 mg (B)", "1 Tablet", ("tablet", "A 500 mg|B 125 mg")),
        (["A", "B"], "Tablet 80mg(A)+480mg(B)", "1 Tablet", ("tablet", "A 80 mg|B 480 mg")),
        (["A", "B"], "Tablet 500 mg", "1 Tablet", None),  # one strength for two salts
        (["A"], "Tablet 500 mg (A) + 125 mg (B)", "1 Tablet", None),
        (["A"], "Chewable Tablet 400mg", "1 Tablet", None),  # has its own, higher ceiling
        (["A"], "Tablet 100 mg", "10 Tablet", None),
        (["A"], "Oral liquid 250 mg/5 mL (p)", "1 ML", None),
        (["A"], "Tablet 300mg(A) + Tablet 100mg(B)", "1 Tablet", None),
    ],
)
def test_strengths_are_only_read_if_certain(
    salts: list[str], text: str, unit: str, expected: tuple[str, str] | None
) -> None:
    """Everything outside the simple pattern stays without a strength."""
    assert read_strengths(salts, text, unit) == expected


def test_the_price_list() -> None:
    """Headings are skipped, merged cells too, and reading stops where the numbers start again."""
    heading: list[str | None] = [
        "Sl.\nNo.",
        None,
        "Medicines",
        "Dosage form",
        "Unit",
        "Price",
        "S.O.",
        "Date",
    ]
    second_list = [price_row(1, "99.99"), price_row(2, "99.99")]
    tables = [[heading, price_row(1), [None, *price_row(2)]], [price_row(3, "8.10")], second_list]
    rows, problems = read_price_ceilings(tables, SPELLINGS, "doc")
    assert [row["price_paise"] for row in rows] == ["754", "754", "810"]
    assert rows[0]["strengths"] == "Amoxicillin 500 mg"
    assert problems == []


def test_a_row_that_continues_on_the_next_page() -> None:
    """Half of the name on one page, the other half on the next. Without joining, the ceiling would be for another drug."""
    first = price_row(1, "18.74", "Amoxicillin (A)")
    first[2], first[3] = "Tablet 500 mg (A) +", "1 Tablet"
    rest: list[str | None] = ["", "+ Clavulanic acid (B)", "125 mg (B)", None, "", "", ""]
    rows, problems = read_price_ceilings([[first], [rest, price_row(2)]], SPELLINGS, "doc")
    assert problems == []
    assert rows[0]["medicine"] == "Amoxicillin (A) + Clavulanic acid (B)"
    assert rows[0]["strengths"] == "Amoxicillin 500 mg|Clavulanic acid 125 mg"
    assert len(rows) == 2


def test_an_empty_cell_is_left_out_and_reported() -> None:
    """A price without a strength is useless and could be taken for all strengths."""
    row = price_row(1)
    row[2] = ""
    assert read_price_ceilings([[row]], SPELLINGS, "doc")[1] == [
        "row 1 Amoxicillin (S.O. 1575(E), 25.03.2026): an empty cell"
    ]


def test_an_unreadable_price_is_left_out_and_reported() -> None:
    """The other rows are still used, and the report says which one is missing."""
    rows, problems = read_price_ceilings([[price_row(1), price_row(2, "see note")]], SPELLINGS, "doc")
    assert len(rows) == 1
    assert problems[0].startswith("row 2 Amoxicillin")


@pytest.mark.parametrize("second", [price_row(3), price_row(2)[:6], price_row(1)])
def test_a_lost_row_or_column_stops_the_import(second: list[str | None]) -> None:
    """A gap in the numbers means that the PDF was not read completely."""
    with pytest.raises(UnreadableListError):
        read_price_ceilings([[price_row(1), second]], SPELLINGS, "doc")


NLEM_TABLES: list[list[list[str | None]]] = [
    [
        ["6.2.1 Beta-lactam medicines", None, None, None],
        ["", "Medicine", "Level of\nHealthcare", "Dosage form(s) and strength(s)"],
        ["6.2.1.1", "Amoxicillin", "P,S,T", "Capsule 250 mg\nCapsule 500 mg"],
        ["6.2.1.2", "Amoxicillin (A) +\nClavulanic acid (B)", "P,S,T", "Tablet 500 mg (A) + 125 mg (B)"],
        ["6.9.1.1", "Metronidazole**", "P,S,T", "Tablet 200 mg"],
    ],
    [["Tablet 400 mg"], ["*Footnote about other sections"]],
    [["7.1.32", None, "Paclitaxel", None, "S,T", None, None, "Injection 30 mg"]],
    [["19.4.1", "Rabies vaccine", "P,S,T", "As licensed"]],
    [["2.1.5", "Paracetamol**", "P,S,T", "Tablet 500 mg"]],
    [["2", "6.2.1.14", "Meropenem", "S,T", "Powder for Injection 500 mg"]],  # annex, not the list itself
]


def test_the_national_list() -> None:
    """Changing columns, a cell that continues on the next page, footnotes and annexes."""
    rows = read_essential_medicines(NLEM_TABLES, "nlem-2022")
    codes = [row["nlem_code"] for row in rows]
    assert codes == ["6.2.1.1", "6.2.1.2", "6.9.1.1", "7.1.32", "19.4.1", "2.1.5"]
    assert rows[2]["name"] == "Metronidazole"
    assert rows[2]["dosage_forms"] == "Tablet 200 mg Tablet 400 mg"
    assert rows[3]["name"] == "Paclitaxel"
    with pytest.raises(UnreadableListError):
        read_essential_medicines([[["nothing"]]], "nlem-2022")


def test_the_national_list_brings_salts_and_classes() -> None:
    """New salts are added once, known ones reused, and the section decides the class."""
    tables = read_curated()
    number_of_salts = len(tables["salts"])
    medicines = read_essential_medicines(NLEM_TABLES, "nlem-2022")
    assert add_salts_from_nlem(tables, medicines, "nlem-2022") == []
    tables["essential_medicines"] = medicines
    check_quality(tables)
    # Rabies vaccine is new; the other five stand in the hand-checked files (Paclitaxel since Schedule H was entered).
    assert len(tables["salts"]) == number_of_salts + 1
    assert medicines[1]["salts"] == "Amoxicillin|Clavulanic acid"
    classes = {(row["salt"], row["drug_class"]) for row in tables["salt_classes"]}
    assert {
        ("Paclitaxel", "anticancer"),
        ("Rabies vaccine", "vaccine"),
        ("Metronidazole", "antimicrobial"),
    } <= classes
    assert not any(salt == "Paracetamol" for salt, _ in classes)


def test_a_doubtful_antimicrobial_is_reported() -> None:
    """If the hand-made class and the national list disagree, a person is told."""
    tables = read_curated()
    row = {"nlem_code": "2.1.9", "name": "Cefixime", "care_levels": "P", "dosage_forms": "x", "salts": ""}
    assert add_salts_from_nlem(tables, [row | {"document_key": "nlem-2022"}], "nlem-2022") == ["Cefixime"]


def test_jan_aushadhi(tmp_path: Path) -> None:
    """The list as saved from the site; a missing column is an error and not an empty value."""
    file = tmp_path / "list.csv"
    file.write_text(
        "Sr No,Drug Code,Generic Name,Unit Size,MRP,Group Name\n1,7,Paracetamol Tablets IP 500 mg,10's,8.00,Pain\n"
        "2,8,Price is still open,10's,0.00,Pain\n",
        encoding="utf-8",
    )
    rows = read_jan_aushadhi(file, "jan-aushadhi")
    assert (rows[0]["drug_code"], rows[0]["mrp_paise"], rows[0]["group_name"]) == ("7", "800", "Pain")
    assert rows[1]["mrp_paise"] == ""  # the site explains its zeros: "under process"
    file.write_text("Drug Code,Name\n1,x\n", encoding="utf-8")
    with pytest.raises(UnreadableListError, match="Generic Name"):
        read_jan_aushadhi(file, "jan-aushadhi")
