"""A file on its way into medoRa.

    start_job --> every line gets its product, or waits in the review queue --> resolve_row --> finish_job

    kind            what comes out
    --------------  -------------------------------------------------------------------------------------
    e_invoice       one delivery (cloud/purchasing/invoices.py). All lines must be clear before it is booked
    supplier_file   the same from a supplier's CSV or Excel file
    products        new products of this pharmacy; known ones are left as they are
    opening_stock   batches with their stock. Clear lines are booked at once, the others after a person has looked

The same file is refused a second time, because its stock would count twice.

Read next: tables.py (columns and values) and finding.py (which product is meant).
"""

from __future__ import annotations

import dataclasses
import hashlib
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from cloud.audit.log import append_entry
from cloud.billing.storage import INDIA
from cloud.database.connection import Connection
from cloud.importing.finding import Found, finder_for, learn, looks_alike
from cloud.importing.tables import (
    TableError,
    read_count,
    read_day,
    read_money,
    read_percent,
    read_table,
    read_text,
)
from cloud.purchasing.e_invoice import EInvoice, read_e_invoice
from cloud.purchasing.invoices import InvoiceLine, NewPurchase, find_or_add_batch, store_purchase
from cloud.purchasing.orders import PurchaseError
from cloud.stock.ledger import NewMovement, record_movement

E_INVOICE, SUPPLIER_FILE, PRODUCTS, OPENING_STOCK = "e_invoice", "supplier_file", "products", "opening_stock"
MATCHED, REVIEW, LEFT_OUT, DONE = "matched", "review", "left_out", "done"
OWN_STOCK = "Stock before medoRa"
# What a file may say about a schedule -> our words. A medicine without this answer is never added by itself, because selling a prescription
# medicine as an ordinary one would break the law.
SCHEDULES = {
    "none": "none", "otc": "none", "no": "none", "general": "none", "g": "schedule_g", "h": "schedule_h", "h1": "schedule_h1", "x": "schedule_x",
}  # fmt: skip


@dataclasses.dataclass(frozen=True)
class NewJob:
    """A file and what belongs to it."""

    shop_id: UUID
    kind: str
    file_name: str
    content: bytes
    actor: str
    # Only for supplier_file: whose invoice it is.
    supplier_id: UUID | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None


def add_supplier(connection: Connection, tenant_id: UUID, name: str, gstin: str | None, actor: str) -> UUID:
    """Find a supplier by GSTIN or, without one, by name. An unknown one is added."""
    column, value = ("gstin", gstin) if gstin else ("name", name)
    row = connection.execute(
        f"SELECT supplier_id FROM suppliers WHERE {column} = %s ORDER BY supplier_id LIMIT 1", (value,)
    ).fetchone()
    if row is not None:
        found: UUID = row[0]
        return found
    supplier_id = uuid4()
    connection.execute(
        "INSERT INTO suppliers (tenant_id, supplier_id, name, gstin) VALUES (%s, %s, %s, %s)",
        (tenant_id, supplier_id, name, gstin),
    )
    append_entry(connection, actor, "supplier.added", "supplier", str(supplier_id), {"name": name})
    return supplier_id


def rows_of_e_invoice(
    connection: Connection, tenant_id: UUID, new: NewJob
) -> tuple[dict[str, Any], list[dict[str, Any]], UUID]:
    """Read an e-invoice into header and rows, and check that it is meant for this shop."""
    invoice: EInvoice = read_e_invoice(read_text(new.content))
    row = connection.execute("SELECT gstin FROM shops WHERE shop_id = %s", (new.shop_id,)).fetchone()
    if row is not None and row[0] and invoice.buyer_gstin and row[0] != invoice.buyer_gstin:
        raise PurchaseError(
            "other_buyer", f"this invoice was written for {invoice.buyer_gstin}, not for this shop"
        )
    supplier_id = add_supplier(connection, tenant_id, invoice.seller_name, invoice.seller_gstin, new.actor)
    header = {
        "supplier_id": supplier_id, "supplier": invoice.seller_name, "invoice_number": invoice.number, "invoice_date": invoice.day,
        "irn": invoice.irn, "is_inter_state": invoice.is_inter_state, "other_paise": invoice.other_paise, "total_paise": invoice.total_paise,
    }  # fmt: skip
    return header, [dataclasses.asdict(item) for item in invoice.items], supplier_id


