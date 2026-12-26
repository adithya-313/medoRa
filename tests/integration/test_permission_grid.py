"""Exit gate: every role calls every endpoint in every app, and the answers match the agreed matrix exactly.

The expected answers come from tests/support/permission_matrix.py, which is written by hand. The list of endpoints is
compared with the application's own list, so a new route without a line here makes the test fail.
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from cloud.database.connection import (
    ActingAs,
    Connection,
    connect_as_app,
    person_transaction,
    tenant_transaction,
)
from cloud.identity.access import Allow, only_signed_in
from cloud.identity.offline_pass import rotate_key
from cloud.identity.rules import Permission, refusal_reason
from tests.support.permission_matrix import (
    ACTIONS,
    APPS,
    CELLS,
    ROLES,
    STAFF_ROLES,
    is_allowed,
    works_in_database,
)
from tests.support.pharmacy_world import World, make_world, movement_body
from tools.testing.identity import AppClient, call_app, list_endpoints

pytestmark = pytest.mark.integration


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


@pytest.fixture(scope="module")
def world(migrated_url: str, app_url: str, tmp_path_factory: pytest.TempPathFactory) -> World:
    """Two pharmacies with everybody hired, and a key for offline passes."""
    folder: Path = tmp_path_factory.mktemp("offline-keys")
    rotate_key(folder, datetime.now(UTC), timedelta(hours=12))
    return make_world(migrated_url, app_url, folder)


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


def test_the_list_of_calls_is_complete(world: World) -> None:
    """Every endpoint of the application is in the grid, and every action of the matrix is used by one."""
    assert {(call.method, call.route) for call in CALLS} | PUBLIC_ROUTES == set(list_endpoints(world.api))
    assert {call.action for call in CALLS if call.action} == set(ACTIONS)


def test_every_route_declares_the_action_the_grid_expects(world: World) -> None:
    """No endpoint can forget its check: each one names its actions, or is one of the few personal ones."""
    routes = list_endpoints(world.api)
    assert len(routes) > 20
    for key, route in routes.items():
        if key in PUBLIC_ROUTES:
            continue
        guards = [dependency.call for dependency in route.dependant.dependencies]
        expected = {call.action for call in CALLS if (call.method, call.route) == key}
        if expected == {None}:
            assert only_signed_in in guards, key
        else:
            declared = [set(guard.actions) for guard in guards if isinstance(guard, Allow)]
            assert declared == [expected], key


def test_the_database_holds_exactly_the_agreed_matrix(migrated_url: str) -> None:
    """The matrix in the database and the one written by hand are the same, cell by cell."""
    letters = {"desktop": "D", "owner": "O", "admin": "A"}
    stored: dict[tuple[str, str], str] = {}
    with psycopg.connect(migrated_url) as admin:
        for role, action, apps, needs_consent in admin.execute(
            "SELECT role, action, apps, needs_consent FROM role_permissions"
        ):
            cell = "".join(letters[app] for app in ("desktop", "owner", "admin") if app in apps)
            stored[(role, action)] = cell + ("!" if needs_consent else "")
        second_factor = admin.execute("SELECT role FROM roles WHERE needs_second_factor").fetchall()
    assert stored == {key: cell for key, cell in CELLS.items() if cell != "-"}
    assert {row[0] for row in second_factor} == {"owner", "sentinel_admin", "sentinel_support"}


@pytest.mark.parametrize("app", APPS)
@pytest.mark.parametrize("role", ROLES)
def test_every_role_gets_exactly_what_the_matrix_says(world: World, role: str, app: str) -> None:
    """One role in one app calls every endpoint."""
    client = world.client(role, app)
    wrong: list[str] = []
    for call in CALLS:
        may = call.action is None or is_allowed(role, call.action, app)
        expected = call.expected if may else 403
        status = make_call(world, client, call)
        if status != expected:
            wrong.append(f"{call.method} {call.route} ({call.action}): {status}, expected {expected}")
    assert wrong == []


@pytest.mark.parametrize("role", ["sentinel_admin", "sentinel_support"])
def test_with_consent_staff_get_exactly_the_consent_cells(world: World, role: str) -> None:
    """The same grid while an owner has opened the shop: only the cells marked with ! change."""
    client = world.client(role, "admin")
    client.extra_headers = {"X-Medora-Consent": world.open_support_access(role, "owner", world.asha)}
    for call in CALLS:
        may = call.action is None or is_allowed(role, call.action, "admin", has_consent=True)
        assert make_call(world, client, call) == (call.expected if may else 403), call


@pytest.mark.parametrize("call", CALLS, ids=lambda call: f"{call.method} {call.route} {call.action}")
def test_nobody_gets_in_without_signing_in(world: World, call: Call) -> None:
    """Without a token every endpoint answers 401. v1's tenant header changes nothing."""
    path = call.route.format(
        shop_id=world.asha.shop_id,
        product_id=uuid.uuid4(),
        membership_id=uuid.uuid4(),
        request_id=uuid.uuid4(),
    )
    headers = {"X-Tenant-ID": str(world.asha.tenant_id)}
    assert call_app(world.api, call.method, path, headers).status_code == 401


