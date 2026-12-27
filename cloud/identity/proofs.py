"""Check the DPoP proof of a request: "the owner of this device key is sending exactly this request, now".

Why this exists. A normal token works like cash: whoever holds it can use it. medoRa's tokens work like a card with a
PIN. The token names the fingerprint of a key that never leaves the device, and every request carries a small note
signed with that key. A copied token without the key is useless. A copied note is useless as well, because it only fits one
request and works only once.

This file has no database and no network. It only answers whether a proof fits a request. Remembering used proofs happens
in people.py. The standard is RFC 9449.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timedelta
from typing import Any

import jwt

ALGORITHM = "ES256"
PROOF_TYPE = "dpop+jwt"
# Together, these four fields are a public key on the curve P-256. A fifth one, "d", would be the private key.
# Round brackets make a tuple, which keeps its order. It is not alphabetical on purpose: key_thumbprint must sort by
# itself, and with a sorted list here no test could notice if that sort were lost.
PUBLIC_KEY_FIELDS = ("kty", "crv", "x", "y")
MAX_PROOF_ID_LENGTH = 128


class ProofError(Exception):
    """The proof is missing, broken, or belongs to another request."""


def base64url(data: bytes) -> str:
    """Encode bytes the way JSON Web Tokens do: base64 for web addresses, without the = signs at the end."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def key_thumbprint(public_key: dict[str, Any]) -> str:
    """Return the fingerprint of a public key (RFC 7638).

    The standard fixes the exact text to hash: only these four fields, in alphabetical order, without spaces. The identity
    provider does the same sum when it writes the fingerprint into the token.
    """
    fields = {name: public_key[name] for name in PUBLIC_KEY_FIELDS}
    text = json.dumps(fields, separators=(",", ":"), sort_keys=True)
    return base64url(hashlib.sha256(text.encode("utf-8")).digest())


def read_public_key(proof: str) -> dict[str, Any]:
    """Take the public key out of the proof's header.

    Raises:
        ProofError: If the header has another type or algorithm, or no plain P-256 public key.
    """
    try:
        header = jwt.get_unverified_header(proof)
    except jwt.PyJWTError as error:
        raise ProofError("the proof is not a signed token") from error
    if header.get("typ") != PROOF_TYPE or header.get("alg") != ALGORITHM:
        raise ProofError("the proof has the wrong type or algorithm")
    key = header.get("jwk")
    # Exactly these fields: a key with extra ones could mean something else to another program, and "d" would be a secret.
    if not isinstance(key, dict) or set(key) != set(PUBLIC_KEY_FIELDS) or key["crv"] != "P-256":
        raise ProofError("the proof contains no usable public key")
    return key


def check_proof(
    proof: str,
    method: str,
    url: str,
    access_token: str,
    token_thumbprint: str,
    now: datetime,
    max_age: timedelta,
    max_ahead: timedelta,
) -> bytes:
    """Check that a proof belongs to this request and to the device the token was made for.

    Args:
        proof: Value of the DPoP header.
        method: The request's HTTP method.
        url: The request's public address without the part after "?".
        access_token: The token sent in the same request.
        token_thumbprint: Fingerprint of the device key, from the token.
        now: Current time, with time zone.
        max_age: How old the proof may be.
        max_ahead: How far its time may lie in the future.

    Returns:
        A 32-byte hash that is different for every proof. Store it; seeing it again means somebody replays the request.

    Raises:
        ProofError: If anything does not fit. The text names the reason without repeating the proof.
    """
    public_key = read_public_key(proof)
    # First the key, then the signature: a correct signature by somebody else's key proves nothing.
    if key_thumbprint(public_key) != token_thumbprint:
        raise ProofError("the token belongs to another device")
    try:
        claims = jwt.decode(
            proof,
            jwt.PyJWK(public_key, algorithm=ALGORITHM),
            algorithms=[ALGORITHM],
            # The time is checked below, against our own limits.
            options={
                "require": ["jti", "htm", "htu", "iat", "ath"],
                "verify_iat": False,
            },
        )
    except jwt.PyJWTError as error:
        raise ProofError("the proof's signature or content is wrong") from error

    if claims["htm"] != method or claims["htu"] != url:
        raise ProofError("the proof was made for another request")
    # "ath" is the hash of the token. Without it, one proof could be combined with several tokens.
    if claims["ath"] != base64url(hashlib.sha256(access_token.encode("ascii")).digest()):
        raise ProofError("the proof was made for another token")
    check_time(claims["iat"], now, max_age, max_ahead)
    proof_id = claims["jti"]
    if not isinstance(proof_id, str) or not 1 <= len(proof_id) <= MAX_PROOF_ID_LENGTH:
        raise ProofError("the proof has no usable ID")
    return hashlib.sha256(f"{token_thumbprint}:{proof_id}".encode()).digest()


def check_time(issued_at: object, now: datetime, max_age: timedelta, max_ahead: timedelta) -> None:
    """Refuse a proof that is too old or from the future.

    Example with max_age = 60 s and max_ahead = 30 s: at 12:00:00, times from 11:59:00 to 12:00:30 are accepted.
    """
    # bool is a kind of int in Python, so True would count as the number 1.
    if not isinstance(issued_at, (int, float)) or isinstance(issued_at, bool):
        raise ProofError("the proof has no time")
    age_seconds = now.timestamp() - issued_at
    if not -max_ahead.total_seconds() <= age_seconds <= max_age.total_seconds():
        # The answer's Date header carries the server's time, so an app can correct a wrong clock and try again.
        raise ProofError("the proof is too old or from the future; compare the clock with the Date header")
