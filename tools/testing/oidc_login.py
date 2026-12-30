"""The steps of an OpenID Connect login that are the same for every identity provider.

1. The app invents a secret (the PKCE verifier) and opens the provider's login address with the secret's hash.
2. The person signs in there. The provider sends the browser back to the app with a one-time code.
3. The app exchanges the code plus the secret for tokens. A stolen code is useless without the secret.
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import secrets
import struct
import time
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from tools.testing.device_key import DeviceKey, base64url

REDIRECT_URI = "http://127.0.0.1:43110/callback"
# The owner app is a web page, so its login ends at a page and not at a program that listens.
OWNER_APP = "http://127.0.0.1:8000/owner/"


@dataclasses.dataclass(frozen=True)
class LoginAttempt:
    """What the app remembers between opening the login page and getting the code."""

    client_id: str
    verifier: str
    state: str

    @property
    def redirect_uri(self) -> str:
        """Where the provider sends the browser afterwards."""
        return OWNER_APP if self.client_id == "medora-owner" else REDIRECT_URI

    @classmethod
    def start(cls, client_id: str) -> LoginAttempt:
        """Begin a login with new random values."""
        return cls(client_id, secrets.token_urlsafe(48), secrets.token_urlsafe(16))

    def address(self, authorization_endpoint: str, scope: str = "openid", **extra: str) -> str:
        """Return the login address to open."""
        challenge = base64url(hashlib.sha256(self.verifier.encode("ascii")).digest())
        parameters = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": scope,
            "state": self.state,
            "nonce": secrets.token_urlsafe(16),
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        return f"{authorization_endpoint}?{urlencode(parameters | extra)}"

    def code_from(self, callback_url: str) -> str:
        """Take the one-time code out of the address the provider sent the browser back to.

        Raises:
            RuntimeError: If the provider reported an error, or answered a different login (wrong state).
        """
        answer = parse_qs(urlsplit(callback_url).query)
        if "code" not in answer:
            raise RuntimeError(f"no code in the callback: {answer}")
        # Supabase and others return the state unchanged; a missing one is as wrong as a different one.
        if answer.get("state") != [self.state]:
            raise RuntimeError("the callback belongs to another login")
        return answer["code"][0]


def request_tokens(
    client: httpx.Client, token_endpoint: str, form: dict[str, str], device: DeviceKey | None
) -> httpx.Response:
    """Ask the provider for tokens, with a DPoP proof if a device is given."""
    headers = {} if device is None else {"DPoP": device.proof("POST", token_endpoint)}
    return client.post(token_endpoint, data=form, headers=headers)


def exchange_code(
    client: httpx.Client, token_endpoint: str, attempt: LoginAttempt, code: str, device: DeviceKey | None
) -> dict[str, Any]:
    """Exchange the one-time code for tokens and return the provider's JSON answer."""
    form = {
        "grant_type": "authorization_code",
        "client_id": attempt.client_id,
        "redirect_uri": attempt.redirect_uri,
        "code": code,
        "code_verifier": attempt.verifier,
    }
    response = request_tokens(client, token_endpoint, form, device)
    if response.status_code != 200:
        raise RuntimeError(f"code exchange failed: {response.status_code} {response.text[:300]}")
    tokens: dict[str, Any] = response.json()
    return tokens


def refresh(
    client: httpx.Client, token_endpoint: str, client_id: str, refresh_token: str, device: DeviceKey | None
) -> httpx.Response:
    """Exchange a refresh token for new tokens. Returns the whole response, because tests expect refusals too."""
    form = {"grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh_token}
    return request_tokens(client, token_endpoint, form, device)


def one_time_code(secret: bytes, at: float | None = None) -> str:
    """Calculate the 6-digit code an authenticator app shows (TOTP, RFC 6238).

    Example: the time is divided into 30-second steps. Step number and shared secret go through HMAC-SHA1, and six
    digits are cut out of the result. Phone and server do the same sum, so no message has to be sent.
    """
    step = int((time.time() if at is None else at) // 30)
    digest = hmac.new(secret, struct.pack(">Q", step), hashlib.sha1).digest()
    # The last 4 bits of the digest say where in it to read the number.
    offset = digest[-1] & 0x0F
    number = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{number % 1_000_000:06d}"


def decode_base32_secret(text: str) -> bytes:
    """Turn the secret as shown to a person (base32 text) into bytes; missing = signs are added."""
    return base64.b32decode(text + "=" * (-len(text) % 8))