def rows_of_supplier_file(new: NewJob) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read a supplier's CSV or Excel file into the same form as an e-invoice. The tax is calculated by us later."""
    if new.supplier_id is None or not new.invoice_number or new.invoice_date is None:
        raise PurchaseError("lines", "say which supplier it is, and the number and day of the invoice")
    rows = []
    for row in read_table(new.content, new.file_name):
        packs = read_count(row.get("packs"), "quantity")
        price = read_money(row.get("purchase_price"), "price")
        if packs is None or price is None:
            raise TableError(f"{row['name']}: quantity or price is missing")
        rows.append(
            {
                "name": row["name"], "hsn_code": row.get("hsn_code"), "barcode": row.get("gtin"), "packs": packs,
                "free_packs": read_count(row.get("free_packs"), "free quantity") or 0, "pack_price_paise": price,
                "discount_paise": read_money(row.get("discount"), "discount") or 0, "gst_rate_basis_points": read_percent(row.get("gst")),
                "batch_number": row.get("batch_number"), "expires_on": read_day(row.get("expires_on")), "mrp_paise": read_money(row.get("mrp"), "MRP"),
            }
        )  # fmt: skip
    header = {
        "supplier_id": new.supplier_id, "invoice_number": new.invoice_number, "invoice_date": new.invoice_date, "irn": None,
        "is_inter_state": False, "other_paise": 0, "total_paise": None,
    }  # fmt: skip
    return header, rows


def problem_of_line(row: dict[str, Any]) -> str | None:
    """What a delivery line needs besides its product."""
    missing = [
        name
        for name, key in (("batch number", "batch_number"), ("expiry", "expires_on"), ("MRP", "mrp_paise"))
        if row.get(key) is None
    ]
    return f"{', '.join(missing)} missing: look at the pack" if missing else None


def start_job(connection: Connection, tenant_id: UUID, new: NewJob) -> UUID:
    """Read a file and find a product for every line. Nothing is booked yet.

    Raises:
        PurchaseError: known_file for a file that was imported before, or what reading an e-invoice raises.
        TableError: If it is no table that we understand.
    """
    digest = hashlib.sha256(new.content).hexdigest()
    known = connection.execute(
        "SELECT 1 FROM import_jobs WHERE shop_id = %s AND file_sha256 = %s AND state <> 'cancelled'",
        (new.shop_id, digest),
    ).fetchone()
    if known is not None:
        raise PurchaseError("known_file", "this file was imported before")
    supplier_id = new.supplier_id
    if new.kind == E_INVOICE:
        header, rows, supplier_id = rows_of_e_invoice(connection, tenant_id, new)
    elif new.kind == SUPPLIER_FILE:
        header, rows = rows_of_supplier_file(new)
    else:
        header, rows = {}, [dict(row) for row in read_table(new.content, new.file_name)]
    if not rows:
        raise TableError("the file has no lines")
    finder = finder_for(connection, supplier_id)
    job_id = uuid4()
    connection.execute(
        "INSERT INTO import_jobs (tenant_id, job_id, shop_id, kind, file_name, file_sha256, header, actor) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, job_id, new.shop_id, new.kind, new.file_name[:200], digest, to_json(header), new.actor),
    )
    values = []
    for number, row in enumerate(rows, start=1):
        found = finder.find(row["name"], row.get("barcode") or row.get("gtin"))
        problem = (
            problem_of_line(row) if new.kind in (E_INVOICE, SUPPLIER_FILE) else problem_of_row(new.kind, row)
        )
        values.append(row_values(tenant_id, job_id, number, row, found, problem))
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO import_rows (tenant_id, job_id, row_number, content, state, product_id, matched_by, suggestions, problem) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
            values,
        )
    details = {"kind": new.kind, "file": new.file_name[:200], "rows": len(rows)}
    append_entry(connection, new.actor, "import.started", "import_job", str(job_id), details)
    return job_id


