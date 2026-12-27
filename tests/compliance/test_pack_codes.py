"""Codes on packs: the four ways they are written, and the comparison with the invoice."""

from __future__ import annotations

import calendar
import dataclasses
import json
from datetime import date

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cloud.catalogue.pack_codes import (
    MATCHES,
    MISMATCH,
    NOT_SCANNED,
    UNREADABLE,
    ExpectedPack,
    PackCode,
    check_scan,
    compare_pack_code,
    read_date,
    read_pack_code,
)

pytestmark = pytest.mark.unit
FNC1 = "\x1d"
AUGUST = date(2026, 8, 31)
PACK = ExpectedPack("AB12", AUGUST, ("08901234567894",), "Azee 500 Tablet", "Cipla Ltd")
FULL = PackCode(gtin="08901234567894", batch_number="AB12", expires_on=AUGUST)


@pytest.mark.parametrize(
    "text",
    [
        "01089012345678941726083110AB12",
        f"010890123456789410AB12{FNC1}17260831",
        "01089012345678941726080010AB12",  # day 00: only the month is printed
        f"]d2{FNC1}01089012345678941726083110AB12",
        "(01)08901234567894(17)260831(10)AB12",
        "https://id.gs1.org/01/08901234567894/10/AB12?17=260831",
        "HTTPS://example.in/01/08901234567894/10/AB12?17=260831&x=1",
    ],
)
def test_gs1_codes(text: str) -> None:
    assert read_pack_code(text) == FULL


@pytest.mark.parametrize(
    "text",
    [
        json.dumps({"Batch No.": "AB12", "Expiry Date": "08/2026", "Brand Name": "Azee 500"}),
        "Batch No: AB12\nExpiry Date: AUG-2026\nBrand Name: Azee 500",
        "BATCH NO : AB12 | EXP : 31/08/2026 | BRAND NAME : Azee 500",
        "Batch Number=AB12;Date of Expiry=2026-08-31;Brand=Azee 500;Colour=red",
        "https://verify.example.in/p?batch=AB12&exp=Aug+2026&brand=Azee%20500",
    ],
)
def test_labelled_codes(text: str) -> None:
    assert read_pack_code(text) == PackCode(batch_number="AB12", expires_on=AUGUST, brand_name="Azee 500")


def test_all_nine_things_the_law_names() -> None:
    """Rule 96(7): eight since 2023, and the excipients, which are only text for people."""
    code = read_pack_code(
        "Unique Product Identification Code: X-9\nProper and Generic Name of the Drug: Azithromycin Tablets IP\n"
        "Brand Name: Azee 500\nName and Address of the Manufacturer: Cipla Ltd: Goa\nBatch Number: AB12\n"
        "Date of Manufacturing: 09/2024\nDate of Expiry: 08/2026\nManufacturing Licence Number: 25/UA/2010\nExcipients: starch"
    )
    assert code == PackCode(
        product_code="X-9",
        generic_name="Azithromycin Tablets IP",
        brand_name="Azee 500",
        manufacturer="Cipla Ltd: Goa",
        batch_number="AB12",
        manufactured_on=date(2024, 9, 1),
        expires_on=AUGUST,
        licence_number="25/UA/2010",
    )


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "8901234567894",  # a plain product number says nothing about the batch
        "https://example.in/about",
        "hello world",
        "{not json",
        "01089012345678941726083",  # cut off in the middle
        "010890123456789499XYZ",  # unknown part: guessing where it ends would be dangerous
        "Batch AB12",  # no separator, so it is no label
        "x" * 7_090,
        "http://[bad/1/08901234567894",  # damaged addresses once stopped the program
        "https://x]y?colour=red",
        '{"a":' * 1_400,
    ],
)
def test_other_texts_are_not_guessed(text: str) -> None:
    assert read_pack_code(text) is None
    assert check_scan(text, PACK).result == UNREADABLE


def test_a_damaged_computer_name_does_not_hide_the_code() -> None:
    """The name in front does not matter for the medicine. What follows it is still readable."""
    code = read_pack_code("http://[bad/01/08901234567894/10/AB12")
    assert code is not None
    assert (code.gtin, code.batch_number) == ("08901234567894", "AB12")


@pytest.mark.parametrize(
    ("text", "expiry", "made"),
    [
        ("08/2026", AUGUST, date(2026, 8, 1)),
        ("8-26", AUGUST, date(2026, 8, 1)),
        ("AUG-2026", AUGUST, date(2026, 8, 1)),
        ("August 26", AUGUST, date(2026, 8, 1)),
        ("2026-08", AUGUST, date(2026, 8, 1)),
        ("05/08/2026", date(2026, 8, 5), date(2026, 8, 5)),  # day first, as in India
        ("5-AUG-2026", date(2026, 8, 5), date(2026, 8, 5)),
        ("2026-08-05", date(2026, 8, 5), date(2026, 8, 5)),
        ("02/2028", date(2028, 2, 29), date(2028, 2, 1)),
        ("13/2026", None, None),
        ("31/02/2026", None, None),
        ("2026", None, None),
        ("24 months from Mfd", None, None),
        ("", None, None),
    ],
)
def test_dates_on_packs(text: str, expiry: date | None, made: date | None) -> None:
    assert (read_date(text, True), read_date(text, False)) == (expiry, made)


