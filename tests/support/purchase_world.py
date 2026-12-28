"""A pharmacy that buys: helpers for orders, invoices and files. All suppliers, medicines and invoices are invented."""

from __future__ import annotations

import csv
import dataclasses
import io
import json
import uuid
from collections.abc import Sequence
from datetime import date
from typing import Any
from uuid import UUID

from cloud.database.connection import ActingAs, connect_as_app
from cloud.importing.jobs import NewJob, start_job
from cloud.purchasing.invoices import InvoiceLine, NewPurchase, StoredPurchase, store_purchase
from cloud.purchasing.orders import SENT, OrderLine, create_order, step_to
from tests.support.billing_world import OWNER, BillingShop

TODAY = date(2026, 12, 28)
EXPIRY = date(2028, 6, 30)
SELLER_GSTIN = "32AAACS1234F1Z1"


@dataclasses.dataclass(frozen=True)
class Buyer:
    """One pharmacy with short ways to do the usual steps."""

    shop: BillingShop

    @property
    def shop_id(self) -> UUID:
        return self.shop.pharmacy.shop_id

    @property
    def tenant_id(self) -> UUID:
        return self.shop.pharmacy.tenant_id

    @property
    def supplier_id(self) -> UUID:
        return self.shop.pharmacy.supplier_id

    def do(self, work: Any, *arguments: Any, acting_as: ActingAs = OWNER, **named: Any) -> Any:
        """Run a function of the program in one transaction. It gets the connection first."""
        with connect_as_app(self.shop.app_url) as connection, self.shop.work(connection, acting_as):
            return work(connection, *arguments, **named)

    def product(self, **changes: Any) -> UUID:
        """A new product without stock."""
        return self.shop.add_batch(0, **changes)[0]

    def order(self, *lines: tuple[UUID, int], price: int | None = 8000, expected_on: date = TODAY) -> UUID:
        """A sent order. Each line is product and tablets."""
        wanted = [OrderLine(product, units, price) for product, units in lines]
        order_id: UUID = self.do(
            create_order, self.tenant_id, self.shop_id, self.supplier_id, wanted, expected_on, "test"
        )
        self.do(step_to, order_id, SENT, "test", through="printed")
        return order_id

    def line(self, product_id: UUID, packs: int = 10, **changes: Any) -> InvoiceLine:
        """10 strips of 10 tablets for ₹80.00 each, 5% GST."""
        values: dict[str, Any] = {
            "batch_number": "B1", "expires_on": EXPIRY, "mrp_paise": 10_500, "units_per_pack": 10, "free_packs": 0,
            "pack_price_paise": 8000, "discount_paise": 0, "hsn_code": "3004", "gst_rate_basis_points": 500,
        }  # fmt: skip
        return InvoiceLine(product_id=product_id, packs=packs, **values | changes)

    def invoice(self, *lines: InvoiceLine, **changes: Any) -> NewPurchase:
        """An invoice of today."""
        values: dict[str, Any] = {
            "shop_id": self.shop_id, "supplier_id": self.supplier_id, "invoice_number": f"S-{uuid.uuid4().hex[:8]}",
            "invoice_date": TODAY, "received_on": TODAY, "idempotency_key": uuid.uuid4(), "actor": "test",
        }  # fmt: skip
        return NewPurchase(lines=lines, **values | changes)

    def buy(self, *lines: InvoiceLine, **changes: Any) -> StoredPurchase:
        """Book an invoice."""
        stored: StoredPurchase = self.do(store_purchase, self.tenant_id, self.invoice(*lines, **changes))
        return stored

    def upload(self, kind: str, content: str | bytes, name: str = "file.csv", **changes: Any) -> UUID:
        """Start an import."""
        data = content.encode() if isinstance(content, str) else content
        job_id: UUID = self.do(
            start_job, self.tenant_id, NewJob(self.shop_id, kind, name, data, "test", **changes)
        )
        return job_id


def rupees(paise: int) -> float:
    """The form uses rupees with two decimals."""
    return round(paise / 100, 2)


def e_invoice(
    number: str, items: list[dict[str, Any]], buyer: str | None = None, **changes: Any
) -> dict[str, Any]:
    """An invented invoice in the government's form INV-01.

    Args:
        number: Of the invoice.
        items: name, packs, price (paise), and optionally free, discount, rate, batch, expiry (DD/MM/YYYY), barcode.
        buyer: GSTIN of the shop.
        **changes: Parts of ValDtls that differ, in rupees.
    """
    lines = []
    for position, item in enumerate(items, start=1):
        gross, discount = item["packs"] * item["price"], item.get("discount", 0)
        taxable, rate = gross - discount, item.get("rate", 5)
        half = (taxable * rate + 100) // 200  # half of the rate, rounded half up
        lines.append(
            {
                "SlNo": str(position), "PrdDesc": item["name"], "IsServc": "N", "HsnCd": "30049099", "Barcde": item.get("barcode"),
                "Qty": item["packs"], "FreeQty": item.get("free", 0), "Unit": "STP", "UnitPrice": rupees(item["price"]),
                "TotAmt": rupees(gross), "Discount": rupees(discount), "AssAmt": rupees(taxable), "GstRt": rate,
                "CgstAmt": rupees(half), "SgstAmt": rupees(half), "IgstAmt": 0, "TotItemVal": rupees(taxable + 2 * half),
                "BchDtls": {"Nm": item.get("batch", "B1"), "ExpDt": item.get("expiry", "30/06/2028")},
            }
        )  # fmt: skip
    total = sum(round(line["TotItemVal"] * 100) for line in lines)
    return {
        "Version": "1.1",
        "TranDtls": {"TaxSch": "GST", "SupTyp": "B2B"},
        "DocDtls": {"Typ": "INV", "No": number, "Dt": "27/12/2026"},
        "SellerDtls": {"Gstin": SELLER_GSTIN, "LglNm": "Sample Distributors", "Addr1": "Road 1", "Loc": "Punalur", "Pin": 691305, "Stcd": "32"},
        "BuyerDtls": {"Gstin": buyer, "LglNm": "Sample Pharmacy", "Pos": "32"},
        "ItemList": lines,
        "ValDtls": {"AssVal": rupees(sum(round(line["AssAmt"] * 100) for line in lines)), "TotInvVal": rupees(total)} | changes,
    }  # fmt: skip


def as_file(document: Any) -> str:
    """JSON text."""
    return json.dumps(document)


def as_table(header: list[str], *rows: Sequence[object], separator: str = ",") -> str:
    """CSV text."""
    out = io.StringIO()
    csv.writer(out, delimiter=separator).writerows([header, *rows])
    return out.getvalue()
