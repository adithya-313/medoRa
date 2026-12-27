"""Read the code that is printed on a medicine pack, and compare it with what we know about the pack.

Since August 2023 the packs of 300 brands carry a QR code or barcode (Schedule H2 of the Drugs Rules). The law names nine things that
must be inside, but not how they are written. So a scanner delivers very different texts, and this file understands four kinds:

    1. GS1 barcode text   01089012345678941726083110AB12       numbers in front of each part say what follows
    2. GS1 web address    https://example.com/01/08901234567894/10/AB12?17=260831
    3. JSON               {"Batch No": "AB12", "Expiry Date": "08/2026"}
    4. Lines with labels  Batch No: AB12 | Exp: AUG-2026 | Brand Name: Azee 500

WHAT THIS CAN AND CANNOT DO. A copied code on a false pack looks genuine here. We only notice a pack whose code does not fit its own
batch, expiry or product. It is a help, not a proof, and the texts for the counter say so (ADR-010).

Only arithmetic and text, no database. The same rules for the counter are in desktop/src/compliance/pack_codes.ts.
"""

from __future__ import annotations

import calendar
import dataclasses
import json
import re
from collections.abc import Callable, Mapping
from datetime import date
from urllib.parse import parse_qsl, unquote

MATCHES, MISMATCH, UNREADABLE, NOT_SCANNED = "matches", "mismatch", "unreadable", "not_scanned"
# A code longer than this is not a medicine code. A QR code can hold at most 7,089 characters.
MAX_LENGTH = 7_089
# In a GS1 barcode this invisible character ends a part whose length is not fixed (its name is FNC1 or "group separator").
END_OF_PART = "\x1d"
# Some scanners send a mark for the kind of barcode first: ]d2 for GS1 DataMatrix, ]Q3 for GS1 QR, ]C1 for GS1-128.
SCANNER_MARK = re.compile(r"^\][A-Za-z][0-9]")

IS_WEB_ADDRESS = re.compile(r"https?://", re.IGNORECASE)
# What counts as a space. Named one by one, because Python and TypeScript have different ideas of it.
SPACES = " \t\r\n"

# GS1 number -> (our name, fixed length or None). Only the parts that a medicine pack can have are listed.
# Source: GS1 General Specifications, "application identifiers".
GS1_PARTS: dict[str, tuple[str, int | None]] = {
    "01": ("gtin", 14),
    "10": ("batch_number", None),
    "11": ("manufactured_on", 6),
    "17": ("expires_on", 6),
    "21": ("serial_number", None),
    "240": ("product_code", None),
    "710": ("product_code", None),
}
# Labels that makers print, in small letters without spaces and dots -> our name. TO UNDERSTAND A NEW LABEL: add it here.
LABELS: dict[str, str] = {
    "uniqueproductidentificationcode": "product_code",
    "uniqueproductcode": "product_code",
    "productcode": "product_code",
    "upic": "product_code",
    "upc": "product_code",
    "gtin": "gtin",
    "genericname": "generic_name",
    "properandgenericname": "generic_name",
    "properandgenericnameofthedrug": "generic_name",
    "brandname": "brand_name",
    "brand": "brand_name",
    "productname": "brand_name",
    "manufacturer": "manufacturer",
    "manufacturername": "manufacturer",
    "nameandaddressofthemanufacturer": "manufacturer",
    "manufacturernameandaddress": "manufacturer",
    "manufacturedby": "manufacturer",
    "mfgby": "manufacturer",
    "batchnumber": "batch_number",
    "batchno": "batch_number",
    "batch": "batch_number",
    "bno": "batch_number",
    "lotno": "batch_number",
    "lot": "batch_number",
    "dateofmanufacturing": "manufactured_on",
    "dateofmanufacture": "manufactured_on",
    "manufacturingdate": "manufactured_on",
    "mfgdate": "manufactured_on",
    "mfddate": "manufactured_on",
    "mfg": "manufactured_on",
    "mfd": "manufactured_on",
    "dateofexpiry": "expires_on",
    "expirydate": "expires_on",
    "expiry": "expires_on",
    "expdate": "expires_on",
    "exp": "expires_on",
    "manufacturinglicencenumber": "licence_number",
    "manufacturinglicensenumber": "licence_number",
    "manufacturinglicenceno": "licence_number",
    "manufacturinglicenseno": "licence_number",
    "mfglicno": "licence_number",
    "licno": "licence_number",
    "serialnumber": "serial_number",
    "serialno": "serial_number",
}
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


@dataclasses.dataclass(frozen=True)
class PackCode:
    """What a code says. Everything can be missing, because makers leave things out.

    expires_on is always the last day of validity: a code that only names a month means the last day of that month.
    """

    gtin: str | None = None
    product_code: str | None = None
    brand_name: str | None = None
    generic_name: str | None = None
    manufacturer: str | None = None
    batch_number: str | None = None
    manufactured_on: date | None = None
    expires_on: date | None = None
    licence_number: str | None = None
    serial_number: str | None = None


