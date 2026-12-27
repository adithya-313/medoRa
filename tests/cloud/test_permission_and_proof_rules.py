"""The permission decision and the check of request proofs.

This file imports nothing that needs a web server or a database, because the mutation gate runs it in a reduced copy of the
project.
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
import pytest

from cloud.identity.proofs import (
    PUBLIC_KEY_FIELDS,
    ProofError,
    base64url,
    check_proof,
    check_time,
    key_thumbprint,
)
from cloud.identity.rules import Permission, refusal_reason
from tools.testing.device_key import DeviceKey

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)
MINUTE, HALF_MINUTE = timedelta(seconds=60), timedelta(seconds=30)
URL = "https://api.example/members"


def test_the_decision() -> None:
    """Missing cell, wrong app, missing consent, allowed."""
    row = {"stock.read": Permission(frozenset({"admin"}), needs_consent=True)}
    assert refusal_reason(row, "sale.record", "admin", True) == "your role does not allow sale.record"
    assert refusal_reason(row, "stock.read", "owner", True) == "stock.read is not possible in the owner app"
    expected = "stock.read needs the owner's approval, and there is none or it has ended"
    assert refusal_reason(row, "stock.read", "admin", False) == expected
    assert refusal_reason(row, "stock.read", "admin", True) is None
    plain = {"stock.read": Permission(frozenset({"admin"}))}
    assert refusal_reason(plain, "stock.read", "admin", False) is None


def test_the_fingerprint_matches_the_example_in_the_standard() -> None:
    """RFC 7638 has no P-256 example, so the P-256 key and fingerprint printed in RFC 9449 (sections 4.1, 6.1) are used."""
    key = {
        "kty": "EC",
        "x": "l8tFrhx-34tV3hRICRDY9zCkDlpBhF42UQUfWVAWBFs",
        "y": "9VE4jf_Ok_o64zbTTlcuNJajHmt6v9TDVrU0CdvGRDA",
        "crv": "P-256",
    }
    assert key_thumbprint(key) == "0ZcOCORZNYy-DWpqq30jZyJGHTN0d2HglBV3uiguA4I"


def test_the_fields_are_listed_in_a_fixed_order_that_is_not_the_alphabet() -> None:
    """The fingerprint sorts the fields itself. A list that is sorted already would hide a missing sort from every test.

    The fields used to be a set. Python shuffles a set at every start, so about 1 start in 24 (4 fields have 24 orders)
    had them in alphabetical order by luck. In such a run the mutation check reported bugs that no test had noticed.
    """
    assert isinstance(PUBLIC_KEY_FIELDS, tuple)
    assert list(PUBLIC_KEY_FIELDS) != sorted(PUBLIC_KEY_FIELDS)


def test_base64url_drops_only_the_equal_signs() -> None:
    """Letters at the end stay, and the two characters that are special in web addresses are replaced."""
    assert base64url(b"\x00\x00\x17") == "AAAX"
    assert base64url(b"\xfb\xff") == "-_8"


def signed_proof(device: DeviceKey, header: dict[str, Any] | None = None, **changes: Any) -> str:
    """A proof for GET /members with the token "token", made at NOW."""
    token_hash = hashlib.sha256(b"token").digest()
    claims = {
        "jti": "1",
        "htm": "GET",
        "htu": URL,
        "iat": NOW.timestamp(),
        "ath": jwt.utils.base64url_encode(token_hash).decode(),
    }
    headers = {"typ": "dpop+jwt", "jwk": device.public_jwk} | (header or {})
    return jwt.encode(claims | changes, device.private_key, "ES256", headers=headers)


def check(proof: str, device: DeviceKey) -> bytes:
    """Check a proof for GET /members at NOW."""
    return check_proof(proof, "GET", URL, "token", device.thumbprint, NOW, MINUTE, HALF_MINUTE)


def test_a_good_proof_gives_a_hash_that_depends_on_device_and_id() -> None:
    """The hash is what makes a replay visible, so different proofs need different hashes and copies the same one."""
    device, other = DeviceKey(), DeviceKey()
    first = check(signed_proof(device), device)
    assert len(first) == 32
    assert check(signed_proof(device), device) == first
    assert check(signed_proof(device, jti="2"), device) != first
    assert check(signed_proof(other), other) != first


def refusal(proof: str, device: DeviceKey) -> str:
    """Return the exact text with which a proof is refused; "accepted" if it is not."""
    try:
        check(proof, device)
    except ProofError as error:
        return str(error)
    return "accepted"


def test_proofs_with_a_strange_header_are_refused() -> None:
    """Wrong type, a private key inside, a missing field, another curve, no key, another person's key."""
    device = DeviceKey()
    without_y = {name: value for name, value in device.public_jwk.items() if name != "y"}
    no_key = "the proof contains no usable public key"
    headers: list[tuple[dict[str, Any], str]] = [
        ({"typ": "JWT"}, "the proof has the wrong type or algorithm"),
        ({"jwk": device.public_jwk | {"d": "secret"}}, no_key),
        ({"jwk": without_y}, no_key),
        ({"jwk": device.public_jwk | {"crv": "P-384"}}, no_key),
        ({"jwk": "text"}, no_key),
        ({"jwk": DeviceKey().public_jwk}, "the token belongs to another device"),
    ]
    for header, reason in headers:
        assert refusal(signed_proof(device, header), device) == reason
    # The right key in the header, but signed with another one.
    thief = DeviceKey()
    forged = signed_proof(thief, {"jwk": device.public_jwk})
    assert refusal(forged, device) == "the proof's signature or content is wrong"
    assert refusal("x", device) == "the proof is not a signed token"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({}, "accepted"),
        ({"jti": "x" * 128}, "accepted"),
        ({"jti": "x" * 129}, "the proof has no usable ID"),
        ({"jti": ""}, "the proof has no usable ID"),
        ({"htm": "POST"}, "the proof was made for another request"),
        ({"htu": URL + "/1"}, "the proof was made for another request"),
        ({"ath": "x"}, "the proof was made for another token"),
        ({"iat": "now"}, "the proof has no time"),
        ({"iat": 0}, "the proof is too old or from the future; compare the clock with the Date header"),
    ],
)
def test_every_claim_must_fit(changes: dict[str, Any], reason: str) -> None:
    """Each claim is changed alone, so a check that is missing shows up as "accepted"."""
    device = DeviceKey()
    assert refusal(signed_proof(device, **changes), device) == reason


