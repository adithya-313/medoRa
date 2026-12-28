"""Goods that expire soon go back to the supplier, and the money has to come back.

    near_expiry --> create_claim (draft) --> send_claim (the goods leave, the return note is printed)
                                                  |
                    supplier's credit note --> add_credit --> match_credit --> part_credited --> credited
                                                                                    |
                                                                       close_claim (less money, with a reason)

AGEING: every open claim shows since how many days the money is missing. Suppliers often stop taking claims after some months, so the oldest
come first.

Read next: the same steps stand in migration 0018, so that nothing can go around them.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4, uuid5

from psycopg.rows import dict_row

from cloud.audit.log import append_entry
from cloud.billing.pricing import divide_rounded
from cloud.billing.storage import lock_stock
from cloud.database.connection import Connection
from cloud.purchasing.orders import PurchaseError
from cloud.stock.ledger import NewMovement, record_movement

DRAFT, SENT, PART_CREDITED, CREDITED, CLOSED = "draft", "sent", "part_credited", "credited", "closed"
STEPS: dict[str, tuple[str, ...]] = {
    DRAFT: (SENT, CLOSED),
    SENT: (PART_CREDITED, CREDITED, CLOSED),
    PART_CREDITED: (CREDITED, CLOSED),
    CREDITED: (),
    CLOSED: (),
}
# Most suppliers want the goods three months before the expiry. The person can choose another number.
USUAL_DAYS = 90
AGE_GROUPS = (
    (30, "up to 30 days"),
    (60, "31 to 60 days"),
    (90, "61 to 90 days"),
    (None, "more than 90 days"),
)

# What one tablet of a batch has cost with GST, from the invoices of this batch. Goods from before medoRa have no invoice; then the purchase
# price of the batch and the product's present tax rate have to do.
NEAR_EXPIRY = """
SELECT batches.batch_id, batches.product_id, products.name AS product, batch_number, expires_on, expires_on - %(today)s AS days_left,
       supplier_id, suppliers.name AS supplier, quantity::integer AS units, products.units_per_pack, products.base_unit, mrp_paise,
       coalesce(cost.paise, purchase_price_paise + purchase_price_paise * gst_rate_basis_points / 10000) AS cost_paise,
       coalesce(cost.units, products.units_per_pack) AS cost_units
FROM current_stock JOIN batches USING (tenant_id, batch_id, product_id) JOIN products USING (product_id)
JOIN suppliers USING (tenant_id, supplier_id)
LEFT JOIN LATERAL (
    SELECT sum(taxable_paise + cgst_paise + sgst_paise + igst_paise)::bigint AS paise,
           sum((packs + free_packs) * purchase_lines.units_per_pack)::bigint AS units
    FROM purchase_lines WHERE purchase_lines.batch_id = batches.batch_id HAVING count(*) > 0
) AS cost ON true
WHERE shop_id = %(shop)s AND quantity > 0 AND expires_on <= %(until)s
  AND (%(batches)s::uuid[] IS NULL OR batches.batch_id = ANY(%(batches)s))
  AND NOT EXISTS (SELECT 1 FROM claim_lines JOIN expiry_claims USING (tenant_id, claim_id)
                  WHERE claim_lines.batch_id = batches.batch_id AND expiry_claims.shop_id = %(shop)s AND state = 'draft')
