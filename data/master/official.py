"""Read the government's lists: price ceilings (NPPA), essential medicines (NLEM) and Jan Aushadhi products.

Both PDF files contain tables with drawn lines. A PDF library gives us those tables as lists of cells; everything after that
is done here, in functions that only see lists. So they can be tested without a PDF.

The rule for unclear cells: never guess. A row whose number, price or salts cannot be read for certain is reported or left
without salts. A wrong price ceiling would tell a pharmacist that a correct price is illegal.
"""

from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path

from data.master.curated import spelling_key
from data.master.tables import LIST_SEPARATOR, Row, Tables

# One table as a PDF library returns it. None stands for a cell that was merged with its neighbour.
Cells = Sequence[Sequence[str | None]]

PRICE_COLUMNS = 7  # number, medicine, form and strength, unit, price, order, date
NLEM_CODE = re.compile(r"\d+(\.\d+)+")
CARE_LEVELS = re.compile(r"[PST](,[PST])*")
# Forms that begin the text of a dosage cell. Used to recognise the rest of a cell that continues on the next page.
DOSAGE_START = re.compile(
    r"(tablet|capsule|injection|oral|powder|drops|ointment|cream|gel|suppository|syrup|solution|lotion|inhalation)",
    re.I,
)
# Sections of the national list whose medicines all belong to one class of the law. TO ADD ONE: section number and class.
# The list has no section for narcotic and psychotropic drugs, so that class has no members yet (see data/README.md).
CLASS_OF_SECTION = {"6.": "antimicrobial", "7.1.": "anticancer", "19.3.": "vaccine", "19.4.": "vaccine"}
JAN_AUSHADHI_COLUMNS = {
    "Drug Code": "drug_code",
    "Generic Name": "generic_name",
    "Unit Size": "unit_size",
    "MRP": "mrp_paise",
    "Group Name": "group_name",
}


class UnreadableListError(Exception):
    """An official list does not look as expected. Loading it would lose rows or mix up columns."""


def one_line(text: str) -> str:
    """Join a cell that is broken into several lines."""
    return " ".join(text.split())


def read_pdf_tables(path: Path) -> Iterator[list[list[str | None]]]:
    """Get the tables of a PDF file one after the other (ADR-007, part 2 decided for this library).

    yield hands out one table at a time and waits. When the reader has enough, the rest of the file is never opened: the
    first list of the price file ends on page 38 of 1,003.
    """
    import pdfplumber  # slow to import, and only needed for this step

    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            yield from page.extract_tables()
            page.close()  # gives the memory of this page back


def paise(text: str) -> int:
    """Read a price in rupees as whole paise. "1,121.96" gives 112196.

    Some cells hold a correction: "11.97 Price revised to Rs. 13.42". Then the revised price counts.

    Raises:
        ValueError: If there is not exactly one price to choose.
    """
    revised = re.search(r"revised\s+to\s+(?:rs\.?\s*)?([\d,]+(?:\.\d+)?)", text, re.I)
    amounts = [revised.group(1)] if revised else re.findall(r"[\d,]+(?:\.\d+)?", text)
    if len(amounts) != 1:
        raise ValueError(f"expected one price, got {text!r}")
    rupees, _, decimals = amounts[0].replace(",", "").partition(".")
    if rupees == "" or len(decimals) > 2:
        raise ValueError(f"not a price in rupees and paise: {text!r}")
    return int(rupees) * 100 + int(decimals.ljust(2, "0"))


def salt_names(medicine: str) -> list[str]:
    """Split a printed medicine name into its salts and remove marks.

    Examples: "Amoxicillin (A) + Clavulanic acid (B)" gives two names; "Lignocaine*" gives "Lignocaine".
    """
    text = re.sub(r"[*#]+", "", one_line(medicine))
    text = re.sub(r"\(\s*[A-E]\s*\)", "", text)
    return [part.strip() for part in text.split("+") if part.strip()]


def without_brackets(name: str) -> str:
    """Remove an explanation in brackets: "Ascorbic acid (Vitamin C)" gives "Ascorbic acid"."""
    return one_line(re.sub(r"\([^)]*\)", " ", name))


def find_salts(medicine: str, spellings: dict[str, str]) -> list[str] | None:
    """Translate a printed name into known salts.

    Args:
        medicine: The name as printed.
        spellings: Known spelling -> name of the salt.

    Returns:
        The salts, or None if any part is unknown. Half a combination would be a different medicine.
    """
    salts: list[str] = []
    for name in salt_names(medicine):
        salt = spellings.get(spelling_key(name)) or spellings.get(spelling_key(without_brackets(name)))
        if salt is None:
            return None
        salts.append(salt)
    if not salts or len(set(salts)) != len(salts):
        return None
    return salts


