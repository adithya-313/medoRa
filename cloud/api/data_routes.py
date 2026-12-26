"""Web addresses (routes) for stock, products and the audit log.

Who is asking? That is answered by an `authenticate` function that the program must supply. There is no default
on purpose. v1 took the tenant from a header anybody could write, and treated a missing header as an
administrator. Real sign-in is built in Phase 3; until then these routes only exist in programs, such as the
tests, that bring their own check.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Generator
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict

from cloud.audit.chain import AuditEntry
from cloud.audit.log import MAX_PAGE_SIZE, AuditFilter, read_page, verify_tenant_chain
from cloud.database.connection import Connection, connect_as_app, tenant_transaction
from cloud.stock.ledger import (
    IdempotencyConflictError,
    NewMovement,
    current_stock,
    record_movement,
)

# Looks at a request and returns the tenant it belongs to, or None if the caller is not signed in.
Authenticator = Callable[[Request], UUID | None]


@dataclasses.dataclass(frozen=True)
class DataAccess:
    """What the data routes need.

    Attributes:
        database_url: Address with a low-privilege login (see cloud/database/connection.py).
        authenticate: Decides which tenant a request belongs to.
    """

    database_url: str
    authenticate: Authenticator


class MovementRequest(BaseModel):
    """The JSON a till sends to record a movement. See NewMovement for what the fields mean.

    Transfers are not accepted here: they consist of two movements that must be saved together.
    """

    # An unknown field is refused. A misspelt "referense" would otherwise be lost without anybody noticing.
    model_config = ConfigDict(extra="forbid")

    shop_id: UUID
    product_id: UUID
    batch_id: UUID
    movement_type: str
    quantity: int
    actor: str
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


def data_access_of(request: Request) -> DataAccess:
    """Return the settings that create_app stored for these routes."""
    access: DataAccess = request.app.state.data_access
    return access


def signed_in_tenant(request: Request) -> UUID:
    """Return the caller's tenant, or answer 401 if the caller is not signed in."""
    tenant_id = data_access_of(request).authenticate(request)
    if tenant_id is None:
        raise HTTPException(status_code=401, detail="sign in first")
    return tenant_id


def open_connection(request: Request) -> Generator[Connection, None, None]:
    """Open a database connection for one request and close it afterwards."""
    with connect_as_app(data_access_of(request).database_url) as connection:
        yield connection


# FastAPI fills these parameters in by calling the functions above, from left to right. Tenant comes first in every
# route, so a caller who is not signed in is refused before a database connection is opened.
Tenant = Annotated[UUID, Depends(signed_in_tenant)]
Database = Annotated[Connection, Depends(open_connection)]


@router.get("/products/{product_id}")
def get_product(tenant: Tenant, database: Database, product_id: UUID) -> dict[str, Any]:
    """Show one product. Another tenant's private product gives the same answer as one that never existed."""
    with tenant_transaction(database, tenant):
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
def get_stock(
    tenant: Tenant, database: Database, shop_id: UUID, product_id: UUID | None = None
) -> list[dict[str, Any]]:
    """List the stock of one shop, or of one product in it. A foreign or unknown shop gives an empty list."""
    with tenant_transaction(database, tenant):
        levels = current_stock(database, shop_id, product_id)
    return [dataclasses.asdict(level) for level in levels]


@router.post("/stock-movements", status_code=201)
def post_movement(tenant: Tenant, database: Database, body: MovementRequest) -> dict[str, Any]:
    """Record one movement. Sending the same one again is safe and returns the same movement_id."""
    if body.movement_type == "transferred":
        raise HTTPException(status_code=422, detail="a transfer cannot be sent as a single movement")
    try:
        with tenant_transaction(database, tenant):
            recorded = record_movement(database, tenant, NewMovement(**body.model_dump()))
    except IdempotencyConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (psycopg.IntegrityError, psycopg.DataError) as error:
        # The name of the broken rule helps the sender. The full message could contain other values.
        rule = error.diag.constraint_name or "invalid value"
        raise HTTPException(status_code=422, detail=f"refused by the database: {rule}") from error
    return dataclasses.asdict(recorded)


@router.get("/audit-log")
def get_audit_log(
    tenant: Tenant,
    database: Database,
    wanted: Annotated[AuditFilter, Depends()],
    before: int | None = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = 50,
) -> list[dict[str, Any]]:
    """Show the audit log, newest first. For the next page, send the last sequence received as `before`."""
    with tenant_transaction(database, tenant):
        entries = read_page(database, wanted, before, limit)
    return [describe_entry(entry) for entry in entries]


@router.get("/audit-log/verification")
def get_verification(tenant: Tenant, database: Database) -> dict[str, Any]:
    """Check the caller's complete audit log for tampering."""
    with tenant_transaction(database, tenant, frozen_view=True):
        report = verify_tenant_chain(database, tenant)
    return dataclasses.asdict(report)
