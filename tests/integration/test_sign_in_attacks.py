"""Exit gate: broken access control, foreign IDs, replayed and expired tokens all fail.

Every test first shows that the honest request works. Otherwise a refusal could have a completely different reason.
"""

from __future__ import annotations

import threading
import time
import uuid
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from cloud.identity.settings import RequestLimits
from tests.support.pharmacy_world import World, make_world, movement_body
from tools.testing.device_key import DeviceKey
from tools.testing.identity import API_URL, AppClient, FakeIssuer, call_app, make_api

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def world(migrated_url: str, app_url: str, tmp_path_factory: pytest.TempPathFactory) -> World:
    """Two pharmacies with people in every role."""
    return make_world(migrated_url, app_url, tmp_path_factory.mktemp("keys"))


@pytest.fixture
def victim(world: World) -> AppClient:
    """The owner app of the first pharmacy's owner; /members is something only owners see."""
    client = world.client("owner", "owner")
    assert client.call("GET", "/members").status_code == 200
    return client


def send(world: World, token: str, proof: str, method: str = "GET", path: str = "/members") -> Any:
    """Send a request with hand-made credentials."""
    return call_app(world.api, method, path, {"Authorization": f"DPoP {token}", "DPoP": proof})


def test_a_recorded_request_cannot_be_sent_again(world: World, victim: AppClient) -> None:
    """Replay: an exact copy of a request that has just worked is refused."""
    headers = victim.headers("GET", "/members")
    assert call_app(world.api, "GET", "/members", headers).status_code == 200
    copy = call_app(world.api, "GET", "/members", headers)
    assert copy.status_code == 401
    assert "already sent once" in copy.text
    assert 'error="invalid_dpop_proof"' in copy.headers["WWW-Authenticate"]


def test_of_many_copies_at_the_same_moment_only_one_works(world: World, victim: AppClient) -> None:
    """Replay as a race: ten copies start together. Checking first and storing later would let several through."""
    headers = victim.headers("GET", "/members")
    barrier = threading.Barrier(10)
    statuses: list[int] = []

    def attack() -> None:
        """Wait for the others, then send."""
        barrier.wait(timeout=10)
        statuses.append(call_app(world.api, "GET", "/members", headers).status_code)

    threads = [threading.Thread(target=attack) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses) == [200] + [401] * 9


def test_a_stolen_token_is_useless_on_another_device(world: World, victim: AppClient) -> None:
    """The thief has the token but not the device's key: as bearer token, without proof, or with an own key."""
    thief = DeviceKey()
    own_proof = thief.proof("GET", API_URL + "/members", victim.token)
    assert "another device" in send(world, victim.token, own_proof).text
    assert send(world, victim.token, own_proof).status_code == 401
    good_proof = victim.device.proof("GET", API_URL + "/members", victim.token)
    for headers in (
        {"Authorization": f"Bearer {victim.token}"},
        {"Authorization": f"Bearer {victim.token}", "DPoP": good_proof},
        {"Authorization": f"DPoP {victim.token}"},
        {"DPoP": good_proof},
        {"Authorization": "DPoP ", "DPoP": good_proof},
        [("Authorization", f"DPoP {victim.token}"), ("DPoP", good_proof), ("DPoP", own_proof)],
    ):
        assert call_app(world.api, "GET", "/members", headers).status_code == 401


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"htm": "POST"}, "another request"),
        ({"htu": API_URL + "/audit-log"}, "another request"),
        ({"htu": "https://evil.example/members"}, "another request"),
        ({"ath": "x"}, "another token"),
        ({"ath": None}, "signature or content"),
        ({"jti": None}, "signature or content"),
        ({"jti": ""}, "no usable ID"),
        ({"jti": "x" * 129}, "no usable ID"),
        ({"iat": 0}, "too old"),
        ({"iat": 9_999_999_999}, "from the future"),
        ({"iat": "now"}, "has no time"),
    ],
)
def test_a_proof_for_anything_else_is_refused(
    world: World, victim: AppClient, changes: dict[str, Any], reason: str
) -> None:
    """A correctly signed proof that belongs to another method, address, token or time."""
    proof = victim.device.proof("GET", API_URL + "/members", victim.token, **changes)
    answer = send(world, victim.token, proof)
    assert answer.status_code == 401
    assert reason in answer.text


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"exp": int(time.time()) - 3600}, "expired"),
        ({"exp": None}, "not valid"),
        ({"iss": "https://evil.example"}, "not valid"),
        ({"aud": "another-program"}, "not valid"),
        ({"azp": "another-app"}, "unknown app"),
        ({"cnf": None}, "not valid"),
        ({"cnf": {}}, "not tied to a device"),
        ({"cnf": "text"}, "not tied to a device"),
        ({"sub": None}, "not valid"),
    ],
)
def test_a_wrong_token_is_refused(world: World, changes: dict[str, Any], reason: str) -> None:
    """Tokens signed by the right provider that are expired or made for something else."""
    device = DeviceKey()
    token = world.issuer.token("owner", "owner", device, **changes)
    answer = send(world, token, device.proof("GET", API_URL + "/members", token))
    assert answer.status_code == 401
    assert reason in answer.text


