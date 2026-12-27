"""Joining and leaving, the pharmacist who moves to another shop, and who is responsible for controlled drugs."""

from __future__ import annotations

import threading
import uuid
from datetime import UTC, datetime, timedelta
from uuid import UUID

import psycopg
import pytest

from cloud.database.connection import ActingAs, connect_as_app, tenant_transaction
from tests.support.pharmacy_world import World, add_batch, make_world, movement_body
from tests.support.store_data import Pharmacy
from tools.testing.identity import AppClient
from tools.testing.postgres import fetch_value

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def world(migrated_url: str, app_url: str, tmp_path_factory: pytest.TempPathFactory) -> World:
    """Two pharmacies with people in every role."""
    return make_world(migrated_url, app_url, tmp_path_factory.mktemp("keys"))


def new_pharmacist(world: World, name: str, council_number: str, pharmacy: Pharmacy) -> tuple[AppClient, str]:
    """Hire a pharmacist with a profile. Returns the desktop app and the membership ID."""
    job = str(world.hire(name, "pharmacist", pharmacy, pharmacy.shop_id))
    client = world.client(name, "desktop")
    saved = client.call("PUT", "/me/pharmacist-profile", json={"council_number": council_number})
    assert saved.status_code == 200
    return client, job


def council_numbers(owner: AppClient) -> dict[str, str | None]:
    """What an owner sees about the staff: name and council number."""
    return {entry["name"]: entry["council_number"] for entry in owner.call("GET", "/members").json()}


def test_a_pharmacist_moves_and_no_shop_learns_about_the_other(world: World) -> None:
    """Exit gate: the profile survives the move, and neither shop sees anything of the other one."""
    asha, binu = world.client("owner", "owner"), world.client("binu-owner", "owner")
    beena, first_job = new_pharmacist(world, "beena", "KL-MOVE-1", world.asha)
    assert beena.call("POST", f"/shops/{world.asha.shop_id}/duty").status_code == 201
    assert council_numbers(asha)["beena"] == "KL-MOVE-1"
    assert "beena" not in council_numbers(binu)
    before = beena.call("GET", "/me").json()

    assert asha.call("DELETE", f"/members/{first_job}").status_code == 200
    # Works at once, although the token itself would be valid for minutes.
    assert beena.call("GET", f"/shops/{world.asha.shop_id}/stock").status_code == 403
    second_job = str(world.hire("beena", "pharmacist", world.binu, world.binu.shop_id))

    after = beena.call("GET", "/me").json()
    assert after["person_id"] == before["person_id"]
    assert after["pharmacist_profile"] == {"council_number": "KL-MOVE-1", "hpr_id": None}
    assert [job["membership_id"] for job in after["jobs"]] == [second_job]

    # The new shop sees the profile and nothing about the old job.
    assert council_numbers(binu)["beena"] == "KL-MOVE-1"
    everything_binu_sees = binu.call("GET", "/members").text + binu.call("GET", "/audit-log").text
    for secret in (first_job, str(world.asha.tenant_id), str(world.asha.shop_id)):
        assert secret not in everything_binu_sees
    assert beena.call("GET", f"/shops/{world.binu.shop_id}").status_code == 200
    assert beena.call("GET", f"/shops/{world.asha.shop_id}").status_code == 404

    # The old shop sees neither the new job nor later changes of the profile, but keeps its own register.
    changed = {"council_number": "KL-MOVE-2", "hpr_id": "HPR-1"}
    assert beena.call("PUT", "/me/pharmacist-profile", json=changed).status_code == 200
    assert "beena" not in council_numbers(asha)
    everything_asha_sees = asha.call("GET", "/members").text + asha.call("GET", "/audit-log").text
    for secret in (second_job, "KL-MOVE-2", "HPR-1", str(world.binu.tenant_id)):
        assert secret not in everything_asha_sees
    with psycopg.connect(world.admin_url) as admin:
        shift = admin.execute(
            "SELECT council_number, ended_at IS NOT NULL FROM duty_shifts WHERE pharmacist_name = 'beena'"
        ).fetchall()
    # Leaving also ended the open shift.
    assert shift == [("KL-MOVE-1", True)]


