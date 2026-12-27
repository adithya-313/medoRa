"""Fetching the lists. The answers have the form that the CDSCO's server gave on 27 December 2026."""

from __future__ import annotations

import io
import json
import urllib.request
from datetime import date
from typing import Any

import pytest

from cloud.recalls import __main__ as command
from cloud.recalls import download as module
from cloud.recalls.download import download, fetch, last_months, list_url, read_answer
from cloud.recalls.readers import UnreadableListError, read_cdsco_csv
from tests.recalls.test_alert_lists import NSQ_TITLES, SPURIOUS_TITLES, make_csv

pytestmark = pytest.mark.unit
NSQ_ENTRY = {
    "str_product_name": "Ramipril Tablets IP",
    "str_batch_no": "4NG022",
    "dt_manufacturing_date": "Oct-2024",
    "dt_expiry_date": "Sep-2027",
    "str_manufactured_by": "Example Ltd. Verna, Goa-403722",
    "str_nsq_result": "Content of Ramipril",
    "str_reporting_source": "State Lab",
    "str_reported_by_lab_or_state": "LUCKNOW",
    "dt_reporting_month_year": "NOV-2026",
    "str_brand_name": "Cardace 5",
}
SPURIOUS_ENTRY = {
    "product_name_from_dtl": "Telmisartan 40 mg and Amlodipine 5 mg Tablets I.P.",
    "str_brand_name": "Telma-AM",
    "str_batch_no": "05251007A",
    "dt_manufacturing_date": "Jul-2025",
    "dt_expiry_date": "Jun-2028",
    "str_manufactured_by": "Under Investigation",
    "str_nsq_result": "TEST FOR IDENTIFICATION",
    "str_reporting_source": "State Lab",
    "str_reported_by_lab_or_state": "Government of NCT of Delhi",
    "dt_reporting_month_year": "NOV-2026",
    "str_nsq_remarks": "Purported to be spurious.",
    "str_firm_reply": "Not made by us.",
    "str_spurious_manufactured_by": "Under Investigation",
    "str_spurious_manufacturer_name": "Under Investigation",
}


def answer(*entries: dict[str, Any], total: int | None = None) -> bytes:
    """What the server sends."""
    count = len(entries) if total is None else total
    return json.dumps({"iTotalDisplayRecords": count, "iTotalRecords": count, "aaData": entries}).encode()


def test_the_addresses() -> None:
    assert list_url("nsq", date(2026, 11, 1)).endswith(
        "filteredNsqDrugTable?month=Nov-2026&source=All&tab=nsq"
    )
    assert list_url("spurious", date(2027, 1, 1)).endswith(
        "filteredSpuriousDrugTable?month=Jan-2027&source=All&tab=spurious"
    )


def test_months_go_over_the_turn_of_the_year() -> None:
    assert last_months(date(2027, 1, 31), 3) == [date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1)]


def test_fetched_and_saved_lists_give_the_same_alerts() -> None:
    """Otherwise the same bad batch would be reported twice after a change from files to fetching."""
    nsq = ["1", "Ramipril Tablets IP (Brand Name : Cardace 5)", "4NG022", "Oct-2024", "Sep-2027",
           "Example Ltd. Verna, Goa-403722", "Content of Ramipril", "State Lab", "LUCKNOW", "NOV-2026"]  # fmt: skip
    spurious = ["1", "Telmisartan 40 mg and Amlodipine 5 mg Tablets I.P. (Brand Name : Telma-AM)", "05251007A",
                "Manufacturing Date: Jul-2025\nExpiry Date: Jun-2028",
                "Manufacturer Name: Under Investigation\nManufactured By: Under Investigation", "State Lab",
                "Government of NCT of Delhi", "NOV-2026",
                "NSQ Remark: Purported to be spurious.\nFirm Reply: Not made by us."]  # fmt: skip
    for entry, name, titles, row in (
        (NSQ_ENTRY, "nsq", NSQ_TITLES, nsq),
        (SPURIOUS_ENTRY, "spurious", SPURIOUS_TITLES, spurious),
    ):
        fetched = read_answer(answer(entry), name, "url")
        assert fetched == read_cdsco_csv(make_csv(titles, row), "url")
        assert len(fetched[0]) == 1


def test_a_missing_value_is_no_word_none() -> None:
    """Some rows of October 2026 have null instead of a text."""
    (found,), _ = read_answer(
        answer(NSQ_ENTRY | {"str_manufactured_by": None, "str_brand_name": None}), "nsq", "url"
    )
    assert (found.manufacturer, found.product_name) == (None, "Ramipril Tablets IP")


@pytest.mark.parametrize(
    "content",
    [
        b"<html>Maintenance</html>",
        b"[]",
        b'{"rows": []}',
        b'{"iTotalRecords": 1, "aaData": ["x"]}',
        answer({name: text for name, text in NSQ_ENTRY.items() if name != "str_batch_no"}),
        answer(NSQ_ENTRY, total=305),
    ],
)
def test_a_changed_answer_is_an_error(content: bytes) -> None:
    with pytest.raises(UnreadableListError):
        read_answer(content, "nsq", "url")


def test_all_lists_of_all_months_are_read() -> None:
    """A month without rows is normal: the newest one is published later."""
    asked = []

    def get(url: str) -> bytes:
        asked.append(url)
        return answer(NSQ_ENTRY) if "Nov-2026" in url and "tab=nsq" in url else answer()

    found = download(date(2026, 12, 27), 2, get)
    assert [(name, len(alerts)) for name, alerts, _ in found] == [
        ("nsq 2026-11", 1),
        ("spurious 2026-11", 0),
        ("nsq 2026-12", 0),
        ("spurious 2026-12", 0),
    ]
    assert len(set(asked)) == 4


def test_complete_silence_is_an_error() -> None:
    with pytest.raises(UnreadableListError, match="not a single alert"):
        download(date(2026, 12, 27), 3, lambda _: answer())


class FakeAnswer(io.BytesIO):
    """An answer of a server, with its address."""

    url = module.BASE + "x"


def test_other_servers_and_endless_answers_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    reply = FakeAnswer(b"12345")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *_, **__: reply)
    assert fetch(module.BASE) == b"12345"
    reply = FakeAnswer(b"12345")
    monkeypatch.setattr(module, "MAX_BYTES", 4)
    with pytest.raises(UnreadableListError, match="more than"):
        fetch(module.BASE)
    reply = FakeAnswer(b"1")
    reply.url = "https://example.org/"
    with pytest.raises(UnreadableListError, match="answered by"):
        fetch(module.BASE)


def test_the_command_fetches_three_months(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: dict[str, Any] = {}
    monkeypatch.setattr(command, "download", lambda today, months: asked.update(months=months) or [])
    monkeypatch.setattr(command, "store", lambda database, lists: asked.update(database=database) or 0)
    assert command.main(["pull", "--database", "postgresql://x"]) == 0
    assert asked == {"months": 3, "database": "postgresql://x"}