@pytest.mark.parametrize(
    ("changes", "result", "differences"),
    [
        ({}, MATCHES, ()),
        ({"batch_number": "ab-12"}, MATCHES, ()),
        ({"batch_number": "AB13"}, MISMATCH, ("batch_number",)),
        ({"expires_on": date(2026, 8, 1)}, MATCHES, ()),  # same month
        ({"expires_on": date(2027, 8, 31)}, MISMATCH, ("expires_on",)),
        ({"gtin": "8901234567894"}, MATCHES, ()),
        ({"gtin": "08901234567887"}, MISMATCH, ("gtin",)),
        ({"brand_name": "AZEE"}, MATCHES, ()),
        ({"brand_name": "Dolo 650"}, MISMATCH, ("product_name",)),
        ({"brand_name": "Dolo 650", "generic_name": "Azee tablet"}, MATCHES, ()),
        ({"manufacturer": "CIPLA LTD, Goa"}, MATCHES, ()),
        ({"manufacturer": "Unknown Labs"}, MISMATCH, ("manufacturer",)),
        ({"batch_number": None}, MATCHES, ()),
        ({"batch_number": None, "expires_on": None}, UNREADABLE, ()),
        (
            {"batch_number": "X", "expires_on": date(2020, 1, 31), "gtin": "1"},
            MISMATCH,
            ("batch_number", "expires_on", "gtin"),
        ),
    ],
)
def test_comparison(changes: dict[str, object], result: str, differences: tuple[str, ...]) -> None:
    check = compare_pack_code(dataclasses.replace(FULL, **changes), PACK)  # type: ignore[arg-type]
    assert (check.result, check.differences) == (result, differences)


def test_what_we_do_not_know_is_not_compared() -> None:
    """The counter shows what was compared, so that "matches" is not trusted too much."""
    unknown = ExpectedPack("AB12")
    assert compare_pack_code(FULL, unknown).compared == ("batch_number",)
    only_expiry = PackCode(expires_on=AUGUST)
    assert compare_pack_code(only_expiry, unknown).result == UNREADABLE
    assert check_scan(None, PACK).result == NOT_SCANNED


BATCH = st.text("ABCDEFGHJKLMNPQRSTUVWXYZ0123456789", min_size=1, max_size=20)


@given(
    gtin=st.from_regex(r"[0-9]{14}", fullmatch=True),
    batch=BATCH,
    month=st.dates(date(2024, 1, 1), date(2049, 12, 31)),
    batch_first=st.booleans(),
)
def test_every_gs1_code_is_read_back(gtin: str, batch: str, month: date, batch_first: bool) -> None:
    """Whatever stands in it, and in whichever order the maker wrote it."""
    expires_on = month.replace(day=calendar.monthrange(month.year, month.month)[1])
    dated = f"17{expires_on:%y%m%d}"
    text = f"01{gtin}10{batch}{FNC1}{dated}" if batch_first else f"01{gtin}{dated}10{batch}"
    code = read_pack_code(text)
    assert code == PackCode(gtin=gtin, batch_number=batch, expires_on=expires_on)
    assert check_scan(text, ExpectedPack(batch, expires_on, (gtin,))).result == MATCHES
    assert check_scan(text, ExpectedPack(batch + "9", expires_on, (gtin,))).differences == ("batch_number",)


@given(st.text(max_size=300))
def test_no_text_makes_the_reader_fail(text: str) -> None:
    """A scanner can deliver anything. The answer may be "unreadable", but the counter must go on."""
    assert check_scan(text, PACK).result in (MATCHES, MISMATCH, UNREADABLE)


def test_words_that_every_company_uses_prove_nothing() -> None:
    """Two makers are not the same because both are a "Private Limited"."""
    pack = dataclasses.replace(PACK, manufacturer="Cipla Private Limited")
    found = compare_pack_code(dataclasses.replace(FULL, manufacturer="Other Private Limited"), pack)
    assert found.differences == ("manufacturer",)


def test_the_longest_code_that_is_read() -> None:
    """7,089 characters fit into the biggest QR code. A longer text is no code."""
    start = "Batch No: AB12\nColour: "
    longest = start + "x" * (7_089 - len(start))
    assert read_pack_code(longest) is not None
    assert read_pack_code(longest + "x") is None


def test_only_the_first_question_mark_begins_the_questions() -> None:
    code = read_pack_code("https://example.in/p?batch=AB12&exp=08/2026&note=what?&x=1#exp")
    assert code is not None
    assert (code.batch_number, code.expires_on) == ("AB12", AUGUST)