def test_a_former_shop_cannot_read_the_person_even_with_raw_sql(world: World, app_url: str) -> None:
    """The staff list leaves out ended jobs. The database must also hide the person's row and profile by itself."""
    owner = ActingAs("owner", world.client("owner", "owner").person_id())
    _, job = new_pharmacist(world, "leaver", "KL-LEAVE-1", world.asha)
    questions = (
        "SELECT count(*) FROM people WHERE display_name = 'leaver'",
        "SELECT count(*) FROM pharmacist_profiles WHERE council_number = 'KL-LEAVE-1'",
    )
    for is_visible in (True, False):
        with connect_as_app(app_url) as app, tenant_transaction(app, world.asha.tenant_id, acting_as=owner):
            assert [fetch_value(app, question) for question in questions] == [int(is_visible)] * 2
        world.client("owner", "owner").call("DELETE", f"/members/{job}")


def test_an_invitation_works_once_and_only_in_time(world: World) -> None:
    """Used, too old, changed and invented codes all give the same answer."""
    owner = world.client("owner", "owner")
    offer = {"role": "cashier", "shop_id": str(world.asha.shop_id)}
    code = owner.call("POST", "/invitations", json=offer).json()["code"]
    newcomer = world.client("newcomer", "desktop")
    changed = ("A" if code[-1] != "A" else "B").join([code[:-1], ""])
    for wrong in (changed, "x", "ä", code + "AAAA"):
        assert newcomer.call("POST", "/invitations/acceptance", json={"code": wrong}).status_code == 404
    accepted = newcomer.call("POST", "/invitations/acceptance", json={"code": code})
    assert accepted.status_code == 201
    second = world.client("second", "desktop").call("POST", "/invitations/acceptance", json={"code": code})
    assert second.status_code == 404
    another = owner.call("POST", "/invitations", json=offer).json()["code"]
    assert newcomer.call("POST", "/invitations/acceptance", json={"code": another}).status_code == 409

    late = owner.call("POST", "/invitations", json=offer).json()["code"]
    with psycopg.connect(world.admin_url) as admin:
        admin.execute(
            "UPDATE invitations SET created_at = now() - interval '8 days', expires_at = now() - interval '1 second' "
            "WHERE accepted_at IS NULL"
        )
        # The code itself is not in the database.
        hashes = admin.execute("SELECT encode(code_hash, 'escape') FROM invitations").fetchall()
    assert all(code not in str(row) for row in hashes)
    assert (
        world.client("late", "desktop")
        .call("POST", "/invitations/acceptance", json={"code": late})
        .status_code
        == 404
    )


