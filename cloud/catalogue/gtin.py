"""Barcode numbers (GTINs) and their check digit.

The last digit of a barcode number is calculated from the others. If a digit is mistyped or misread, the
calculation no longer fits, and the number is refused instead of finding the wrong medicine.
"""

from __future__ import annotations

GTIN_LENGTH = 14


def check_digit(digits: str) -> int:
    """Calculate the check digit for a barcode number without its last digit.

    Starting from the right, the digits are multiplied by 3, 1, 3, 1, ... and added up. The check digit is what
    is missing to the next multiple of 10. Example: 629104150021 gives 57, so the check digit is 3.

    Args:
        digits: The number without its check digit; only 0 to 9.

    Raises:
        ValueError: If the text is empty or contains anything but digits.
    """
    # isdecimal alone would also accept digits of other scripts, such as Malayalam ones.
    if not (digits.isascii() and digits.isdecimal()):
        raise ValueError(f"expected only digits, got {digits!r}")
    total = 0
    for position, digit in enumerate(reversed(digits)):
        weight = 3 if position % 2 == 0 else 1
        total += int(digit) * weight
    return -total % 10


def normalise_gtin(barcode: str) -> str:
    """Bring a scanned barcode number to the 14-digit form used in the database.

    Packs carry 8, 12, 13 or 14 digits. Zeros in front make them equally long without changing the check digit,
    so the same product is found whichever form was scanned.

    Args:
        barcode: The scanned number.

    Returns:
        The number with 14 digits.

    Raises:
        ValueError: If the length is not a barcode length, or the check digit is wrong.
    """
    if len(barcode) not in (8, 12, 13, GTIN_LENGTH):
        raise ValueError(f"a barcode number has 8, 12, 13 or 14 digits, got {len(barcode)}")
    if check_digit(barcode[:-1]) != int(barcode[-1]):
        raise ValueError(f"the check digit of {barcode} is wrong; it was probably misread")
    return barcode.zfill(GTIN_LENGTH)