def test_forged_signatures_are_refused(world: World) -> None:
    """A token somebody signed alone: with an own key, without a signature, or with the public key as a password."""
    device = DeviceKey()
    honest = world.issuer.token("owner", "owner", device)
    claims = jwt.decode(honest, options={"verify_signature": False})
    header = {"kid": world.issuer.current}
    own_key = ec.generate_private_key(ec.SECP256R1())
    forged = [
        jwt.encode(claims, own_key, "ES256", headers=header),
        jwt.encode(claims, own_key, "ES256", headers={"kid": "unknown"}),
        jwt.encode(claims, own_key, "ES256"),
        jwt.encode(claims, "", "none", headers=header),
        jwt.encode(claims, "a secret of at least thirty-two characters", "HS256", headers=header),
        honest[:-4] + ("AAAA" if honest[-4:] != "AAAA" else "BBBB"),
        "not-a-token",
    ]
    assert send(world, honest, device.proof("GET", API_URL + "/members", honest)).status_code == 200
    for token in forged:
        answer = send(world, token, device.proof("GET", API_URL + "/members", token))
        assert answer.status_code == 401, token


def test_a_replaced_signing_key_works_without_a_restart(world: World, victim: AppClient) -> None:
    """Key rotation at the provider: new tokens work at once and the old ones until they expire."""
    world.issuer.change_key()
    assert world.client("owner", "owner").call("GET", "/members").status_code == 200
    assert victim.call("GET", "/members").status_code == 200


@pytest.mark.parametrize("role", ["owner", "sentinel_admin", "sentinel_support"])
def test_a_password_alone_is_not_enough_for_powerful_roles(world: World, role: str) -> None:
    """Without a second factor the answer tells the app to ask for one. Other roles may use only a password."""
    app = "owner" if role == "owner" else "admin"
    path = "/members" if role == "owner" else "/totals"
    assert world.client(role, app).call("GET", path).status_code == 200
    weak = world.client(role, app, methods=("pwd",)).call("GET", path)
    assert weak.status_code == 401
    assert "insufficient_user_authentication" in weak.headers["WWW-Authenticate"]
    stock = f"/shops/{world.asha.shop_id}/stock"
    assert world.client("cashier", "desktop", methods=("pwd",)).call("GET", stock).status_code == 200


def test_foreign_ids_show_and_change_nothing(world: World, victim: AppClient) -> None:
    """IDOR: a signed-in owner uses the other pharmacy's real IDs in every address that takes one."""
    theirs = world.binu
    thief = world.client("binu-owner", "owner")
    their_member = thief.call("GET", "/members").json()[0]["membership_id"]
    asked = world.client("sentinel_admin", "admin").call(
        "POST",
        "/support/access-requests",
        json={
            "tenant_id": str(theirs.tenant_id),
            "shop_id": str(theirs.shop_id),
            "reason": "x",
            "minutes": 5,
        },
    )
    their_request = asked.json()["request_id"]
    assert victim.call("GET", f"/shops/{theirs.shop_id}").status_code == 404
    assert victim.call("GET", f"/shops/{theirs.shop_id}/stock").json() == []
    assert victim.call("GET", f"/shops/{theirs.shop_id}/duty").json() == {"on_duty": None}
    assert victim.call("GET", f"/products/{theirs.private_product_id}").status_code == 404
    assert victim.call("DELETE", f"/members/{their_member}").status_code == 404
    decision = f"/access-requests/{their_request}/decision"
    assert victim.call("POST", decision, json={"approve": True}).status_code == 404
    assert victim.call("DELETE", f"/access-requests/{their_request}").status_code == 404
    assert victim.call("GET", "/access-requests").json() == []
    invite = {"role": "cashier", "shop_id": str(theirs.shop_id)}
    assert victim.call("POST", "/invitations", json=invite).status_code == 422

    # Nothing of the second pharmacy has changed.
    assert [entry["membership_id"] for entry in thief.call("GET", "/members").json()] == [their_member]
    assert [entry["decision"] for entry in thief.call("GET", "/access-requests").json()] == [None]


