"""The offline pass as the API issues it, and that it opens nothing online."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import jwt
import pytest

from cloud.identity.offline_pass import AUDIENCE, PASS_TYPE, rotate_key
from tests.support.permission_matrix import ACTIONS, is_allowed
from tests.support.pharmacy_world import World, make_world
from tools.testing.identity import API_URL, call_app

pytestmark = pytest.mark.integration
LIFETIME = timedelta(hours=12)


@pytest.fixture(scope="module")
def key_folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder with one signing key."""
    folder: Path = tmp_path_factory.mktemp("keys")
    rotate_key(folder, datetime.now(UTC), LIFETIME)
    return folder


@pytest.fixture(scope="module")
def world(migrated_url: str, app_url: str, key_folder: Path) -> World:
    """Two pharmacies with people in every role."""
    return make_world(migrated_url, app_url, key_folder)


def read_pass(answer: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Check the signature with the keys in the same answer; return header and content."""
    header = jwt.get_unverified_header(answer["offline_pass"])
    key = next(jwt.PyJWK(entry) for entry in answer["keys"]["keys"] if entry["kid"] == header["kid"])
    content = jwt.decode(answer["offline_pass"], key, algorithms=["ES256"], audience=AUDIENCE, issuer=API_URL)
    return header, content


@pytest.mark.parametrize("role", ["owner", "pharmacist", "cashier"])
def test_the_pass_says_who_where_what_and_how_long(world: World, role: str) -> None:
    """The pass has the format of the golden file that the desktop's tests use, and never more rights than the matrix."""
    client = world.client(role, "desktop")
    header, content = read_pass(client.call("POST", "/offline-passes").json())
    golden = json.loads(Path("tests/fixtures/offline_pass_golden.json").read_text(encoding="utf-8"))
    assert header["typ"] == PASS_TYPE
    assert set(content) == set(golden["content"])
    assert content["sub"] == str(client.person_id())
    assert content["cnf"] == {"jkt": client.device.thumbprint}
    assert content["shop_id"] == (None if role == "owner" else str(world.asha.shop_id))
    assert content["exp"] - content["iat"] == 12 * 3600
    # Without internet: look things up and sell. Nothing that changes people, corrects stock or reads the audit log.
    selling = ["duty.read", "product.read", "sale.record", "stock.read"]
    # Approving prescription medicines too, but only for a pharmacist. The counter asks the pass for it, also while there is internet.
    approving = ["sale.approve"] if role == "pharmacist" else []
    assert content["actions"] == sorted(selling + approving)
    assert all(is_allowed(role, action, "desktop") for action in content["actions"])
    assert set(content["actions"]) < set(ACTIONS)


def test_the_pass_names_the_pharmacist_on_duty(world: World) -> None:
    """So that the counter knows offline who is responsible for controlled drugs."""
    pharmacist, cashier = world.client("pharmacist", "desktop"), world.client("cashier", "desktop")
    assert read_pass(cashier.call("POST", "/offline-passes").json())[1]["on_duty"] is None
    shift = pharmacist.call("POST", f"/shops/{world.asha.shop_id}/duty").json()
    on_duty = read_pass(cashier.call("POST", "/offline-passes").json())[1]["on_duty"]
    golden = json.loads(Path("tests/fixtures/offline_pass_golden.json").read_text(encoding="utf-8"))
    assert set(on_duty) == set(golden["content"]["on_duty"])
    assert on_duty["council_number"] == shift["council_number"]
    assert on_duty["until"] == int(datetime.fromisoformat(shift["ends_at"]).timestamp())


def test_the_pass_is_no_login(world: World) -> None:
    """Sending the pass to the API instead of an access token is refused."""
    client = world.client("owner", "desktop")
    offline_pass = client.call("POST", "/offline-passes").json()["offline_pass"]
    proof = client.device.proof("GET", f"{API_URL}/me", offline_pass)
    headers = {"Authorization": f"DPoP {offline_pass}", "DPoP": proof}
    assert call_app(world.api, "GET", "/me", headers).status_code == 401


def test_a_new_key_is_used_at_once_and_old_passes_stay_valid(world: World, key_folder: Path) -> None:
    """Rotation without a restart: the next pass has the new key, and its answer still contains the old public key."""
    client = world.client("cashier", "desktop")
    old_answer = client.call("POST", "/offline-passes").json()
    # One second later, because the file names carry the time in seconds.
    new_id, deleted = rotate_key(key_folder, datetime.now(UTC) + timedelta(seconds=1), LIFETIME)
    new_answer = client.call("POST", "/offline-passes").json()
    assert deleted == []
    assert jwt.get_unverified_header(new_answer["offline_pass"])["kid"] == new_id
    old_id = jwt.get_unverified_header(old_answer["offline_pass"])["kid"]
    assert {entry["kid"] for entry in new_answer["keys"]["keys"]} >= {old_id, new_id}
