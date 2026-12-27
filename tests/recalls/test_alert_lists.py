"""Reading the monthly lists of the authorities. The strange cells below all stood in the lists of October and November 2026."""

from __future__ import annotations

import csv
import io
from datetime import date

import pytest

from cloud.recalls.readers import (
    Alert,
    UnreadableListError,
    batch_numbers,
    product_name,
    read_cdsco_csv,
    tidy,
)

pytestmark = pytest.mark.unit
URL = "https://example.org/list"
NSQ_TITLES = [
    "S.No", "Name of Product", "Batch No", "Manufacturing Date", "Expiry Date", "Manufactured By", "NSQ Result",
    "Reporting Source", "Reporting by Lab/State", "Reporting Month & Year",
]  # fmt: skip
SPURIOUS_TITLES = [
    "S.No", "Name of Product", "Batch No", "Manufacturing Dates ", "Manufacturer Details", "Reporting Source",
    "Reporting by Lab/State", "Reporting Month & Year", "Remarks",
]  # fmt: skip


def make_csv(titles: list[str], *rows: list[str]) -> str:
    """A file as the page would give it."""
    output = io.StringIO()
    csv.writer(output).writerows([titles, *rows])
    return output.getvalue()


def nsq_row(name: str = "Letrozole Tablets IP 2.5mg (Brand Name : NA)", batch: str = "T26E247A") -> list[str]:
    """One row of the list of drugs not of standard quality."""
    return ["1", name, batch, "May-2026", "Apr-2028", "Bajaj Formulations,\nRoorkee", "fails  Dissolution", "CDSCO Labs",
            "CDL, Kolkata", "NOV-2026"]  # fmt: skip


def test_a_row_of_the_central_laboratory() -> None:
    alerts, skipped = read_cdsco_csv(make_csv(NSQ_TITLES, nsq_row()), URL)
    assert skipped == []
    assert alerts == [
        Alert(
            source="cdsco",
            kind="nsq",
            product_name="Letrozole Tablets IP 2.5mg",
            batch_number="T26E247A",
            manufacturer="Bajaj Formulations, Roorkee",
            manufactured_on=date(2026, 5, 1),
            expires_on=date(2028, 4, 30),
            reason="fails Dissolution",
            reference="CDSCO list of drugs not of standard quality, NOV-2026, reported by CDL, Kolkata",
            source_url=URL,
            published_on=date(2026, 11, 30),
        )
    ]


def test_a_counterfeit_has_two_lines_in_one_cell() -> None:
    row = ["1", "Rabies Vaccine (Brand Name : NA)", "1630T092", "Manufacturing Date: Feb-2026\nExpiry Date: Jan-2029",
           "Manufacturer Name: Under Investigation\nManufactured By: X", "State Lab", "Kerala", "NOV-2026", ""]  # fmt: skip
    (alert,), _ = read_cdsco_csv("\ufeff" + make_csv(SPURIOUS_TITLES, row), URL)
    assert (alert.kind, alert.source, alert.manufacturer) == ("spurious", "state", "Under Investigation")
    assert (alert.manufactured_on, alert.expires_on) == (date(2026, 2, 1), date(2029, 1, 31))
    assert alert.reason == "reported as spurious"


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("MD24K21", ["MD24K21"]),
        ("CLX 2518", ["CLX 2518"]),
        ("B/AG/06", ["B/AG/06"]),
        ("01", ["01"]),
        ("MKLD-25026,", ["MKLD-25026"]),
        ("325-864AB;PartA:325-864A,PartB;325-864B", ["325-864AB", "325-864A", "325-864B"]),
        ("A1, A1", ["A1"]),
        ("Not Mentioned", []),
        ("ONTS-Bruised", []),
        ("", []),
    ],
)
def test_batch_cells(cell: str, expected: list[str]) -> None:
    assert batch_numbers(cell) == expected


def test_a_row_without_batch_number_is_reported() -> None:
    """Leaving it out silently would look as if everything had been read."""
    text = make_csv(NSQ_TITLES, nsq_row("Vatachurna", "Not Mentioned"), nsq_row(), nsq_row("", "X1"))
    alerts, skipped = read_cdsco_csv(text, URL)
    assert len(alerts) == 1
    assert skipped == [
        "row 1 (Vatachurna): no batch number in 'Not Mentioned'",
        "row 3 (no name): no batch number in 'X1'",
    ]


