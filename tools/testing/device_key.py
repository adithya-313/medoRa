"""A stand-in for one app installation: it owns a key pair and signs a DPoP proof for every request.

DPoP (RFC 9449) ties a token to a key that never leaves the device. With every request the app sends a small signed
note, the proof: "I, the owner of this key, am sending exactly this request now". Somebody who only copied the token
cannot sign such a note. The real apps get this from Phase 7 on; tests, benchmarks and showcases use this file.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
import uuid
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import ec


def base64url(data: bytes) -> str:
    """Encode bytes the way JSON Web Tokens do: base64 for web addresses, without the = signs at the end."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class DeviceKey:
    """The key pair of one device."""

    def __init__(self) -> None:
        """Create a new key pair on the elliptic curve P-256, the one ES256 signatures use."""
        self.private_key = ec.generate_private_key(ec.SECP256R1())
        full_jwk: dict[str, Any] = json.loads(
            jwt.algorithms.ECAlgorithm.to_jwk(self.private_key.public_key())
        )
        # A JWK is a public key written as JSON. Only these four fields belong to its fingerprint (RFC 7638).
        self.public_jwk: dict[str, str] = {name: full_jwk[name] for name in ("crv", "kty", "x", "y")}

    @property
    def thumbprint(self) -> str:
        """Return the key's fingerprint, which the token carries as cnf.jkt."""
        # RFC 7638 fixes the exact text that is hashed: fields in alphabetical order and no spaces.
        text = json.dumps(self.public_jwk, separators=(",", ":"), sort_keys=True)
        return base64url(hashlib.sha256(text.encode()).digest())

    def proof(self, method: str, url: str, access_token: str | None = None, **changes: Any) -> str:
        """Sign a proof for one request.

        Args:
            method: HTTP method of the request.
            url: Address of the request. Everything from ? on is left out, as the standard says.
            access_token: The token sent along; its hash becomes part of the proof. None when asking for a token.
            changes: Claims to replace, for attacks in tests. The value None removes the claim.
        """
        claims: dict[str, Any] = {
            "jti": uuid.uuid4().hex,
            "htm": method,
            "htu": url.split("?")[0],
            "iat": int(time.time()),
        }
        if access_token is not None:
            claims["ath"] = base64url(hashlib.sha256(access_token.encode("ascii")).digest())
        claims |= changes
        kept = {name: value for name, value in claims.items() if value is not None}
        headers = {"typ": "dpop+jwt", "jwk": self.public_jwk}
        return jwt.encode(kept, self.private_key, algorithm="ES256", headers=headers)
