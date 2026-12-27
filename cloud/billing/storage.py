"""Save bills and credit notes, and read them again.

What happens for one bill, all in one transaction (so all of it is saved, or nothing):

    1. lock the stock of the products     nobody else can sell them now
    2. was this key used before?          then the stored bill is the answer, and nothing is written
    3. choose batches                     fefo.py; recalled batches are left out
    4. ask the legal rules                cloud/compliance; one broken rule can stop the sale
    5. calculate the price                pricing.py
    6. store bill, prescription, lines    the database gives out the number and writes the registers
    7. store payments and debt            the database checks the credit limit
    8. store the stock movements          cloud/stock/ledger.py, each with its audit entry
    9. store the audit entry of the bill

Every function expects to be called inside tenant_transaction. The order of the locks is explained in migration 0013.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

import psycopg

from cloud.audit.log import append_entry
from cloud.billing.fefo import BatchStock, Pick, choose_batches
from cloud.billing.pricing import (
    Cart,
    CartLine,
    PricedBill,
    PricedLine,
    price_cart,
)
from cloud.compliance.approvals import (
    content_fingerprint,
    is_pharmacist_on_duty,
    is_valid_approval,
    store_approval,
)
from cloud.compliance.facts import CheckedLine, LineToCheck, Prescription, check_sale, refuse_if_blocked
from cloud.compliance.rules import WARN, Decision
from cloud.database.connection import Connection
from cloud.stock.ledger import IdempotencyConflictError, NewMovement, record_movement

INDIA = ZoneInfo("Asia/Kolkata")
KERALA_STATE_CODE = "32"
CREDIT = "credit"


class BillingError(Exception):
    """The bill cannot be made. `code` is for programs, `details` helps the counter to correct the request."""

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


@dataclasses.dataclass(frozen=True)
class WantedLine:
    """One product a customer wants.

    Attributes:
        product_id: The product.
        units: Base units, such as 3 tablets.
        discount_basis_points: 1000 for 10%.
        pack_price_paise: Price of one pack; None for the MRP of the batch.
        batch_id: Only if a pharmacist insists on this batch; None: the first to expire.
        override_reason: Why; required together with batch_id.
        scanned_code: Text of the code on the pack, if it was scanned (Schedule H2).
    """

    product_id: UUID
    units: int
    discount_basis_points: int = 0
    pack_price_paise: int | None = None
    batch_id: UUID | None = None
    override_reason: str | None = None
    scanned_code: str | None = None


@dataclasses.dataclass(frozen=True)
class NewBill:
    """A sale to be stored.

    Attributes:
        shop_id: Where it happens.
        lines: What is sold.
        payments: How it is paid: method -> paise. "credit" (udhaar) needs a customer. Together exactly the amount to pay.
        idempotency_key: Chosen by the counter. Sending the same bill again with the same key never makes a second one.
        billed_at: Moment of the sale, with time zone.
        actor: Who sells.
        bill_discount_paise: Discount on the whole bill.
        customer_id: None for an anonymous customer.
        is_business_sale: True: the customer's tax number goes on the bill.
        price_includes_tax: False if the prices were quoted without GST.
        prescription: What was copied from the prescription; needed for prescription medicines.
        approval_id: The pharmacist's approval, if somebody else sells. A pharmacist on duty needs none.
    """

    shop_id: UUID
    lines: tuple[WantedLine, ...]
    payments: dict[str, int]
    idempotency_key: UUID
    billed_at: datetime
    actor: str
    bill_discount_paise: int = 0
    customer_id: UUID | None = None
    is_business_sale: bool = False
    price_includes_tax: bool = True
    prescription: Prescription | None = None
    approval_id: UUID | None = None


@dataclasses.dataclass(frozen=True)
class NewReturn:
    """Goods that come back.

    Attributes:
        bill_id: The bill they were sold with.
        units_by_line: Line number on that bill -> units that come back.
        reason: Why; it is printed on the credit note.
        refund_method: How money is handed back: cash, upi or card. A debt from the same bill is reduced first.
        goes_back_to_stock: False: the goods may not be sold again and leave the stock at once.
        idempotency_key, billed_at, actor: As in NewBill.
    """

    bill_id: UUID
    units_by_line: dict[int, int]
    reason: str
    refund_method: str
    goes_back_to_stock: bool
    idempotency_key: UUID
    billed_at: datetime
    actor: str


@dataclasses.dataclass(frozen=True)
class StoredBill:
    """The answer: which bill it is, and whether it had been stored before.

    warnings: What the rules noticed without stopping the sale, as pairs of line number and decision. Empty for a stored bill.
    """

    bill_id: UUID
    number: str
    total_paise: int
    round_off_paise: int
    payable_paise: int
    already_stored: bool
    warnings: tuple[tuple[int, Decision], ...] = ()


@dataclasses.dataclass(frozen=True)
class SoldLine:
    """A line ready to be stored: a part of a wanted line that comes from one batch."""

    product_id: UUID
    batch_id: UUID
    cart_line: CartLine
    hsn_code: str
    override_reason: str | None
    scanned_code: str | None = None


def fingerprint(request: NewBill | NewReturn) -> str:
    """Recognise the same request. Time and person may differ: a counter sends again later, maybe after a colleague took over."""
    content = dataclasses.asdict(request)
    del content["billed_at"], content["actor"]
    # A sale that is sent again after a lost answer can carry a new approval. It is still the same sale.
    content.pop("approval_id", None)
    # default=str writes IDs as text; sort_keys gives the same text for the same content.
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def find_stored(connection: Connection, key: UUID, request_sha256: str) -> StoredBill | None:
    """Look for a bill that was stored with this key.

    Raises:
        IdempotencyConflictError: If the key was used for a different request.
    """
    row = connection.execute(
        "SELECT bill_id, number, total_paise, round_off_paise, payable_paise, request_sha256 "
        "FROM bills WHERE idempotency_key = %s",
        (key,),
    ).fetchone()
    if row is None:
        return None
    if row[5] != request_sha256:
        raise IdempotencyConflictError(f"key {key} belongs to another bill")
    bill_id, number, total, round_off, payable, _ = row
    return StoredBill(bill_id, number, total, round_off, payable, already_stored=True)


def lock_stock(connection: Connection, shop_id: UUID, product_ids: Sequence[UUID]) -> None:
    """Step 1. Waits until no other sale of these products in this shop is running (ADR-008)."""
    connection.execute("SELECT lock_stock(%s, %s)", (shop_id, sorted(set(product_ids))))


def batches_in_stock(
    connection: Connection, shop_id: UUID, product_id: UUID
) -> dict[str, tuple[BatchStock, int]]:
    """All batches of a product that have stock in a shop and may be sold: ID -> (batch, MRP in paise).

    Recalled batches are left out, so the next good batch is taken without anybody having to think of it.
    """
    rows = connection.execute(
        "SELECT batch_id, quantity, expires_on, mrp_paise FROM current_stock JOIN batches USING (tenant_id, batch_id, product_id) "
        "WHERE shop_id = %s AND product_id = %s "
        "AND NOT EXISTS (SELECT 1 FROM batch_recall(batch_id) WHERE state = 'frozen')",
        (shop_id, product_id),
    ).fetchall()
    return {str(row[0]): (BatchStock(str(row[0]), int(row[1]), row[2]), int(row[3])) for row in rows}


def sold_lines_for(
    connection: Connection, new: NewBill, wanted: WantedLine, taken: dict[str, int], today: date
) -> list[SoldLine]:
    """Step 3 for one wanted line: choose batches and prepare one bill line per batch.

    Args:
        connection: Inside tenant_transaction, stock already locked.
        new: The whole request.
        wanted: The line.
        taken: Units that earlier lines of this bill already took from each batch; is updated. Without it, the same product
            on two lines could use the same tablets twice.
        today: Day of the sale in India.
    """
    product = connection.execute(
        "SELECT units_per_pack, gst_rate_basis_points, hsn_code, name FROM products WHERE product_id = %s AND is_active",
        (wanted.product_id,),
    ).fetchone()
    if product is None:
        raise BillingError("unknown_product", "no such product", product_id=str(wanted.product_id))
    units_per_pack, gst_rate, hsn_code, _ = product
    batches = batches_in_stock(connection, new.shop_id, wanted.product_id)
    left = [
        dataclasses.replace(batch, units=batch.units - taken.get(batch_id, 0))
        for batch_id, (batch, _) in batches.items()
    ]
    chosen_batch = str(wanted.batch_id) if wanted.batch_id else None
    picks: list[Pick] = choose_batches(left, wanted.units, today, chosen_batch, wanted.override_reason)
    lines: list[SoldLine] = []
    for pick in picks:
        taken[pick.batch_id] = taken.get(pick.batch_id, 0) + pick.units
        mrp = batches[pick.batch_id][1]
        price = mrp if wanted.pack_price_paise is None else wanted.pack_price_paise
        cart_line = CartLine(pick.units, units_per_pack, price, mrp, gst_rate, wanted.discount_basis_points)
        reason = wanted.override_reason if chosen_batch else None
        lines.append(
            SoldLine(wanted.product_id, UUID(pick.batch_id), cart_line, hsn_code, reason, wanted.scanned_code)
        )
    return lines


def choose_lines(connection: Connection, new: NewBill) -> list[SoldLine]:
    """Step 3 for the whole bill."""
    today = new.billed_at.astimezone(INDIA).date()
    taken: dict[str, int] = {}
    return [part for wanted in new.lines for part in sold_lines_for(connection, new, wanted, taken, today)]


def check_before_sale(connection: Connection, new: NewBill) -> list[CheckedLine]:
    """Ask the rules without selling, so that the counter can show early what is still missing.

    The same batches are chosen as in a sale at this moment. Nothing is locked and nothing is stored, so a sale a minute later can
    still have another answer; create_bill asks again. Payments and prices are not looked at.
    """
    is_approved, _ = approval_for(connection, new)
    lines = [
        LineToCheck(part.product_id, part.batch_id, part.cart_line.units, part.scanned_code)
        for part in choose_lines(connection, new)
    ]
    return check_sale(connection, lines, new.prescription, is_approved, new.billed_at)


def tax_situation(connection: Connection, new: NewBill) -> tuple[str | None, bool]:
    """Find the buyer's tax number and whether the goods go to another state.

    Returns:
        The buyer's GSTIN (None for a normal customer), and True for a sale to another state.
    """
    if not new.is_business_sale:
        return (
            None,
            False,
        )  # At the counter the goods change hands in the shop, so it is always the shop's state.
    buyer = connection.execute(
        "SELECT gstin FROM customers WHERE customer_id = %s", (new.customer_id,)
    ).fetchone()
    if buyer is None or buyer[0] is None:
        raise BillingError("buyer_gstin_missing", "a business bill needs a customer with a GSTIN")
    seller = connection.execute("SELECT gstin FROM shops WHERE shop_id = %s", (new.shop_id,)).fetchone()
    seller_state = seller[0][:2] if seller and seller[0] else KERALA_STATE_CODE
    return buyer[0], buyer[0][:2] != seller_state


def check_payments(payments: dict[str, int], payable: int, customer_id: UUID | None) -> None:
    """The payments must be exactly the amount to pay. The answer names the amount, so the counter can correct it."""
    if sum(payments.values()) != payable or any(amount <= 0 for amount in payments.values()):
        raise BillingError(
            "payment_mismatch", "the payments are not the amount to pay", payable_paise=payable
        )
    if CREDIT in payments and customer_id is None:
        raise BillingError("credit_needs_customer", "credit is only given to a known customer")


def insert_bill(connection: Connection, tenant_id: UUID, values: dict[str, Any]) -> StoredBill:
    """Step 6a. The database fills in number, serial and financial year.

    Raises:
        IdempotencyConflictError: If the key was used for another request that did not touch the same products.
    """
    columns = ", ".join(["tenant_id", *values])
    places = ", ".join(["%s"] * (len(values) + 1))
    try:
        row = connection.execute(
            f"INSERT INTO bills ({columns}) VALUES ({places}) "
            "RETURNING bill_id, number, total_paise, round_off_paise, payable_paise",
            (tenant_id, *values.values()),
        ).fetchone()
    except psycopg.errors.UniqueViolation as error:
        raise IdempotencyConflictError(f"key {values['idempotency_key']} belongs to another bill") from error
    assert row is not None  # an INSERT without error always returns its row
    bill_id, number, total, round_off, payable = row
    return StoredBill(bill_id, number, total, round_off, payable, already_stored=False)


def insert_lines(
    connection: Connection, tenant_id: UUID, bill_id: UUID, rows: Sequence[dict[str, Any]]
) -> None:
    """Step 6c. All rows have the same columns."""
    columns = list(rows[0])
    statement = (
        f"INSERT INTO bill_lines (tenant_id, bill_id, line_number, {', '.join(columns)}) "
        f"VALUES (%s, %s, %s, {', '.join(['%s'] * len(columns))})"
    )
    for number, row in enumerate(rows, start=1):
        connection.execute(statement, (tenant_id, bill_id, number, *row.values()))


def insert_payments(
    connection: Connection, tenant_id: UUID, bill: StoredBill, kind: str, payments: dict[str, int]
) -> None:
    """Step 7a."""
    for method, amount in payments.items():
        connection.execute(
            "INSERT INTO bill_payments (tenant_id, bill_id, kind, method, amount_paise) VALUES (%s, %s, %s, %s, %s)",
            (tenant_id, bill.bill_id, kind, method, amount),
        )


def insert_debt(
    connection: Connection,
    tenant_id: UUID,
    bill: StoredBill,
    kind: str,
    amount: int,
    request: NewBill | NewReturn,
    customer_id: UUID,
) -> None:
    """Step 7b. The database refuses a sale above the customer's limit."""
    connection.execute(
        "INSERT INTO credit_entries (tenant_id, customer_id, kind, amount_paise, bill_id, actor, occurred_at, "
        "idempotency_key) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (
            tenant_id,
            customer_id,
            kind,
            amount,
            bill.bill_id,
            request.actor,
            request.billed_at,
            uuid5(request.idempotency_key, "credit"),
        ),
    )


