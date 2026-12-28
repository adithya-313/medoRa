"""Write products and stock as CSV files that cloud/importing/jobs.py reads again without a question.

So a pharmacy can take its data along at any time, and a test can prove that nothing is lost on the way (tests/integration/test_importing.py).
"""

from __future__ import annotations

import csv
import io
from uuid import UUID

from cloud.database.connection import Connection

PRODUCTS = """
SELECT name, coalesce(gtin, '') AS gtin, hsn_code, gst_rate_basis_points, replace(regulatory_class, 'schedule_', ''), base_unit, units_per_pack
FROM products WHERE is_active AND (owner_tenant_id IS NOT NULL
    OR product_id IN (SELECT product_id FROM stock_movements WHERE shop_id = %s)) ORDER BY name, product_id
"""
STOCK = """
SELECT products.name, coalesce(products.gtin, ''), batch_number, coalesce(expires_on::text, ''), mrp_paise, purchase_price_paise,
       quantity, suppliers.name
FROM current_stock JOIN batches USING (tenant_id, batch_id, product_id) JOIN products USING (product_id)
JOIN suppliers USING (tenant_id, supplier_id)
WHERE shop_id = %s AND quantity <> 0 ORDER BY products.name, batch_number, suppliers.name
"""


def rupees(paise: int) -> str:
    """3360 -> "33.60"."""
    return f"{paise // 100}.{paise % 100:02d}"


def table(header: list[str], rows: list[tuple[object, ...]]) -> str:
    """One CSV text."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(header)
    writer.writerows(rows)
    return out.getvalue()


def export_products(connection: Connection, shop_id: UUID) -> str:
    """All products that this pharmacy has added or that lie in this shop."""
    rows = connection.execute(PRODUCTS, (shop_id,)).fetchall()
    header = ["Name", "GTIN", "HSN code", "GST %", "Schedule", "Base unit", "Units per pack"]
    return table(header, [(*row[:3], rupees(row[3]), *row[4:]) for row in rows])


def export_stock(connection: Connection, shop_id: UUID) -> str:
    """Every batch with stock. A negative stock is written as it is; the import refuses it, because it has to be cleared up first."""
    rows = connection.execute(STOCK, (shop_id,)).fetchall()
    header = ["Name", "GTIN", "Batch number", "Expires on", "MRP", "Purchase price", "Units", "Supplier"]
    return table(header, [(*row[:4], rupees(row[4]), rupees(row[5]), row[6], row[7]) for row in rows])