@pytest.mark.parametrize("claim", ["jti", "htm", "htu", "iat", "ath"])
def test_a_missing_claim_is_a_refusal_and_not_a_crash(claim: str) -> None:
    """Leaving a claim out must not end in an unhandled error."""
    device = DeviceKey()
    complete = jwt.decode(signed_proof(device), options={"verify_signature": False})
    del complete[claim]
    headers = {"typ": "dpop+jwt", "jwk": device.public_jwk}
    incomplete = jwt.encode(complete, device.private_key, "ES256", headers=headers)
    assert refusal(incomplete, device) == "the proof's signature or content is wrong"


@pytest.mark.parametrize(
    ("seconds", "is_accepted"), [(-30, True), (-30.5, False), (0, True), (60, True), (60.5, False)]
)
def test_the_time_window_of_a_proof(seconds: float, is_accepted: bool) -> None:
    """Exactly 60 seconds old and exactly 30 seconds ahead are the last accepted times."""
    issued_at = NOW.timestamp() - seconds
    if is_accepted:
        check_time(issued_at, NOW, MINUTE, HALF_MINUTE)
    else:
        with pytest.raises(ProofError, match="too old or from the future"):
            check_time(issued_at, NOW, MINUTE, HALF_MINUTE)
    for nonsense in (None, "1", True, float("nan")):
        with pytest.raises(ProofError):
            check_time(nonsense, NOW, MINUTE, HALF_MINUTE)