def lock_customer(connection: Connection, customer_id: UUID | None) -> None:
    """Take the lock on the customer before the bill is stored (see migration 0013 for the reason)."""
    if customer_id is None:
        return
    row = connection.execute("SELECT lock_customer(%s)", (customer_id,)).fetchone()
    if row is None or not row[0]:
        raise BillingError("unknown_customer", "no such customer")


def amounts_of(line: PricedLine, sign: int) -> dict[str, int]:
    """The money columns of a bill line; sign is -1 for a return."""
    return {name: sign * amount for name, amount in dataclasses.asdict(line).items()}


def line_row(part: SoldLine, line: PricedLine) -> dict[str, Any]:
    """One row of bill_lines for a sale."""
    return {
        "kind": "sale",
        "product_id": part.product_id,
        "batch_id": part.batch_id,
        "units": part.cart_line.units,
        "units_per_pack": part.cart_line.units_per_pack,
        "pack_price_paise": part.cart_line.pack_price_paise,
        "mrp_paise": part.cart_line.mrp_paise,
        "gst_rate_basis_points": part.cart_line.gst_rate_basis_points,
        "hsn_code": part.hsn_code,
        **amounts_of(line, 1),
        "override_reason": part.override_reason,
    }


def record_sold_stock(
    connection: Connection, tenant_id: UUID, new: NewBill, number: str, sold: Sequence[SoldLine]
) -> None:
    """Step 8. The keys are made from the bill's key, so the ledger also recognises a repeated bill."""
    for position, part in enumerate(sold):
        movement = NewMovement(
            shop_id=new.shop_id,
            product_id=part.product_id,
            batch_id=part.batch_id,
            movement_type="sold",
            quantity=-part.cart_line.units,
            actor=new.actor,
            occurred_at=new.billed_at,
            idempotency_key=uuid5(new.idempotency_key, f"line {position}"),
            reference=number,
            reason=part.override_reason,
        )
        record_movement(connection, tenant_id, movement)


