"""Rules of the sign-in check that need no database: decision, proofs, key rotation and limits."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import jwt
import pytest
from fastapi import FastAPI, Request
from hypothesis import given
from hypothesis import strategies as st

from cloud.identity.offline_pass import OfflineKeys, rotate_key
from cloud.identity.proofs import ProofError, check_proof, check_time, key_thumbprint
from cloud.identity.rules import Permission, refusal_reason
from cloud.identity.settings import RequestLimits
from cloud.identity.tokens import PublishedKeys
from cloud.limits import RateLimiter, RequestLimitsMiddleware, address_group, json_depth
from tools.testing.device_key import DeviceKey
from tools.testing.identity import FakeIssuer, call_app
from tools.testing.oidc_login import one_time_code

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


def test_proofs_with_a_strange_header_are_refused() -> None:
    """Wrong type, a private key inside, a missing field, another curve, no key, another person's key."""
    device = DeviceKey()
    without_y = {name: value for name, value in device.public_jwk.items() if name != "y"}
    headers: list[tuple[dict[str, Any], str]] = [
        ({"typ": "JWT"}, "wrong type"),
        ({"jwk": device.public_jwk | {"d": "secret"}}, "no usable public key"),
        ({"jwk": without_y}, "no usable public key"),
        ({"jwk": device.public_jwk | {"crv": "P-384"}}, "no usable public key"),
        ({"jwk": "text"}, "no usable public key"),
        ({"jwk": DeviceKey().public_jwk}, "another device"),
    ]
    for header, reason in headers:
        with pytest.raises(ProofError, match=reason):
            check(signed_proof(device, header), device)
    # The right key in the header, but signed with another one.
    thief = DeviceKey()
    with pytest.raises(ProofError, match="signature"):
        check(signed_proof(thief, {"jwk": device.public_jwk}), device)
    with pytest.raises(ProofError, match="not a signed token"):
        check("x", device)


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


class PublishedByProvider:
    """A provider whose key list can be changed or switched off, and a clock that is moved by hand."""

    def __init__(self) -> None:
        """Start with one key."""
        self.issuer = FakeIssuer()
        self.answer = self.issuer.published()
        self.is_down = False
        self.loads = 0
        self.now = 1000.0
        self.keys = PublishedKeys("https://login.example/keys", self.load, lambda: self.now)

    def load(self, address: str) -> dict[str, Any]:
        """Answer like the provider."""
        self.loads += 1
        if self.is_down:
            raise httpx.ConnectError("down")
        return self.answer


def test_new_provider_keys_are_found_and_removed_ones_forgotten() -> None:
    """Rotation: an unknown key ID loads the list again; a removed key stops working after ten minutes."""
    provider = PublishedByProvider()
    assert provider.keys.find("key-1") is not None
    assert provider.keys.find("key-1") is not None
    assert provider.loads == 1
    provider.issuer.change_key()
    provider.answer = {"keys": provider.issuer.published()["keys"][1:]}
    provider.now += 11
    assert provider.keys.find("key-2") is not None
    assert provider.keys.find("key-1") is None

    provider.answer = {"keys": []}
    provider.now += 600
    assert provider.keys.find("key-2") is not None
    provider.now += 1
    assert provider.keys.find("key-2") is None


def test_invented_key_ids_cannot_flood_the_provider() -> None:
    """However many unknown keys arrive, the list is loaded at most every ten seconds."""
    provider = PublishedByProvider()
    for number in range(100):
        assert provider.keys.find(f"invented-{number}") is None
    assert provider.loads == 1
    provider.now += 10
    provider.keys.find("invented")
    assert provider.loads == 2


def test_known_keys_survive_an_outage_of_the_provider() -> None:
    """If the provider is down when the list is due, people who are signed in can go on working."""
    provider = PublishedByProvider()
    assert provider.keys.find("key-1") is not None
    provider.is_down = True
    provider.now += 700
    assert provider.keys.find("key-1") is not None


def test_keys_of_other_kinds_are_ignored() -> None:
    """Encryption keys and keys of other algorithms never verify a token."""
    provider = PublishedByProvider()
    entry = provider.answer["keys"][0]
    provider.answer = {"keys": [entry | {"use": "enc"}, entry | {"kid": "2", "alg": "RS256"}]}
    assert provider.keys.find("key-1") is None
    assert provider.keys.find("2") is None


def test_offline_keys_rotate_and_old_ones_disappear_when_nobody_needs_them(tmp_path: Path) -> None:
    """A key is deleted only after the last pass signed by it has ended: 12 hours after it was replaced."""
    folder, lifetime = tmp_path / "keys", timedelta(hours=12)
    with pytest.raises(RuntimeError, match="no signing key"):
        OfflineKeys(folder).newest()
    first, _ = rotate_key(folder, NOW, lifetime)
    second, deleted = rotate_key(folder, NOW + timedelta(hours=1), lifetime)
    assert deleted == []
    assert OfflineKeys(folder).newest()[0] == second
    # The first key was replaced at 13:00, so its last pass ends at 01:00.
    third, deleted = rotate_key(folder, NOW + timedelta(hours=13), lifetime)
    assert deleted == []
    _, deleted = rotate_key(folder, NOW + timedelta(hours=13, seconds=1), lifetime)
    assert deleted == [first]
    published = OfflineKeys(folder).published()["keys"]
    assert [key["kid"] for key in published][:2] == [second, third]
    assert all("d" not in key for key in published)
    assert all(path.stat().st_mode & 0o077 == 0 for path in folder.iterdir())
    assert not list(folder.glob("*.new"))


