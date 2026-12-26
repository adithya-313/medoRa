"""Routes for support access and for totals. See cloud/identity/support_access.py for the rules."""

from __future__ import annotations

import dataclasses
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from cloud.api.identity_routes import StrictBody, Text
from cloud.identity import support_access
from cloud.identity.access import Access, Allow

router = APIRouter()

MayDecide = Annotated[Access, Depends(Allow("consent.decide"))]


class AccessRequestBody(StrictBody):
    """Which shop, why, and for how long. The owner reads the reason."""

    tenant_id: UUID
    shop_id: UUID
    reason: Text
    minutes: Annotated[int, Field(ge=1, le=240)]


class DecisionBody(StrictBody):
    """The owner's decision."""

    approve: bool


@router.post("/support/access-requests", status_code=201)
def post_access_request(
    access: Annotated[Access, Depends(Allow("access.request"))], body: AccessRequestBody
) -> dict[str, UUID]:
    """Ask an owner for access to one shop. The IDs come from the owner; there is no list of shops to choose from."""
    signed_in = access.signed_in
    staff = (signed_in.person.person_id, signed_in.person.name)
    try:
        with access.transaction_for_request_to(body.tenant_id) as connection:
            request_id = support_access.request_access(
                connection, body.tenant_id, body.shop_id, staff, signed_in.actor, body.reason, body.minutes
            )
    except psycopg.errors.ForeignKeyViolation as error:
        raise HTTPException(404, "no such shop") from error
    return {"request_id": request_id}


@router.get("/access-requests")
def get_access_requests(access: MayDecide) -> list[dict[str, Any]]:
    """Show the owner who asked for access, and what became of it."""
    with access.transaction() as connection:
        found = support_access.list_requests(connection)
    return [dataclasses.asdict(entry) for entry in found]


@router.post("/access-requests/{request_id}/decision")
def post_decision(access: MayDecide, request_id: UUID, body: DecisionBody) -> dict[str, Any]:
    """Approve or refuse a request. A decision cannot be changed; an approved access can be ended early."""
    owner, actor = access.signed_in.person.person_id, access.signed_in.actor
    with access.transaction() as connection:
        decision = support_access.decide(connection, request_id, owner, actor, body.approve)
    if decision is None:
        raise HTTPException(404, "no such open request")
    return decision


@router.delete("/access-requests/{request_id}")
def delete_access(access: MayDecide, request_id: UUID) -> dict[str, str]:
    """End an approved access at once."""
    with access.transaction() as connection:
        was_open = support_access.revoke(connection, request_id, access.signed_in.actor)
    if not was_open:
        raise HTTPException(404, "this access is not open")
    return {"status": "revoked"}


@router.get("/totals")
def get_totals(access: Annotated[Access, Depends(Allow("aggregate.read"))]) -> list[dict[str, Any]]:
    """Units sold per product type in the last 30 days. Only lines with at least five pharmacies are shown."""
    with access.transaction_without_tenant() as connection:
        rows = connection.execute("SELECT * FROM pharmacy_totals()").fetchall()
    names = ("product_type", "pharmacies", "shops", "units_sold")
    return [dict(zip(names, row, strict=True)) for row in rows]