def test_several_batches_in_one_row_become_several_alerts() -> None:
    alerts, _ = read_cdsco_csv(make_csv(NSQ_TITLES, nsq_row(batch="A1;B2")), URL)
    assert [alert.batch_number for alert in alerts] == ["A1", "B2"]
    assert len({alert.alert_key for alert in alerts}) == 2


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("Letrozole Tablets IP 2.5mg (Brand Name : NA)", "Letrozole Tablets IP 2.5mg"),
        ("Ramipril Tablets IP (Brand Name : Cardace 5)", "Ramipril Tablets IP (Cardace 5)"),
        ("Vaccine (Freeze Dried ) (Brand Name : NA)", "Vaccine (Freeze Dried )"),
        ("RAMIGO  (Brand Name : Ramigo)", "RAMIGO"),
        ("Soap", "Soap"),
    ],
)
def test_product_names(printed: str, expected: str) -> None:
    assert product_name(printed) == expected


def test_reading_twice_gives_the_same_keys() -> None:
    """The key ignores the row number, because the page sorts its rows anew every month."""
    first, _ = read_cdsco_csv(make_csv(NSQ_TITLES, nsq_row()), URL)
    second, _ = read_cdsco_csv(make_csv(NSQ_TITLES, nsq_row("Other 1", "Z9"), ["7", *nsq_row()[1:]]), URL)
    assert first[0].alert_key == second[1].alert_key != second[0].alert_key


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Name,Batch\nA,B1\n",
        make_csv([title for title in NSQ_TITLES if title != "Expiry Date"], nsq_row()[:4] + nsq_row()[5:]),
        make_csv(NSQ_TITLES, [*nsq_row()[:-1], "last month"]),
    ],
)
def test_a_changed_page_is_an_error(text: str) -> None:
    """An empty answer would look like "no bad batches this month"."""
    with pytest.raises(UnreadableListError):
        read_cdsco_csv(text, URL)


def test_an_empty_list_is_fine_if_the_titles_are_there() -> None:
    """October 2026 had no counterfeit medicines."""
    assert read_cdsco_csv(make_csv(SPURIOUS_TITLES), URL) == ([], [])


def test_words_for_nothing() -> None:
    assert [tidy(text) for text in ("NA", " n/a ", "-", "Nanda", None)] == ["", "", "", "Nanda", ""]


def test_the_invisible_mark_of_excel_does_not_hide_the_first_column() -> None:
    """Without the column S.No the mark stands directly in front of "Name of Product"."""
    text = "\ufeff" + make_csv(NSQ_TITLES[1:], nsq_row()[1:])
    assert len(read_cdsco_csv(text, URL)[0]) == 1


def test_a_counterfeit_names_its_reason_and_its_list() -> None:
    def row(remarks: str) -> list[str]:
        return ["1", "Azee 500", "AB12", "Manufacturing Date: Feb-2026\nExpiry Date: Jan-2029", "Made: somewhere", "State Lab", "",
                "NOV-2026", remarks]  # fmt: skip

    (first, second), _ = read_cdsco_csv(make_csv(SPURIOUS_TITLES, row("Not made by us."), row("")), URL)
    assert (first.reason, second.reason) == ("Not made by us.", "reported as spurious")
    assert first.reference == "CDSCO list of spurious drugs, NOV-2026, reported by unknown"
    assert (first.source, first.manufacturer) == ("state", None)


def test_errors_name_the_problem() -> None:
    """Somebody has to find out from the message what has changed on the page."""
    with pytest.raises(UnreadableListError, match=r"missing columns: \['Batch No'\]"):
        read_cdsco_csv(make_csv([title for title in NSQ_TITLES if title != "Batch No"], nsq_row()[1:]), URL)
    row = nsq_row()
    row[-1] = "soon"
    with pytest.raises(UnreadableListError, match="not a month: 'soon'"):
        read_cdsco_csv(make_csv(NSQ_TITLES, row), URL)
