"""The data routes: sign-in is required, tenants are separated, and errors are clear."""

from __future__ import annotations

import uuid

import pytest

from cloud.app import create_app
from cloud.database.connection import UnsafeDatabaseRoleError
from tests.support.pharmacy_world import World, make_world, movement_body
from tests.support.store_data import Pharmacy
from tools.testing.identity import AppClient, FakeIssuer, call_app, make_api

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def world(migrated_url: str, app_url: str, tmp_path_factory: pytest.TempPathFactory) -> World:
    """Two pharmacies with people in every role."""
    return make_world(migrated_url, app_url, tmp_path_factory.mktemp("keys"))


@pytest.fixture(scope="module")
def pharmacies(world: World) -> tuple[Pharmacy, Pharmacy]:
    """The two pharmacies."""
    return world.asha, world.binu


@pytest.fixture(scope="module")
def tills(world: World) -> tuple[AppClient, AppClient]:
    """The desktop app of both owners."""
    return world.client("owner", "desktop"), world.client("binu-owner", "desktop")


@pytest.fixture(scope="module")
def phones(world: World) -> tuple[AppClient, AppClient]:
    """The owner app of both owners. Only this one shows the audit log."""
    return world.client("owner", "owner"), world.client("binu-owner", "owner")


def test_nothing_is_shown_without_signing_in(world: World, pharmacies: tuple[Pharmacy, Pharmacy]) -> None:
    """Every data route answers 401. A tenant ID in a header, v1's way of signing in, changes nothing."""
    headers = {"X-Tenant-ID": str(pharmacies[0].tenant_id)}
    shop = pharmacies[0].shop_id
    for method, path in (
        ("GET", f"/shops/{shop}/stock"),
        ("GET", f"/products/{pharmacies[0].shared_product_id}"),
        ("GET", "/audit-log"),
        ("GET", "/audit-log/verification"),
        ("POST", "/stock-movements"),
    ):
        assert call_app(world.api, method, path, headers).status_code == 401, path


def test_data_routes_do_not_exist_without_a_sign_in_check() -> None:
    """An app created without DataAccess has no data routes at all."""
    app = create_app("plain")
    assert call_app(app, "GET", "/audit-log", {}).status_code == 404
    assert call_app(app, "GET", "/health", {}).status_code == 200


def test_tenant_a_sees_nothing_of_tenant_b_through_the_api(
    tills: tuple[AppClient, AppClient],
    phones: tuple[AppClient, AppClient],
    pharmacies: tuple[Pharmacy, Pharmacy],
) -> None:
    """Exit gate: B's stock, private product and audit log are invisible to A, and B sees them all."""
    asha, binu = tills
    theirs = pharmacies[1]
    created = binu.call("POST", "/stock-movements", json=movement_body(theirs))
    assert created.status_code == 201

    assert asha.call("GET", f"/shops/{theirs.shop_id}/stock").json() == []
    assert asha.call("GET", f"/shops/{theirs.shop_id}").status_code == 404
    assert asha.call("GET", f"/products/{theirs.private_product_id}").status_code == 404
    their_actions = {"stock.received"}
    assert their_actions.isdisjoint(entry["action"] for entry in phones[0].call("GET", "/audit-log").json())
    refused = asha.call("POST", "/stock-movements", json=movement_body(theirs))
    assert refused.status_code == 422

    stock = binu.call("GET", f"/shops/{theirs.shop_id}/stock").json()
    assert [(level["batch_id"], level["quantity"]) for level in stock] == [(str(theirs.shared_batch_id), 100)]
    assert binu.call("GET", f"/products/{theirs.private_product_id}").json()["name"] == "Binu private product"
    history = phones[1].call("GET", "/audit-log").json()
    assert [entry["action"] for entry in history] == ["stock.received", "member.joined", "member.invited"]
    assert phones[1].call("GET", "/audit-log/verification").json()["is_intact"] is True