def read_strengths(salts: Sequence[str], strength_text: str, price_unit: str) -> tuple[str, str] | None:
    """Read form and strengths of a tablet or capsule.

    Only the simple, certain pattern is accepted: one strength for each salt, in the order of the salts, and a price for
    one tablet or capsule. Example: "Tablet 500 mg (A) + 125 mg (B)" with ["Amoxicillin", "Clavulanic acid"] gives
    ("tablet", "Amoxicillin 500 mg|Clavulanic acid 125 mg").

    Returns:
        The form and the strengths as text, or None for everything else (liquids, injections, combination packs, ...).
    """
    text = re.sub(r"\(\s*(?:[A-E]|p)\s*\)", "", one_line(strength_text)).strip()
    amount = r"(\d+(?:\.\d+)?)\s*(mg|mcg|g|gm|IU)"
    found = re.fullmatch(rf"(tablet|capsule)\s*({amount}(?:\s*\+\s*{amount})*)", text, re.I)
    if found is None:
        return None
    form = found.group(1).lower()
    if spelling_key(price_unit) != f"1 {form}":
        return None
    amounts = re.findall(amount, found.group(2), re.I)
    if len(amounts) != len(salts):
        return None
    units = {"mg": "mg", "mcg": "mcg", "g": "g", "gm": "g", "iu": "IU"}
    parts = [
        f"{salt} {number} {units[unit.lower()]}" for salt, (number, unit) in zip(salts, amounts, strict=True)
    ]
    return form, LIST_SEPARATOR.join(parts)


def numbered_price_rows(tables: Iterable[Cells]) -> list[list[str]]:
    """Collect the rows of the first list of the NPPA file, each with its seven cells.

    A row at the bottom of a page can continue on the next page. The rest then stands in a row without a number:

        900. | Zidovudine (A)    | Tablet 300mg(A)+150mg(B) | 1 Tablet | 21.60 | ...
             | + Lamivudine (B)  |                          |          |       |

    It is added to the row before, cell by cell. Without this step, the medicine would silently lose half of its name.

    Raises:
        UnreadableListError: If a number is missing or a row has an unexpected number of cells.
    """
    rows: list[list[str]] = []
    for table in tables:
        for raw in table:
            # Merged cells (None) only occur in the headings of the first page, where they shift the columns.
            present = raw if len(raw) == PRICE_COLUMNS else [cell for cell in raw if cell is not None]
            cells = [one_line(cell or "") for cell in present]
            if len(cells) == PRICE_COLUMNS and cells[0] == "" and rows:
                rows[-1] = [f"{start} {rest}".strip() for start, rest in zip(rows[-1], cells, strict=True)]
                continue
            if not cells or not re.fullmatch(r"\d+\.", cells[0]):
                continue
            number = int(cells[0][:-1])
            if number == 1 and len(rows) > 1:
                return rows  # the next list begins
            if number != len(rows) + 1 or len(cells) != PRICE_COLUMNS:
                raise UnreadableListError(f"after row {len(rows)} came {cells}")
            rows.append(cells)
    return rows


def read_price_ceilings(
    tables: Iterable[Cells], spellings: dict[str, str], document_key: str
) -> tuple[list[Row], list[str]]:
    """Read the first list of the NPPA file: ceiling prices per unit. The later lists have other columns and are not read.

    The rows are numbered 1., 2., 3., ... without gaps. The numbers are used as a check: if one is missing, a row was
    lost, and the whole list is refused. The list ends where the numbers start again from 1.

    Args:
        tables: All tables of the PDF.
        spellings: Known spelling -> salt.
        document_key: The document the rows belong to.

    Returns:
        The rows, and a description of every row that was left out because its price or strength was not readable.

    Raises:
        UnreadableListError: If a number is missing or a row has an unexpected number of cells.
    """
    rows: list[Row] = []
    problems: list[str] = []
    for number_text, medicine, strength_text, price_unit, price, order, order_date in numbered_price_rows(
        tables
    ):
        number = int(number_text[:-1])
        row = {
            "ceiling_key": f"{number:04d}",
            "medicine": medicine,
            "strength_text": strength_text,
            "price_unit": price_unit,
            "dosage_form": "",
            "strengths": "",
            "document_key": document_key,
        }
        try:
            row["price_paise"] = str(paise(price))
            if not (medicine and strength_text and price_unit):
                raise ValueError("an empty cell")
        except ValueError as error:
            problems.append(f"row {number} {medicine} ({order}, {order_date}): {error}")
            continue
        salts = find_salts(medicine, spellings)
        strengths = read_strengths(salts, strength_text, price_unit) if salts else None
        if strengths is not None:
            row["dosage_form"], row["strengths"] = strengths
        rows.append(row)
    return rows, problems