def test_the_rate_limiter_counts_per_name_and_minute() -> None:
    """The third request is one too many; another name and the next minute start from zero."""
    now = [100.0]
    limiter = RateLimiter(2, lambda: now[0])
    assert [limiter.seconds_to_wait("a") for _ in range(3)] == [0, 0, 60]
    assert limiter.seconds_to_wait("b") == 0
    now[0] = 159.5
    assert limiter.seconds_to_wait("a") == 1
    now[0] = 160.0
    assert limiter.seconds_to_wait("a") == 0
    assert limiter.counts == {"a": 1}


def test_ipv6_customers_are_counted_by_network() -> None:
    """All addresses of one IPv6 connection count together, IPv4 addresses one by one."""
    assert address_group("2001:db8:1:2:aaaa::1") == address_group("2001:db8:1:2:bbbb::9")
    assert address_group("2001:db8:1:2::1") != address_group("2001:db8:1:3::1")
    assert address_group("10.0.0.1") == "10.0.0.1"
    assert address_group("unknown") == "unknown"


@pytest.mark.parametrize(
    ("body", "depth"),
    [
        (b"", 0),
        (b"5", 0),
        (b'{"a": [1, 2], "b": [3]}', 2),
        (b'{"a": "[[[[["}', 1),
        (b'{"a": "\\"[[["}', 1),
        (b'{"a": "\\\\", "b": [[]]}', 3),
        (b"[" * 100_000, 100_000),
    ],
)
def test_json_depth_of_examples(body: bytes, depth: int) -> None:
    """Brackets in texts do not count, also after escaped quotes and backslashes."""
    assert json_depth(body) == depth


NESTED = st.recursive(
    st.text() | st.integers(), lambda inner: st.lists(inner) | st.dictionaries(st.text(), inner)
)


@given(NESTED)
def test_json_depth_equals_a_real_parser(value: Any) -> None:
    """For any valid JSON the count is the same as walking through the parsed value."""

    def walk(part: Any) -> int:
        """Depth of a parsed value."""
        if isinstance(part, dict):
            part = list(part.values())
        return 1 + max(map(walk, part), default=0) if isinstance(part, list) else 0

    assert json_depth(json.dumps(value).encode()) == walk(value)


def app_with_limits() -> FastAPI:
    """An app that reports how many bytes reached it."""
    app = FastAPI()
    limits = RequestLimits(body_bytes=100, json_depth=3, requests_per_address=4)
    app.add_middleware(RequestLimitsMiddleware, limits=limits)

    @app.post("/size")
    async def size(request: Request) -> int:
        """Return the size of the body."""
        return len(await request.body())

    return app


def test_large_deep_and_frequent_requests_are_stopped() -> None:
    """Exactly 100 bytes and depth 3 pass; one more of either does not. The fifth request in a minute is refused."""
    app = app_with_limits()
    assert call_app(app, "POST", "/size", {}, content=b"x" * 100).json() == 100
    assert call_app(app, "POST", "/size", {}, content=b"x" * 101).status_code == 413
    assert call_app(app, "POST", "/size", {}, content=b"[[[]]]").json() == 6
    assert call_app(app, "POST", "/size", {}, content=b"[[[[]]]]").status_code == 422
    refused = call_app(app, "POST", "/size", {}, content=b"x")
    assert refused.status_code == 429
    assert refused.headers["retry-after"] == "60"


def test_a_body_without_a_stated_size_is_counted_while_it_arrives() -> None:
    """A sender that hides or lies about the size is stopped after the limit, not after everything has been read."""
    pieces_read = 0

    async def endless() -> dict[str, Any]:
        """Deliver ten bytes at a time, forever."""
        nonlocal pieces_read
        pieces_read += 1
        return {"type": "http.request", "body": b"x" * 10, "more_body": True}

    answers: list[Any] = []

    async def remember(message: Any) -> None:
        """Collect the answer."""
        answers.append(message)

    scope = {"type": "http", "method": "POST", "path": "/size", "headers": [], "client": ("10.0.0.1", 1)}
    middleware = RequestLimitsMiddleware(app_with_limits(), RequestLimits(body_bytes=100))
    asyncio.run(middleware(scope, endless, remember))
    assert answers[0]["status"] == 413
    assert pieces_read == 11


def test_one_time_codes_match_the_standard() -> None:
    """The first test values of RFC 6238 (SHA-1), shortened to six digits."""
    examples: list[tuple[int, str]] = [(59, "287082"), (1111111109, "081804"), (1234567890, "005924")]
    calculate: Callable[[bytes, float], str] = one_time_code
    assert [calculate(b"12345678901234567890", moment) for moment, _ in examples] == [
        code for _, code in examples
    ]