def to_json(content: dict[str, Any]) -> Jsonb:
    """Days and IDs become texts."""
    return Jsonb(
        {
            key: value if isinstance(value, int | str | bool | None) else str(value)
            for key, value in content.items()
        }
    )


def row_values(
    tenant_id: UUID, job_id: UUID, number: int, row: dict[str, Any], found: Found, problem: str | None
) -> tuple[object, ...]:
    """One row of import_rows. A row waits for a person if its product or anything else is unclear."""
    if found.product_id is None:
        problem = f"which product is this? {problem or ''}".strip()
    state = MATCHED if problem is None else REVIEW
    suggestions = Jsonb(
        [{"product_id": str(product_id), "name": name} for product_id, name in found.suggestions]
    )
    return (
        tenant_id, job_id, number, to_json(row), state, found.product_id, found.matched_by, suggestions, problem,
    )  # fmt: skip


def problem_of_row(kind: str, row: dict[str, Any]) -> str | None:
    """Read all values of a product or stock line once, so that a mistake is seen now and not while booking."""
    try:
        if kind == OPENING_STOCK:
            read_stock_row(row)
        else:
            read_product_row(row)
    except TableError as error:
        return str(error)
    return None


@dataclasses.dataclass(frozen=True)
class StockRow:
    """An opening stock line with real values."""

    batch_number: str
    expires_on: date | None
    mrp_paise: int
    purchase_price_paise: int
    units: int | None
    packs: int | None


def read_stock_row(row: dict[str, Any]) -> StockRow:
    """Read a line of opening stock. Either `units` (tablets) or `packs` (strips) says how much there is."""
    batch, mrp = row.get("batch_number"), read_money(row.get("mrp"), "MRP")
    units, packs = read_count(row.get("units"), "units"), read_count(row.get("packs"), "quantity")
    if not batch or mrp is None or (units is None and packs is None):
        raise TableError("batch, MRP or quantity is missing")
    price = read_money(row.get("purchase_price"), "purchase price")
    return StockRow(batch, read_day(row.get("expires_on")), mrp, price or 0, units, packs)


def read_product_row(row: dict[str, Any]) -> dict[str, Any]:
    """Read a line of a product list into the columns of the table products."""
    gst, pack = read_percent(row.get("gst")), read_count(row.get("units_per_pack"), "pack size")
    schedule = SCHEDULES.get(str(row.get("schedule", "")).lower().replace("schedule", "").strip(" _"))
    if gst is None or pack is None or pack < 1 or not row.get("hsn_code"):
        raise TableError("GST, pack size or HSN code is missing")
    if schedule is None:
        raise TableError("say whether it needs a prescription: schedule none, G, H, H1 or X")
    needs_prescription = schedule in ("schedule_h", "schedule_h1", "schedule_x")
    return {
        "name": row["name"], "hsn_code": row["hsn_code"], "gst_rate_basis_points": gst, "units_per_pack": pack,
        "base_unit": row.get("base_unit") or "tablet", "regulatory_class": schedule, "product_type": "rx" if needs_prescription else "otc",
        "storage_class": "room",
    }  # fmt: skip


def lock_job(connection: Connection, job_id: UUID) -> dict[str, Any]:
    """Read a job and keep it for us."""
    with connection.cursor(row_factory=dict_row) as cursor:
        job = cursor.execute("SELECT * FROM import_jobs WHERE job_id = %s FOR UPDATE", (job_id,)).fetchone()
    if job is None:
        raise PurchaseError("no_job", "there is no such import")
    if job["state"] != "open":
        raise PurchaseError("job_closed", "this import is finished")
    return job


def add_product(connection: Connection, tenant_id: UUID, row: dict[str, Any], actor: str) -> UUID:
    """Add a product that only this pharmacy has.

    The list of categories belongs to medoRa's team. A file rarely has one of its names, so the first one is taken; it is only used for sorting.
    """
    values = read_product_row(row)
    category = connection.execute("SELECT category_id FROM categories ORDER BY name LIMIT 1").fetchone()
    if category is None:
        raise PurchaseError("no_category", "medoRa has no list of categories yet")
    product_id = uuid4()
    values |= {"product_id": product_id, "owner_tenant_id": tenant_id, "category_id": category[0]}
    columns = ", ".join(values)
    places = ", ".join(["%s"] * len(values))
    connection.execute(f"INSERT INTO products ({columns}) VALUES ({places})", tuple(values.values()))
    append_entry(connection, actor, "product.added", "product", str(product_id), {"name": values["name"]})
    return product_id