def read_essential_medicines(tables: Iterable[Cells], document_key: str) -> list[Row]:
    """Read the national list. Rows look like: 6.2.1.1 | Amoxicillin | P,S,T | Capsule 250 mg ...

    The number of columns changes from page to page, because empty and merged cells come and go. Therefore the filled cells
    are recognised by their content: the code first, the care levels second to last, the forms last.
    The annexes at the end (added and deleted medicines) begin with a running number without a dot and are skipped.
    """
    rows: list[Row] = []
    for table in tables:
        for raw in table:
            cells = [one_line(cell) for cell in raw if cell and cell.strip()]
            if len(cells) == 1 and rows and DOSAGE_START.match(cells[0]):
                rows[-1]["dosage_forms"] += " " + cells[0]  # the rest of the cell from the page before
            if len(cells) < 4 or not NLEM_CODE.fullmatch(cells[0]):
                continue
            levels = cells[-2].replace(" ", "")
            if not CARE_LEVELS.fullmatch(levels):
                continue
            rows.append(
                {
                    "nlem_code": cells[0],
                    "name": re.sub(r"\s*[*#]+", "", " ".join(cells[1:-2])),
                    "care_levels": levels,
                    "dosage_forms": cells[-1],
                    "salts": "",
                    "document_key": document_key,
                }
            )
    if not rows:
        raise UnreadableListError("no row of the national list was found")
    return rows


def add_salts_from_nlem(tables: Tables, medicines: Sequence[Row], document_key: str) -> list[str]:
    """Add the salts of the national list, connect its medicines with them, and set the classes of its sections.

    Args:
        tables: The snapshot so far; salts, spellings and classes are extended.
        medicines: Rows from read_essential_medicines; their column "salts" is filled.
        document_key: The document they come from.

    Returns:
        Every ingredient that the hand-checked file calls an antimicrobial but the national list puts elsewhere. A person
        should look at those.
    """
    spellings = {row["spelling"]: row["salt"] for row in tables["salt_spellings"]}
    classes = {(row["salt"], row["drug_class"]) for row in tables["salt_classes"]}
    sections_of: dict[str, set[str]] = {}
    for medicine in medicines:
        salts: list[str] = []
        for printed in salt_names(medicine["name"]):
            name = without_brackets(printed) or printed
            salt = spellings.setdefault(spelling_key(name), name)
            if salt == name and name not in {row["name"] for row in tables["salts"]}:
                tables["salts"].append({"name": name, "document_key": document_key})
            salts.append(salt)
        medicine["salts"] = LIST_SEPARATOR.join(sorted(set(salts)))
        for salt in salts:
            sections_of.setdefault(salt, set()).add(medicine["nlem_code"])
            for section, drug_class in CLASS_OF_SECTION.items():
                if medicine["nlem_code"].startswith(section) and (salt, drug_class) not in classes:
                    classes.add((salt, drug_class))
                    tables["salt_classes"].append(
                        {"salt": salt, "drug_class": drug_class, "document_key": document_key}
                    )
    tables["salt_spellings"] = [{"spelling": key, "salt": salt} for key, salt in spellings.items()]
    return sorted(
        salt
        for salt, drug_class in classes
        if drug_class == "antimicrobial"
        and salt in sections_of
        and not any(code.startswith("6.") for code in sections_of[salt])
    )


def read_jan_aushadhi(path: Path, document_key: str) -> list[Row]:
    """Read the Jan Aushadhi list from a CSV file that somebody saved from the official site.

    Raises:
        UnreadableListError: If a column is missing. The names are those of the official page.
    """
    with path.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        missing = [column for column in JAN_AUSHADHI_COLUMNS if column not in (reader.fieldnames or [])]
        if missing:
            raise UnreadableListError(f"{path.name}: missing columns {missing}")
        rows: list[Row] = []
        for entry in reader:
            row = {ours: one_line(entry[theirs] or "") for theirs, ours in JAN_AUSHADHI_COLUMNS.items()}
            price = paise(row["mrp_paise"])
            # The page explains its zeros: "Zero MRP products are under process". No price is not a price of zero.
            row["mrp_paise"] = str(price) if price > 0 else ""
            rows.append(row | {"document_key": document_key})
    return rows