@dataclasses.dataclass(frozen=True)
class ExpectedPack:
    """What medoRa knows from the invoice and the catalogue. None: we do not know it, so it is not compared."""

    batch_number: str
    expires_on: date | None = None
    gtins: tuple[str, ...] = ()
    product_name: str | None = None
    manufacturer: str | None = None


@dataclasses.dataclass(frozen=True)
class CodeCheck:
    """The result of a comparison.

    Attributes:
        result: matches, mismatch or unreadable.
        differences: Names of the parts that differ, such as ("batch_number",).
        compared: Names of the parts that could be compared. The counter shows it, so that "matches" is not trusted too much.
    """

    result: str
    differences: tuple[str, ...] = ()
    compared: tuple[str, ...] = ()


def last_day(year: int, month: int) -> date:
    """The last day of a month. Example: 2028 and 2 give 29 February 2028."""
    return date(year, month, calendar.monthrange(year, month)[1])


def full_year(text: str) -> int:
    """Turn "26" into 2026; "2026" stays. No medicine on sale was made before 2000."""
    return int(text) if len(text) == 4 else 2000 + int(text)


def read_date(text: str, is_expiry: bool) -> date | None:
    """Read a date the way packs print it. India writes the day first.

    Examples:
        "08/2026", "AUG-2026", "Aug 26", "2026-08"     -> 31 August 2026 for an expiry, 1 August for a manufacturing date
        "31/08/2026", "2026-08-31", "31-AUG-2026"      -> that day

    Returns:
        The date, or None if the text is not a date.
    """
    parts = re.findall(r"[0-9]+|[a-z]+", text.lower())
    months = [str(MONTHS.index(part[:3]) + 1) if part[:3] in MONTHS else part for part in parts]
    if not 2 <= len(months) <= 3 or not all(part.isdecimal() for part in months):
        return None
    # The year comes first in "2026-08-31". Everything else has it at the end.
    if len(months[0]) == 4:
        months.reverse()
    *before, year = months
    if len(year) not in (2, 4):
        return None
    try:
        if len(before) == 2:
            return date(full_year(year), int(before[1]), int(before[0]))
        month = int(before[0])
        return last_day(full_year(year), month) if is_expiry else date(full_year(year), month, 1)
    except ValueError:  # a month 13 or a 31 February
        return None


def read_gs1_date(text: str, is_expiry: bool) -> date | None:
    """Read the six digits of a GS1 date: year, month, day. Day 00 means "only the month is known"."""
    if len(text) != 6 or not text.isdecimal():
        return None
    year, month, day = text[:2], text[2:4], text[4:]
    return read_date(f"{month}/{year}" if day == "00" else f"{day}/{month}/{year}", is_expiry)


def make_code(parts: Mapping[str, str], reader: Callable[[str, bool], date | None]) -> PackCode:
    """Build a PackCode from raw texts. Dates are read with the given function; everything else only loses surrounding spaces."""
    values: dict[str, object] = {}
    for name, raw in parts.items():
        text = raw.strip(SPACES)
        if name in ("expires_on", "manufactured_on"):
            values[name] = reader(text, name == "expires_on")
        elif text:
            values[name] = text
    return PackCode(**values)  # type: ignore[arg-type]


def read_gs1_text(text: str) -> dict[str, str] | None:
    """Take a GS1 barcode text apart.

    How it works: read a number such as 01, look up how long its part is, cut the part off, and continue with the rest. A part
    without fixed length ends at the invisible character or at the end of the text.

    Returns:
        The raw parts, or None if the text is not such a barcode.
    """
    # The printed form "(01)08901234567894(10)AB12" is turned into the scanned form first.
    if text.startswith("("):
        text = re.sub(r"\((\d{2,3})\)", END_OF_PART + r"\1", text)
    rest = text.lstrip(END_OF_PART)
    parts: dict[str, str] = {}
    while rest:
        number = next((candidate for candidate in GS1_PARTS if rest.startswith(candidate)), None)
        if number is None:
            return None
        name, length = GS1_PARTS[number]
        rest = rest.removeprefix(number)
        if length is None:
            part, _, rest = rest.partition(END_OF_PART)
        else:
            part, rest = rest[:length], rest[length:]
            if len(part) != length or not part.isdecimal():
                return None
        if not part:
            return None
        parts[name] = part
        rest = rest.lstrip(END_OF_PART)
    return parts or None


def read_web_address(text: str) -> dict[str, str] | None:
    """Read a GS1 web address (GS1 Digital Link), or a normal address whose questions carry labels.

    Examples:
        https://id.gs1.org/01/08901234567894/10/AB12?17=260831
        https://check.example.in/?batch=AB12&exp=08/2026        (the second kind is answered by read_labels)
    """
    if not IS_WEB_ADDRESS.match(text):
        return None
    # Taken apart by hand and not with a library: the libraries of Python and TypeScript disagree about damaged addresses, and the
    # counter must read the same as the cloud. The first three parts between slashes are "https:", nothing, and the computer's name.
    address, _, questions = text.partition("#")[0].partition("?")
    steps = [unquote(step) for step in address.split("/")[3:] if step]
    pairs = list(zip(steps, steps[1:], strict=False)) + parse_qsl(questions)
    found = {GS1_PARTS[number][0]: value for number, value in pairs if number in GS1_PARTS}
    return found if "gtin" in found else None


