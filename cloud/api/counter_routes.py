"""Route for setting up a counter: where to sign in. Its data comes from sync_routes.py."""

from __future__ import annotations

from fastapi import APIRouter, Request

router = APIRouter()


@router.get("/sign-in")
def get_sign_in(request: Request) -> dict[str, str]:
    """Say where the login page is and how this API is called in tokens. Needs no login and says nothing about any pharmacy."""
    settings = request.app.state.identity.settings
    return {"issuer": settings.issuer, "api": settings.public_url}
