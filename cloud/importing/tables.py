"""Read a table that another program has written: CSV with any separator, or an Excel workbook.

Every program names its columns differently. COLUMNS knows the usual names, among them those that Marg users see on their screens. We have no
real export of Marg yet, so its list is a guess that must be checked with the first real file (docs/purchasing/README.md).

    "Item Name","Batch","Exp.","MRP","Qty"        -->        name, batch_number, expires_on, mrp, packs

Values stay texts here. The functions read_money, read_day and read_count turn them into numbers and days, or say in words what is wrong.
"""

from __future__ import annotations

import calendar
import csv
import io
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import openpyxl

MAX_ROWS = 100_000
# Our name -> the names that others use, in small letters without signs.
COLUMNS: dict[str, tuple[str, ...]] = {
    "name": (
        "name",
        "item name",
        "item",
        "product",
        "product name",
        "particulars",
        "description",
        "medicine",
    ),
    "manufacturer": ("manufacturer", "company", "mfg company", "mfr", "make", "brand company"),
    "gtin": ("gtin", "barcode", "bar code", "ean", "product code"),
    "hsn_code": ("hsn code", "hsn", "hsn sac"),
    "gst": ("gst", "gst percent", "tax", "tax percent", "gst rate"),
    "schedule": ("schedule", "drug schedule", "sch"),
    "base_unit": ("base unit", "unit", "uom"),
    "units_per_pack": ("units per pack", "pack size", "conv", "conversion", "pack", "packing"),
    "batch_number": ("batch number", "batch", "batch no", "b no", "lot"),
    "expires_on": ("expires on", "expiry", "exp", "exp date", "expiry date"),
    "mrp": ("mrp", "m r p"),
    "purchase_price": ("purchase price", "purchase rate", "p rate", "ptr", "rate", "cost"),
    "units": ("units", "loose qty", "total units", "tablets"),
    "packs": ("packs", "qty", "quantity", "stock", "closing stock", "cl stock", "strips"),
    "free_packs": ("free packs", "free", "free qty", "scheme qty"),
    "discount": ("discount", "disc", "disc amount"),
    "supplier": ("supplier", "party", "distributor", "party name"),
    "received_units": ("received units",),
}
FIELD_OF = {word: field for field, words in COLUMNS.items() for word in words}
NOTHING = ("", "-", "na", "n/a", "nil", "none")


class TableError(ValueError):
    """The file cannot be read as a table, or a value has a wrong form."""


