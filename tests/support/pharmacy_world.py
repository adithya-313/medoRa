"""Two pharmacies with people in every role, made through the real invitation and sign-in steps."""

from __future__ import annotations

import dataclasses
import uuid
from pathlib import Path
from uuid import UUID

import psycopg
from fastapi import FastAPI

from cloud.database.connection import tenant_transaction
from cloud.identity.members import invite
from cloud.identity.provision import set_staff_role
from tests.support.master_world import load_rules_into
from tests.support.permission_matrix import ROLES, STAFF_ROLES
from tests.support.store_data import NOON, Pharmacy, add_pharmacy, add_product
from tools.testing.identity import AppClient, FakeIssuer, make_api


@dataclasses.dataclass
class World:
    """Everything a test needs.

    Attributes:
        api: The API.
        issuer: Signs the tokens.
        admin_url: The database as administrator.
        asha: First pharmacy.
        binu: Second pharmacy.
        controlled_product_id: A shared Schedule H1 product.
        customer_id, bill_id: Only filled by tests that need a customer and a bill of the first pharmacy.
    """

    api: FastAPI
    issuer: FakeIssuer
    admin_url: str
    asha: Pharmacy
    binu: Pharmacy
    controlled_product_id: UUID
    customer_id: str | None = None
    bill_id: str | None = None
    hold_id: int | None = None

    def client(self, subject: str, app: str, methods: tuple[str, ...] = ("pwd", "otp")) -> AppClient:
        """Sign somebody in on a new device."""
        return AppClient(self.api, self.issuer, subject, app, methods)

    def hire(self, subject: str, role: str, pharmacy: Pharmacy, shop_id: UUID | None = None) -> UUID:
        """Give a person a job through an invitation and return the membership ID."""
        with (
            psycopg.connect(self.admin_url, autocommit=True) as admin,
            tenant_transaction(admin, pharmacy.tenant_id),
        ):
            code = invite(admin, pharmacy.tenant_id, role, shop_id, None, "test")
        answer = self.client(subject, "desktop").call("POST", "/invitations/acceptance", json={"code": code})
        assert answer.status_code == 201, answer.text
        return UUID(answer.json()["membership_id"])

    def hire_staff(self, subject: str, role: str) -> None:
        """Give a person a role at medoRa itself."""
        person_id = self.client(subject, "admin").person_id()
        with psycopg.connect(self.admin_url, autocommit=True) as admin:
            set_staff_role(admin, person_id, role)

    def open_support_access(self, staff: str, owner: str, pharmacy: Pharmacy, minutes: int = 30) -> str:
        """Let staff ask and the owner approve. Returns the request ID."""
        body = {
            "tenant_id": str(pharmacy.tenant_id),
            "shop_id": str(pharmacy.shop_id),
            "reason": "printer shows wrong stock",
            "minutes": minutes,
        }
        asked = self.client(staff, "admin").call("POST", "/support/access-requests", json=body)
        assert asked.status_code == 201, asked.text
        request_id: str = asked.json()["request_id"]
        path = f"/access-requests/{request_id}/decision"
        decided = self.client(owner, "owner").call("POST", path, json={"approve": True})
        assert decided.status_code == 200, decided.text
        return request_id


def movement_body(pharmacy: Pharmacy, **changes: object) -> dict[str, object]:
    """The JSON for a valid delivery of 100 units, with some fields changed."""
    body: dict[str, object] = {
        "shop_id": str(pharmacy.shop_id),
        "product_id": str(pharmacy.shared_product_id),
        "batch_id": str(pharmacy.shared_batch_id),
        "movement_type": "received",
        "quantity": 100,
        "occurred_at": NOON.isoformat(),
        "idempotency_key": str(uuid.uuid4()),
    }
    return body | changes


def make_world(admin_url: str, app_url: str, key_folder: Path) -> World:
    """Build both pharmacies. In the first one, a person named like the role works in every role."""
    issuer = FakeIssuer()
    api = make_api(app_url, issuer, key_folder)
    load_rules_into(admin_url)
    with psycopg.connect(admin_url) as admin:
        shared = add_product(admin, f"Shared {uuid.uuid4()}")
        controlled = add_product(
            admin, f"Cefixime {uuid.uuid4()}", product_type="rx", regulatory_class="schedule_h1"
        )
        asha, binu = add_pharmacy(admin, "Asha", shared), add_pharmacy(admin, "Binu", shared)
    world = World(api, issuer, admin_url, asha, binu, controlled)
    for role in ROLES:
        if role in STAFF_ROLES:
            world.hire_staff(role, role)
        else:
            needs_shop = role in ("pharmacist", "cashier")
            world.hire(role, role, asha, asha.shop_id if needs_shop else None)
    world.hire("binu-owner", "owner", binu)
    profile = {"council_number": f"KL-{uuid.uuid4().hex[:8]}"}
    saved = world.client("pharmacist", "desktop").call("PUT", "/me/pharmacist-profile", json=profile)
    assert saved.status_code == 200, saved.text
    return world


def add_batch(world: World, pharmacy: Pharmacy, product_id: UUID) -> UUID:
    """Give a pharmacy a batch of another product and return its ID."""
    with psycopg.connect(world.admin_url) as admin:
        row = admin.execute(
            "INSERT INTO batches (tenant_id, product_id, batch_number, supplier_id, purchase_price_paise, mrp_paise) "
            "VALUES (%s, %s, %s, %s, 1000, 1500) RETURNING batch_id",
            (pharmacy.tenant_id, product_id, uuid.uuid4().hex, pharmacy.supplier_id),
        ).fetchone()
        assert row is not None
        return UUID(str(row[0]))