# For every action: a statement that touches exactly the data behind it. A question ends in a number of rows seen.
SQL_FOR_ACTION = {
    "shop.read": "SELECT count(*) FROM shops",
    "product.read": "SELECT count(*) FROM products",
    "stock.read": "SELECT count(*) FROM stock_movements",
    "audit.read": "SELECT count(*) FROM audit_log",
    "member.read": "SELECT count(*) FROM memberships WHERE person_id <> current_person_id()",
    "duty.read": "SELECT count(*) FROM duty_shifts",
    "consent.decide": "SELECT count(*) FROM access_requests WHERE requested_by <> current_person_id()",
    "sale.record": "sold",
    "stock.receive": "received",
    "stock.adjust": "adjusted",
    "member.manage": "INSERT INTO invitations (tenant_id, role, code_hash, invited_by, expires_at) VALUES "
    "(current_tenant_id(), 'auditor', sha256(gen_random_uuid()::text::bytea), current_person_id(), now() + '1 day')",
    "duty.take": "INSERT INTO duty_shifts (tenant_id, shop_id, person_id, pharmacist_name, council_number) "
    "SELECT current_tenant_id(), %(shop)s, person_id, 'x', council_number FROM pharmacist_profiles "
    "WHERE person_id = current_person_id()",
    "access.request": "INSERT INTO access_requests (tenant_id, shop_id, requested_by, requester_name, reason, minutes) "
    "VALUES (current_tenant_id(), %(shop)s, current_person_id(), 'x', 'x', 5)",
    "aggregate.read": "SELECT 1 + count(*) FROM pharmacy_totals()",
}
INSERT_MOVEMENT = (
    "INSERT INTO stock_movements (tenant_id, shop_id, product_id, batch_id, movement_type, quantity, reason, actor, "
    "idempotency_key, occurred_at) VALUES (current_tenant_id(), %(shop)s, %(product)s, %(batch)s, %(kind)s, "
    "%(quantity)s, 'x', 'x', gen_random_uuid(), now())"
)


def database_allows(connection: Connection, world: World, action: str) -> bool:
    """Try the action with raw SQL in the running transaction, without the API's own check."""
    statement = SQL_FOR_ACTION[action]
    values: dict[str, object] = {
        "shop": world.asha.shop_id,
        "product": world.asha.shared_product_id,
        "batch": world.asha.shared_batch_id,
    }
    if statement in ("sold", "received", "adjusted"):
        values |= {"kind": statement, "quantity": -1 if statement == "sold" else 1}
        statement = INSERT_MOVEMENT
    try:
        with connection.transaction(force_rollback=True):
            cursor = connection.execute(statement, values)
            if statement.startswith("SELECT"):
                row = cursor.fetchone()
                return row is not None and row[0] > 0
            return cursor.rowcount == 1
    except psycopg.errors.InsufficientPrivilege:
        return False


@pytest.fixture(scope="module")
def filled_world(world: World) -> World:
    """The database test needs at least one row behind every action, or "sees nothing" would prove nothing."""
    world.client("pharmacist", "desktop").call("POST", "/stock-movements", json=movement_body(world.asha))
    pharmacist = world.client("pharmacist", "desktop")
    assert pharmacist.call("POST", f"/shops/{world.asha.shop_id}/duty").status_code == 201
    assert pharmacist.call("DELETE", f"/shops/{world.asha.shop_id}/duty").status_code == 200
    world.open_support_access("sentinel_admin", "owner", world.asha)
    return world


@pytest.fixture
def connection(app_url: str) -> Generator[Connection, None, None]:
    """A connection with the API's low-privilege login."""
    with connect_as_app(app_url) as opened:
        yield opened


@pytest.mark.parametrize("role", ROLES)
def test_the_database_enforces_the_same_matrix_without_the_api(
    filled_world: World, connection: Connection, role: str
) -> None:
    """Raw SQL in the name of each role: what the matrix forbids shows no rows and stores nothing."""
    world = filled_world
    app = "admin" if role in STAFF_ROLES else "desktop"
    person_id = world.client(role, app).person_id()
    shop_id = None if role in ("owner", "auditor") else world.asha.shop_id
    consents: list[uuid.UUID | None] = [None]
    if role in ("sentinel_admin", "sentinel_support"):
        consents.append(uuid.UUID(world.open_support_access(role, "owner", world.asha)))
    for consent_id in consents:
        acting_as = ActingAs(role, person_id, shop_id, consent_id)
        for action in SQL_FOR_ACTION:
            expected = works_in_database(role, action, has_consent=consent_id is not None)
            with tenant_transaction(connection, world.asha.tenant_id, acting_as=acting_as):
                allowed = database_allows(connection, world, action)
            assert allowed == expected, (role, action, consent_id)


def test_without_a_role_the_database_gives_nothing(filled_world: World, connection: Connection) -> None:
    """A route that forgets to say who is acting sees and changes nothing at all."""
    world = filled_world
    for action in SQL_FOR_ACTION:
        with tenant_transaction(connection, world.asha.tenant_id):
            assert database_allows(connection, world, action) is False, action
        with person_transaction(connection):
            assert database_allows(connection, world, action) is False, action


def test_the_rule_itself() -> None:
    """The decision without web and database: missing cell, wrong app, missing consent, allowed."""
    row = {"stock.read": Permission(frozenset({"admin"}), needs_consent=True)}
    assert refusal_reason(row, "sale.record", "admin", True) == "your role does not allow sale.record"
    assert refusal_reason(row, "stock.read", "owner", True) == "stock.read is not possible in the owner app"
    assert "owner's approval" in str(refusal_reason(row, "stock.read", "admin", False))
    assert refusal_reason(row, "stock.read", "admin", True) is None