def simple(header: str) -> str:
    """ "Exp. Date" -> "exp date", "GST %" -> "gst"."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", header.lower()).split())


def read_text(content: bytes) -> str:
    """Bytes to text. Old Windows programs write CP1252; everything newer writes UTF-8."""
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError:
        return content.decode("cp1252", errors="replace")


def rows_of_csv(content: bytes) -> list[list[str]]:
    """The rows of a text table. The separator is the sign that appears most often in the first line with several columns."""
    text = read_text(content)
    first = next((line for line in text.splitlines() if sum(line.count(sign) for sign in ",;\t|") > 0), "")
    separator = max(",;\t|", key=first.count)
    return [[cell.strip() for cell in row] for row in csv.reader(io.StringIO(text), delimiter=separator)]


def rows_of_workbook(content: bytes) -> list[list[str]]:
    """The rows of the first sheet. Formulas count with their last result."""
    book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    sheet = book.worksheets[0]
    rows = []
    for row in sheet.iter_rows(max_row=MAX_ROWS + 50, values_only=True):
        cells = [cell.date().isoformat() if isinstance(cell, datetime) else cell for cell in row]
        rows.append(["" if cell is None else str(cell).strip() for cell in cells])
    book.close()
    return rows


def fields_of(row: list[str]) -> list[str | None]:
    """What every column of a header means. None: a column that we do not need."""
    return [FIELD_OF.get(simple(cell)) for cell in row]


def find_header(rows: list[list[str]]) -> int:
    """The position of the row with the names of the columns."""
    for position, row in enumerate(rows[:50]):
        known = {field for field in fields_of(row) if field is not None}
        if len(known) >= 3 and "name" in known:
            return position
    raise TableError("no row with known column names was found, such as Name, Batch, Expiry, MRP")


def read_table(content: bytes, file_name: str) -> list[dict[str, str]]:
    """Read a file into rows with our field names.

    Programs like to write the name of the shop and a date above the table. So the header is the first row in which at least three columns
    are known. Rows without a name (sums, empty lines) are left out.

    Raises:
        TableError: If no such header is found, or the file is too long.
    """
    try:
        rows = rows_of_workbook(content) if content[:2] == b"PK" else rows_of_csv(content)
    except (csv.Error, zipfile.BadZipFile, KeyError, ValueError, OSError) as error:
        raise TableError(f"{file_name} cannot be read as a table") from error
    position = find_header(rows)
    fields, body = fields_of(rows[position]), rows[position + 1 :]
    if len(body) > MAX_ROWS:
        raise TableError(f"the file has more than {MAX_ROWS} rows")
    found = []
    for row in body:
        values: dict[str, str] = {}
        for field, cell in zip(fields, row, strict=False):
            # If two columns mean the same, the first one that is filled counts.
            if field is not None and cell and field not in values:
                values[field] = cell
        if values.get("name"):
            found.append(values)
    return found


def read_money(text: str | None, what: str) -> int | None:
    """Rupees to paise. Example: "1,234.50" or "₹ 1234.5" -> 123450. None: nothing is written there."""
    cleaned = re.sub(r"[₹,\s]|rs\.?", "", (text or "").lower())
    if cleaned in NOTHING:
        return None
    try:
        amount = Decimal(cleaned) * 100
    except InvalidOperation as error:
        raise TableError(f"{what} {text} is no amount") from error
    if amount < 0 or amount != amount.to_integral_value():
        raise TableError(f"{what} {text} is negative or smaller than a paisa")
    return int(amount)


def read_count(text: str | None, what: str) -> int | None:
    """A whole number. Example: "10.00" -> 10, "1x10" and "10's" -> 10 (packing). None: nothing is written there."""
    cleaned = (text or "").strip().lower().replace(",", "")
    if cleaned in NOTHING:
        return None
    packing = re.fullmatch(r"(?:1\s*[x*]\s*)?(\d+)\s*(?:'?s|tab|cap|ml|gm?|pcs?)?", cleaned)
    if packing is not None:
        return int(packing.group(1))
    try:
        number = Decimal(cleaned)
    except InvalidOperation as error:
        raise TableError(f"{what} {text} is no number") from error
    if number != number.to_integral_value() or number < 0:
        raise TableError(f"{what} {text} is not a whole number")
    return int(number)


def read_percent(text: str | None) -> int | None:
    """ "5", "5%" or "5.00" -> 500 basis points."""
    cleaned = (text or "").replace("%", "").strip()
    if cleaned.lower() in NOTHING:
        return None
    try:
        rate = Decimal(cleaned) * 100
    except InvalidOperation as error:
        raise TableError(f"GST {text} is no percentage") from error
    if not 0 <= rate <= 10_000 or rate != rate.to_integral_value():
        raise TableError(f"GST {text} is no percentage")
    return int(rate)


def last_day(year: int, month: int) -> date:
    """An expiry without a day means the last day of the month."""
    if not 1 <= month <= 12:
        raise TableError(f"there is no month {month}")
    return date(year, month, calendar.monthrange(year, month)[1])


MONTHS = {name.lower(): number for number, name in enumerate(calendar.month_abbr) if name}


def read_day(text: str | None) -> date | None:
    """An expiry in one of the usual forms: 2028-03-31, 31/03/2028, 31-03-28, 03/28, 03/2028, Mar-28. India writes the day before the month."""
    cleaned = (text or "").strip().lower()
    if cleaned in NOTHING:
        return None
    if match := re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", cleaned):
        year, month, day = (int(part) for part in match.groups())
    elif match := re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4}|\d{2})", cleaned):
        day, month, year = (int(part) for part in match.groups())
    elif match := re.fullmatch(r"(\d{1,2})[/.-](\d{4}|\d{2})", cleaned):
        return last_day(full_year(int(match.group(2))), int(match.group(1)))
    elif match := re.fullmatch(r"([a-z]{3})[a-z]*[/. -]*(\d{4}|\d{2})", cleaned):
        return last_day(full_year(int(match.group(2))), MONTHS.get(match.group(1), 0))
    else:
        raise TableError(f"{text} is no day that we understand")
    try:
        return date(full_year(year), month, day)
    except ValueError as error:
        raise TableError(f"{text} is no day") from error


def full_year(year: int) -> int:
    """28 -> 2028."""
    return year + 2000 if year < 100 else year