ORDER BY expires_on, products.name, batch_number
"""


def near_expiry(
    connection: Connection,
    shop_id: UUID,
    today: date,
    days: int = USUAL_DAYS,
    batches: Sequence[UUID] | None = None,
) -> list[dict[str, Any]]:
    """What expires within some days, or has expired, and is on no other draft. Each with its purchase value."""
    values = {"shop": shop_id, "today": today, "until": today + timedelta(days=days), "batches": batches}
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(
            NEAR_EXPIRY, {**values, "batches": None if batches is None else list(batches)}
        ).fetchall()
    return [
        row | {"value_paise": divide_rounded(row["cost_paise"] * row["units"], row["cost_units"])}
        for row in rows
    ]


def create_claim(
    connection: Connection, tenant_id: UUID, shop_id: UUID, batch_ids: Sequence[UUID], today: date, actor: str
) -> UUID:
    """Put batches of one supplier on a new return note. The stock changes only when the goods leave.

    Raises:
        PurchaseError: lines if a batch has no stock, is on another draft, or the batches belong to several suppliers.
    """
    far = 100 * 365  # Which batches, was decided by a person. The number of days does not matter any more.
    rows = near_expiry(connection, shop_id, today, far, batch_ids)
    suppliers = {row["supplier_id"] for row in rows}
    if not rows or len(rows) != len(set(batch_ids)) or len(suppliers) != 1:
        raise PurchaseError(
            "lines", "a claim needs batches with stock, all from one supplier, that are on no other draft"
        )
    claim_id = uuid4()
    connection.execute(
        "INSERT INTO expiry_claims (tenant_id, claim_id, shop_id, supplier_id, number, actor) VALUES (%s, %s, %s, %s, 0, %s)",
        (tenant_id, claim_id, shop_id, suppliers.pop(), actor),
    )
    for number, row in enumerate(rows, start=1):
        connection.execute(
            "INSERT INTO claim_lines (tenant_id, claim_id, line_number, product_id, batch_id, units, value_paise) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                tenant_id,
                claim_id,
                number,
                row["product_id"],
                row["batch_id"],
                row["units"],
                row["value_paise"],
            ),
        )
    append_entry(connection, actor, "claim.created", "expiry_claim", str(claim_id), {"lines": len(rows)})
    return claim_id


def lock_claim(connection: Connection, claim_id: UUID) -> dict[str, Any]:
    """Read a claim and keep it for us."""
    with connection.cursor(row_factory=dict_row) as cursor:
        claim = cursor.execute(
            "SELECT * FROM expiry_claims WHERE claim_id = %s FOR UPDATE", (claim_id,)
        ).fetchone()
    if claim is None:
        raise PurchaseError("no_claim", "there is no such claim")
    return claim


def check_step(state: str, wanted: str) -> None:
    """Refuse a step that does not exist."""
    if wanted not in STEPS[state]:
        raise PurchaseError("wrong_step", f"a claim that is {state} cannot become {wanted}")


def send_claim(connection: Connection, tenant_id: UUID, claim_id: UUID, actor: str) -> int:
    """The goods leave the shop: the stock goes down, and the value is fixed.

    Returns:
        The claimed amount in paise.

    Raises:
        PurchaseError: not_enough if some of it was sold since the draft was written.
    """
    claim = lock_claim(connection, claim_id)
    check_step(claim["state"], SENT)
    lines = connection.execute(
        "SELECT line_number, product_id, batch_id, units, value_paise FROM claim_lines WHERE claim_id = %s ORDER BY line_number",
        (claim_id,),
    ).fetchall()
    lock_stock(connection, claim["shop_id"], [line[1] for line in lines])
    left = dict(
        connection.execute(
            "SELECT batch_id, quantity FROM current_stock WHERE shop_id = %s AND batch_id = ANY(%s)",
            (claim["shop_id"], [line[2] for line in lines]),
        ).fetchall()
    )
    for number, product_id, batch_id, units, _ in lines:
        if left.get(batch_id, 0) < units:
            raise PurchaseError(
                "not_enough", f"line {number}: only {left.get(batch_id, 0)} are left. Write the claim again"
            )
        movement = NewMovement(
            shop_id=claim["shop_id"],
            product_id=product_id,
            batch_id=batch_id,
            movement_type="returned",
            quantity=-units,
            actor=actor,
            occurred_at=datetime.now(UTC),
            idempotency_key=uuid5(claim_id, f"line {number}"),
            reference=f"Return note {claim['number']}",
            reason="to the supplier, near expiry",
        )
        record_movement(connection, tenant_id, movement)
    claimed = sum(line[4] for line in lines)
    connection.execute(
        "UPDATE expiry_claims SET state = 'sent', sent_at = now(), claimed_paise = %s WHERE claim_id = %s",
        (claimed, claim_id),
    )
    append_entry(connection, actor, "claim.sent", "expiry_claim", str(claim_id), {"claimed_paise": claimed})
    return int(claimed)


def close_claim(connection: Connection, claim_id: UUID, reason: str, actor: str) -> None:
    """Expect no more money, or throw a draft away. The reason is kept."""
    claim = lock_claim(connection, claim_id)
    check_step(claim["state"], CLOSED)
    if not reason.strip():
        raise PurchaseError("no_reason", "say why no more money is expected")
    connection.execute(
        "UPDATE expiry_claims SET state = 'closed', closed_at = now(), close_reason = %s WHERE claim_id = %s",
        (reason, claim_id),
    )
    append_entry(connection, actor, "claim.closed", "expiry_claim", str(claim_id), {"reason": reason})


def add_credit(
    connection: Connection,
    tenant_id: UUID,
    shop_id: UUID,
    supplier_id: UUID,
    number: str,
    day: date,
    amount_paise: int,
    actor: str,
) -> tuple[UUID, UUID | None]:
    """Write down a supplier's credit note, and match it if it is clear which claim it pays.

    Clear means: exactly one open claim of this supplier has exactly this amount missing. Otherwise a person chooses (match_credit).

    Returns:
        The ID of the credit note, and that of the claim or None.
    """
    credit_id = uuid4()
    connection.execute(
        "INSERT INTO supplier_credits (tenant_id, credit_id, shop_id, supplier_id, note_number, credited_on, amount_paise, actor) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, credit_id, shop_id, supplier_id, number.strip(), day, amount_paise, actor),
    )
    append_entry(
        connection, actor, "credit.added", "supplier_credit", str(credit_id), {"amount_paise": amount_paise}
    )
    fitting = [
        claim["claim_id"]
        for claim in list_claims(connection, shop_id, day)
        if claim["supplier_id"] == supplier_id
        and claim["state"] in (SENT, PART_CREDITED)
        and claim["missing_paise"] == amount_paise
    ]
    if len(fitting) != 1:
        return credit_id, None
    match_credit(connection, credit_id, fitting[0], actor)
    return credit_id, fitting[0]


def match_credit(connection: Connection, credit_id: UUID, claim_id: UUID, actor: str) -> str:
    """Say which claim a credit note pays. Returns the new state of the claim."""
    claim = lock_claim(connection, claim_id)
    credit = connection.execute(
        "SELECT supplier_id, claim_id FROM supplier_credits WHERE credit_id = %s FOR UPDATE", (credit_id,)
    ).fetchone()
    if credit is None or credit[1] is not None or credit[0] != claim["supplier_id"]:
        raise PurchaseError("no_credit", "this credit note is used already or comes from another supplier")
    if claim["state"] not in (SENT, PART_CREDITED):
        raise PurchaseError("wrong_step", f"a claim that is {claim['state']} gets no money")
    connection.execute(
        "UPDATE supplier_credits SET claim_id = %s WHERE credit_id = %s", (claim_id, credit_id)
    )
    row = connection.execute(
        "SELECT sum(amount_paise) FROM supplier_credits WHERE claim_id = %s", (claim_id,)
    ).fetchone()
    credited = int(row[0]) if row else 0
    wanted = CREDITED if credited >= claim["claimed_paise"] else PART_CREDITED
    if wanted != claim["state"]:
        check_step(claim["state"], wanted)
        connection.execute("UPDATE expiry_claims SET state = %s WHERE claim_id = %s", (wanted, claim_id))
    details = {"credit": str(credit_id), "credited_paise": credited, "state": wanted}
    append_entry(connection, actor, "claim.credited", "expiry_claim", str(claim_id), details)
    return wanted


CLAIMS = """
SELECT claim_id, number, state, supplier_id, suppliers.name AS supplier, sent_at, close_reason, created_at,
       (SELECT count(*) FROM claim_lines WHERE claim_lines.claim_id = expiry_claims.claim_id)::integer AS batches,
       CASE WHEN state = 'draft' THEN (SELECT coalesce(sum(value_paise), 0) FROM claim_lines WHERE claim_lines.claim_id = expiry_claims.claim_id)
            ELSE claimed_paise END::bigint AS claimed_paise,
       (SELECT coalesce(sum(amount_paise), 0) FROM supplier_credits WHERE supplier_credits.claim_id = expiry_claims.claim_id)::bigint AS credited_paise,
       CASE WHEN state IN ('sent', 'part_credited') THEN %(today)s - (sent_at AT TIME ZONE 'Asia/Kolkata')::date END AS days_waiting