@dataclasses.dataclass(frozen=True)
class Choice:
    """What a person says about one line. product_id None and is_new False: leave the line out."""

    product_id: UUID | None = None
    is_new: bool = False
    # Values that were missing or wrong, such as {"mrp_paise": 3360}.
    corrections: dict[str, Any] = dataclasses.field(default_factory=dict)


CORRECTABLE = {
    "batch_number", "expires_on", "mrp_paise", "mrp", "schedule", "gst", "hsn_code", "units_per_pack", "units", "packs", "purchase_price", "received_units",
}  # fmt: skip


def read_corrections(corrections: dict[str, Any], is_delivery: bool) -> dict[str, Any]:
    """Check what a person has typed for a line, so that a mistake is answered now and not while booking.

    Lines of a delivery hold finished values (whole paise, a day), the other files hold texts as they stood in the table.

    Raises:
        TableError: If a value has a wrong form.
    """
    if not corrections.keys() <= CORRECTABLE:
        raise TableError("this value cannot be corrected here")
    if not is_delivery:
        return {key: str(value) for key, value in corrections.items()}
    values = dict(corrections)
    if "expires_on" in values:
        values["expires_on"] = str(read_day(str(values["expires_on"])) or "") or None
    for key in ("mrp_paise", "received_units"):
        # In Python, True is a whole number as well.
        if key in values and (type(values[key]) is not int or values[key] < 0):
            raise TableError(f"{key} has to be a whole number")
    return values


def resolve_row(
    connection: Connection, tenant_id: UUID, job_id: UUID, number: int, choice: Choice, actor: str
) -> None:
    """Clear one line of the queue. The choice is remembered for the next file of the same supplier."""
    job = lock_job(connection, job_id)
    row = connection.execute(
        "SELECT content, state FROM import_rows WHERE job_id = %s AND row_number = %s", (job_id, number)
    ).fetchone()
    if row is None or row[1] == DONE:
        raise PurchaseError("no_row", "there is no such open line")
    is_delivery = job["kind"] in (E_INVOICE, SUPPLIER_FILE)
    content = row[0] | read_corrections(choice.corrections, is_delivery)
    if choice.product_id is None and not choice.is_new:
        state, product_id, problem = LEFT_OUT, None, None
    else:
        product_id = choice.product_id or add_product(connection, tenant_id, content, actor)
        problem = problem_of_line(content) if is_delivery else None
        if job["kind"] == OPENING_STOCK:
            problem = problem_of_row(OPENING_STOCK, content)
        state = MATCHED if problem is None else REVIEW
        supplier_id = job["header"].get("supplier_id")
        if supplier_id:
            learn(connection, tenant_id, UUID(supplier_id), content["name"], product_id, actor)
    connection.execute(
        "UPDATE import_rows SET content = %s, state = %s, product_id = %s, matched_by = 'person', problem = %s "
        "WHERE job_id = %s AND row_number = %s",
        (to_json(content), state, product_id, problem, job_id, number),
    )


def accept_new_products(connection: Connection, tenant_id: UUID, job_id: UUID, actor: str) -> int:
    """Add every open line of a product list as a new product, if no known name looks like it and all its values are there.

    Somebody who changes from another program has thousands of products. Only the doubtful ones are worth a person's time.

    Returns:
        How many were added.
    """
    job = lock_job(connection, job_id)
    if job["kind"] != PRODUCTS:
        raise PurchaseError("wrong_kind", "only a list of products can be accepted as a whole")
    rows = connection.execute(
        "SELECT row_number, content, suggestions FROM import_rows WHERE job_id = %s AND state = 'review' ORDER BY row_number",
        (job_id,),
    ).fetchall()
    clear = []
    for number, content, suggestions in rows:
        may_be_known = any(looks_alike(content["name"], one["name"]) for one in suggestions)
        if not may_be_known and problem_of_row(PRODUCTS, content) is None:
            clear.append(number)
    for number in clear:
        resolve_row(connection, tenant_id, job_id, number, Choice(is_new=True), actor)
    return len(clear)


