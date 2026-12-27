"""The pharmacist's approval of a prescription sale.

Two ways, and both leave the same row in sale_approvals:

    the pharmacist on duty sells       the approval is written together with the bill
    somebody else sells                the pharmacist approves first (POST .../sale-approvals), and the cashier sends its ID along

An approval holds a fingerprint of the medicines and the prescription. If the cashier changes anything afterwards, it no longer fits.
Who approved, and in which time on duty, is filled in by the database (migration 0015).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Iterable
from uuid import UUID, uuid4

from cloud.audit.log import append_entry
from cloud.compliance.facts import Prescription
from cloud.database.connection import Connection


def content_fingerprint(
    shop_id: UUID, products: Iterable[tuple[UUID, int]], prescription: Prescription | None
) -> str:
    """Recognise the approved content again: shop, units of each product, and the prescription.

    Prices, discounts and batches are not part of it. They do not concern the prescription, and the batch may change between
    approval and sale.
    """
    units: dict[str, int] = {}
    for product_id, number in products:
        units[str(product_id)] = units.get(str(product_id), 0) + number
    content = {
        "shop": str(shop_id),
        "units": units,
        "prescription": None if prescription is None else dataclasses.asdict(prescription),
    }
    return hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()


def is_pharmacist_on_duty(connection: Connection, shop_id: UUID) -> bool:
    """True if the acting person may approve and is on duty in this shop now."""
    row = connection.execute(
        "SELECT current_role_may('sale.approve') AND EXISTS (SELECT 1 FROM duty_shifts WHERE shop_id = %s "
        "AND person_id = current_person_id() AND started_at <= now() AND now() < duty_shift_end(started_at, ended_at))",
        (shop_id,),
    ).fetchone()
    return bool(row and row[0])


def is_valid_approval(connection: Connection, approval_id: UUID, shop_id: UUID, content_sha256: str) -> bool:
    """True if this approval fits the content and is still unused and fresh. The database checks the last two again."""
    row = connection.execute(
        "SELECT 1 FROM sale_approvals WHERE approval_id = %s AND shop_id = %s AND content_sha256 = %s "
        "AND approved_at > now() - interval '15 minutes' "
        "AND NOT EXISTS (SELECT 1 FROM bills WHERE bills.approval_id = sale_approvals.approval_id)",
        (approval_id, shop_id, content_sha256),
    ).fetchone()
    return row is not None


def store_approval(connection: Connection, tenant_id: UUID, shop_id: UUID, content_sha256: str) -> UUID:
    """Write an approval in the name of the acting pharmacist, without an audit entry.

    Used while a bill is stored: the audit log is locked last there, so that two sales can never wait for each other (see the order of
    locks in migration 0013). The bill's own audit entry names the approval.

    Raises:
        psycopg.errors.CheckViolation: If the person is not on duty in this shop.
        psycopg.errors.InsufficientPrivilege: If the person is no pharmacist.
    """
    approval_id = uuid4()
    connection.execute(
        "INSERT INTO sale_approvals (tenant_id, approval_id, shop_id, content_sha256) VALUES (%s, %s, %s, %s)",
        (tenant_id, approval_id, shop_id, content_sha256),
    )
    return approval_id


def approve(connection: Connection, tenant_id: UUID, shop_id: UUID, content_sha256: str, actor: str) -> UUID:
    """Give an approval before the sale, for a bill that somebody else will make. Raises the same errors as store_approval."""
    approval_id = store_approval(connection, tenant_id, shop_id, content_sha256)
    append_entry(
        connection, actor, "sale.approved", "sale_approval", str(approval_id), {"shop_id": str(shop_id)}
    )
    return approval_id
