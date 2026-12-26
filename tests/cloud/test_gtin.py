"""Unit tests for barcode numbers."""

from __future__ import annotations

import pytest

from cloud.catalogue.gtin import check_digit, normalise_gtin

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("digits", "expected"),
    [("629104150021", 3), ("0", 0), ("1", 7), ("400638133393", 1), ("9638507", 4)],
)
def test_known_check_digits(digits: str, expected: int) -> None:
    """The first one is worked out in the function's description; the others are common textbook examples."""
    assert check_digit(digits) == expected


@pytest.mark.parametrize("text", ["", "12a", "12 3", "-1", "൧൨"])
def test_only_plain_digits_are_accepted(text: str) -> None:
    """Letters, spaces, signs and digits of other scripts are refused."""
    with pytest.raises(ValueError, match="expected only digits"):
        check_digit(text)


def test_all_barcode_lengths_get_fourteen_digits() -> None:
    """The same product is found from its short and its long form."""
    assert normalise_gtin("6291041500213") == "06291041500213"
    assert normalise_gtin("06291041500213") == "06291041500213"
    assert normalise_gtin("036000291452") == "00036000291452"
    assert normalise_gtin("96385074") == "00000096385074"


def test_misread_barcodes_are_refused() -> None:
    """A single wrong digit is always noticed, and so is a wrong length."""
    good = "6291041500213"
    for position in range(len(good)):
        for digit in "0123456789":
            misread = good[:position] + digit + good[position + 1 :]
            if misread != good:
                with pytest.raises(ValueError, match="probably misread"):
                    normalise_gtin(misread)
    with pytest.raises(ValueError, match="got 10"):
        normalise_gtin("6291041500")
