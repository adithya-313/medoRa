"""Changes of a customer's name, phone or address that a counter made without internet. The last change wins."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from cloud.audit.log import append_entry
from cloud.database.connection import Connection
from cloud.sync.clock import limited

FIELDS = ("name", "phone", "gstin", "address", "place", "pin_code")


def store_contact(
    connection: Connection, tenant_id: UUID, change: dict[str, Any], clock: str, actor: str, now: datetime
) -> bool:
    """Store a changed or new customer, unless a newer change is there already.

    The customer is one unit: mixing the name of one change with the phone of another could give a customer who does not exist.
    The audit log says who changed which customer, but not the names themselves, because the log can never be erased.

    Args:
        connection: Inside a tenant_transaction in the name of the person who made the change.
        tenant_id: The pharmacy.
        change: customer_id and the values of FIELDS.
        clock: The event's hybrid clock.
        actor: Who made the change.
        now: The cloud's time. A clock that is too far ahead of it is limited.

    Returns:
        True if it is stored, False if a newer change was there already.
    """
    customer_id, edited = UUID(change["customer_id"]), limited(clock, now)
    values = [change.get(field) for field in FIELDS]
    columns, places = ", ".join(FIELDS), ", ".join(["%s"] * len(FIELDS))
    # One statement decides and writes, so two counters at the same moment cannot both believe that they are the newest.
    row = connection.execute(
        f"INSERT INTO customers (tenant_id, customer_id, edited_hlc, {columns}) VALUES (%s, %s, %s, {places}) "
        f"ON CONFLICT (tenant_id, customer_id) DO UPDATE SET edited_hlc = EXCLUDED.edited_hlc, "
        f"{', '.join(f'{field} = EXCLUDED.{field}' for field in FIELDS)} "
        "WHERE customers.edited_hlc IS NULL OR customers.edited_hlc < EXCLUDED.edited_hlc RETURNING customer_id",
        (tenant_id, customer_id, edited, *values),
    ).fetchone()
    action = "customer.edited" if row is not None else "customer.edit_superseded"
    append_entry(connection, actor, action, "customer", str(customer_id), {"hlc": edited})
    return row is not None
