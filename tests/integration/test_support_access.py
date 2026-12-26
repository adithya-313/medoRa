"""Exit gate: without the owner's consent staff see nothing; with it, access ends on time and is in the audit chain."""

from __future__ import annotations

import uuid

import psycopg
import pytest

from tests.support.pharmacy_world import World, make_world, movement_body
from tools.testing.identity import AppClient

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def world(migrated_url: str, app_url: str, tmp_path_factory: pytest.TempPathFactory) -> World:
    """Two pharmacies; the first one has stock, so that "sees nothing" means something."""
    created = make_world(migrated_url, app_url, tmp_path_factory.mktemp("keys"))
    owner = created.client("owner", "desktop")
    for shop_id in (created.asha.shop_id, created.asha.other_shop_id):
        body = movement_body(created.asha, shop_id=str(shop_id))
        assert owner.call("POST", "/stock-movements", json=body).status_code == 201
    return created


def ask(world: World, staff: str = "sentinel_support", minutes: int = 30) -> str:
    """Leave a request at the first pharmacy and return its ID."""
    body = {
        "tenant_id": str(world.asha.tenant_id),
        "shop_id": str(world.asha.shop_id),
        "reason": "stock looks wrong",
        "minutes": minutes,
    }
    answer = world.client(staff, "admin").call("POST", "/support/access-requests", json=body)
    assert answer.status_code == 201
    request_id: str = answer.json()["request_id"]
    return request_id


def staff_with(world: World, request_id: str, staff: str = "sentinel_support") -> AppClient:
    """A staff member's admin app that uses this request."""
    client = world.client(staff, "admin")
    client.extra_headers = {"X-Medora-Consent": request_id}
    return client


def history(world: World, request_id: str) -> list[str]:
    """What the pharmacy's audit log says about a request, oldest first."""
    params = {"entity_type": "access_request", "entity_id": request_id}
    entries = world.client("owner", "owner").call("GET", "/audit-log", params=params).json()
    return [entry["action"] for entry in reversed(entries)]


def let_time_pass(world: World, request_id: str) -> None:
    """Move a request's times 31 minutes into the past, as if that time had gone by."""
    with psycopg.connect(world.admin_url) as admin:
        admin.execute(
            "UPDATE access_requests SET requested_at = requested_at - interval '31 min', "
            "decided_at = decided_at - interval '31 min', expires_at = expires_at - interval '31 min' "
            "WHERE request_id = %s",
            (request_id,),
        )


def test_the_whole_life_of_an_access(world: World) -> None:
    """Asked, not yet approved, approved, used, expired: only while approved and in time is the shop open."""
    stock = f"/shops/{world.asha.shop_id}/stock"
    request_id = ask(world)
    staff = staff_with(world, request_id)
    assert staff.call("GET", stock).status_code == 403

    owner = world.client("owner", "owner")
    waiting = [
        entry for entry in owner.call("GET", "/access-requests").json() if entry["request_id"] == request_id
    ]
    assert waiting[0]["requester_name"] == "sentinel_support"
    assert waiting[0]["reason"] == "stock looks wrong"
    decided = owner.call("POST", f"/access-requests/{request_id}/decision", json={"approve": True})
    assert decided.status_code == 200

    assert len(staff.call("GET", stock).json()) == 1
    assert history(world, request_id) == ["support.requested", "support.approved", "support.opened"]

    let_time_pass(world, request_id)
    assert staff.call("GET", stock).status_code == 403
    assert staff.call("GET", stock).status_code == 403
    # The end is written down exactly once, although it was noticed twice.
    assert history(world, request_id)[-1] == "support.access_expired"
    assert history(world, request_id).count("support.access_expired") == 1
    assert owner.call("GET", "/audit-log/verification").json()["is_intact"] is True


def test_an_access_ends_at_the_exact_second_without_anybody_doing_anything(world: World) -> None:
    """The real clock: an access that ends in one second works now and not after it."""
    request_id = world.open_support_access("sentinel_support", "owner", world.asha)
    with psycopg.connect(world.admin_url) as admin:
        admin.execute(
            "UPDATE access_requests SET expires_at = clock_timestamp() + interval '1.5 second' WHERE request_id = %s",
            (request_id,),
        )
    staff = staff_with(world, request_id)
    path = f"/shops/{world.asha.shop_id}"
    assert staff.call("GET", path).status_code == 200
    with psycopg.connect(world.admin_url) as admin:
        admin.execute("SELECT pg_sleep(1.6)")
    assert staff.call("GET", path).status_code == 403


def test_the_owner_sees_the_end_in_the_list_and_in_the_log(world: World) -> None:
    """If staff never come back, opening the list is what writes the end into the audit log."""
    request_id = world.open_support_access("sentinel_admin", "owner", world.asha)
    let_time_pass(world, request_id)
    assert world.client("owner", "owner").call("GET", "/access-requests").status_code == 200
    assert history(world, request_id)[-1] == "support.access_expired"