def test_two_people_cannot_use_one_code_at_the_same_time(world: World) -> None:
    """A race for one invitation has exactly one winner."""
    offer = {"role": "cashier", "shop_id": str(world.asha.shop_id)}
    code = world.client("owner", "owner").call("POST", "/invitations", json=offer).json()["code"]
    clients = [world.client(f"racer-{number}", "desktop") for number in range(6)]
    for client in clients:
        client.person_id()
    barrier = threading.Barrier(len(clients))
    statuses: list[int] = []

    def accept(client: AppClient) -> None:
        """Wait for the others, then enter the code."""
        barrier.wait(timeout=10)
        statuses.append(client.call("POST", "/invitations/acceptance", json={"code": code}).status_code)

    threads = [threading.Thread(target=accept, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(statuses) == [201] + [404] * 5


@pytest.mark.parametrize(
    ("role", "has_shop", "rule"),
    [
        ("cashier", False, "shop_fits_role"),
        ("owner", True, "shop_fits_role"),
        ("sentinel_admin", True, "role_fkey"),
        ("king", True, "role_fkey"),
    ],
)
def test_impossible_jobs_are_refused(world: World, role: str, has_shop: bool, rule: str) -> None:
    """An owner cannot invite medoRa staff, unknown roles, or a cashier without a shop."""
    body = {"role": role} | ({"shop_id": str(world.asha.shop_id)} if has_shop else {})
    answer = world.client("owner", "owner").call("POST", "/invitations", json=body)
    assert answer.status_code == 422
    assert rule in answer.text


def test_a_pharmacy_never_loses_its_last_owner(world: World) -> None:
    """The only owner cannot leave. With two owners who remove each other at the same moment, one stays."""
    owner = world.client("binu-owner", "owner")
    first = owner.call("GET", "/me").json()["jobs"][0]["membership_id"]
    assert owner.call("DELETE", f"/members/{first}").status_code == 409
    second = str(world.hire("binu-partner", "owner", world.binu))
    partner = world.client("binu-partner", "owner")
    barrier = threading.Barrier(2)
    statuses: list[int] = []

    def remove(client: AppClient, membership_id: str) -> None:
        """Wait for the other one, then remove them."""
        barrier.wait(timeout=10)
        statuses.append(client.call("DELETE", f"/members/{membership_id}").status_code)

    threads = [
        threading.Thread(target=remove, args=arguments) for arguments in ((owner, second), (partner, first))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert statuses.count(200) == 1
    with psycopg.connect(world.admin_url) as admin:
        count = (
            "SELECT count(*) FROM memberships WHERE tenant_id = %s AND role = 'owner' AND ended_at IS NULL"
        )
        assert fetch_value(admin, count, (world.binu.tenant_id,)) == 1
        # For the tests that follow, the first owner must be there again.
        admin.execute("UPDATE memberships SET ended_at = NULL WHERE membership_id = %s", (first,))


def controlled_sale(
    world: World, batch_id: UUID, at: datetime, shop_id: UUID | None = None
) -> dict[str, object]:
    """The JSON for selling one Schedule H1 tablet."""
    return movement_body(
        world.asha,
        shop_id=str(shop_id or world.asha.shop_id),
        product_id=str(world.controlled_product_id),
        batch_id=str(batch_id),
        movement_type="sold",
        quantity=-1,
        occurred_at=at.isoformat(),
    )


def responsible_for(world: World, sale: dict[str, object]) -> str:
    """Write a controlled sale straight into the ledger and return the council number the database puts next to it.

    Through the API, such a sale now needs a bill with a prescription (Phase 6), and a bill always has the present time. The ledger's
    own rule is about sales that arrive late, so it is tested directly. The row is undone at the end.
    """
    columns = (
        "shop_id",
        "product_id",
        "batch_id",
        "movement_type",
        "quantity",
        "occurred_at",
        "idempotency_key",
    )
    with psycopg.connect(world.admin_url) as admin:
        council_number: str = fetch_value(
            admin,
            f"WITH stored AS (INSERT INTO stock_movements (tenant_id, actor, {', '.join(columns)}) "
            f"VALUES (%s, 'test', {', '.join(['%s'] * len(columns))}) RETURNING duty_shift_id) "
            "SELECT council_number FROM duty_shifts JOIN stored ON stored.duty_shift_id = duty_shifts.shift_id",
            (world.asha.tenant_id, *(sale[column] for column in columns)),
        )
        admin.rollback()
    return council_number


def test_a_controlled_sale_names_the_pharmacist_on_duty_at_that_time(world: World) -> None:
    """The pharmacist of that moment is responsible, also for a sale that arrives late."""
    batch_id = add_batch(world, world.asha, world.controlled_product_id)
    cashier = world.client("cashier", "desktop")
    now = datetime.now(UTC)
    duty = f"/shops/{world.asha.shop_id}/duty"
    before = cashier.call("POST", "/stock-movements", json=controlled_sale(world, batch_id, now))
    assert before.status_code == 422
    assert "controlled_sale_needs_pharmacist" in before.text
    # An ordinary product needs nobody on duty.
    ordinary = movement_body(world.asha, movement_type="sold", quantity=-1, occurred_at=now.isoformat())
    assert cashier.call("POST", "/stock-movements", json=ordinary).status_code == 201

    morning, _ = new_pharmacist(world, "morning", "KL-DUTY-1", world.asha)
    evening, _ = new_pharmacist(world, "evening", "KL-DUTY-2", world.asha)
    assert morning.call("POST", duty).status_code == 201
    assert evening.call("POST", duty).status_code == 201  # relieves the morning shift
    assert cashier.call("GET", duty).json()["on_duty"]["pharmacist_name"] == "evening"
    with psycopg.connect(world.admin_url) as admin:
        admin.execute(
            "UPDATE duty_shifts SET started_at = now() - interval '6 hours', ended_at = now() - interval '2 hours' "
            "WHERE pharmacist_name = 'morning'"
        )
        admin.execute(
            "UPDATE duty_shifts SET started_at = now() - interval '2 hours' WHERE pharmacist_name = 'evening'"
        )
    now = datetime.now(UTC)
    for hours_ago, expected in ((1, "KL-DUTY-2"), (3, "KL-DUTY-1")):
        sale = controlled_sale(world, batch_id, now - timedelta(hours=hours_ago))
        assert responsible_for(world, sale) == expected
        # Since Phase 6 a pharmacist on duty is not enough: without a bill there is no prescription.
        answer = cashier.call("POST", "/stock-movements", json=sale | {"idempotency_key": str(uuid.uuid4())})
        assert answer.status_code == 422
        assert "prescription_sale_needs_bill" in answer.text
    with pytest.raises(psycopg.errors.CheckViolation, match="on duty"):
        responsible_for(world, controlled_sale(world, batch_id, now - timedelta(hours=7)))
    # A pharmacist in one shop does not cover the sister shop.
    elsewhere = controlled_sale(world, batch_id, now, world.asha.other_shop_id)
    with pytest.raises(psycopg.errors.CheckViolation, match="on duty"):
        responsible_for(world, elsewhere)


def test_a_forgotten_shift_ends_by_itself(world: World) -> None:
    """After 14 hours nobody is on duty any more, even if nobody pressed the button."""
    sleepy, _ = new_pharmacist(world, "sleepy", "KL-DUTY-3", world.binu)
    duty = f"/shops/{world.binu.shop_id}/duty"
    assert sleepy.call("POST", duty).status_code == 201
    for minutes, is_on_duty in ((14 * 60 - 1, True), (14 * 60 + 1, False)):
        with psycopg.connect(world.admin_url) as admin:
            admin.execute(
                "UPDATE duty_shifts SET started_at = now() - %s * interval '1 minute' WHERE pharmacist_name = 'sleepy'",
                (minutes,),
            )
        assert (sleepy.call("GET", duty).json()["on_duty"] is not None) is is_on_duty


def test_going_on_duty_needs_a_profile_and_the_own_shop(world: World) -> None:
    """No council number, no duty. Another shop's duty and a colleague's shift are out of reach."""
    world.hire("no-number", "pharmacist", world.asha, world.asha.shop_id)
    fresh = world.client("no-number", "desktop")
    assert fresh.call("POST", f"/shops/{world.asha.shop_id}/duty").status_code == 409
    pharmacist = world.client("pharmacist", "desktop")
    assert pharmacist.call("POST", f"/shops/{world.asha.other_shop_id}/duty").status_code == 404
    assert pharmacist.call("POST", f"/shops/{world.asha.shop_id}/duty").status_code == 201
    assert fresh.call("DELETE", f"/shops/{world.asha.shop_id}/duty").status_code == 404
    assert pharmacist.call("DELETE", f"/shops/{world.asha.shop_id}/duty").status_code == 200


def test_a_council_number_belongs_to_one_person(world: World) -> None:
    """Nobody can enter a colleague's registration number."""
    number = f"KL-{uuid.uuid4().hex[:6]}"
    first, second = world.client("twin-1", "desktop"), world.client("twin-2", "desktop")
    assert first.call("PUT", "/me/pharmacist-profile", json={"council_number": number}).status_code == 200
    assert (
        second.call("PUT", "/me/pharmacist-profile", json={"council_number": f" {number} "}).status_code
        == 409
    )