def approval_for(connection: Connection, new: NewBill) -> tuple[bool, UUID | None]:
    """Find out whether this sale is approved.

    Returns:
        True and the ID of an approval that was given before; True and None if the seller is the pharmacist on duty, whose approval
        is written together with the bill; False and None if nobody has approved it.

    Raises:
        BillingError: If the approval that was sent does not fit: too old, already used, or for other medicines.
    """
    if new.approval_id is not None:
        content = content_fingerprint(
            new.shop_id, [(line.product_id, line.units) for line in new.lines], new.prescription
        )
        if not is_valid_approval(connection, new.approval_id, new.shop_id, content):
            raise BillingError(
                "approval_invalid", "the approval is too old, used, or was given for something else"
            )
        return True, new.approval_id
    return is_pharmacist_on_duty(connection, new.shop_id), None


def check_rules(
    connection: Connection, new: NewBill, sold: Sequence[SoldLine], is_approved: bool
) -> list[CheckedLine]:
    """Step 4. Ask the legal rules about every line.

    Raises:
        SaleBlockedError: If a rule forbids the sale as it is.
    """
    lines = [
        LineToCheck(part.product_id, part.batch_id, part.cart_line.units, part.scanned_code) for part in sold
    ]
    checked = check_sale(connection, lines, new.prescription, is_approved, new.billed_at)
    refuse_if_blocked(checked)
    return checked


