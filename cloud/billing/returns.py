"""Take goods back: a credit note is a second bill with negative numbers, and the old one stays as it was.

Everything that came back earlier is counted first, under the same lock as a sale. So two counters cannot take back the same
strip twice, and all credit notes of a bill together never hand back a paisa more than was paid.
"""

from __future__ import annotations

import dataclasses
from typing import Any
from uuid import UUID, uuid5

from cloud.audit.log import append_entry
from cloud.billing.pricing import PricedLine, price_return, refund_payable
from cloud.billing.storage import (
    CREDIT,
    BillingError,
    NewReturn,
    StoredBill,
    amounts_of,
    find_stored,
    fingerprint,
    insert_bill,
    insert_debt,
    insert_lines,
    insert_payments,
    lock_customer,
    lock_stock,
)
from cloud.database.connection import Connection
from cloud.stock.ledger import NewMovement, record_movement

# In the order of PricedLine's attributes.
MONEY_COLUMNS = "gross_paise, discount_paise, taxable_paise, cgst_paise, sgst_paise, igst_paise, total_paise"
COPIED_COLUMNS = (
    "product_id",
    "batch_id",
    "units_per_pack",
    "pack_price_paise",
    "mrp_paise",
    "gst_rate_basis_points",
    "hsn_code",
)


@dataclasses.dataclass(frozen=True)
class OriginalLine:
    """A line of the bill the goods were sold with.

    Attributes:
        units: Units sold.
        returned: Units that came back before.
        priced: What the line cost.
        copied: Columns that the credit note repeats, such as product and tax rate.
    """

    units: int
    returned: int
    priced: PricedLine
    copied: dict[str, Any]


def load_original_lines(connection: Connection, bill_id: UUID) -> dict[int, OriginalLine]:
    """Read the lines of a bill and how much of each came back: line number -> line."""
    returned = {
        int(line): -int(units)
        for line, units in connection.execute(
            "SELECT returned_line, sum(units) FROM bill_lines JOIN bills USING (tenant_id, bill_id) "
            "WHERE original_bill_id = %s GROUP BY returned_line",
            (bill_id,),
        )
    }
    lines: dict[int, OriginalLine] = {}
    for row in connection.execute(
        f"SELECT line_number, units, {MONEY_COLUMNS}, {', '.join(COPIED_COLUMNS)} FROM bill_lines WHERE bill_id = %s",
        (bill_id,),
    ):
        number, units, *values = row
        priced, copied = PricedLine(*values[:7]), dict(zip(COPIED_COLUMNS, values[7:], strict=True))
        lines[number] = OriginalLine(units, returned.get(number, 0), priced, copied)
    return lines


def money_so_far(connection: Connection, bill_id: UUID) -> tuple[int, int]:
    """What earlier credit notes of a bill gave back: (sum of their lines, reduction of the debt), both positive."""
    row = connection.execute(
        "SELECT coalesce(-sum(total_paise), 0), coalesce(-sum((SELECT amount_paise FROM bill_payments "
        "WHERE bill_payments.bill_id = bills.bill_id AND method = 'credit')), 0) "
        "FROM bills WHERE original_bill_id = %s",
        (bill_id,),
    ).fetchone()
    assert row is not None  # an aggregate always returns one row
    return int(row[0]), int(row[1])


def split_refund(
    connection: Connection, bill_id: UUID, refund: int, credit_before: int, method: str
) -> dict[str, int]:
    """Decide how the money goes back: first the debt from this bill disappears, the rest is handed out.

    Example: a bill of ₹100, ₹60 of it on credit. ₹80 come back: ₹60 less debt and ₹20 in cash. Handing out ₹80 in cash would
    give the customer money that was never paid.
    """
    row = connection.execute(
        "SELECT amount_paise FROM bill_payments WHERE bill_id = %s AND method = %s", (bill_id, CREDIT)
    ).fetchone()
    debt_left = (int(row[0]) if row else 0) - credit_before
    from_debt = min(refund, debt_left)
    parts = {CREDIT: from_debt, method: refund - from_debt}
    return {name: -amount for name, amount in parts.items() if amount > 0}


def price_returned_lines(
    lines: dict[int, OriginalLine], units_by_line: dict[int, int]
) -> list[tuple[int, OriginalLine, int, PricedLine]]:
    """Calculate every returned line: (line number, original, units, amounts).

    Raises:
        BillingError: If the bill has no such line.
        PricingError: If more would come back than was sold.
    """
    result: list[tuple[int, OriginalLine, int, PricedLine]] = []
    for number, units in sorted(units_by_line.items()):
        if number not in lines:
            raise BillingError("unknown_line", f"the bill has no line {number}")
        original = lines[number]
        result.append(
            (number, original, units, price_return(original.priced, original.units, original.returned, units))
        )
    if not result:
        raise BillingError("nothing_returned", "a return needs at least one line")
    return result


