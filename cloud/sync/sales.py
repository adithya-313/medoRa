"""Store a sale that a counter has made without the cloud.

create_bill() in cloud/billing decides whether a sale may happen. Here it has happened: batches, prices and answers of the rules are taken as the
counter wrote them. The database still checks every sum. What would have stopped the sale becomes a task for the pharmacist.

The order of the locks is that of cloud/billing/storage.py: stock, bill counter, prescription, audit chain. Every one is taken as late as this order
allows, because after a day without internet several counters send hundreds of bills at the same time, often with the same medicines.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid5

from cloud.audit.log import append_entry
from cloud.billing.storage import (
    INDIA,
    insert_bill,
    insert_lines,
    insert_payments,
    insert_prescription,
    lock_stock,
)
from cloud.compliance.approvals import content_fingerprint, store_approval
from cloud.compliance.facts import Prescription
from cloud.database.connection import Connection, apply_settings
from cloud.stock.ledger import NewMovement, record_movement
from cloud.sync.sellers import Seller
from cloud.sync.tasks import add_task

# The columns of bill_lines that a counter fills in. The names are the same in its own database.
LINE_COLUMNS = (
    "product_id", "batch_id", "units", "units_per_pack", "pack_price_paise", "mrp_paise", "gst_rate_basis_points", "hsn_code",
    "gross_paise", "discount_paise", "taxable_paise", "cgst_paise", "sgst_paise", "igst_paise", "total_paise", "override_reason",
)  # fmt: skip


# (product, day) -> (class of prescription, banned)
Laws = dict[tuple[str, date], tuple[str, bool]]


class UnusableSaleError(Exception):
    """The sale cannot be stored as it is. It is parked, not thrown away."""


def read_prescription(content: dict[str, Any] | None) -> Prescription | None:
    """The prescription in the form of cloud/compliance."""
    if content is None:
        return None
    prescribed_on = content.get("prescribed_on")
    return Prescription(**content | {"prescribed_on": prescribed_on and date.fromisoformat(prescribed_on)})


def store_synced_sale(
    connection: Connection,
    tenant_id: UUID,
    shop_id: UUID,
    letter: str,
    sale: dict[str, Any],
    seller: Seller,
    laws: Laws,
) -> UUID:
    """Store bill, prescription, lines, payments and stock, and write tasks for what needs a person.

    Args:
        connection: Inside a tenant_transaction in the name of the seller.
        tenant_id: The pharmacy.
        shop_id: The shop of the counter.
        letter: The counter's letter.
        sale: The content of the event, as desktop/core/src/store.rs writes it.
        seller: From the signed pass.
        laws: Answers of law_on that are known already. New ones are added.

    Returns:
        The bill's ID. The counter has chosen it.

    Raises:
        UnusableSaleError: If the printed number is not the one that belongs to this counter, or the seller's pass is from another time.
        psycopg.errors.IntegrityError: If the database refuses, for example because the sums are wrong.
    """
    billed_at = datetime.fromisoformat(sale["billed_at"])
    if not seller.was_there(billed_at):
        raise UnusableSaleError("the seller's pass does not belong to the time of the sale")
    bill_id, lines = UUID(sale["bill_id"]), sale["lines"]
    # From here on, the database knows that this sale is over (migration 0017).
    apply_settings(connection, {"app.synced_at": billed_at.isoformat()})
    classes = {
        line["product_id"]: law_on(connection, laws, line["product_id"], billed_at.astimezone(INDIA).date())
        for line in lines
    }
    needs_prescription = any(class_name != "none" for class_name, _ in classes.values())
    products = [(UUID(line["product_id"]), int(line["units"])) for line in lines]
    if needs_prescription or sale["prescription"] is not None:
        # Prescriptions and registers have locks of their own, and the stock comes before them.
        lock_stock(connection, shop_id, [product_id for product_id, _ in products])
    prescription = read_prescription(sale["prescription"])
    was_used_up = prescription is not None and is_used_up(connection, prescription)
    approval_id = None
    if needs_prescription and seller.was_on_duty:
        approval_id = store_approval(
            connection, tenant_id, shop_id, content_fingerprint(shop_id, products, prescription)
        )
    bill = insert_bill(
        connection,
        tenant_id,
        {
            "bill_id": bill_id,
            "shop_id": shop_id,
            "kind": "sale",
            "counter_letter": letter,
            "serial": sale["serial"],
            "price_includes_tax": True,
            "is_inter_state": False,
            "rounds_to_rupee": True,
            "total_paise": sale["total_paise"],
            "round_off_paise": sale["round_off_paise"],
            "payable_paise": sale["payable_paise"],
            "billed_at": billed_at,
            "actor": seller.actor,
            "idempotency_key": bill_id,
            "request_sha256": sale["request_sha256"],
            "approval_id": approval_id,
        },
    )
    if bill.number != sale["number"]:
        raise UnusableSaleError(
            f"{sale['number']} is printed on the bill, but here it would be {bill.number}"
        )
    if prescription is not None:
        insert_prescription(connection, tenant_id, bill_id, prescription)
    insert_lines(
        connection,
        tenant_id,
        bill_id,
        [{"kind": "sale"} | {name: line[name] for name in LINE_COLUMNS} for line in lines],
    )
    insert_counter_findings(connection, tenant_id, bill_id, lines)
    insert_payments(connection, tenant_id, bill, "sale", sale["payments"])
    # From here on nobody else changes the stock of these products. If we hold the lock already, asking again changes nothing.
    lock_stock(connection, shop_id, [product_id for product_id, _ in products])
    note_stock_and_recalls(connection, tenant_id, shop_id, bill_id, lines)
    note_laws(connection, tenant_id, shop_id, bill_id, classes, prescription is not None)
    if was_used_up:
        reused = f"Bill {bill.number}: the prescription was used more often than the doctor has allowed"
        add_task(connection, tenant_id, shop_id, "prescription_reused", reused, bill_id=bill_id)
    if needs_prescription and not is_covered_by_duty(connection, approval_id, billed_at):
        off_duty = f"Bill {bill.number}: no pharmacist was on duty at the time of the sale"
        add_task(connection, tenant_id, shop_id, "approved_off_duty", off_duty, bill_id=bill_id)
    # From here on we hold the end of the pharmacy's audit chain, and every other sale of this pharmacy waits. So this comes last. When three
    # counters send a whole day at once, it makes the difference between working side by side and one after the other.
    for position, line in enumerate(lines):
        record_movement(
            connection,
            tenant_id,
            NewMovement(
                shop_id=shop_id,
                product_id=UUID(line["product_id"]),
                batch_id=UUID(line["batch_id"]),
                movement_type="sold",
                quantity=-line["units"],
                actor=seller.actor,
                occurred_at=billed_at,
                idempotency_key=uuid5(bill_id, f"line {position}"),
                reference=bill.number,
                reason=line["override_reason"],
            ),
        )
    details = {
        "number": bill.number,
        "payable_paise": bill.payable_paise,
        "payments": sale["payments"],
        "lines": len(lines),
        "sold_without_internet": True,
    }
    append_entry(connection, seller.actor, "bill.created", "bill", str(bill_id), details)
    return bill_id


def is_used_up(connection: Connection, given: Prescription) -> bool:
    """True if this prescription may not be used once more."""
    row = connection.execute(
        "SELECT prescription_uses_left(%s, %s, %s, %s) < 1",
        (given.prescriber_registration, given.reference, given.prescribed_on, given.repeats_allowed),
    ).fetchone()
    return bool(row and row[0])


def law_on(connection: Connection, laws: Laws, product_id: str, day: date) -> tuple[str, bool]:
    """What the law really said about a product on the day of the sale: class of prescription, and whether it was banned.

    The question goes through all legal lists and takes about 15 ms. After a day without internet, a hundred bills arrive in one request and
    ask about the same few products again and again. So the answers are kept in `laws` for this one request.
    """
    if (product_id, day) not in laws:
        row = connection.execute(
            "SELECT prescription_class(%(product)s, %(day)s), "
            "EXISTS (SELECT 1 FROM product_flags(%(product)s, %(day)s) WHERE flag = 'banned')",
            {"product": product_id, "day": day},
        ).fetchone()
        assert row is not None  # A SELECT without FROM always returns one row.
        laws[product_id, day] = (str(row[0]), bool(row[1]))
    return laws[product_id, day]


def is_covered_by_duty(connection: Connection, approval_id: UUID | None, billed_at: datetime) -> bool:
    """True if the pharmacist who approved was still on duty. The counter could not know that a shift was ended on another computer."""
    row = connection.execute(
        "SELECT 1 FROM sale_approvals JOIN duty_shifts USING (tenant_id, shift_id) "
        "WHERE approval_id = %s AND started_at <= %s AND %s < duty_shift_end(started_at, ended_at)",
        (approval_id, billed_at, billed_at),
    ).fetchone()
    return row is not None


def insert_counter_findings(
    connection: Connection, tenant_id: UUID, bill_id: UUID, lines: list[dict[str, Any]]
) -> None:
    """Keep what the rules said at the counter."""
    rows = [
        (tenant_id, bill_id, number, found["rule_key"], found["outcome"], found["citation"], found["detail"])
        for number, line in enumerate(lines, start=1)
        for found in line["findings"]
    ]
    with connection.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO bill_findings (tenant_id, bill_id, line_number, rule_key, outcome, citation, detail) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s)",
            rows,
        )


def note_stock_and_recalls(
    connection: Connection, tenant_id: UUID, shop_id: UUID, bill_id: UUID, lines: list[dict[str, Any]]
) -> None:
    """Write a task for every batch that this sale brings below zero, and for every batch that is recalled.

    Runs before the sale is subtracted. Nobody else can change the stock in between, because we hold the lock of these products.
    """
    sold: Counter[UUID] = Counter()
    for line in lines:
        sold[UUID(line["batch_id"])] += line["units"]
    rows = connection.execute(
        "SELECT batches.product_id, batches.batch_id, products.name, batch_number, "
        "(SELECT coalesce(sum(quantity), 0) FROM stock_movements WHERE shop_id = %(shop)s AND batch_id = batches.batch_id), "
        "(SELECT alert FROM batch_recall(batches.batch_id) WHERE state = 'frozen') "
        "FROM batches JOIN products USING (product_id) WHERE batch_id = ANY(%(batches)s) ORDER BY batches.batch_id",
        {"shop": shop_id, "batches": list(sold)},
    ).fetchall()
    for product_id, batch_id, name, batch_number, units, alert in rows:
        left = units - sold[batch_id]
        about: dict[str, Any] = {"bill_id": bill_id, "product_id": product_id, "batch_id": batch_id}
        if left < 0:
            text = f"{name}, batch {batch_number}: {-left} more sold than there were. Count the shelf"
            add_task(connection, tenant_id, shop_id, "oversold", text, units=int(left), **about)
        if alert is not None:
            text = f"{name}, batch {batch_number}, was sold although it is recalled. {alert}"
            add_task(connection, tenant_id, shop_id, "recalled_sold", text, **about)


def note_laws(
    connection: Connection,
    tenant_id: UUID,
    shop_id: UUID,
    bill_id: UUID,
    classes: dict[str, tuple[str, bool]],
    has_prescription: bool,
) -> None:
    """Write a task for every medicine that the newest law would not have allowed."""
    for product_id, (class_name, is_banned) in classes.items():
        about: dict[str, Any] = {"bill_id": bill_id, "product_id": UUID(product_id)}
        if is_banned:
            text = "A medicine was sold that is banned since then. The counter did not know the new law yet"
            add_task(connection, tenant_id, shop_id, "banned_sold", text, **about)
        if class_name != "none" and not has_prescription:
            text = "A medicine was sold without a prescription. The counter did not know the new law yet"
            add_task(connection, tenant_id, shop_id, "prescription_missing", text, **about)