def insert_prescription(
    connection: Connection, tenant_id: UUID, bill_id: UUID, prescription: Prescription
) -> None:
    """Step 6b. The rules have checked that nothing is missing, and the database checks it again."""
    values = dataclasses.asdict(prescription)
    connection.execute(
        f"INSERT INTO prescriptions (tenant_id, bill_id, {', '.join(values)}) "
        f"VALUES (%s, %s, {', '.join(['%s'] * len(values))})",
        (tenant_id, bill_id, *values.values()),
    )


def insert_findings(
    connection: Connection, tenant_id: UUID, bill_id: UUID, checked: Sequence[CheckedLine]
) -> None:
    """Step 6d. Keep what every rule said, so that a bill can still be explained years later."""
    rows = [
        (tenant_id, bill_id, line.line_number, found.rule_key, found.outcome, found.citation, found.detail)
        for line in checked
        for found in line.decisions
    ]
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO bill_findings (tenant_id, bill_id, line_number, rule_key, outcome, citation, detail) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            rows,
        )


def store_sale(
    connection: Connection,
    tenant_id: UUID,
    new: NewBill,
    sold: Sequence[SoldLine],
    cart: Cart,
    priced: PricedBill,
    buyer_gstin: str | None,
    checked: Sequence[CheckedLine],
    approval_id: UUID | None,
) -> StoredBill:
    """Steps 6 to 9: write everything that belongs to a finished bill."""
    values = {
        "shop_id": new.shop_id,
        "kind": "sale",
        "customer_id": new.customer_id,
        "buyer_gstin": buyer_gstin,
        "price_includes_tax": cart.price_includes_tax,
        "is_inter_state": cart.is_inter_state,
        "rounds_to_rupee": cart.rounds_to_rupee,
        "total_paise": priced.total_paise,
        "round_off_paise": priced.round_off_paise,
        "payable_paise": priced.payable_paise,
        "billed_at": new.billed_at,
        "actor": new.actor,
        "idempotency_key": new.idempotency_key,
        "request_sha256": fingerprint(new),
        "approval_id": approval_id,
    }
    bill = insert_bill(connection, tenant_id, values)
    # Before the lines: when a line is stored, the database looks for the prescription.
    if new.prescription is not None and any(line.prescription_class != "none" for line in checked):
        insert_prescription(connection, tenant_id, bill.bill_id, new.prescription)
    rows = [line_row(part, line) for part, line in zip(sold, priced.lines, strict=True)]
    insert_lines(connection, tenant_id, bill.bill_id, rows)
    insert_findings(connection, tenant_id, bill.bill_id, checked)
    insert_payments(connection, tenant_id, bill, "sale", new.payments)
    if CREDIT in new.payments and new.customer_id is not None:
        insert_debt(connection, tenant_id, bill, "sale", new.payments[CREDIT], new, new.customer_id)
    record_sold_stock(connection, tenant_id, new, bill.number, sold)
    details = {
        "number": bill.number,
        "payable_paise": bill.payable_paise,
        "payments": new.payments,
        "lines": len(rows),
    }
    if approval_id is not None:
        details["approval_id"] = str(approval_id)
    append_entry(connection, new.actor, "bill.created", "bill", str(bill.bill_id), details)
    return bill


