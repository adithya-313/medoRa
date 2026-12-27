"""Read a stored bill again, for showing, printing and the e-invoice file."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from cloud.billing.documents import InvoiceItem, Party, build_e_invoice
from cloud.billing.pricing import PricedBill, PricedLine
from cloud.billing.storage import INDIA, BillingError
from cloud.database.connection import Connection

BILL_QUERY = """
    SELECT bill_id, shop_id, kind, number, original_bill_id, reason, customer_id, buyer_gstin, price_includes_tax,
           is_inter_state, total_paise, round_off_paise, payable_paise, billed_at, actor
    FROM bills WHERE bill_id = %s
"""
LINES_QUERY = """
    SELECT line_number, product_id, batch_id, products.name, batch_number, expires_on, base_unit, units, bill_lines.units_per_pack,
           pack_price_paise, bill_lines.mrp_paise, bill_lines.gst_rate_basis_points, bill_lines.hsn_code, gross_paise,
           discount_paise, taxable_paise, cgst_paise, sgst_paise, igst_paise, total_paise, override_reason, returned_line,
           (SELECT coalesce(-sum(back.units), 0)::integer FROM bill_lines back JOIN bills note USING (tenant_id, bill_id)
            WHERE note.original_bill_id = bill_lines.bill_id AND back.returned_line = bill_lines.line_number) AS returned_units
    FROM bill_lines JOIN products USING (product_id) JOIN batches USING (tenant_id, batch_id, product_id)
    WHERE bill_id = %s ORDER BY line_number
"""


def read_bill(connection: Connection, bill_id: UUID) -> dict[str, Any] | None:
    """A bill with its lines, payments and credit notes; None if the caller may not see it or it does not exist."""
    with connection.cursor(row_factory=dict_row) as cursor:
        bill = cursor.execute(BILL_QUERY, (bill_id,)).fetchone()
        if bill is None:
            return None
        bill["lines"] = cursor.execute(LINES_QUERY, (bill_id,)).fetchall()
        payments = cursor.execute(
            "SELECT method, amount_paise FROM bill_payments WHERE bill_id = %s ORDER BY method", (bill_id,)
        ).fetchall()
        bill["payments"] = {payment["method"]: payment["amount_paise"] for payment in payments}
        bill["credit_notes"] = cursor.execute(
            "SELECT bill_id, number, payable_paise FROM bills WHERE original_bill_id = %s ORDER BY serial",
            (bill_id,),
        ).fetchall()
    return bill


def make_party(row: dict[str, Any] | None, name_column: str, who: str) -> Party:
    """Build seller or buyer from a database row.

    Raises:
        BillingError: Naming the fields that are still empty.
    """
    needed = (name_column, "gstin", "address", "place", "pin_code")
    missing = [column for column in needed if row is None or row[column] is None]
    if row is None or missing:
        raise BillingError("details_missing", f"the {who}'s details are incomplete", missing=missing)
    return Party(row["gstin"], row[name_column], row["address"], row["place"], row["pin_code"])


def e_invoice_for(connection: Connection, bill_id: UUID) -> dict[str, Any]:
    """Build the e-invoice file of a stored bill to a business.

    A credit note is sent with positive amounts; its type CRN says that it reduces.

    Raises:
        BillingError: If it is not a bill to a business, or address data is missing.
        DocumentError: If the government's portal would refuse a value.
    """
    bill = read_bill(connection, bill_id)
    if bill is None:
        raise BillingError("unknown_bill", "no such bill")
    if bill["buyer_gstin"] is None:
        raise BillingError("not_a_business_bill", "e-invoices are only for bills to a business")
    with connection.cursor(row_factory=dict_row) as cursor:
        shop = cursor.execute("SELECT * FROM shops WHERE shop_id = %s", (bill["shop_id"],)).fetchone()
        buyer = cursor.execute(
            "SELECT * FROM customers WHERE customer_id = %s", (bill["customer_id"],)
        ).fetchone()
    if buyer is not None:
        # The number as it was on the day of the sale, even if the customer has changed it since.
        buyer["gstin"] = bill["buyer_gstin"]
    seller_party = make_party(shop, "legal_name", "shop")
    buyer_party = make_party(buyer, "name", "buyer")
    sign = -1 if bill["kind"] == "return" else 1
    items = [
        InvoiceItem(
            line["name"],
            line["hsn_code"],
            sign * line["units"],
            line["base_unit"],
            line["gst_rate_basis_points"],
            line["batch_number"],
            line["expires_on"],
        )
        for line in bill["lines"]
    ]
    priced = PricedBill(
        tuple(
            PricedLine(
                *(
                    sign * line[f"{name}_paise"]
                    for name in ("gross", "discount", "taxable", "cgst", "sgst", "igst", "total")
                )
            )
            for line in bill["lines"]
        ),
        sign * bill["total_paise"],
        sign * bill["round_off_paise"],
        sign * bill["payable_paise"],
    )
    day = bill["billed_at"].astimezone(INDIA).date()
    return build_e_invoice(
        bill["number"], day, seller_party, buyer_party, items, priced, is_credit_note=bill["kind"] == "return"
    )
