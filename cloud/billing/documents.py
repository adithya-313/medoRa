"""GST registration numbers, bill numbers and the e-invoice file. Only text and rules, no database.

BILL NUMBERS. Rule 46(b) of the CGST Rules asks for a consecutive number of at most 16 characters (letters, digits, "-" and
"/") that is unique for the financial year. All shops of a business in one state share one GST registration, so two shops must
not both write bill 1. Therefore every number begins with the shop's own prefix:

    K1/2627/000123    shop K1, financial year April 2026 to March 2027, 123rd bill
    K1C/2627/000004   4th credit note of the same shop

E-INVOICE. A business whose yearly turnover was above ₹5 crore must register its bills to other businesses with the government,
which answers with a number (IRN) and a QR code. This module only builds the file. Sending it needs the shop's own login at the
government's portal and is not built yet.

Read next: storage.py, which gives out the numbers.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Sequence
from datetime import date
from typing import Any

from cloud.billing.pricing import PricedBill, PricedLine

GSTIN_PATTERN = re.compile(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]")
CHECK_CHARACTERS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
MAX_NUMBER_LENGTH = 16
# Units the e-invoice portal knows (UQC). Everything else is counted in NOS, "numbers".
UNIT_CODES = {"tablet": "TBS", "ml": "MLT", "g": "GMS", "piece": "PCS", "bottle": "BTL"}


class DocumentError(ValueError):
    """A number or e-invoice cannot be built from these values."""


def is_valid_gstin(gstin: str) -> bool:
    """Check format and check character of a GST registration number.

    The last character is calculated from the 14 before it. Their values (0 to 35) are multiplied by 1, 2, 1, 2, ...; from every
    product, the two "digits" of the number system with 36 digits are added. The check character fills up to the next 36.

    Example: 27AAPFU0939F1ZV is valid; with a wrong last letter it is not.
    """
    if not GSTIN_PATTERN.fullmatch(gstin):
        return False
    total = 0
    for position, character in enumerate(gstin[:14]):
        product = CHECK_CHARACTERS.index(character) * (1 if position % 2 == 0 else 2)
        total += product // 36 + product % 36
    return CHECK_CHARACTERS[-total % 36] == gstin[14]


def financial_year(day: date) -> str:
    """The Indian financial year of a day: 31 March 2027 gives "2627", 1 April 2027 gives "2728".

    Args:
        day: The day in Indian time. A bill of 1 April, 00:10 belongs to the new year, although it is still 31 March in UTC.
    """
    first = day.year if day.month >= 4 else day.year - 1
    return f"{first % 100:02d}{(first + 1) % 100:02d}"


def format_number(prefix: str, is_credit_note: bool, year: str, serial: int) -> str:
    """Build a number like K1/2627/000123.

    Raises:
        DocumentError: If it would be longer than the law allows.
    """
    number = f"{prefix}{'C' if is_credit_note else ''}/{year}/{serial:06d}"
    if len(number) > MAX_NUMBER_LENGTH:
        raise DocumentError(f"{number} has more than {MAX_NUMBER_LENGTH} characters")
    return number


@dataclasses.dataclass(frozen=True)
class Party:
    """Seller or buyer of an e-invoice. state_code: the first two digits of the GSTIN, 32 for Kerala."""

    gstin: str
    legal_name: str
    address: str
    place: str
    pin_code: int

    @property
    def state_code(self) -> str:
        """Two digits of the state."""
        return self.gstin[:2]


@dataclasses.dataclass(frozen=True)
class InvoiceItem:
    """What an e-invoice says about a line in addition to its price."""

    name: str
    hsn_code: str
    units: int
    base_unit: str
    gst_rate_basis_points: int
    batch_number: str
    expires_on: date | None


def rupees(paise: int) -> float:
    """The portal wants rupees as a number with two decimals. Only for the file; nothing is calculated with it."""
    return round(paise / 100, 2)


def item_entry(position: int, item: InvoiceItem, line: PricedLine) -> dict[str, Any]:
    """One entry of ItemList.

    The portal checks quantity x unit price = total, and total - discount = taxable value, all without tax. A price that
    includes tax has no discount in that sense, so the taxable value is given as the total and the discount as 0.
    """
    before_discount = line.gross_paise
    discount = line.discount_paise
    if before_discount - discount != line.taxable_paise:
        before_discount, discount = line.taxable_paise, 0
    entry: dict[str, Any] = {
        "SlNo": str(position),
        "PrdDesc": item.name[:300],
        "IsServc": "N",
        "HsnCd": item.hsn_code,
        "Qty": item.units,
        "Unit": UNIT_CODES.get(item.base_unit, "NOS"),
        "UnitPrice": round(before_discount / 100 / item.units, 3),
        "TotAmt": rupees(before_discount),
        "Discount": rupees(discount),
        "AssAmt": rupees(line.taxable_paise),
        "GstRt": item.gst_rate_basis_points / 100,
        "IgstAmt": rupees(line.igst_paise),
        "CgstAmt": rupees(line.cgst_paise),
        "SgstAmt": rupees(line.sgst_paise),
        "TotItemVal": rupees(line.total_paise),
        "BchDtls": {"Nm": item.batch_number[:20]},
    }
    if item.expires_on is not None:
        entry["BchDtls"]["ExpDt"] = item.expires_on.strftime("%d/%m/%Y")
    return entry


def party_entry(party: Party) -> dict[str, Any]:
    """Seller or buyer.

    Raises:
        DocumentError: If a value would be refused by the portal.
    """
    if not is_valid_gstin(party.gstin):
        raise DocumentError(f"{party.gstin} is not a valid GSTIN")
    if not 100_000 <= party.pin_code <= 999_999:
        raise DocumentError("a PIN code has six digits")
    for name, text in (("name", party.legal_name), ("address", party.address), ("place", party.place)):
        if not 3 <= len(text.strip()) <= 100:
            raise DocumentError(f"the {name} of {party.gstin} needs 3 to 100 characters")
    return {
        "Gstin": party.gstin,
        "LglNm": party.legal_name.strip(),
        "Addr1": party.address.strip(),
        "Loc": party.place.strip(),
        "Pin": party.pin_code,
        "Stcd": party.state_code,
    }


def build_e_invoice(
    number: str,
    day: date,
    seller: Party,
    buyer: Party,
    items: Sequence[InvoiceItem],
    bill: PricedBill,
    is_credit_note: bool = False,
) -> dict[str, Any]:
    """Build the e-invoice as the portal's form INV-01, version 1.1, expects it.

    Args:
        number: Bill or credit note number.
        day: Date of the document in Indian time.
        seller: The shop.
        buyer: The business that buys. Its state is the place of supply.
        items: One entry per line of the bill, in the same order.
        bill: The priced bill.
        is_credit_note: True for a return.

    Raises:
        DocumentError: If seller, buyer or items do not fit.
    """
    if len(items) != len(bill.lines):
        raise DocumentError("every line of the bill needs its item")
    if any(len(item.hsn_code) < 6 for item in items):
        # Six digits are required above ₹5 crore turnover, and only such businesses send e-invoices.
        raise DocumentError("an e-invoice needs tariff numbers (HSN) with at least 6 digits")
    return {
        "Version": "1.1",
        "TranDtls": {"TaxSch": "GST", "SupTyp": "B2B", "RegRev": "N", "IgstOnIntra": "N"},
        "DocDtls": {"Typ": "CRN" if is_credit_note else "INV", "No": number, "Dt": day.strftime("%d/%m/%Y")},
        "SellerDtls": party_entry(seller),
        "BuyerDtls": party_entry(buyer) | {"Pos": buyer.state_code},
        "ItemList": [
            item_entry(position, item, line)
            for position, (item, line) in enumerate(zip(items, bill.lines, strict=True), start=1)
        ],
        "ValDtls": {
            "AssVal": rupees(sum(line.taxable_paise for line in bill.lines)),
            "CgstVal": rupees(sum(line.cgst_paise for line in bill.lines)),
            "SgstVal": rupees(sum(line.sgst_paise for line in bill.lines)),
            "IgstVal": rupees(sum(line.igst_paise for line in bill.lines)),
            "RndOffAmt": rupees(bill.round_off_paise),
            "TotInvVal": rupees(bill.payable_paise),
        },
    }