def create_bill(connection: Connection, tenant_id: UUID, new: NewBill) -> StoredBill:
    """Sell: store one bill with everything that belongs to it.

    Args:
        connection: Connection inside tenant_transaction for the same tenant.
        tenant_id: The pharmacy business.
        new: The sale.

    Returns:
        The stored bill; if the key was used before, the bill from then.

    Raises:
        BillingError: If product, customer or payments do not fit.
        PricingError: If a price or discount is impossible (pricing.py).
        BatchChoiceError: If there is not enough good stock (fefo.py).
        SaleBlockedError: If a legal rule forbids the sale as it is (cloud/compliance).
        IdempotencyConflictError: If the key belongs to a different request.
        psycopg.errors.IntegrityError: If the database refuses, for example because of the credit limit or because no
            pharmacist is on duty for a controlled drug.
    """
    if new.billed_at.tzinfo is None:
        raise ValueError("billed_at needs a time zone")
    lock_stock(connection, new.shop_id, [line.product_id for line in new.lines])
    # Looked up only after waiting for the lock: if the same request was running at the same time, it has finished now.
    stored = find_stored(connection, new.idempotency_key, fingerprint(new))
    if stored is not None:
        return stored
    lock_customer(connection, new.customer_id)

    sold = choose_lines(connection, new)
    is_approved, approval_id = approval_for(connection, new)
    checked = check_rules(connection, new, sold, is_approved)

    buyer_gstin, is_inter_state = tax_situation(connection, new)
    cart = Cart(
        tuple(part.cart_line for part in sold),
        new.bill_discount_paise,
        price_includes_tax=new.price_includes_tax,
        is_inter_state=is_inter_state,
    )
    priced = price_cart(cart)
    check_payments(new.payments, priced.payable_paise, new.customer_id)
    if approval_id is None and is_approved and any(line.needs_pharmacist for line in checked):
        # The seller is the pharmacist on duty. The approval is written down all the same, so every register line has one.
        content = content_fingerprint(
            new.shop_id, [(line.product_id, line.units) for line in new.lines], new.prescription
        )
        approval_id = store_approval(connection, tenant_id, new.shop_id, content)
    bill = store_sale(connection, tenant_id, new, sold, cart, priced, buyer_gstin, checked, approval_id)
    warnings = tuple(
        (line.line_number, found) for line in checked for found in line.decisions if found.outcome == WARN
    )
    return dataclasses.replace(bill, warnings=warnings)