FROM expiry_claims JOIN suppliers USING (tenant_id, supplier_id) WHERE shop_id = %(shop)s
ORDER BY days_waiting DESC NULLS LAST, number DESC LIMIT 200
"""


def age_group(days: int | None) -> str | None:
    """45 -> "31 to 60 days"."""
    if days is None:
        return None
    return next(name for limit, name in AGE_GROUPS if limit is None or days <= limit)


def list_claims(connection: Connection, shop_id: UUID, today: date) -> list[dict[str, Any]]:
    """The claims of a shop, the longest wait first."""
    with connection.cursor(row_factory=dict_row) as cursor:
        rows = cursor.execute(CLAIMS, {"shop": shop_id, "today": today}).fetchall()
    return [
        row
        | {
            "age_group": age_group(row["days_waiting"]),
            "missing_paise": max(0, row["claimed_paise"] - row["credited_paise"])
            if row["state"] in (SENT, PART_CREDITED)
            else 0,
        }
        for row in rows
    ]


CLAIM_LINES = """
SELECT line_number, products.name AS product, batch_number, expires_on, units, products.units_per_pack, base_unit, value_paise
FROM claim_lines JOIN products USING (product_id) JOIN batches USING (tenant_id, batch_id) WHERE claim_id = %s ORDER BY line_number
"""


def read_claim(connection: Connection, claim_id: UUID, today: date) -> dict[str, Any]:
    """A claim with its lines, the credit notes that belong to it, and those of the supplier that belong to nothing yet."""
    shop = connection.execute("SELECT shop_id FROM expiry_claims WHERE claim_id = %s", (claim_id,)).fetchone()
    if shop is None:
        raise PurchaseError("no_claim", "there is no such claim")
    claim = next(claim for claim in list_claims(connection, shop[0], today) if claim["claim_id"] == claim_id)
    with connection.cursor(row_factory=dict_row) as cursor:
        lines = cursor.execute(CLAIM_LINES, (claim_id,)).fetchall()
        credits = cursor.execute(
            "SELECT credit_id, note_number, credited_on, amount_paise, claim_id IS NOT NULL AS is_used FROM supplier_credits "
            "WHERE claim_id = %s OR (claim_id IS NULL AND supplier_id = %s) ORDER BY credited_on, note_number",
            (claim_id, claim["supplier_id"]),
        ).fetchall()
    return claim | {"lines": lines, "credits": credits}
