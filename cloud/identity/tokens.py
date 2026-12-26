"""Check an access token: who signed it, for whom, and is it still valid?

The identity provider (Keycloak, see docs/adr/ADR-006-identity-provider.md) signs tokens with a private key. The matching
public keys are published at a fixed address. This file downloads them and checks every token with them, so the API never has
to ask the provider about a single request.

Read next: proofs.py (is it the right device?), then access.py (what may this person do?).
"""

from __future__ import annotations

import dataclasses
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

import httpx
import jwt

from cloud.identity.settings import IdentitySettings

ALGORITHM = "ES256"
# The provider changes its key now and then, and removes one at once if it was stolen. After this time the list is
# loaded again, so a removed key stops working here within ten minutes.
KEYS_MAX_AGE_SECONDS = 600.0
# An unknown key can mean "just changed" or "invented". Asking at most this often keeps invented ones from flooding the
# provider.
MIN_SECONDS_BETWEEN_LOADS = 10.0


class TokenError(Exception):
    """The token is not valid for this API."""


@dataclasses.dataclass(frozen=True)
class VerifiedToken:
    """What a valid token says.

    Attributes:
        issuer: The identity provider.
        subject: The provider's ID of the person. Never changes.
        name: Name to show.
        app: desktop, owner or admin.
        has_second_factor: True if the login used more than a password.
        device_thumbprint: Fingerprint of the key of the device this token was given to.
    """

    issuer: str
    subject: str
    name: str
    app: str
    has_second_factor: bool
    device_thumbprint: str


class KeySource(Protocol):
    """Something that knows the identity provider's public keys."""

    def find(self, key_id: str) -> jwt.PyJWK | None:
        """Return the key with this ID, or None if there is none."""
        ...


def download_keys(address: str) -> dict[str, Any]:
    """Load the published keys. Raises httpx.HTTPError if that fails."""
    response = httpx.get(address, timeout=5)
    response.raise_for_status()
    keys: dict[str, Any] = response.json()
    return keys


class PublishedKeys:
    """The provider's keys, kept in memory and reloaded when needed.

    Key rotation works without a restart: a token signed with a new key has an unknown key ID, which triggers a reload.
    """

    def __init__(
        self,
        address: str,
        load: Callable[[str], dict[str, Any]] = download_keys,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Remember where the keys are. Nothing is loaded yet.

        Args:
            address: The provider's "jwks_uri".
            load: Downloads the keys; replaced in tests.
            clock: Seconds that only ever count up; replaced in tests.
        """
        self.address = address
        self.load = load
        self.clock = clock
        self.keys: dict[str, jwt.PyJWK] = {}
        self.loaded_at = float("-inf")
        self.tried_at = float("-inf")
        # Several requests run at the same time in different threads. The lock lets one of them do the loading.
        self.lock = threading.Lock()

    def find(self, key_id: str) -> jwt.PyJWK | None:
        """Return the key with this ID, loading the list again if it is old or does not contain the ID."""
        with self.lock:
            now = self.clock()
            is_old = now - self.loaded_at > KEYS_MAX_AGE_SECONDS
            may_load = now - self.tried_at >= MIN_SECONDS_BETWEEN_LOADS
            if (is_old or key_id not in self.keys) and may_load:
                self.tried_at = now
                self.reload(now)
            return self.keys.get(key_id)

    def reload(self, now: float) -> None:
        """Replace the list. If the provider cannot be reached, the old keys keep working and sign-in stays possible."""
        try:
            published = self.load(self.address)
        except httpx.HTTPError:
            return
        keys: dict[str, jwt.PyJWK] = {}
        for entry in published.get("keys", []):
            # The provider also publishes keys for other purposes; only signing keys of our algorithm count.
            if entry.get("alg") == ALGORITHM and entry.get("use") == "sig":
                keys[entry["kid"]] = jwt.PyJWK(entry)
        self.keys = keys
        self.loaded_at = now


def find_signing_key(token: str, keys: KeySource) -> jwt.PyJWK:
    """Find the public key that belongs to a token.

    Raises:
        TokenError: If the token is not a token, or was signed with another algorithm or an unknown key.
    """
    try:
        header = jwt.get_unverified_header(token)
    except jwt.PyJWTError as error:
        raise TokenError("this is not a signed token") from error
    # The header is written by whoever made the token, so it must not choose the algorithm ("none" would mean unsigned).
    if header.get("alg") != ALGORITHM or not isinstance(header.get("kid"), str):
        raise TokenError("the token has the wrong algorithm or no key ID")
    key = keys.find(header["kid"])
    if key is None:
        raise TokenError("the token was signed with an unknown key")
    return key


def readable_name(value: object) -> str:
    """Clean a name from a token: no invisible control characters, no blanks around it, at most 100 characters.

    People choose this text themselves at the identity provider. It is shown to owners and written into the audit log.
    """
    if not isinstance(value, str):
        return ""
    # Two invisible characters are kept, because Malayalam and other Indian scripts need them to join letters correctly.
    letter_joiners = "\u200c\u200d"
    printable = "".join(
        character for character in value if character.isprintable() or character in letter_joiners
    )
    return printable.strip()[:100].strip()


def verify_token(token: str, keys: KeySource, settings: IdentitySettings) -> VerifiedToken:
    """Check a token completely and return what it says.

    Args:
        token: The access token from the Authorization header.
        keys: The identity provider's public keys.
        settings: Expected issuer, audience and apps.

    Raises:
        TokenError: If it is expired, not signed by our provider, made for another program or another app, or not tied to
            a device.
    """
    key = find_signing_key(token, keys)
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=[ALGORITHM],
            issuer=settings.issuer,
            audience=settings.audience,
            leeway=settings.clock_leeway,
            options={"require": ["exp", "iat", "iss", "aud", "sub", "azp", "cnf"]},
        )
    except jwt.ExpiredSignatureError as error:
        raise TokenError("the token has expired") from error
    except jwt.PyJWTError as error:
        raise TokenError("the token is not valid for this API") from error

    # "azp" is the client the token was given to.
    app = settings.clients.get(claims["azp"])
    if app is None:
        raise TokenError("the token was given to an unknown app")
    confirmation = claims["cnf"]
    thumbprint = confirmation.get("jkt") if isinstance(confirmation, dict) else None
    if not isinstance(thumbprint, str):
        raise TokenError("the token is not tied to a device")
    methods = claims.get("amr", [])
    used_methods = set(methods) if isinstance(methods, list) else set()
    return VerifiedToken(
        issuer=claims["iss"],
        subject=claims["sub"],
        name=readable_name(claims.get("name"))
        or readable_name(claims.get("preferred_username"))
        or "unnamed",
        app=app,
        has_second_factor=bool(used_methods & settings.second_factor_methods),
        device_thumbprint=thumbprint,
    )
