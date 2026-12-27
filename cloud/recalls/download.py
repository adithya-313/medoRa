"""Fetch the monthly alert lists straight from the CDSCO, so that nobody has to save files by hand.

The page https://cdsco.gov.in/opencms/opencms/en/Notifications/nsq-drugs/ fills its table from the addresses below. They were looked up on
that page on 27 December 2026; no login is needed. They are not documented, so they may change without notice. Then this file raises an
error instead of saying "no alerts", because silence would look like good news.

The CDSCO's server did not answer from computers outside India in our trials. Run this from India.

Read next: readers.py, which turns the rows into alerts.
"""

from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable
from datetime import date
from typing import Any
from urllib.parse import urlencode

from cloud.catalogue.pack_codes import MONTHS
from cloud.recalls.readers import Alert, UnreadableListError, read_cdsco_rows

BASE = "https://cdscoonline.gov.in/CDSCO/"
# Name of the list -> the last part of its address.
LISTS = {"nsq": "filteredNsqDrugTable", "spurious": "filteredSpuriousDrugTable"}
TIMEOUT_SECONDS = 60
# The largest list so far (October 2026) had 165,000 characters. 100 times that is certainly a mistake.
MAX_BYTES = 16_000_000

# Takes an address and returns what is stored there. Tests pass their own.
Fetch = Callable[[str], bytes]


def list_url(name: str, month: date) -> str:
    """Address of one list. Example: nsq, November 2026 -> ...filteredNsqDrugTable?month=Nov-2026&source=All&tab=nsq."""
    # The page writes months in English. strftime("%b") would follow the language of the computer.
    month_name = f"{MONTHS[month.month - 1].capitalize()}-{month.year}"
    return f"{BASE}{LISTS[name]}?{urlencode({'month': month_name, 'source': 'All', 'tab': name})}"


def last_months(today: date, number: int) -> list[date]:
    """The first days of this month and the ones before, oldest first.

    Several months are read every time, because states report late: on 27 December 2026, 18 states were still missing for November.
    Example: 27 December 2026, 3 -> 1 October, 1 November, 1 December.
    """
    months = []
    for back in range(number - 1, -1, -1):
        # Months counted from year 0, so that January minus one is December of the year before.
        count = today.year * 12 + today.month - 1 - back
        months.append(date(count // 12, count % 12 + 1, 1))
    return months


def fetch(url: str) -> bytes:
    """Read an address.

    Raises:
        OSError: If the server does not answer or refuses.
        UnreadableListError: If the answer is far too long, or came from another server.
    """
    with urllib.request.urlopen(url, timeout=TIMEOUT_SECONDS) as answer:
        if not answer.url.startswith(BASE):
            raise UnreadableListError(f"{url} was answered by {answer.url}")
        content: bytes = answer.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise UnreadableListError(f"{url}: more than {MAX_BYTES} bytes")
    return content


def as_page_row(entry: dict[str, Any], name: str) -> dict[str, str]:
    """Give the values the titles they have on the page, so that both ways of reading share all rules in readers.py.

    Raises:
        KeyError: If a value is missing. The caller turns it into an UnreadableListError.
    """

    def value(key: str) -> str:
        return "" if entry[key] is None else str(entry[key])

    product = value("product_name_from_dtl" if name == "spurious" else "str_product_name")
    row = {
        "Name of Product": f"{product} (Brand Name : {value('str_brand_name') or 'NA'})",
        "Batch No": value("str_batch_no"),
        "Reporting Source": value("str_reporting_source"),
        "Reporting by Lab/State": value("str_reported_by_lab_or_state"),
        "Reporting Month & Year": value("dt_reporting_month_year"),
    }
    made, expires = value("dt_manufacturing_date"), value("dt_expiry_date")
    if name == "nsq":
        return row | {
            "Manufacturing Date": made,
            "Expiry Date": expires,
            "Manufactured By": value("str_manufactured_by"),
            "NSQ Result": value("str_nsq_result"),
        }
    return row | {
        "Manufacturing Dates": f"Manufacturing Date: {made}\nExpiry Date: {expires}",
        "Manufacturer Details": f"Manufacturer Name: {value('str_spurious_manufacturer_name')}\n"
        f"Manufactured By: {value('str_spurious_manufactured_by')}",
        "Remarks": f"NSQ Remark: {value('str_nsq_remarks')}\nFirm Reply: {value('str_firm_reply')}",
    }


def read_answer(content: bytes, name: str, source_url: str) -> tuple[list[Alert], list[str]]:
    """Turn the server's answer into alerts.

    Returns:
        The alerts, and one sentence for every row that had to be left out.

    Raises:
        UnreadableListError: If the answer does not have the known form.
    """
    try:
        # The server says ISO-8859-1 in its answer. Every byte is a character there, so this step cannot fail.
        answer = json.loads(content.decode("iso-8859-1"))
        entries = answer["aaData"]
        announced = answer["iTotalRecords"]
        rows = [as_page_row(entry, name) for entry in entries]
    except (ValueError, KeyError, TypeError) as problem:
        raise UnreadableListError(f"{source_url}: unknown form of answer ({problem!r})") from problem
    if len(rows) != announced:
        raise UnreadableListError(f"{source_url}: {len(rows)} rows, but {announced} were announced")
    return read_cdsco_rows(rows, source_url)


def download(today: date, months: int, get: Fetch = fetch) -> list[tuple[str, list[Alert], list[str]]]:
    """Fetch all lists of the last months.

    Args:
        today: Today in India.
        months: How many months, this one included.
        get: Reads an address.

    Returns:
        For every list its name, such as "nsq Nov-2026", the alerts, and the rows that were left out.

    Raises:
        UnreadableListError: If a list has an unknown form, or if all months together have no substandard drug at all. In real
            life there are about 300 a month, so nothing at all means that the addresses have changed.
    """
    found = []
    for month in last_months(today, months):
        for name in LISTS:
            url = list_url(name, month)
            alerts, left_out = read_answer(get(url), name, url)
            found.append((f"{name} {month:%Y-%m}", alerts, left_out))
    if not any(alerts for label, alerts, _ in found if label.startswith("nsq")):
        raise UnreadableListError(f"not a single alert in {months} months; the page has probably changed")
    return found