def record_returned_stock(
    connection: Connection,
    tenant_id: UUID,
    shop_id: UUID,
    note: StoredBill,
    new: NewReturn,
    line: OriginalLine,
    number: int,
    units: int,
) -> None:
    """Put the units back into the ledger. Goods that may not be sold again leave it at once, with the reason."""
    movement = NewMovement(
        shop_id=shop_id,
        product_id=line.copied["product_id"],
        batch_id=line.copied["batch_id"],
        movement_type="returned",
        quantity=units,
        actor=new.actor,
        occurred_at=new.billed_at,
        idempotency_key=uuid5(new.idempotency_key, f"line {number}"),
        reference=note.number,
        reason=new.reason,
    )
    record_movement(connection, tenant_id, movement)
    if not new.goes_back_to_stock:
        removal = dataclasses.replace(
            movement,
            movement_type="adjusted",
            quantity=-units,
            idempotency_key=uuid5(new.idempotency_key, f"removed {number}"),
            reason=f"returned, not to be sold again: {new.reason}",
        )
        record_movement(connection, tenant_id, removal)


def return_goods(connection: Connection, tenant_id: UUID, new: NewReturn) -> StoredBill:
    """Write one credit note.

    Args:
        connection: Connection inside tenant_transaction for the same tenant.
        tenant_id: The pharmacy business.
        new: What comes back.

    Returns:
        The credit note; its amounts are negative. If the key was used before, the note from then.

    Raises:
        BillingError: If the bill or line does not exist.
        PricingError: If more would come back than was sold.
        IdempotencyConflictError: If the key belongs to a different request.
    """
    row = connection.execute(
        "SELECT shop_id, customer_id, buyer_gstin, price_includes_tax, is_inter_state, rounds_to_rupee "
        "FROM bills WHERE bill_id = %s AND kind = 'sale'",
        (new.bill_id,),
    ).fetchone()
    if row is None:
        raise BillingError("unknown_bill", "no such bill")
    shop_id, customer_id, buyer_gstin, price_includes_tax, is_inter_state, rounds_to_rupee = row
    # All products of the bill are locked, not only the returned ones: the rounding of this note depends on all earlier
    # notes of the bill, so two notes of one bill must never be calculated at the same time.
    products = [
        product
        for (product,) in connection.execute(
            "SELECT product_id FROM bill_lines WHERE bill_id = %s", (new.bill_id,)
        )
    ]
    lock_stock(connection, shop_id, products)
    request_sha256 = fingerprint(new)
    stored = find_stored(connection, new.idempotency_key, request_sha256)
    if stored is not None:
        return stored
    lock_customer(connection, customer_id)

    returned = price_returned_lines(load_original_lines(connection, new.bill_id), new.units_by_line)
    total = sum(priced.total_paise for _, _, _, priced in returned)
    refunded_before, credit_before = money_so_far(connection, new.bill_id)
    refund = refund_payable(refunded_before, refunded_before + total, rounds_to_rupee)
    payments = split_refund(connection, new.bill_id, refund, credit_before, new.refund_method)

    note = insert_bill(
        connection,
        tenant_id,
        {
            "shop_id": shop_id,
            "kind": "return",
            "original_bill_id": new.bill_id,
            "reason": new.reason,
            "customer_id": customer_id,
            "buyer_gstin": buyer_gstin,
            "price_includes_tax": price_includes_tax,
            "is_inter_state": is_inter_state,
            "rounds_to_rupee": rounds_to_rupee,
            "total_paise": -total,
            "round_off_paise": total - refund,
            "payable_paise": -refund,
            "billed_at": new.billed_at,
            "actor": new.actor,
            "idempotency_key": new.idempotency_key,
            "request_sha256": request_sha256,
        },
    )
    rows = [
        {
            "kind": "return",
            "units": -units,
            "returned_line": number,
            **original.copied,
            **amounts_of(priced, -1),
        }
        for number, original, units, priced in returned
    ]
    insert_lines(connection, tenant_id, note.bill_id, rows)
    insert_payments(connection, tenant_id, note, "return", payments)
    if CREDIT in payments:
        insert_debt(connection, tenant_id, note, "return", payments[CREDIT], new, customer_id)
    for number, original, units, _ in returned:
        record_returned_stock(connection, tenant_id, shop_id, note, new, original, number, units)
    append_entry(
        connection,
        new.actor,
        "bill.returned",
        "bill",
        str(new.bill_id),
        {
            "number": note.number,
            "payable_paise": note.payable_paise,
            "payments": payments,
            "reason": new.reason,
        },
    )
    return note
