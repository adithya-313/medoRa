"""Customers and their credit account (udhaar, "pay later"), which is common in Kerala's shops.

The account is a ledger like the stock: nobody changes a number, every event adds a row. What a customer owes is the sum of
the rows. A sale on credit is stored together with its bill (storage.py); here are payments and corrections.

Every function expects to be called inside tenant_transaction.
"""

from __future__ import annotations

import dataclasses
from typing import Any
from uuid import UUID

import psycopg

from cloud.audit.log import append_entry
from cloud.billing.documents import is_valid_gstin
from cloud.billing.storage import BillingError, lock_customer
from cloud.database.connection import Connection
from cloud.stock.ledger import IdempotencyConflictError


@dataclasses.dataclass(frozen=True)
class CustomerDetails:
    """What a customer tells the shop. Only the name is required; a business bill also needs GSTIN and address."""

    name: str
    phone: str | None = None
    gstin: str | None = None
    address: str | None = None
    place: str | None = None
    pin_code: int | None = None


@dataclasses.dataclass(frozen=True)
class AccountEvent:
    """A payment or a correction of a customer's account.

    Attributes:
        customer_id: Whose account.
        kind: "payment" or "correction".
        amount_paise: Change of the debt: negative for a payment.
        idempotency_key: One key, one row.
        actor: Who records it.
        method: For a payment: cash, upi or card.
        reason: For a correction: why.
    """

    customer_id: UUID
    kind: str
    amount_paise: int
    idempotency_key: UUID
    actor: str
    method: str | None = None
    reason: str | None = None


def add_customer(connection: Connection, tenant_id: UUID, details: CustomerDetails, actor: str) -> UUID:
    """Add a customer without credit; an owner can allow credit afterwards.

    Raises:
        BillingError: If the GSTIN is wrong. A bill with a wrong number gives the buyer no tax credit.
    """
    if details.gstin is not None and not is_valid_gstin(details.gstin):
        raise BillingError("gstin_invalid", "this GSTIN is not valid")
    values = dataclasses.asdict(details)
    row = connection.execute(
        f"INSERT INTO customers (tenant_id, {', '.join(values)}) VALUES (%s, {', '.join(['%s'] * len(values))}) "
        "RETURNING customer_id",
        (tenant_id, *values.values()),
    ).fetchone()
    assert row is not None  # an INSERT without error always returns its row
    customer_id: UUID = row[0]
    # The log names the customer by ID only. It can never be erased, so it must not hold a private person's name or phone.
    append_entry(connection, actor, "customer.added", "customer", str(customer_id), {})
    return customer_id


def balance(connection: Connection, customer_id: UUID) -> int:
    """What a customer owes, in paise. Negative: the customer has paid too much."""
    row = connection.execute(
        "SELECT coalesce(sum(amount_paise), 0) FROM credit_entries WHERE customer_id = %s", (customer_id,)
    ).fetchone()
    assert row is not None  # an aggregate always returns one row
    return int(row[0])


def set_credit_limit(connection: Connection, customer_id: UUID, limit_paise: int, actor: str) -> None:
    """Allow a customer to owe up to this amount. A lower limit than the present debt only stops new credit.

    Raises:
        BillingError: If there is no such customer.
    """
    row = connection.execute("SELECT set_credit_limit(%s, %s)", (customer_id, limit_paise)).fetchone()
    if row is None or not row[0]:
        raise BillingError("unknown_customer", "no such customer")
    append_entry(
        connection,
        actor,
        "credit.limit_set",
        "customer",
        str(customer_id),
        {"credit_limit_paise": limit_paise},
    )


def same_event(stored: tuple[Any, ...], event: AccountEvent) -> bool:
    """True if a stored row is this event again. The person may be another one."""
    return stored == (event.customer_id, event.kind, event.amount_paise, event.method, event.reason)


def record_event(connection: Connection, tenant_id: UUID, event: AccountEvent) -> int:
    """Store a payment or correction.

    Returns:
        What the customer owes now.

    Raises:
        BillingError: If there is no such customer.
        IdempotencyConflictError: If the key was used for something else.
        psycopg.errors.CheckViolation: If kind, sign, method or reason do not fit together.
    """
    lock_customer(connection, event.customer_id)
    stored = connection.execute(
        "SELECT customer_id, kind, amount_paise, method, reason FROM credit_entries WHERE idempotency_key = %s",
        (event.idempotency_key,),
    ).fetchone()
    if stored is not None:
        if not same_event(stored, event):
            raise IdempotencyConflictError(f"key {event.idempotency_key} belongs to another entry")
        return balance(connection, event.customer_id)
    try:
        connection.execute(
            "INSERT INTO credit_entries (tenant_id, customer_id, kind, amount_paise, method, reason, actor, idempotency_key) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                tenant_id,
                event.customer_id,
                event.kind,
                event.amount_paise,
                event.method,
                event.reason,
                event.actor,
                event.idempotency_key,
            ),
        )
    except psycopg.errors.UniqueViolation as error:
        raise IdempotencyConflictError(f"key {event.idempotency_key} belongs to another entry") from error
    owed = balance(connection, event.customer_id)
    append_entry(
        connection,
        event.actor,
        f"credit.{event.kind}",
        "customer",
        str(event.customer_id),
        {
            "amount_paise": event.amount_paise,
            "owed_paise": owed,
            "method": event.method,
            "reason": event.reason,
        },
    )
    return owed
