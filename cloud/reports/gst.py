"""Figures for the monthly GST returns GSTR-1 and GSTR-3B.

These are HELPERS: the numbers are sorted into the tables of the forms, and an accountant or the shop's own tax program files them. medoRa files
nothing. An accountant has to check this page before the first real shop uses it (PROJECT_RULES.md, rule 8).

    GSTR-1   4   bills to businesses, one by one        7   everything else, summed per tax rate
             9B  credit notes to businesses             12  sums per HSN code         13  which bill numbers were used
    GSTR-3B  3.1 tax on sales                           4   tax that was paid to suppliers and is subtracted

Credit notes to normal customers are subtracted in table 7, as the form wants it. All sums are compared with the bills to the paisa.
"""

from __future__ import annotations

import csv
import io
from datetime import date
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from cloud.database.connection import Connection
from cloud.reports.sales import IN_PERIOD

AMOUNTS = ("taxable_paise", "cgst_paise", "sgst_paise", "igst_paise")
SUM_OF_AMOUNTS = ", ".join(f"sum({name})::bigint AS {name}" for name in AMOUNTS)
LINES = f"FROM bill_lines JOIN bills USING (tenant_id, bill_id) WHERE {IN_PERIOD}"
TO_BUSINESSES = f"""
SELECT bills.kind, buyer_gstin, coalesce(customers.name, '') AS buyer, number, (billed_at AT TIME ZONE 'Asia/Kolkata')::date AS day,
       payable_paise, gst_rate_basis_points, {SUM_OF_AMOUNTS}
FROM bill_lines JOIN bills USING (tenant_id, bill_id) LEFT JOIN customers USING (tenant_id, customer_id)
WHERE {IN_PERIOD} AND buyer_gstin IS NOT NULL
GROUP BY bills.kind, buyer_gstin, customers.name, number, billed_at, payable_paise, gst_rate_basis_points ORDER BY billed_at, number, gst_rate_basis_points
"""
TO_OTHERS = f"""
SELECT gst_rate_basis_points, bills.is_inter_state, {SUM_OF_AMOUNTS} {LINES} AND buyer_gstin IS NULL
GROUP BY gst_rate_basis_points, bills.is_inter_state ORDER BY gst_rate_basis_points, bills.is_inter_state
"""
BY_HSN = f"""
SELECT bill_lines.hsn_code, buyer_gstin IS NOT NULL AS to_business, gst_rate_basis_points, sum(bill_lines.units)::bigint AS units, {SUM_OF_AMOUNTS} {LINES}
GROUP BY bill_lines.hsn_code, to_business, gst_rate_basis_points ORDER BY bill_lines.hsn_code, to_business, gst_rate_basis_points
"""
# Every counter has its own row of numbers, and so have credit notes. The part before the last slash names the row.
NUMBERS = f"""
SELECT kind, regexp_replace(number, '/[0-9]+$', '') AS series, min(number) AS first_number, max(number) AS last_number, count(*)::integer AS documents,
       max(serial) - min(serial) + 1 = count(*) AS has_no_gaps
FROM bills WHERE {IN_PERIOD} GROUP BY kind, series ORDER BY kind DESC, series
"""
TOTAL = f"SELECT {', '.join(f'coalesce(sum({name}), 0)::bigint AS {name}' for name in AMOUNTS)} {LINES}"
PAID_TO_SUPPLIERS = """
SELECT count(*)::integer AS invoices, coalesce(sum(taxable_paise), 0)::bigint AS taxable_paise, coalesce(sum(cgst_paise), 0)::bigint AS cgst_paise,
       coalesce(sum(sgst_paise), 0)::bigint AS sgst_paise, coalesce(sum(igst_paise), 0)::bigint AS igst_paise
FROM purchases WHERE shop_id = %(shop)s AND invoice_date BETWEEN %(first)s AND %(last)s
"""


def add_up(rows: list[dict[str, Any]]) -> dict[str, int]:
    """The sums of the four amounts."""
    return {name: sum(int(row[name]) for row in rows) for name in AMOUNTS}


def gstr1(connection: Connection, shop_id: UUID, first: date, last: date) -> dict[str, Any]:
    """The tables of GSTR-1 for a period, normally one month."""
    values = {"shop": shop_id, "first": first, "last": last}
    with connection.cursor(row_factory=dict_row) as cursor:
        business = cursor.execute(TO_BUSINESSES, values).fetchall()
        others = cursor.execute(TO_OTHERS, values).fetchall()
        by_hsn = cursor.execute(BY_HSN, values).fetchall()
        numbers = cursor.execute(NUMBERS, values).fetchall()
        total = cursor.execute(TOTAL, values).fetchone() or {}
    return {
        "first": first,
        "last": last,
        "b2b": [row for row in business if row["kind"] == "sale"],
        "credit_notes": [row for row in business if row["kind"] == "return"],
        "b2cs": others,
        "hsn": by_hsn,
        "documents": numbers,
        "total": total,
        # Two ways through the tables must give the sum of all bill lines.
        "is_complete": add_up([*business, *others]) == add_up(by_hsn) == dict(total),
    }


def gstr3b(connection: Connection, shop_id: UUID, first: date, last: date) -> dict[str, Any]:
    """The sums for GSTR-3B: tax on sales, tax paid to suppliers, and what is left to pay.

    Every kind of tax is shown on its own. How a surplus of IGST may be used for CGST and SGST is left to the accountant.
    """
    values = {"shop": shop_id, "first": first, "last": last}
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            f"SELECT gst_rate_basis_points = 0 AS is_free, {SUM_OF_AMOUNTS} {LINES} GROUP BY is_free", values
        ).fetchall()
        total = cursor.execute(TOTAL, values).fetchone() or {}
        paid = cursor.execute(PAID_TO_SUPPLIERS, values).fetchone() or {}
    taxed, free = (add_up([row for row in rows if row["is_free"] is is_free]) for is_free in (False, True))
    taxes = ("cgst_paise", "sgst_paise", "igst_paise")
    return {
        "first": first,
        "last": last,
        "outward_taxable": taxed,
        "outward_nil_rated": free,
        "input_tax_credit": paid,
        "difference": {tax: taxed[tax] - paid[tax] for tax in taxes},
        "is_complete": {name: taxed[name] + free[name] for name in AMOUNTS} == dict(total),
    }


def rupees(paise: int) -> str:
    """-150050 -> "-1500.50"."""
    return f"{'-' if paise < 0 else ''}{abs(paise) // 100}.{abs(paise) % 100:02d}"


def as_csv(rows: list[dict[str, Any]]) -> str:
    """One table for Excel or a tax program. Amounts become rupees, rates become percent."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    if rows:
        writer.writerow(
            [name.replace("_paise", "").replace("gst_rate_basis_points", "gst_percent") for name in rows[0]]
        )
    for row in rows:
        cells = []
        for name, value in row.items():
            if name.endswith("_paise"):
                cells.append(rupees(int(value)))
            elif name == "gst_rate_basis_points":
                cells.append(rupees(int(value)))
            else:
                text = str(value)
                # A text that begins with one of these signs would be run as a formula by Excel.
                cells.append(f"'{text}" if text[:1] in "=+-@" else text)
        writer.writerow(cells)
    return out.getvalue()
