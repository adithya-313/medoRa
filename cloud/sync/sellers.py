"""Who made a sale without internet? The offline pass says it, and the cloud signed that pass itself.

Every sale carries the pass that was used for it. The person who sends the events later may be somebody else, for example the colleague of the
next morning. So the sender proves nothing, and the pass proves everything: person, role, shop, and which pharmacist was on duty.

The pass may have ended when the sale arrives. That is normal after a night without internet. Only its signature counts here.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jwt

from cloud.database.connection import ActingAs
from cloud.identity.offline_pass import ALGORITHM, AUDIENCE, PASS_TYPE, OfflineKeys


class UnprovenSellerError(Exception):
    """The pass is missing, was not signed by us, or belongs to another pharmacy."""


CLOCK_ALLOWANCE = timedelta(days=1)


@dataclasses.dataclass(frozen=True)
class Seller:
    """The person at the counter.

    was_on_duty: The pass names this person as the pharmacist on duty, so the sale was approved by them.
    """

    acting_as: ActingAs
    actor: str
    was_on_duty: bool
    signed_at: datetime
    ends_at: datetime

    def was_there(self, moment: datetime) -> bool:
        """True if the pass was good at this moment, with a day to spare on both sides because the counter's clock can be wrong.

        Without this check, a pass that somebody copied last year would still let them write bills in this person's name.
        """
        return self.signed_at - CLOCK_ALLOWANCE <= moment <= self.ends_at + CLOCK_ALLOWANCE


def read_seller(
    offline_pass: object, keys: OfflineKeys, issuer: str, tenant_id: UUID, shop_id: UUID
) -> Seller:
    """Check a pass and say who it belongs to.

    Args:
        offline_pass: The signed text from the event.
        keys: The API's keys. Public halves are kept for ever, also of keys that no longer sign.
        issuer: Public address of the API.
        tenant_id: The pharmacy to which the event was sent.
        shop_id: The shop of the counter.

    Raises:
        UnprovenSellerError: If the pass proves nothing.
    """
    try:
        header = jwt.get_unverified_header(str(offline_pass))
        key = keys.find_public(str(header.get("kid")))
        if key is None or header.get("typ") != PASS_TYPE:
            raise UnprovenSellerError("the pass was not signed by this server")
        claims: dict[str, Any] = jwt.decode(
            str(offline_pass),
            key,
            [ALGORITHM],
            audience=AUDIENCE,
            issuer=issuer,
            options={"verify_exp": False},
        )
        person_id, role = UUID(claims["sub"]), str(claims["role"])
        shop = None if claims["shop_id"] is None else UUID(claims["shop_id"])
        is_ours = UUID(claims["tenant_id"]) == tenant_id and shop in (None, shop_id)
        on_duty = claims.get("on_duty") or {}
        signed_at, ends_at = (datetime.fromtimestamp(claims[name], UTC) for name in ("iat", "exp"))
    except (jwt.InvalidTokenError, KeyError, ValueError, TypeError) as error:
        raise UnprovenSellerError(f"the pass cannot be read: {type(error).__name__}") from error
    if not is_ours:
        raise UnprovenSellerError("the pass belongs to another shop")
    was_on_duty = role == "pharmacist" and on_duty.get("person_id") == str(person_id)
    return Seller(
        ActingAs(role, person_id, shop_id), f"{claims['name']} ({person_id})", was_on_duty, signed_at, ends_at
    )
