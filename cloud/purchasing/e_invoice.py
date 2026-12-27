"""Read an e-invoice, the JSON file that a supplier has registered with the government (Invoice Registration Portal, IRP).

The names of the fields are those of the notified form GST INV-01, version 1.1. The file comes in three wrappings:

    the invoice itself                                 {"Version": "1.1", "DocDtls": {...}, "ItemList": [...], ...}
    the portal's answer                                {"Irn": "...", "SignedInvoice": "<three parts with dots>", ...}
    a list with one of them                            [{...}]

The portal signs its answer. We do NOT check this signature: the portal's public certificate is not in our hands yet. A forged file could
therefore name wrong goods, but the pharmacist sees every line and counts the box before anything is booked.

Read next: cloud/importing/jobs.py, which finds our products for these lines.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from cloud.billing.documents import is_valid_gstin
from cloud.purchasing.orders import PurchaseError

IRN_PATTERN = re.compile(r"[0-9a-f]{64}")
INVOICE = "INV"


@dataclasses.dataclass(frozen=True)
class EInvoiceItem:
    """One line as the supplier has written it. Amounts in paise, quantities in the supplier's packs."""

    name: str
    hsn_code: str
    barcode: str | None
    packs: int
    free_packs: int
    pack_price_paise: int
    discount_paise: int
    gst_rate_basis_points: int
    taxable_paise: int
    cgst_paise: int
    sgst_paise: int
    igst_paise: int
    batch_number: str | None
    expires_on: date | None


@dataclasses.dataclass(frozen=True)
class EInvoice:
    """The whole document."""

    irn: str | None
    number: str
    day: date
    seller_gstin: str
    seller_name: str
    buyer_gstin: str | None
    is_inter_state: bool
    other_paise: int
    total_paise: int
    items: tuple[EInvoiceItem, ...]


def paise(value: Any) -> int:
    """Rupees with decimals to whole paise, without a detour over inexact numbers. Example: 9978.84 -> 997884."""
    try:
        # str() gives back the digits that stood in the file; Decimal keeps them exactly.
        amount = Decimal(str(value if value is not None else 0)) * 100
    except InvalidOperation as error:
        raise PurchaseError("unreadable", f"{value!r} is no amount") from error
    return int(amount.quantize(Decimal(1)))


def whole(value: Any, what: str) -> int:
    """A quantity that must be whole: nobody delivers half a strip."""
    amount = Decimal(str(value if value is not None else 0))
    if amount != amount.to_integral_value():
        raise PurchaseError("unreadable", f"{what} {value} is not a whole number")
    return int(amount)


def read_day(text: str | None) -> date | None:
    """DD/MM/YYYY, as the form wants it."""
    if not text:
        return None
    try:
        return datetime.strptime(text, "%d/%m/%Y").date()
    except ValueError as error:
        raise PurchaseError("unreadable", f"{text} is no day like 31/12/2026") from error


def unwrap(document: Any) -> tuple[dict[str, Any], str | None]:
    """Take the invoice out of its wrapping. Returns it with its reference number (IRN), if there is one."""
    if isinstance(document, list) and len(document) == 1:
        document = document[0]
    if not isinstance(document, dict):
        raise PurchaseError("unreadable", "this file holds no single invoice")
    irn = document.get("Irn")
    signed = document.get("SignedInvoice")
    if isinstance(signed, str) and signed.count(".") == 2:
        # A signed text has three parts. The middle one is the content, and in it "data" holds the invoice as text.
        middle = signed.split(".")[1]
        content = json.loads(base64.urlsafe_b64decode(middle + "=" * (-len(middle) % 4)))
        document = json.loads(content["data"]) if "data" in content else content
        irn = document.get("Irn", irn)
    return document, irn


def read_item(entry: dict[str, Any]) -> EInvoiceItem:
    """Read one entry of ItemList."""
    batch = entry.get("BchDtls") or {}
    return EInvoiceItem(
        name=str(entry.get("PrdDesc") or "").strip(),
        hsn_code=str(entry["HsnCd"]).strip(),
        barcode=str(entry.get("Barcde") or "").strip() or None,
        packs=whole(entry.get("Qty"), "the quantity"),
        free_packs=whole(entry.get("FreeQty"), "the free quantity"),
        pack_price_paise=paise(entry["UnitPrice"]),
        discount_paise=paise(entry.get("Discount")),
        gst_rate_basis_points=int(Decimal(str(entry["GstRt"])) * 100),
        taxable_paise=paise(entry["AssAmt"]),
        cgst_paise=paise(entry.get("CgstAmt")),
        sgst_paise=paise(entry.get("SgstAmt")),
        igst_paise=paise(entry.get("IgstAmt")),
        batch_number=str(batch.get("Nm") or "").strip() or None,
        expires_on=read_day(batch.get("ExpDt")),
    )


def read_e_invoice(text: str) -> EInvoice:
    """Read a file.

    Raises:
        PurchaseError: unreadable if a needed part is missing or has a wrong form; not_an_invoice for a credit or debit note.
    """
    try:
        document, irn = unwrap(json.loads(text))
        header, totals = document["DocDtls"], document["ValDtls"]
        if header["Typ"] != INVOICE:
            raise PurchaseError(
                "not_an_invoice", f"this is a document of the kind {header['Typ']}, not an invoice"
            )
        day = read_day(header["Dt"])
        seller = document["SellerDtls"]
        buyer = document.get("BuyerDtls") or {}
        items = tuple(read_item(entry) for entry in document["ItemList"])
        # Freight and cess come on top of the lines, a discount on the whole invoice is subtracted.
        other = (
            paise(totals.get("OthChrg"))
            + paise(totals.get("RndOffAmt"))
            + paise(totals.get("CesVal"))
            + paise(totals.get("StCesVal"))
            - paise(totals.get("Discount"))
        )
        invoice = EInvoice(
            irn=irn.lower() if isinstance(irn, str) else None,
            number=str(header["No"]).strip(),
            day=day or date.min,
            seller_gstin=str(seller["Gstin"]),
            seller_name=str(seller.get("TrdNm") or seller["LglNm"]).strip(),
            buyer_gstin=buyer.get("Gstin"),
            is_inter_state=any(item.igst_paise for item in items),
            other_paise=other,
            total_paise=paise(totals["TotInvVal"]),
            items=items,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise PurchaseError("unreadable", f"this is no e-invoice: {type(error).__name__} {error}") from error
    if not items or day is None or not is_valid_gstin(invoice.seller_gstin):
        raise PurchaseError(
            "unreadable", "the invoice has no lines, no day, or a wrong GSTIN of the supplier"
        )
    if invoice.irn is not None and not IRN_PATTERN.fullmatch(invoice.irn):
        raise PurchaseError("unreadable", "the reference number of the invoice is damaged")
    return invoice
