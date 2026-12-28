"""Every number and address the sign-in check depends on, in one place.

TO CHANGE A LIMIT: change the default here. The reason for each value is written next to it. If you make access tokens or
the offline pass live longer, remember that a stolen device also stays useful for longer.
Read next: tokens.py (who is asking), then access.py (may they).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import timedelta
from types import MappingProxyType

# Client ID at the identity provider -> name of the app in the permission matrix.
DEFAULT_CLIENTS: Mapping[str, str] = MappingProxyType(
    {"medora-desktop": "desktop", "medora-owner": "owner", "medora-admin": "admin"}
)


@dataclasses.dataclass(frozen=True)
class IdentitySettings:
    """How sign-in is checked.

    Attributes:
        issuer: Address of the identity provider's realm, exactly as it appears in its tokens.
        public_url: Address under which the apps reach this API, without a slash at the end. Every request proof names
            it, so a proof made for another server does not work here.
        audience: Tokens must be made for this API. A token for another program of the same provider is refused.
        clients: The three apps. A token from any other client is refused.
        second_factor_methods: Values of the token claim "amr" that count as a second factor.
        clock_leeway: Tolerated difference between the clocks of the identity provider and this server.
        proof_max_age: How old a request proof may be. Long enough for a slow connection, short enough that the list of
            used proofs stays small.
        proof_max_ahead: How far a proof's time may lie in the future, because a till's clock runs fast.
        offline_pass_lifetime: How long a counter may work without internet: one long working day.
    """

    issuer: str
    public_url: str
    audience: str = "medora-api"
    clients: Mapping[str, str] = DEFAULT_CLIENTS
    second_factor_methods: frozenset[str] = frozenset({"otp", "hwk"})
    clock_leeway: timedelta = timedelta(seconds=10)
    proof_max_age: timedelta = timedelta(seconds=60)
    proof_max_ahead: timedelta = timedelta(seconds=30)
    offline_pass_lifetime: timedelta = timedelta(hours=12)


@dataclasses.dataclass(frozen=True)
class RequestLimits:
    """Protection against floods and oversized requests.

    Attributes:
        body_bytes: Largest request body. The biggest real one, a stock movement, has less than 1 KB.
        events_bytes: Largest request to EVENTS_PATH, where a counter sends many bills at once. The counter fills a request with about
            400 KB (MAX_MESSAGE in desktop/core/src/sync.rs); a single bill with 500 lines can have 300 KB and goes alone.
        json_depth: How deep JSON may be nested. Real requests use 1; extreme nesting makes parsers crash.
        requests_per_address: Requests per minute from one internet address. A shop with several tills shares one.
        requests_per_person: Requests per minute from one signed-in person. A fast cashier scans about one item a second.
    """

    body_bytes: int = 64 * 1024
    events_bytes: int = 1_500_000
    json_depth: int = 10
    requests_per_address: int = 1200
    requests_per_person: int = 300