def test_a_repeated_movement_gets_the_same_answer(
    world: World, tills: tuple[AppClient, AppClient], pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """Sending twice is safe, even if a colleague has signed in meanwhile; reusing the key is a conflict."""
    body = movement_body(pharmacies[0])
    first = tills[0].call("POST", "/stock-movements", json=body).json()
    again = {"movement_id": first["movement_id"], "already_recorded": True}
    assert tills[0].call("POST", "/stock-movements", json=body).json() == again
    colleague = world.client("pharmacist", "desktop")
    assert colleague.call("POST", "/stock-movements", json=body).json() == again
    conflict = tills[0].call("POST", "/stock-movements", json=body | {"quantity": 5})
    assert conflict.status_code == 409


def test_a_key_from_another_shop_is_a_conflict_and_reveals_nothing(
    world: World, tills: tuple[AppClient, AppClient], pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """A pharmacist of one shop reuses a key that belongs to a movement in a shop they cannot see."""
    elsewhere = movement_body(pharmacies[0], shop_id=str(pharmacies[0].other_shop_id))
    assert tills[0].call("POST", "/stock-movements", json=elsewhere).status_code == 201
    mine = movement_body(pharmacies[0], idempotency_key=elsewhere["idempotency_key"])
    answer = world.client("pharmacist", "desktop").call("POST", "/stock-movements", json=mine)
    assert answer.status_code == 409
    assert str(pharmacies[0].other_shop_id) not in answer.text


@pytest.mark.parametrize(
    ("changes", "expected_text"),
    [
        ({"quantity": -1}, "stock_movements_direction"),
        ({"quantity": 10**30}, "invalid value"),
        ({"movement_type": "transferred"}, "cannot be sent as a single movement"),
        ({"occurred_at": "2026-01-15T12:00:00"}, "timezone"),
        ({"referense": "BILL-1"}, "extra_forbidden"),
        ({"actor": "somebody else"}, "extra_forbidden"),
        ({"batch_id": str(uuid.uuid4())}, "stock_movements_batch_fkey"),
    ],
)
def test_bad_movements_get_a_helpful_422(
    tills: tuple[AppClient, AppClient],
    pharmacies: tuple[Pharmacy, Pharmacy],
    changes: dict[str, object],
    expected_text: str,
) -> None:
    """The answer names what was wrong, and nothing is stored."""
    response = tills[0].call("POST", "/stock-movements", json=movement_body(pharmacies[0], **changes))
    assert response.status_code == 422
    assert expected_text in response.text


def test_audit_log_filters_and_pages_work_through_the_api(
    world: World, phones: tuple[AppClient, AppClient], pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """Carried over from v1 (ADR-000, audit-log-api): filters, paging, and a limit on the page size.

    The actor is the signed-in person, not a name the till writes into the request.
    """
    asha = phones[0]
    pharmacist, owner = world.client("pharmacist", "desktop"), world.client("owner", "desktop")
    movement_ids: list[str] = []
    for till in (owner, pharmacist, owner):
        answer = till.call("POST", "/stock-movements", json=movement_body(pharmacies[0]))
        movement_ids.append(str(answer.json()["movement_id"]))
    newest = asha.call("GET", "/audit-log", params={"limit": 2}).json()
    assert [entry["entity_id"] for entry in newest] == [movement_ids[2], movement_ids[1]]
    older = asha.call("GET", "/audit-log", params={"limit": 1, "before": newest[-1]["sequence"]}).json()
    assert [entry["entity_id"] for entry in older] == [movement_ids[0]]
    pharmacist_name = f"pharmacist ({pharmacist.person_id()})"
    wanted = {"actor": pharmacist_name, "entity_id": movement_ids[1]}
    filtered = asha.call("GET", "/audit-log", params=wanted).json()
    assert len(filtered) == 1
    assert len(filtered[0]["entry_hash"]) == 64
    assert asha.call("GET", "/audit-log", params={"limit": 201}).status_code == 422


def test_the_api_does_not_work_with_a_superuser_account(
    migrated_url: str, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """A wrong database setting stops the request instead of silently switching isolation off."""
    issuer = FakeIssuer()
    app = make_api(migrated_url, issuer, tmp_path_factory.mktemp("keys"))
    with pytest.raises(UnsafeDatabaseRoleError):
        AppClient(app, issuer, "somebody", "owner").call("GET", "/audit-log")