def test_access_covers_one_shop_and_one_person(world: World) -> None:
    """The sister shop, the other pharmacy and a colleague of the same staff stay outside."""
    request_id = world.open_support_access("sentinel_admin", "owner", world.asha)
    staff = staff_with(world, request_id, "sentinel_admin")
    assert staff.call("GET", f"/shops/{world.asha.shop_id}").status_code == 200
    assert staff.call("GET", f"/shops/{world.asha.other_shop_id}").status_code == 404
    assert staff.call("GET", f"/shops/{world.asha.other_shop_id}/stock").json() == []
    assert staff.call("GET", f"/shops/{world.binu.shop_id}").status_code == 404
    colleague = staff_with(world, request_id, "sentinel_support")
    assert colleague.call("GET", f"/shops/{world.asha.shop_id}").status_code == 403


def test_refused_and_ended_access_stays_closed(world: World) -> None:
    """A refusal cannot be turned into an approval, and an ended access cannot be decided or ended again."""
    owner = world.client("owner", "owner")
    path = f"/shops/{world.asha.shop_id}"
    refused = ask(world)
    decision = f"/access-requests/{refused}/decision"
    assert owner.call("POST", decision, json={"approve": False}).json()["decision"] == "refused"
    assert owner.call("POST", decision, json={"approve": True}).status_code == 404
    assert staff_with(world, refused).call("GET", path).status_code == 403

    opened = world.open_support_access("sentinel_support", "owner", world.asha)
    assert staff_with(world, opened).call("GET", path).status_code == 200
    assert owner.call("DELETE", f"/access-requests/{opened}").status_code == 200
    assert staff_with(world, opened).call("GET", path).status_code == 403
    assert owner.call("DELETE", f"/access-requests/{opened}").status_code == 404
    assert history(world, opened)[-1] == "support.revoked"


def test_nobody_else_can_give_consent(world: World) -> None:
    """Staff cannot approve themselves, the owner cannot do it from the counter, and invented IDs open nothing."""
    request_id = ask(world, "sentinel_admin")
    decision = f"/access-requests/{request_id}/decision"
    for person, app in (("sentinel_admin", "admin"), ("pharmacist", "desktop"), ("owner", "desktop")):
        assert world.client(person, app).call("POST", decision, json={"approve": True}).status_code == 403
    assert (
        world.client("binu-owner", "owner").call("POST", decision, json={"approve": True}).status_code == 404
    )
    for invented in (request_id, str(uuid.uuid4())):
        staff = staff_with(world, invented, "sentinel_admin")
        assert staff.call("GET", f"/shops/{world.asha.shop_id}").status_code == 403


def test_a_consent_header_gives_other_people_nothing(world: World) -> None:
    """A cashier who sends the ID of an open access stays a cashier of the own shop."""
    request_id = world.open_support_access("sentinel_admin", "owner", world.asha)
    cashier = world.client("cashier", "desktop")
    cashier.extra_headers = {"X-Medora-Consent": request_id}
    assert cashier.call("GET", f"/shops/{world.asha.shop_id}").status_code == 200
    assert cashier.call("GET", "/members").status_code == 403


@pytest.mark.parametrize(("minutes", "status"), [(0, 422), (1, 201), (240, 201), (241, 422)])
def test_the_length_is_limited(world: World, minutes: int, status: int) -> None:
    """One minute to four hours."""
    body = {
        "tenant_id": str(world.asha.tenant_id),
        "shop_id": str(world.asha.shop_id),
        "reason": "x",
        "minutes": minutes,
    }
    staff = world.client("sentinel_support", "admin")
    assert staff.call("POST", "/support/access-requests", json=body).status_code == status
    unknown = body | {"shop_id": str(uuid.uuid4()), "minutes": 5}
    assert staff.call("POST", "/support/access-requests", json=unknown).status_code == 404


def test_totals_hide_small_groups(world: World) -> None:
    """With sales in four pharmacies there is no line; with a fifth one there is, and it names nobody."""
    from datetime import UTC, datetime

    from tests.support.store_data import add_pharmacy

    viewer = world.client("government_viewer", "admin")
    with psycopg.connect(world.admin_url) as admin:
        product_id = world.asha.shared_product_id
        shops = [add_pharmacy(admin, f"Total {number}", product_id) for number in range(5)]
    for number, pharmacy in enumerate(shops, start=1):
        with psycopg.connect(world.admin_url) as admin:
            admin.execute(
                "INSERT INTO stock_movements (tenant_id, shop_id, product_id, batch_id, movement_type, quantity, "
                "actor, idempotency_key, occurred_at) VALUES (%s, %s, %s, %s, 'sold', -3, 'x', gen_random_uuid(), %s)",
                (
                    pharmacy.tenant_id,
                    pharmacy.shop_id,
                    product_id,
                    pharmacy.shared_batch_id,
                    datetime.now(UTC),
                ),
            )
        expected = (
            [{"product_type": "otc", "pharmacies": 5, "shops": 5, "units_sold": 15}] if number == 5 else []
        )
        assert viewer.call("GET", "/totals").json() == expected
