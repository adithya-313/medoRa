"""Every endpoint of the API with a valid request, for the permission grid in the tests and in the showcase."""

from __future__ import annotations

import dataclasses
import uuid

from tests.support.pharmacy_world import World, movement_body
from tools.testing.identity import AppClient


@dataclasses.dataclass(frozen=True)
class Call:
    """One endpoint with a request that is valid apart from permissions.

    Attributes:
        method: HTTP method.
        route: The route as written in the code.
        action: The action it needs; None if every signed-in person may use it.
        expected: The status when it is allowed. 404 and 409 are used where success would change the test world.
        body: Name of the JSON to send, see body_of.
    """

    method: str
    route: str
    action: str | None
    expected: int
    body: str | None = None


CALLS = [
    Call("GET", "/me", None, 200),
    Call("PUT", "/me/pharmacist-profile", None, 200, "profile"),
    Call("POST", "/invitations/acceptance", None, 404, "wrong code"),
    Call("GET", "/shops/{shop_id}", "shop.read", 200),
    Call("GET", "/products/{product_id}", "product.read", 200),
    Call("GET", "/shops/{shop_id}/stock", "stock.read", 200),
    Call("POST", "/stock-movements", "sale.record", 201, "sold"),
    Call("POST", "/stock-movements", "stock.receive", 201, "received"),
    Call("POST", "/stock-movements", "stock.adjust", 201, "adjusted"),
    Call("GET", "/audit-log", "audit.read", 200),
    Call("GET", "/audit-log/verification", "audit.read", 200),
    Call("GET", "/members", "member.read", 200),
    Call("POST", "/invitations", "member.manage", 201, "invitation"),
    Call("DELETE", "/members/{membership_id}", "member.manage", 404),
    Call("GET", "/shops/{shop_id}/duty", "duty.read", 200),
    Call("POST", "/shops/{shop_id}/duty", "duty.take", 201),
    Call("DELETE", "/shops/{shop_id}/duty", "duty.take", 200),
    Call("POST", "/offline-passes", "offline_pass.issue", 201),
    Call("GET", "/access-requests", "consent.decide", 200),
    Call("POST", "/access-requests/{request_id}/decision", "consent.decide", 404, "decision"),
    Call("DELETE", "/access-requests/{request_id}", "consent.decide", 404),
    Call("POST", "/support/access-requests", "access.request", 201, "access request"),
    Call("GET", "/totals", "aggregate.read", 200),
]
PUBLIC_ROUTES = {("GET", "/health")}


def body_of(name: str, world: World) -> dict[str, object]:
    """Build the JSON for a call."""
    shop = world.asha
    match name:
        case "sold":
            return movement_body(shop, movement_type="sold", quantity=-1)
        case "received":
            return movement_body(shop)
        case "adjusted":
            return movement_body(shop, movement_type="adjusted", quantity=1, reason="count")
        case "profile":
            return {"council_number": f"KL-{uuid.uuid4().hex[:8]}"}
        case "wrong code":
            return {"code": "wrong"}
        case "invitation":
            return {"role": "auditor"}
        case "decision":
            return {"approve": True}
        case _:
            return {
                "tenant_id": str(shop.tenant_id),
                "shop_id": str(shop.shop_id),
                "reason": "grid",
                "minutes": 5,
            }


def make_call(world: World, client: AppClient, call: Call) -> int:
    """Send the call and return the status."""
    path = call.route.format(
        shop_id=world.asha.shop_id,
        product_id=world.asha.shared_product_id,
        membership_id=uuid.uuid4(),
        request_id=uuid.uuid4(),
    )
    body = None if call.body is None else body_of(call.body, world)
    return client.call(call.method, path, json=body).status_code
