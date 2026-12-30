"""The login page of the trial: choose a name instead of typing a password.

The app cannot tell the difference to the real one (Keycloak): it opens the browser, gets a code back, and exchanges code and secret for tokens
that are tied to its key. Everything is checked here as well, except who the person is. Therefore the trial only runs on this computer, with
invented data (server.py).

Read next: desktop/src/cloud/login.ts, the other side.
"""

from __future__ import annotations

import dataclasses
import hashlib
import secrets
from typing import Annotated
from urllib.parse import parse_qsl, urlencode

import jwt
from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from cloud.identity.proofs import base64url, key_thumbprint, read_public_key
from tools.testing.identity import FakeIssuer

# Where the counter app waits for the browser (desktop/core/src/cloud.rs).
APP_ADDRESS = "http://127.0.0.1:43110/callback"
PAGE = """<!doctype html><meta charset="utf-8"><title>medoRa trial</title>
<body style="font:20px system-ui;margin:12vh auto;max-width:26rem">
<h1>Who is at the counter?</h1><p>This is a trial with invented data. There is no password.</p>{buttons}</body>"""
BUTTON = '<p><a href="{address}" style="display:block;padding:.8rem 1rem;border:1px solid;border-radius:.6rem;color:inherit">{name}</a></p>'


@dataclasses.dataclass(frozen=True)
class Device:
    """Only the fingerprint of the app's key, which a token has to carry."""

    thumbprint: str


class TrialLogin:
    """Codes and refresh tokens of the people who are signed in. They live only in memory."""

    def __init__(self, issuer: FakeIssuer, people: dict[str, str], public_url: str) -> None:
        """`people`: subject -> name. `public_url`: address of the API, which also serves the owner app."""
        self.issuer = issuer
        self.people = people
        # Client ID -> (name of the app in a token, where its answer goes). Any other address is refused, as with the real login page.
        self.apps = {
            "medora-desktop": ("desktop", APP_ADDRESS),
            "medora-owner": ("owner", f"{public_url}/owner/"),
        }
        # Code -> (person, challenge, client ID), and refresh token -> (person, fingerprint of the key, client ID).
        self.codes: dict[str, tuple[str, str, str]] = {}
        self.refresh_tokens: dict[str, tuple[str, str, str]] = {}
        self.router = APIRouter()
        self.router.add_api_route("/protocol/openid-connect/auth", self.page, methods=["GET"])
        self.router.add_api_route("/protocol/openid-connect/token", self.exchange, methods=["POST"])

    def page(
        self,
        client_id: Annotated[str, Query()],
        redirect_uri: Annotated[str, Query()],
        state: Annotated[str, Query()],
        code_challenge: Annotated[str, Query()],
        person: Annotated[str | None, Query()] = None,
    ) -> Response:
        """Show the names, or send the browser back to the app with a code."""
        if redirect_uri != self.apps.get(client_id, ("", ""))[1]:
            raise HTTPException(status_code=400, detail="unknown app")
        if person is None:
            question = {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "code_challenge": code_challenge,
            }
            buttons = [
                BUTTON.format(address=f"?{urlencode(question | {'person': subject})}", name=name)
                for subject, name in self.people.items()
            ]
            return HTMLResponse(PAGE.format(buttons="".join(buttons)))
        if person not in self.people:
            raise HTTPException(status_code=400, detail="unknown person")
        code = secrets.token_urlsafe(24)
        self.codes[code] = (person, code_challenge, client_id)
        return RedirectResponse(
            f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", status_code=303
        )

    async def exchange(self, request: Request, dpop: Annotated[str, Header()]) -> dict[str, object]:
        """Give tokens for a code or a refresh token. Both work once, and only with the key that they belong to."""
        form = dict(parse_qsl((await request.body()).decode()))
        thumbprint = self.key_of(dpop)
        refused = HTTPException(status_code=400, detail="invalid_grant")
        if form.get("grant_type") == "authorization_code":
            person, challenge, client_id = self.codes.pop(form.get("code", ""), ("", "", ""))
            if (
                not person
                or base64url(hashlib.sha256(form.get("code_verifier", "").encode()).digest()) != challenge
            ):
                raise refused
        else:
            person, holder, client_id = self.refresh_tokens.pop(form.get("refresh_token", ""), ("", "", ""))
            if not person or holder != thumbprint:
                raise refused
        if form.get("client_id") != client_id:
            raise refused
        fresh = secrets.token_urlsafe(24)
        self.refresh_tokens[fresh] = (person, thumbprint, client_id)
        app, _ = self.apps[client_id]
        access = self.issuer.token(person, app, Device(thumbprint), name=self.people[person])  # type: ignore[arg-type]
        return {"access_token": access, "refresh_token": fresh, "expires_in": 300, "token_type": "DPoP"}

    def key_of(self, proof: str) -> str:
        """The fingerprint of the key that signed a proof."""
        try:
            public_key = read_public_key(proof)
            key = jwt.PyJWK(public_key, algorithm="ES256")
            jwt.decode(proof, key, algorithms=["ES256"], options={"verify_iat": False})
        except (ValueError, jwt.PyJWTError) as error:
            raise HTTPException(status_code=400, detail="invalid_dpop_proof") from error
        return key_thumbprint(public_key)