def label_of(text: str) -> str | None:
    """Our name for a printed label. "Batch No." and "BATCH NO" are the same."""
    return LABELS.get(re.sub(r"[^a-z]", "", text.lower()))


def read_labels(text: str) -> dict[str, str] | None:
    """Read JSON, the questions of a web address, or lines with labels.

    Returns:
        The raw parts, or None if no known label was found.
    """
    pairs: list[tuple[str, str]] = []
    if text.startswith("{"):
        try:
            content = json.loads(text)
        except (json.JSONDecodeError, RecursionError):  # no JSON, or brackets nested a thousand times
            return None
        pairs = [(str(label), str(value)) for label, value in content.items()]
    elif IS_WEB_ADDRESS.match(text):
        # The questions stand behind the first "?". Cutting them off by hand works for damaged addresses too.
        pairs = parse_qsl(text.partition("#")[0].partition("?")[2])
    else:
        for line in re.split(r"[\n\r|;]+", text):
            label, separator, value = re.sub(r"[ \t]*[:=][ \t]*", ":", line, count=1).partition(":")
            if separator:
                pairs.append((label, value))
    found: dict[str, str] = {}
    for label, value in pairs:
        name = label_of(label)
        # The first one wins: a second "Name" further down could belong to something else.
        if name is not None and name not in found:
            found[name] = value
    return found or None


def read_pack_code(text: str) -> PackCode | None:
    """Read whatever the scanner delivered.

    Returns:
        What the code says, or None if it is none of the four kinds. A plain product number (EAN-13) gives None as well: it says
        nothing about batch and expiry, so there is nothing to compare.
    """
    cleaned = SCANNER_MARK.sub("", text.strip(SPACES))
    if not cleaned or len(cleaned) > MAX_LENGTH:
        return None
    gs1 = read_web_address(cleaned) or read_gs1_text(cleaned)
    if gs1 is not None:
        return make_code(gs1, read_gs1_date)
    labelled = read_labels(cleaned)
    return None if labelled is None else make_code(labelled, read_date)


def simple(text: str) -> str:
    """Letters and digits only, in capitals: "ab-12 " and "AB12" are the same batch."""
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def words(text: str) -> set[str]:
    """The words of a name with at least four letters or digits. Short ones such as "mg" and "Ltd" say nothing."""
    return {word for word in re.findall(r"[a-z0-9]+", text.lower()) if len(word) >= 4} - {
        "limited",
        "private",
    }


def compare_pack_code(code: PackCode, expected: ExpectedPack) -> CodeCheck:
    """Compare a code with our own knowledge about the pack.

    Only parts that both sides know are compared. Without batch and expiry in the code nothing can be said, so it counts as
    unreadable and not as a match.

    Example: the invoice says batch AB12, expiry August 2026. A code with AB12 and 08/2026 matches; a code with AB13 does not.
    """
    if code.batch_number is None and code.expires_on is None:
        return CodeCheck(UNREADABLE)
    fits: dict[str, bool] = {}
    if code.batch_number is not None:
        fits["batch_number"] = simple(code.batch_number) == simple(expected.batch_number)
    if code.expires_on is not None and expected.expires_on is not None:
        # Only year and month: packs print the month, and an invoice may say the first or the last day of it.
        ours, theirs = expected.expires_on, code.expires_on
        fits["expires_on"] = (ours.year, ours.month) == (theirs.year, theirs.month)
    if code.gtin is not None and expected.gtins:
        fits["gtin"] = code.gtin.zfill(14) in {gtin.zfill(14) for gtin in expected.gtins}
    names = " ".join(name for name in (code.brand_name, code.generic_name) if name)
    if words(names) and expected.product_name and words(expected.product_name):
        fits["product_name"] = bool(words(names) & words(expected.product_name))
    if code.manufacturer and expected.manufacturer and words(expected.manufacturer):
        fits["manufacturer"] = bool(words(code.manufacturer) & words(expected.manufacturer))
    differences = tuple(name for name, is_equal in fits.items() if not is_equal)
    if not fits:
        return CodeCheck(UNREADABLE)
    return CodeCheck(MISMATCH if differences else MATCHES, differences, tuple(fits))


def check_scan(text: str | None, expected: ExpectedPack) -> CodeCheck:
    """From the scanned text to the result."""
    if text is None:
        return CodeCheck(NOT_SCANNED)
    code = read_pack_code(text)
    return CodeCheck(UNREADABLE) if code is None else compare_pack_code(code, expected)
