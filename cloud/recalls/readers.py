"""Turn a list of an authority into alerts.

The central authority (CDSCO) shows its monthly lists as a table at https://cdsco.gov.in/opencms/opencms/en/Notifications/nsq-drugs/.
This file reads that table, saved as CSV with the page's own column titles. Two kinds exist:

    not of standard quality    one column each for manufacturing and expiry date
    spurious (counterfeit)     both dates in one cell: "Manufacturing Date: Feb-2026 <new line> Expiry Date: Jan-2029"

Nothing is guessed. A row without a usable batch number cannot be matched with any shelf; it is reported and left out.

Read next: inbox.py, which stores the alerts. The database compares them with all shelves (migration 0016).
"""

from __future__ import annotations

import csv
import dataclasses
import hashlib
import re
from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any

from cloud.catalogue.pack_codes import last_day, read_date, simple

MONTH = "Reporting Month & Year"
PRODUCT, BATCH = "Name of Product", "Batch No"
# Titles that only one of the two kinds has.
NSQ_COLUMNS = ("Manufacturing Date", "Expiry Date", "Manufactured By", "NSQ Result")
SPURIOUS_COLUMNS = ("Manufacturing Dates", "Manufacturer Details", "Remarks")


class UnreadableListError(Exception):
    """The file does not look like one of the known lists. Reading it anyway could miss a dangerous batch."""


@dataclasses.dataclass(frozen=True)
class Alert:
    """One bad batch. See the table safety_alerts for the meaning of every value."""

    source: str
    kind: str
    product_name: str
    batch_number: str
    manufacturer: str | None
    manufactured_on: date | None
    expires_on: date | None
    reason: str
    reference: str
    source_url: str | None
    published_on: date
    recall_class: int | None = None
    was_read_exactly: bool = True

    @property
    def alert_key(self) -> str:
        """The same for the same row of the same list, so that a list can be read twice without doubling anything.

        Two laboratories can report the same batch in the same month for different reasons. Both stay, so the reason is part of it.
        """
        parts = (
            self.source,
            self.kind,
            self.product_name.lower(),
            simple(self.batch_number),
            (self.manufacturer or "").lower(),
            self.reason.lower(),
            self.published_on.isoformat(),
        )
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()


def tidy(value: str | None) -> str:
    """Single spaces, no line breaks. "NA" and similar words mean "nothing"."""
    text = " ".join((value or "").split())
    return "" if text.lower() in ("na", "n/a", "nil", "-", "--") else text


def product_name(printed: str) -> str:
    """Take the brand out of its label.

    Examples:
        "Letrozole Tablets IP 2.5mg (Brand Name : NA)"     -> "Letrozole Tablets IP 2.5mg"
        "Ramipril Tablets IP (Brand Name : Cardace 5)"     -> "Ramipril Tablets IP (Cardace 5)"
    """
    match = re.fullmatch(r"(.*?)\s*\(\s*Brand Name\s*:\s*(.*)\)\s*", tidy(printed), re.IGNORECASE)
    if match is None:
        return tidy(printed)
    name, brand = tidy(match[1]), tidy(match[2])
    return f"{name} ({brand})" if brand and brand.lower() != name.lower() else name


def batch_numbers(printed: str) -> list[str]:
    """The batch numbers of a cell. Usually one; sometimes several, sometimes none.

    Examples:
        "MD24K21"                                          -> ["MD24K21"]
        "325-864AB;PartA:325-864A,PartB;325-864B"          -> ["325-864AB", "325-864A", "325-864B"]
        "Not Mentioned"                                    -> []
    """
    found: list[str] = []
    for part in re.split(r"[;,]", printed):
        number = tidy(re.sub(r"^\s*(?:part|kit)\s*[a-z]?\s*:", "", part, flags=re.IGNORECASE))
        # A batch number always has a digit. Words such as "Not Mentioned" and "Part B" have none.
        if any(sign.isdigit() for sign in number) and number not in found:
            found.append(number)
    return found


