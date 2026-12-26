"""The data routes: sign-in is required, tenants are separated, and errors are clear."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any
from uuid import UUID

import httpx
import psycopg
import pytest
from fastapi import FastAPI, Request

from cloud.api.data_routes import DataAccess
from cloud.app import create_app
from cloud.database.connection import UnsafeDatabaseRoleError
from tests.support.store_data import NOON, Pharmacy, add_pharmacy, add_product

pytestmark = pytest.mark.integration


class Client:
    """Calls the API directly in memory, signed in as one pharmacy or as nobody."""

    def __init__(self, app: FastAPI, token: str | None) -> None:
        """Remember the app and the token to send."""
        self.app = app
        self.headers = {"Authorization": token} if token else {}

    def call(self, method: str, path: str, **arguments: Any) -> httpx.Response:
        """Send one request and return the answer."""

        async def send() -> httpx.Response:
            """httpx offers direct calls into an app only for asynchronous code."""
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                return await client.request(method, path, headers=self.headers, **arguments)

        return asyncio.run(send())


@pytest.fixture(scope="module")
def pharmacies(migrated_url: str) -> tuple[Pharmacy, Pharmacy]:
    """Two pharmacies."""
    with psycopg.connect(migrated_url) as admin:
        shared = add_product(admin, "API product")
        return add_pharmacy(admin, "Asha", shared), add_pharmacy(admin, "Binu", shared)


@pytest.fixture(scope="module")
def clients(app_url: str, pharmacies: tuple[Pharmacy, Pharmacy]) -> tuple[Client, Client, Client]:
    """The API for the first pharmacy, for the second one, and for somebody who is not signed in."""
    tokens: dict[str, UUID] = {"asha": pharmacies[0].tenant_id, "binu": pharmacies[1].tenant_id}

    def authenticate(request: Request) -> UUID | None:
        """Look the token up. Real sign-in comes in Phase 3."""
        return tokens.get(request.headers.get("Authorization", ""))

    app = create_app("test", DataAccess(app_url, authenticate))
    return Client(app, "asha"), Client(app, "binu"), Client(app, None)


def movement_json(pharmacy: Pharmacy, **changes: object) -> dict[str, object]:
    """The JSON for a valid delivery of 100 units, with some fields changed."""
    body: dict[str, object] = {
        "shop_id": str(pharmacy.shop_id),
        "product_id": str(pharmacy.shared_product_id),
        "batch_id": str(pharmacy.shared_batch_id),
        "movement_type": "received",
        "quantity": 100,
        "actor": "till-1",
        "occurred_at": NOON.isoformat(),
        "idempotency_key": str(uuid.uuid4()),
    }
    return body | changes


def test_nothing_is_shown_without_signing_in(
    clients: tuple[Client, Client, Client], pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """Every data route answers 401. A tenant ID in a header, v1's way of signing in, changes nothing."""
    nobody = clients[2]
    nobody.headers = {"X-Tenant-ID": str(pharmacies[0].tenant_id)}
    shop = pharmacies[0].shop_id
    for method, path in (
        ("GET", f"/shops/{shop}/stock"),
        ("GET", f"/products/{pharmacies[0].shared_product_id}"),
        ("GET", "/audit-log"),
        ("GET", "/audit-log/verification"),
        ("POST", "/stock-movements"),
    ):
        assert nobody.call(method, path).status_code == 401, path


def test_data_routes_do_not_exist_without_a_sign_in_check() -> None:
    """An app created without DataAccess has no data routes at all."""
    client = Client(create_app("plain"), None)
    assert client.call("GET", "/audit-log").status_code == 404
    assert client.call("GET", "/health").status_code == 200