def test_a_cashier_sees_only_the_own_shop(world: World) -> None:
    """IDOR inside one business: the sister shop's stock, details and duty are invisible, and selling there fails."""
    owner = world.client("owner", "desktop")
    sister = str(world.asha.other_shop_id)
    assert (
        owner.call("POST", "/stock-movements", json=movement_body(world.asha, shop_id=sister)).status_code
        == 201
    )
    assert len(owner.call("GET", f"/shops/{sister}/stock").json()) == 1
    cashier = world.client("cashier", "desktop")
    assert cashier.call("GET", f"/shops/{sister}/stock").json() == []
    assert cashier.call("GET", f"/shops/{sister}").status_code == 404
    sale = movement_body(world.asha, shop_id=sister, movement_type="sold", quantity=-1)
    assert cashier.call("POST", "/stock-movements", json=sale).status_code == 403


def test_a_header_can_only_choose_among_own_jobs(world: World) -> None:
    """Broken access control as in v1: naming somebody else's job in a header gives nothing."""
    own = world.client("cashier", "desktop")
    own_job = own.call("GET", "/me").json()["jobs"][0]["membership_id"]
    stock = f"/shops/{world.asha.shop_id}/stock"
    owners_job = world.client("owner", "owner").call("GET", "/me").json()["jobs"][0]["membership_id"]
    for wanted, status in ((own_job, 200), (owners_job, 403), (str(uuid.uuid4()), 403), ("text", 400)):
        own.extra_headers = {"X-Medora-Membership": wanted}
        assert own.call("GET", stock).status_code == status, wanted


def test_somebody_with_two_jobs_must_choose(world: World) -> None:
    """The API never guesses for which pharmacy a sale is meant."""
    jobs = [
        str(world.hire("two-jobs", "cashier", pharmacy, pharmacy.shop_id))
        for pharmacy in (world.asha, world.binu)
    ]
    client = world.client("two-jobs", "desktop")
    assert client.call("GET", f"/shops/{world.asha.shop_id}").status_code == 400
    for job, own, other in ((jobs[0], world.asha, world.binu), (jobs[1], world.binu, world.asha)):
        client.extra_headers = {"X-Medora-Membership": job}
        assert client.call("GET", f"/shops/{own.shop_id}").status_code == 200
        assert client.call("GET", f"/shops/{other.shop_id}").status_code == 404


def test_strange_text_is_refused_or_cleaned_without_a_crash(world: World) -> None:
    """A login without a usable name works; control characters in the profile are a clear 422."""
    device = DeviceKey()
    token = world.issuer.token("nameless", "desktop", device, name=" ", preferred_username=None)
    answer = send(world, token, device.proof("GET", API_URL + "/me", token), path="/me")
    assert answer.json()["name"] == "unnamed"
    client = world.client("nameless", "desktop")
    for text in ("a\x00b", "a\nb", " ", "x" * 101):
        body = {"council_number": text}
        assert client.call("PUT", "/me/pharmacist-profile", json=body).status_code == 422, text


def test_a_new_login_has_no_rights(world: World) -> None:
    """Anybody may create a login at the provider. Without a job it opens nothing, in none of the apps."""
    for app, path in (("desktop", "/offline-passes"), ("owner", "/members"), ("admin", "/totals")):
        stranger = world.client(f"stranger-{app}", app)
        method = "POST" if app == "desktop" else "GET"
        assert stranger.call(method, path).status_code == 403
        assert stranger.call("GET", "/me").json()["jobs"] == []


def test_the_first_requests_of_a_new_person_create_one_person(world: World) -> None:
    """An app sends several requests at once after the first login. They must all find the same person."""
    client = world.client("newcomer", "desktop")
    barrier = threading.Barrier(8)
    found: list[str] = []

    def ask() -> None:
        """Wait for the others, then ask who I am."""
        barrier.wait(timeout=10)
        found.append(client.call("GET", "/me").json()["person_id"])

    threads = [threading.Thread(target=ask) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(found) == 8
    assert len(set(found)) == 1


def test_one_person_cannot_flood_the_api(world: World, app_url: str, tmp_path_factory: Any) -> None:
    """After the allowed number of requests the answer is 429, and other people are not affected."""
    issuer = FakeIssuer()
    limits = RequestLimits(requests_per_address=1000, requests_per_person=3)
    api = make_api(app_url, issuer, tmp_path_factory.mktemp("keys"), limits)
    loud = AppClient(api, issuer, "loud", "desktop")
    statuses = [loud.call("GET", "/me").status_code for _ in range(5)]
    assert statuses == [200, 200, 200, 429, 429]
    assert 1 <= int(loud.call("GET", "/me").headers["Retry-After"]) <= 60
    assert AppClient(api, issuer, "quiet", "desktop").call("GET", "/me").status_code == 200