def last_day_of_month(printed: str) -> date:
    """The last day of the month the list is about, such as NOV-2026. The page does not name the exact day of publication.

    Raises:
        UnreadableListError: If the text is no month.
    """
    found = read_date(printed, is_expiry=True)
    if found is None:
        raise UnreadableListError(f"not a month: {printed!r}")
    return last_day(found.year, found.month)


def labelled(cell: str, label: str) -> str:
    """One line of a cell with several labelled lines: "Expiry Date: Jan-2029"."""
    match = re.search(rf"^\s*{re.escape(label)}\s*:(.*)$", cell, re.IGNORECASE | re.MULTILINE)
    return tidy(match[1]) if match else ""


def details_of(row: Mapping[str, str], is_spurious: bool) -> dict[str, Any]:
    """The part of an alert that is written differently in the two kinds of lists."""
    if is_spurious:
        dates, maker = row["Manufacturing Dates"], row["Manufacturer Details"]
        return {
            "kind": "spurious",
            "manufacturer": labelled(maker, "Manufacturer Name") or None,
            "manufactured_on": read_date(labelled(dates, "Manufacturing Date"), is_expiry=False),
            "expires_on": read_date(labelled(dates, "Expiry Date"), is_expiry=True),
            "reason": tidy(row["Remarks"]) or "reported as spurious",
        }
    return {
        "kind": "nsq",
        "manufacturer": tidy(row["Manufactured By"]) or None,
        "manufactured_on": read_date(row["Manufacturing Date"], is_expiry=False),
        "expires_on": read_date(row["Expiry Date"], is_expiry=True),
        "reason": tidy(row["NSQ Result"]) or "not of standard quality",
    }


def read_cdsco_rows(
    rows: Iterable[Mapping[str, str | None]], source_url: str
) -> tuple[list[Alert], list[str]]:
    """Read the rows of one monthly list.

    Args:
        rows: One mapping per row: title of the column -> text.
        source_url: Address of the page.

    Returns:
        The alerts, and one sentence for every row that had to be left out.

    Raises:
        UnreadableListError: If a column is missing or the list is of no known kind. The page has probably changed.
    """
    alerts: list[Alert] = []
    skipped: list[str] = []
    for position, raw in enumerate(rows, start=1):
        row = {str(title).strip(): text or "" for title, text in raw.items()}
        is_spurious = "Remarks" in row
        needed = {PRODUCT, BATCH, MONTH, *(SPURIOUS_COLUMNS if is_spurious else NSQ_COLUMNS)}
        if not needed <= set(row):
            raise UnreadableListError(f"missing columns: {sorted(needed - set(row))}")
        numbers = batch_numbers(row[BATCH])
        name = product_name(row[PRODUCT])
        if not numbers or not name:
            skipped.append(f"row {position} ({name or 'no name'}): no batch number in {tidy(row[BATCH])!r}")
            continue
        laboratory = tidy(row.get("Reporting by Lab/State"))
        list_name = "spurious drugs" if is_spurious else "drugs not of standard quality"
        for number in numbers:
            alerts.append(
                Alert(
                    source="state" if "state" in row.get("Reporting Source", "").lower() else "cdsco",
                    product_name=name,
                    batch_number=number,
                    reference=f"CDSCO list of {list_name}, {tidy(row[MONTH])}, reported by {laboratory or 'unknown'}",
                    source_url=source_url,
                    published_on=last_day_of_month(row[MONTH]),
                    **details_of(row, is_spurious),
                )
            )
    return alerts, skipped


def read_cdsco_csv(text: str, source_url: str) -> tuple[list[Alert], list[str]]:
    """Read a saved list. Excel puts an invisible mark in front of the first title; it is removed.

    Raises:
        UnreadableListError: Also for a file without any titles, because "nothing found" would look like good news.
    """
    reader = csv.DictReader(text.removeprefix("\ufeff").splitlines(keepends=True))
    if not reader.fieldnames or PRODUCT not in [title.strip() for title in reader.fieldnames]:
        raise UnreadableListError("this file has no column 'Name of Product'")
    return read_cdsco_rows(list(reader), source_url)