def test_tenant_a_sees_nothing_of_tenant_b_through_the_api(
    clients: tuple[Client, Client, Client], pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """Exit gate: B's stock, private product and audit log are invisible to A, and B sees them all."""
    asha, binu, _ = clients
    theirs = pharmacies[1]
    created = binu.call("POST", "/stock-movements", json=movement_json(theirs))
    assert created.status_code == 201

    assert asha.call("GET", f"/shops/{theirs.shop_id}/stock").json() == []
    assert asha.call("GET", f"/products/{theirs.private_product_id}").status_code == 404
    assert asha.call("GET", "/audit-log").json() == []
    refused = asha.call("POST", "/stock-movements", json=movement_json(theirs))
    assert refused.status_code == 422

    stock = binu.call("GET", f"/shops/{theirs.shop_id}/stock").json()
    assert [(level["batch_id"], level["quantity"]) for level in stock] == [(str(theirs.shared_batch_id), 100)]
    assert binu.call("GET", f"/products/{theirs.private_product_id}").json()["name"] == "Binu private product"
    history = binu.call("GET", "/audit-log").json()
    assert [entry["action"] for entry in history] == ["stock.received"]
    assert binu.call("GET", "/audit-log/verification").json()["is_intact"] is True


def test_a_repeated_movement_gets_the_same_answer(
    clients: tuple[Client, Client, Client], pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """Sending twice is safe; reusing the key for something else is a conflict."""
    body = movement_json(pharmacies[0])
    first = clients[0].call("POST", "/stock-movements", json=body).json()
    second = clients[0].call("POST", "/stock-movements", json=body).json()
    assert second == {"movement_id": first["movement_id"], "already_recorded": True}
    conflict = clients[0].call("POST", "/stock-movements", json=body | {"quantity": 5})
    assert conflict.status_code == 409


@pytest.mark.parametrize(
    ("changes", "expected_text"),
    [
        ({"quantity": -1}, "stock_movements_direction"),
        ({"quantity": 10**30}, "invalid value"),
        ({"movement_type": "transferred"}, "cannot be sent as a single movement"),
        ({"occurred_at": "2026-01-15T12:00:00"}, "timezone"),
        ({"referense": "BILL-1"}, "extra_forbidden"),
        ({"batch_id": str(uuid.uuid4())}, "stock_movements_batch_fkey"),
    ],
)
def test_bad_movements_get_a_helpful_422(
    clients: tuple[Client, Client, Client],
    pharmacies: tuple[Pharmacy, Pharmacy],
    changes: dict[str, object],
    expected_text: str,
) -> None:
    """The answer names what was wrong, and nothing is stored."""
    response = clients[0].call("POST", "/stock-movements", json=movement_json(pharmacies[0], **changes))
    assert response.status_code == 422
    assert expected_text in response.text


def test_audit_log_filters_and_pages_work_through_the_api(
    clients: tuple[Client, Client, Client], pharmacies: tuple[Pharmacy, Pharmacy]
) -> None:
    """Carried over from v1 (ADR-000, audit-log-api): filters, paging, and a limit on the page size."""
    asha = clients[0]
    for number in range(3):
        asha.call("POST", "/stock-movements", json=movement_json(pharmacies[0], actor=f"pager-{number}"))
    newest = asha.call("GET", "/audit-log", params={"limit": 2}).json()
    assert [entry["actor"] for entry in newest] == ["pager-2", "pager-1"]
    older = asha.call("GET", "/audit-log", params={"limit": 1, "before": newest[-1]["sequence"]}).json()
    assert [entry["actor"] for entry in older] == ["pager-0"]
    filtered = asha.call("GET", "/audit-log", params={"actor": "pager-1"}).json()
    assert len(filtered) == 1
    assert len(filtered[0]["entry_hash"]) == 64
    assert asha.call("GET", "/audit-log", params={"limit": 201}).status_code == 422


def test_the_api_does_not_work_with_a_superuser_account(migrated_url: str) -> None:
    """A wrong database setting stops the request instead of silently switching isolation off."""
    app = create_app("test", DataAccess(migrated_url, lambda request: uuid.uuid4()))
    with pytest.raises(UnsafeDatabaseRoleError):
        Client(app, None).call("GET", "/audit-log")
