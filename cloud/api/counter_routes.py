"""Routes for setting up a counter: where to sign in, and the data to sell without internet."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request

from cloud.counter.data_file import counter_data
from cloud.identity.access import Access, Allow

router = APIRouter()


@router.get("/sign-in")
def get_sign_in(request: Request) -> dict[str, str]:
    """Say where the login page is and how this API is called in tokens. Needs no login and says nothing about any pharmacy."""
    settings = request.app.state.identity.settings
    return {"issuer": settings.issuer, "api": settings.public_url}


@router.get("/shops/{shop_id}/counter-data")
def get_counter_data(
    access: Annotated[Access, Depends(Allow("offline_pass.issue"))], shop_id: UUID
) -> dict[str, Any]:
    """Give a counter everything it needs to sell without internet. Whoever may work offline may have it."""
    # One frozen view: stock and products must belong together, although other counters go on selling.
    with access.transaction(frozen_view=True) as connection:
        try:
            return counter_data(connection, shop_id, datetime.now(UTC))
        except LookupError as error:
            raise HTTPException(status_code=404, detail="no such shop") from error
