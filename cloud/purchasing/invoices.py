"""Suppliers' invoices: check them, and turn them into batches and stock.

    invoice --> check_invoice (sums, tax, dates) --> batches --> stock_movements "received" --> the order moves on

Amounts of a supplier's invoice are without GST. The supplier's own rounding is accepted up to one rupee, more is a mistake that a person has
to look at. All amounts are whole paise.

FREE GOODS. "10 + 1" means: 10 packs are paid, 11 arrive. The stock grows by 11, the price of the line is that of 10, and one tablet therefore costs
less than the price on the invoice says (cloud/reports/sales.py uses this real cost).

Read next: orders.py. An e-invoice is read in e_invoice.py and ends up here as well.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4, uuid5

from psycopg.rows import dict_row

from cloud.audit.log import append_entry
from cloud.billing.documents import financial_year
from cloud.billing.pricing import divide_rounded
from cloud.database.connection import Connection
from cloud.purchasing.orders import PART_RECEIVED, SENT, PurchaseError, lock_order, note_delivery
from cloud.stock.ledger import NewMovement, record_movement

FULL = 10_000  # 100% in basis points
# Suppliers round every line and the total in their own way. More than a rupee is no rounding.
ROUNDING_PAISE = 100
TAXES = ("cgst_paise", "sgst_paise", "igst_paise")


@dataclasses.dataclass(frozen=True)
class InvoiceLine:
    """One line of a supplier's invoice.

    Attributes:
        product_id: Our product.
        batch_number, expires_on, manufactured_on, mrp_paise: As printed on the pack; the MRP is per pack.
        units_per_pack: Tablets in one strip.
        packs: Packs that are paid.
        free_packs: Packs that came for nothing.
        pack_price_paise: Price of one paid pack, without GST and before the discount.
        discount_paise: Discount on the whole line.
        hsn_code, gst_rate_basis_points: For the tax.
        received_units: Tablets that really were in the box. None: exactly what the invoice says.
        amounts: (taxable, CGST, SGST, IGST) if the supplier has printed them. None: we calculate them.
    """

    product_id: UUID
    batch_number: str
    expires_on: date | None
    mrp_paise: int
    units_per_pack: int
    packs: int
    free_packs: int
    pack_price_paise: int
    discount_paise: int
    hsn_code: str
    gst_rate_basis_points: int
    manufactured_on: date | None = None
    received_units: int | None = None
    amounts: tuple[int, int, int, int] | None = None

    @property
    def billed_units(self) -> int:
        """Tablets that the invoice promises, with the free ones."""
        return (self.packs + self.free_packs) * self.units_per_pack


@dataclasses.dataclass(frozen=True)
class NewPurchase:
    """A whole invoice.

    Attributes:
        total_paise: The amount at the bottom of the paper. None for a typed invoice without it; then ours is taken.
        idempotency_key: Chosen by the sender. The same key means the same delivery.
    """

    shop_id: UUID
    supplier_id: UUID
    invoice_number: str
    invoice_date: date
    received_on: date
    lines: tuple[InvoiceLine, ...]
    idempotency_key: UUID
    actor: str
    order_id: UUID | None = None
    irn: str | None = None
    source: str = "typed"
    is_inter_state: bool = False
    other_paise: int = 0
    total_paise: int | None = None


@dataclasses.dataclass(frozen=True)
class CheckedPurchase:
    """The amounts per line (taxable, CGST, SGST, IGST), and the total that the supplier gets."""

    amounts: tuple[tuple[int, int, int, int], ...]
    other_paise: int
    total_paise: int


def line_amounts(line: InvoiceLine, is_inter_state: bool) -> tuple[int, int, int, int]:
    """Calculate a line. Example: 10 packs of ₹80.00 with 5% -> (80000, 2000, 2000, 0)."""
    taxable = line.packs * line.pack_price_paise - line.discount_paise
    if taxable < 0:
        raise PurchaseError("wrong_amount", "the discount is larger than the line")
    if is_inter_state:
        return taxable, 0, 0, divide_rounded(taxable * line.gst_rate_basis_points, FULL)
    half = divide_rounded(taxable * line.gst_rate_basis_points, 2 * FULL)
    return taxable, half, half, 0


def check_line(line: InvoiceLine, new: NewPurchase) -> tuple[int, int, int, int]:
    """Check one line and return its amounts: those of the supplier if they are printed, otherwise ours."""
    numbers = (line.packs, line.free_packs, line.pack_price_paise, line.discount_paise, line.mrp_paise)
    if min(numbers) < 0 or line.billed_units < 1 or not 0 <= line.gst_rate_basis_points <= FULL:
        raise PurchaseError(
            "wrong_amount", f"batch {line.batch_number}: an amount is negative or nothing was delivered"
        )
    if line.expires_on is not None and line.expires_on < new.received_on:
        raise PurchaseError("expired", f"batch {line.batch_number} has expired. Send it back, do not book it")
    ours = line_amounts(line, new.is_inter_state)
    if line.amounts is None:
        return ours
    if any(abs(printed - own) > ROUNDING_PAISE for printed, own in zip(line.amounts, ours, strict=True)):
        raise PurchaseError(
            "wrong_amount",
            f"batch {line.batch_number}: the invoice says {line.amounts}, but packs x price gives {ours} paise",
        )
    return line.amounts


def check_invoice(new: NewPurchase) -> CheckedPurchase:
    """Check a whole invoice before anything is written.

    Raises:
        PurchaseError: lines, wrong_amount, wrong_total, expired or dates.
    """
    if not new.lines:
        raise PurchaseError("lines", "an invoice needs at least one line")
    if new.invoice_date > new.received_on:
        raise PurchaseError("dates", "the invoice is from a later day than the delivery")
    amounts = tuple(check_line(line, new) for line in new.lines)
    of_lines = sum(sum(line) for line in amounts)
    if new.total_paise is None:
        return CheckedPurchase(amounts, new.other_paise, of_lines + new.other_paise)
    rest = new.total_paise - of_lines - new.other_paise
    if abs(rest) > ROUNDING_PAISE:
        raise PurchaseError(
            "wrong_total",
            f"the lines give {of_lines + new.other_paise} paise, but the invoice says {new.total_paise}",
        )
    return CheckedPurchase(amounts, new.other_paise + rest, new.total_paise)


def request_fingerprint(new: NewPurchase) -> str:
    """The same for the same request. `actor` stays out: a colleague may press the button again."""
    content = dataclasses.asdict(new) | {"actor": None}
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def find_or_add_batch(connection: Connection, tenant_id: UUID, supplier_id: UUID, line: InvoiceLine) -> UUID:
    """The batch of a line. The same batch often comes with several deliveries.

    Raises:
        PurchaseError: batch_differs if it is known with another expiry or MRP. One of the two is a typing mistake, and a wrong expiry is dangerous.
    """
    row = connection.execute(
        "SELECT batch_id, expires_on, mrp_paise FROM batches WHERE product_id = %s AND supplier_id = %s AND batch_number = %s",
        (line.product_id, supplier_id, line.batch_number),
    ).fetchone()
    if row is not None:
        batch_id: UUID = row[0]
        if (row[1], row[2]) != (line.expires_on, line.mrp_paise):
            raise PurchaseError(
                "batch_differs",
                f"batch {line.batch_number} is known with expiry {row[1]} and an MRP of {row[2]} paise. Look at the pack",
            )
        return batch_id
    batch_id = uuid4()
    price = divide_rounded(line.packs * line.pack_price_paise - line.discount_paise, max(line.packs, 1))
    connection.execute(
        "INSERT INTO batches (tenant_id, batch_id, product_id, batch_number, supplier_id, manufactured_on, expires_on, "
        "purchase_price_paise, mrp_paise) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            tenant_id,
            batch_id,
            line.product_id,
            line.batch_number,
            supplier_id,
            line.manufactured_on,
            line.expires_on,
            price,
            line.mrp_paise,
        ),
    )
    return batch_id


def find_mismatch(line: InvoiceLine, agreed: dict[UUID, int | None] | None) -> str | None:
    """Say in words what does not fit. None: everything is right.

    Args:
        line: The line.
        agreed: Product -> agreed price per pack from the order. None: there was no order.
    """
    found = []
    received = line.billed_units if line.received_units is None else line.received_units
    if received != line.billed_units:
        word = "fewer" if received < line.billed_units else "more"
        found.append(f"{abs(received - line.billed_units)} {word} in the box than on the invoice")
    if agreed is not None and line.product_id not in agreed:
        found.append("not ordered")
    price = None if agreed is None else agreed.get(line.product_id)
    if price is not None and line.pack_price_paise > price:
        found.append(f"{(line.pack_price_paise - price) / 100:.2f} rupees more per pack than agreed")
    return "; ".join(found) or None


@dataclasses.dataclass(frozen=True)
class StoredPurchase:
    """The answer: the delivery, what did not fit, and the new state of the order."""

    purchase_id: UUID
    total_paise: int
    mismatches: tuple[str, ...]
    order_state: str | None
    was_repeated: bool = False


def find_stored(connection: Connection, new: NewPurchase, request_sha256: str) -> StoredPurchase | None:
    """The answer of an earlier attempt with the same key."""
    row = connection.execute(
        "SELECT purchase_id, total_paise, request_sha256, order_id FROM purchases WHERE idempotency_key = %s",
        (new.idempotency_key,),
    ).fetchone()
    if row is None:
        return None
    if row[2] != request_sha256:
        raise PurchaseError("other_request", "this key was used for another delivery")
    mismatches = connection.execute(
        "SELECT mismatch FROM purchase_lines WHERE purchase_id = %s AND mismatch IS NOT NULL ORDER BY line_number",
        (row[0],),
    ).fetchall()
    state = None if row[3] is None else str(lock_order(connection, row[3])["state"])
    return StoredPurchase(row[0], row[1], tuple(str(found[0]) for found in mismatches), state, True)


def check_order(connection: Connection, new: NewPurchase) -> dict[UUID, int | None] | None:
    """The agreed prices of the order that this delivery answers."""
    if new.order_id is None:
        return None
    order = lock_order(connection, new.order_id)
    if order["state"] not in (SENT, PART_RECEIVED):
        raise PurchaseError("wrong_step", f"goods cannot arrive for an order that is {order['state']}")
    if (order["shop_id"], order["supplier_id"]) != (new.shop_id, new.supplier_id):
        raise PurchaseError("other_order", "this order belongs to another shop or supplier")
    return dict(
        connection.execute(
            "SELECT product_id, pack_price_paise FROM purchase_order_lines WHERE order_id = %s",
            (new.order_id,),
        ).fetchall()
    )


def store_purchase(connection: Connection, tenant_id: UUID, new: NewPurchase) -> StoredPurchase:
    """Book a delivery: invoice, batches, stock, audit log, and the order.

    Example: 10 + 1 strips of 15 tablets with one strip missing. The stock grows by 150, the line keeps "15 fewer in the box than on the
    invoice", and the supplier's score learns of it.

    Args:
        connection: Inside a tenant_transaction.
        tenant_id: The pharmacy.
        new: The invoice.

    Raises:
        PurchaseError: See check_invoice, find_or_add_batch and check_order; other_request for a key that was used before.
        psycopg.errors.UniqueViolation: If this invoice of this supplier was booked before.
    """
    checked = check_invoice(new)
    request_sha256 = request_fingerprint(new)
    stored = find_stored(connection, new, request_sha256)
    if stored is not None:
        return stored
    agreed = check_order(connection, new)
    purchase_id = uuid4()
    sums = [sum(line[place] for line in checked.amounts) for place in range(4)]
    connection.execute(
        "INSERT INTO purchases (tenant_id, purchase_id, shop_id, supplier_id, order_id, invoice_number, invoice_date, financial_year, "
        "received_on, irn, source, is_inter_state, taxable_paise, cgst_paise, sgst_paise, igst_paise, other_paise, total_paise, actor, "
        "idempotency_key, request_sha256) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            tenant_id, purchase_id, new.shop_id, new.supplier_id, new.order_id, new.invoice_number.strip(), new.invoice_date,
            financial_year(new.invoice_date), new.received_on, new.irn, new.source, new.is_inter_state, *sums, checked.other_paise,
            checked.total_paise, new.actor, new.idempotency_key, request_sha256,
        ),
    )  # fmt: skip
    mismatches = []
    for number, (line, amounts) in enumerate(zip(new.lines, checked.amounts, strict=True), start=1):
        batch_id = find_or_add_batch(connection, tenant_id, new.supplier_id, line)
        mismatch = find_mismatch(line, agreed)
        received = line.billed_units if line.received_units is None else line.received_units
        connection.execute(
            "INSERT INTO purchase_lines (tenant_id, purchase_id, line_number, product_id, batch_id, units_per_pack, packs, free_packs, "
            "received_units, pack_price_paise, discount_paise, hsn_code, gst_rate_basis_points, taxable_paise, cgst_paise, sgst_paise, "
            "igst_paise, mismatch) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                tenant_id, purchase_id, number, line.product_id, batch_id, line.units_per_pack, line.packs, line.free_packs, received,
                line.pack_price_paise, line.discount_paise, line.hsn_code, line.gst_rate_basis_points, *amounts, mismatch,
            ),
        )  # fmt: skip
        if mismatch is not None:
            mismatches.append(mismatch)
        if received > 0:
            movement = NewMovement(
                shop_id=new.shop_id,
                product_id=line.product_id,
                batch_id=batch_id,
                movement_type="received",
                quantity=received,
                actor=new.actor,
                occurred_at=datetime.now(UTC),
                idempotency_key=uuid5(purchase_id, f"line {number}"),
                reference=new.invoice_number.strip(),
            )
            record_movement(connection, tenant_id, movement)
    details: dict[str, Any] = {
        "invoice": new.invoice_number.strip(),
        "total_paise": checked.total_paise,
        "lines": len(new.lines),
        "source": new.source,
    }
    append_entry(connection, new.actor, "purchase.booked", "purchase", str(purchase_id), details)
    state = None if new.order_id is None else note_delivery(connection, new.order_id, new.actor)
    return StoredPurchase(purchase_id, checked.total_paise, tuple(mismatches), state)


PURCHASES = """
SELECT purchase_id, suppliers.name AS supplier, invoice_number, invoice_date, received_on, purchases.total_paise, source, purchase_orders.number AS order_number,
       (SELECT count(*) FROM purchase_lines WHERE purchase_lines.purchase_id = purchases.purchase_id)::integer AS lines,
       (SELECT count(*) FROM purchase_lines WHERE purchase_lines.purchase_id = purchases.purchase_id AND mismatch IS NOT NULL)::integer AS mismatches
FROM purchases JOIN suppliers USING (tenant_id, supplier_id) LEFT JOIN purchase_orders USING (tenant_id, order_id)
WHERE purchases.shop_id = %s ORDER BY received_on DESC, purchases.created_at DESC LIMIT 100
"""


def list_purchases(connection: Connection, shop_id: UUID) -> list[dict[str, Any]]:
    """The last hundred deliveries of a shop."""
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(PURCHASES, (shop_id,)).fetchall()