@dataclasses.dataclass(frozen=True)
class Finished:
    """What came out: booked lines, lines that still wait, and the delivery."""

    booked: int
    waiting: int
    purchase_id: UUID | None = None
    mismatches: tuple[str, ...] = ()


def finish_job(
    connection: Connection,
    tenant_id: UUID,
    job_id: UUID,
    actor: str,
    order_id: UUID | None = None,
    received_on: date | None = None,
) -> Finished:
    """Book everything that is clear.

    A delivery is booked as a whole or not at all, because its sums must fit the paper. The other kinds book the clear lines and stay open
    until the queue is empty.
    """
    job = lock_job(connection, job_id)
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            "SELECT row_number, content, state, product_id FROM import_rows WHERE job_id = %s ORDER BY row_number",
            (job_id,),
        ).fetchall()
    waiting = sum(row["state"] == REVIEW for row in rows)
    ready = [row for row in rows if row["state"] == MATCHED]
    purchase_id: UUID | None = None
    mismatches: tuple[str, ...] = ()
    if job["kind"] in (E_INVOICE, SUPPLIER_FILE):
        if waiting or any(row["state"] == LEFT_OUT for row in rows):
            raise PurchaseError(
                "lines_open", f"{waiting} lines are not clear yet, and an invoice cannot be booked in part"
            )
        stored = store_purchase(
            connection, tenant_id, delivery_from(connection, job, ready, actor, order_id, received_on)
        )
        purchase_id, mismatches = stored.purchase_id, stored.mismatches
    elif job["kind"] == OPENING_STOCK:
        for row in ready:
            book_opening_stock(connection, tenant_id, job, row, actor)
    connection.execute(
        "UPDATE import_rows SET state = 'done' WHERE job_id = %s AND state = 'matched'", (job_id,)
    )
    if not waiting:
        connection.execute(
            "UPDATE import_jobs SET state = 'done', purchase_id = %s WHERE job_id = %s", (purchase_id, job_id)
        )
    append_entry(
        connection,
        actor,
        "import.booked",
        "import_job",
        str(job_id),
        {"rows": len(ready), "waiting": waiting},
    )
    return Finished(len(ready), waiting, purchase_id, mismatches)


def delivery_from(
    connection: Connection,
    job: dict[str, Any],
    rows: list[dict[str, Any]],
    actor: str,
    order_id: UUID | None,
    received_on: date | None,
) -> NewPurchase:
    """Turn the lines of a file into an invoice for store_purchase."""
    header = job["header"]
    known = {
        row[0]: row[1:]
        for row in connection.execute(
            "SELECT product_id, units_per_pack, hsn_code, gst_rate_basis_points FROM products WHERE product_id = ANY(%s)",
            ([row["product_id"] for row in rows],),
        )
    }
    lines = []
    for row in rows:
        content = row["content"]
        pack, hsn_code, gst = known[row["product_id"]]
        amounts = None
        if "taxable_paise" in content:
            amounts = tuple(
                content[name] for name in ("taxable_paise", "cgst_paise", "sgst_paise", "igst_paise")
            )
        rate = content.get("gst_rate_basis_points")
        lines.append(
            InvoiceLine(
                product_id=row["product_id"], batch_number=content["batch_number"],
                expires_on=date.fromisoformat(content["expires_on"]) if content.get("expires_on") else None,
                mrp_paise=content["mrp_paise"], units_per_pack=pack, packs=content["packs"], free_packs=content["free_packs"],
                pack_price_paise=content["pack_price_paise"], discount_paise=content["discount_paise"],
                hsn_code=content.get("hsn_code") or hsn_code, gst_rate_basis_points=gst if rate is None else rate,
                received_units=content.get("received_units"), amounts=amounts,
            )
        )  # fmt: skip
    return NewPurchase(
        shop_id=job["shop_id"], supplier_id=UUID(header["supplier_id"]), invoice_number=header["invoice_number"],
        invoice_date=date.fromisoformat(header["invoice_date"]), received_on=received_on or datetime.now(INDIA).date(), lines=tuple(lines),
        idempotency_key=uuid5(job["job_id"], "delivery"), actor=actor, order_id=order_id, irn=header["irn"],
        source=E_INVOICE if job["kind"] == E_INVOICE else "file", is_inter_state=header["is_inter_state"], other_paise=header["other_paise"],
        total_paise=header["total_paise"],
    )  # fmt: skip


