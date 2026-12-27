"""Web addresses (routes) for shops, stock, products and the audit log.

Who is asking, and whether they may, is decided before the code here runs: every route names the action it needs with
Allow(...) (see cloud/identity/access.py). The routes only do the work, inside access.transaction().
"""

from __future__ import annotations

import dataclasses
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, ConfigDict

from cloud.audit.chain import AuditEntry
from cloud.audit.log import MAX_PAGE_SIZE, AuditFilter, read_page, verify_tenant_chain
from cloud.identity.access import Access, Allow
from cloud.stock.ledger import (
    IdempotencyConflictError,
    NewMovement,
    current_stock,
    record_movement,
)

ReadProducts = Annotated[Access, Depends(Allow("product.read"))]
ReadStock = Annotated[Access, Depends(Allow("stock.read"))]
ReadAudit = Annotated[Access, Depends(Allow("audit.read"))]
# The exact action depends on the kind of movement, which is only known once the body has been read.
RecordMovement = Annotated[Access, Depends(Allow("sale.record", "stock.receive", "stock.adjust"))]


class MovementRequest(BaseModel):
    """The JSON a till sends to record a movement. See NewMovement for what the fields mean.

    Who did it is not part of it: that comes from the login. Transfers are not accepted here: they consist of two movements that must be saved together.
    """

    # An unknown field is refused. A misspelt "referense" would otherwise be lost without anybody noticing.
    model_config = ConfigDict(extra="forbid")

    shop_id: UUID
    product_id: UUID
    batch_id: UUID
    movement_type: str
    quantity: int
    occurred_at: AwareDatetime
    idempotency_key: UUID
    reference: str | None = None
    reason: str | None = None
    corrects_movement_id: int | None = None


def describe_entry(entry: AuditEntry) -> dict[str, Any]:
    """Turn an audit entry into JSON-friendly values; fingerprints become readable hexadecimal text."""
    values = dataclasses.asdict(entry)
    values["previous_hash"] = entry.previous_hash.hex()
    values["entry_hash"] = entry.entry_hash.hex()
    return values


router = APIRouter()


def action_for(access: Access, movement_type: str) -> str:
    """Return the action a movement stands for. The database's own function answers, so both sides always agree."""
    row = access.signed_in.connection.execute("SELECT action_for_movement(%s)", (movement_type,)).fetchone()
    assert row is not None  # Calling a function always returns one row.
    return str(row[0])


@router.get("/shops")
def get_shops(access: Annotated[Access, Depends(Allow("shop.read"))]) -> list[dict[str, Any]]:
    """List the shops this person may see. An owner has no shop of their own, so a new counter has to offer all of them."""
    with access.transaction() as connection:
        rows = connection.execute("SELECT shop_id, name FROM shops ORDER BY name, shop_id").fetchall()
    return [{"shop_id": shop_id, "name": name} for shop_id, name in rows]


@router.get("/shops/{shop_id}")
def get_shop(access: Annotated[Access, Depends(Allow("shop.read"))], shop_id: UUID) -> dict[str, Any]:
    """Show a shop's details. A shop the person may not see gives the same answer as one that never existed."""
    with access.transaction() as connection:
        row = connection.execute(
            "SELECT name, drug_licence_number, gstin FROM shops WHERE shop_id = %s", (shop_id,)
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no such shop")
    return {"shop_id": shop_id, "name": row[0], "drug_licence_number": row[1], "gstin": row[2]}


@router.get("/products/{product_id}")
def get_product(access: ReadProducts, product_id: UUID) -> dict[str, Any]:
    """Show one product. Another tenant's private product gives the same answer as one that never existed."""
    with access.transaction() as database:
        row = database.execute(
            "SELECT name, product_type, gtin, hsn_code, gst_rate_basis_points, regulatory_class, "
            "storage_class, minimum_age_years, is_discreet FROM products WHERE product_id = %s",
            (product_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no such product")
    names = (
        "name",
        "product_type",
        "gtin",
        "hsn_code",
        "gst_rate_basis_points",
        "regulatory_class",
        "storage_class",
        "minimum_age_years",
        "is_discreet",
    )
    return {"product_id": product_id, **dict(zip(names, row, strict=True))}


@router.get("/shops/{shop_id}/stock")
def get_stock(access: ReadStock, shop_id: UUID, product_id: UUID | None = None) -> list[dict[str, Any]]:
    """List the stock of one shop, or of one product in it. A foreign or unknown shop gives an empty list."""
    with access.transaction() as database:
        levels = current_stock(database, shop_id, product_id)
    return [dataclasses.asdict(level) for level in levels]


@router.post("/stock-movements", status_code=201)
def post_movement(access: RecordMovement, body: MovementRequest) -> dict[str, Any]:
    """Record one movement. Sending the same one again is safe and returns the same movement_id."""
    if body.movement_type == "transferred":
        raise HTTPException(status_code=422, detail="a transfer cannot be sent as a single movement")
    access.require(action_for(access, body.movement_type))
    # The name in the ledger comes from the login. In Phase 2 the till could write any name into the request.
    movement = NewMovement(**body.model_dump(), actor=access.signed_in.actor)
    try:
        with access.transaction() as database:
            recorded = record_movement(database, access.tenant, movement)
    except IdempotencyConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (psycopg.IntegrityError, psycopg.DataError) as error:
        # The name of the broken rule helps the sender. The full message could contain other values.
        rule = error.diag.constraint_name or "invalid value"
        raise HTTPException(status_code=422, detail=f"refused by the database: {rule}") from error
    return dataclasses.asdict(recorded)


@router.get("/audit-log")
def get_audit_log(
    access: ReadAudit,
    wanted: Annotated[AuditFilter, Depends()],
    before: int | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
) -> list[dict[str, Any]]:
    """Show the audit log, newest first. For the next page, send the last sequence received as `before`."""
    with access.transaction() as database:
        entries = read_page(database, wanted, before, limit)
    return [describe_entry(entry) for entry in entries]


@router.get("/audit-log/verification")
def get_verification(access: ReadAudit) -> dict[str, Any]:
    """Check the caller's complete audit log for tampering."""
    with access.transaction(frozen_view=True) as database:
        report = verify_tenant_chain(database, access.tenant)
    return dataclasses.asdict(report)
