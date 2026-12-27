"""A small identity provider and app client for tests and showcases.

The API is checked with its real token and proof checks; only the provider that signs the tokens is a stand-in, because a
real Keycloak needs a minute to start. That the real one fits is tested in tests/integration/test_keycloak_login.py.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from pathlib import Path
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi import FastAPI
from fastapi.routing import APIRoute
from starlette.routing import Route

from cloud.app import DataAccess, create_app
from cloud.identity.offline_pass import OfflineKeys, public_jwk
from cloud.identity.settings import IdentitySettings, RequestLimits
from tools.testing.device_key import DeviceKey

ISSUER = "https://login.example/realms/medora"
API_URL = "https://api.example"
CLIENT_IDS = {"desktop": "medora-desktop", "owner": "medora-owner", "admin": "medora-admin"}


class FakeIssuer:
    """Signs access tokens that look like Keycloak's."""

    def __init__(self, address: str = ISSUER) -> None:
        """Start with one signing key. `address` stands in every token."""
        self.address = address
        self.private_keys: dict[str, ec.EllipticCurvePrivateKey] = {}
        self.current = ""
        self.change_key()

    def change_key(self) -> None:
        """Rotate: sign with a new key from now on; the old one stays published."""
        self.current = f"key-{len(self.private_keys) + 1}"
        self.private_keys[self.current] = ec.generate_private_key(ec.SECP256R1())

    def published(self) -> dict[str, Any]:
        """The public keys in the usual format (JWKS)."""
        return {"keys": [public_jwk(key_id, key) for key_id, key in self.private_keys.items()]}

    def find(self, key_id: str) -> jwt.PyJWK | None:
        """Be a KeySource for the API."""
        for entry in self.published()["keys"]:
            if entry["kid"] == key_id:
                return jwt.PyJWK(entry)
        return None

    def token(
        self,
        subject: str,
        app: str,
        device: DeviceKey,
        methods: tuple[str, ...] = ("pwd", "otp"),
        **changes: Any,
    ) -> str:
        """Sign an access token.

        Args:
            subject: The person's ID at the provider; also used as the name.
            app: desktop, owner or admin.
            device: The device the token is tied to.
            methods: How the person signed in.
            changes: Claims to replace, for attacks. The value None removes the claim.
        """
        now = int(time.time())
        claims: dict[str, Any] = {
            "iss": self.address,
            "aud": "medora-api",
            "sub": subject,
            "azp": CLIENT_IDS[app],
            "name": subject,
            "iat": now,
            "exp": now + 300,
            "amr": list(methods),
            "cnf": {"jkt": device.thumbprint},
        }
        claims |= changes
        kept = {name: value for name, value in claims.items() if value is not None}
        return jwt.encode(kept, self.private_keys[self.current], "ES256", headers={"kid": self.current})


def list_endpoints(app: FastAPI) -> dict[tuple[str, str], APIRoute]:
    """List every endpoint of an application by method and path.

    FastAPI keeps the routes of an included router inside a wrapper (attribute original_router), so they are unpacked.
    FastAPI's own documentation pages are plain Routes and are left out.

    Raises:
        TypeError: For anything else. An endpoint this function does not understand must not be overlooked silently.
    """
    found: dict[tuple[str, str], APIRoute] = {}
    waiting: list[Any] = list(app.routes)
    while waiting:
        route = waiting.pop()
        if isinstance(route, APIRoute):
            for method in route.methods or set():
                found[(method, route.path)] = route
        elif hasattr(route, "original_router"):
            waiting.extend(route.original_router.routes)
        elif type(route) is not Route:
            raise TypeError(f"unknown kind of route: {route!r}")
    return found


def call_app(app: FastAPI, method: str, path: str, headers: Any, **arguments: Any) -> httpx.Response:
    """Send one request directly into an application in memory."""

    async def send() -> httpx.Response:
        """httpx offers direct calls into an app only for asynchronous code."""
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url=API_URL) as client:
            return await client.request(method, path, headers=headers, **arguments)

    return asyncio.run(send())


class AppClient:
    """One app on one device, with one person signed in."""

    def __init__(
        self,
        api: FastAPI,
        issuer: FakeIssuer,
        subject: str,
        app: str,
        methods: tuple[str, ...] = ("pwd", "otp"),
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        """Sign in. Extra headers, such as X-Medora-Membership, are sent with every request."""
        self.api = api
        self.issuer = issuer
        self.subject = subject
        self.device = DeviceKey()
        self.token = issuer.token(subject, app, self.device, methods)
        self.extra_headers = extra_headers or {}

    def headers(self, method: str, path: str) -> dict[str, str]:
        """Return the headers of one honest request, with a fresh proof."""
        proof = self.device.proof(method, API_URL + path, self.token)
        return {"Authorization": f"DPoP {self.token}", "DPoP": proof, **self.extra_headers}

    def call(self, method: str, path: str, **arguments: Any) -> httpx.Response:
        """Send one honest request."""
        return call_app(self.api, method, path, self.headers(method, path), **arguments)

    def person_id(self) -> uuid.UUID:
        """Ask the API who this is. The very first request also adds the person."""
        return uuid.UUID(self.call("GET", "/me").json()["person_id"])


def make_api(
    app_url: str, issuer: FakeIssuer, key_folder: Path, limits: RequestLimits | None = None
) -> FastAPI:
    """Create the API with the stand-in provider. Without limits given, tests may send as many requests as they like."""
    generous = RequestLimits(requests_per_address=1_000_000, requests_per_person=1_000_000)
    settings = IdentitySettings(issuer=ISSUER, public_url=API_URL)
    access = DataAccess(app_url, settings, issuer, OfflineKeys(key_folder), limits or generous)
    return create_app("test", access)