def book_opening_stock(
    connection: Connection, tenant_id: UUID, job: dict[str, Any], row: dict[str, Any], actor: str
) -> None:
    """Add one batch with the stock that was there before medoRa."""
    content, product_id = row["content"], row["product_id"]
    stock = read_stock_row(content)
    pack = connection.execute(
        "SELECT units_per_pack, hsn_code, gst_rate_basis_points FROM products WHERE product_id = %s",
        (product_id,),
    ).fetchone()
    assert pack is not None  # The row has a foreign key to the product.
    units = stock.units if stock.units is not None else (stock.packs or 0) * int(pack[0])
    supplier_id = add_supplier(connection, tenant_id, content.get("supplier") or OWN_STOCK, None, actor)
    line = InvoiceLine(
        product_id, stock.batch_number, stock.expires_on, stock.mrp_paise, int(pack[0]), 1, 0, stock.purchase_price_paise, 0, pack[1], pack[2],
    )  # fmt: skip
    batch_id = find_or_add_batch(connection, tenant_id, supplier_id, line)
    if units:
        movement = NewMovement(
            shop_id=job["shop_id"], product_id=product_id, batch_id=batch_id, movement_type="received", quantity=units, actor=actor,
            occurred_at=datetime.now(UTC), idempotency_key=uuid5(job["job_id"], f"row {row['row_number']}"), reference="Opening stock",
        )  # fmt: skip
        record_movement(connection, tenant_id, movement)


JOB = """
SELECT job_id, shop_id, kind, file_name, header, state, purchase_id, created_at,
       (SELECT count(*) FROM import_rows WHERE job_id = import_jobs.job_id AND state = 'review')::integer AS waiting,
       (SELECT count(*) FROM import_rows WHERE job_id = import_jobs.job_id)::integer AS lines,
       (SELECT count(*) FROM import_rows WHERE job_id = import_jobs.job_id AND matched_by IN ('learned', 'code', 'name'))::integer AS found_alone
FROM import_jobs
"""


def read_job(connection: Connection, job_id: UUID, only_open_rows: bool = False) -> dict[str, Any]:
    """A job with its lines."""
    with connection.cursor(row_factory=dict_row) as cursor:
        job = cursor.execute(JOB + " WHERE job_id = %s", (job_id,)).fetchone()
        if job is None:
            raise PurchaseError("no_job", "there is no such import")
        rows = cursor.execute(
            "SELECT row_number, content, import_rows.state, product_id, products.name AS product, matched_by, suggestions, problem "
            "FROM import_rows LEFT JOIN products USING (product_id) WHERE job_id = %s AND (%s IS FALSE OR state = 'review') "
            "ORDER BY row_number LIMIT 2000",
            (job_id, only_open_rows),
        ).fetchall()
    return job | {"rows": rows}


def list_jobs(connection: Connection, shop_id: UUID) -> list[dict[str, Any]]:
    """The imports of a shop, those with open questions first."""
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            JOB + " WHERE shop_id = %s ORDER BY state <> 'open', created_at DESC LIMIT 100", (shop_id,)
        ).fetchall()


def cancel_job(connection: Connection, job_id: UUID, actor: str) -> None:
    """Throw an import away, for example because it was the wrong file. Only if nothing of it was booked."""
    lock_job(connection, job_id)
    booked = connection.execute(
        "SELECT 1 FROM import_rows WHERE job_id = %s AND state = 'done' LIMIT 1", (job_id,)
    ).fetchone()
    if booked is not None:
        raise PurchaseError("job_closed", "a part of this file is booked already")
    connection.execute("UPDATE import_jobs SET state = 'cancelled' WHERE job_id = %s", (job_id,))
    append_entry(connection, actor, "import.cancelled", "import_job", str(job_id), {})
