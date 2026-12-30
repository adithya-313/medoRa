"""The owner app through its routes: who sees what, notes, birthdays, requests to the counter, inbox and papers."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pytest

from cloud.billing.storage import WantedLine
from cloud.compliance.facts import INDIA
from cloud.database.connection import ActingAs
from cloud.identity.offline_pass import rotate_key
from cloud.stock import counts
from tests.support.compliance_world import make_compliance_shop, new_prescription
from tests.support.screen_types import fields_of
from tools.testing.identity import AppClient, FakeIssuer, make_api
from tools.trial.history import History, at
from tools.trial.shop import add_login, hire

pytestmark = pytest.mark.integration
TODAY = datetime.now(INDIA).date()
FAR = TODAY + timedelta(days=700)


class Shop:
    """One pharmacy with an owner, a pharmacist and two cashiers, and the API in front of it."""

    def __init__(self, admin_url: str, app_url: str, folder: Path) -> None:
        self.issuer = FakeIssuer()
        self.api = make_api(app_url, self.issuer, folder)
        self.history = History(make_compliance_shop(admin_url, app_url))
        world = self.history.world
        self.path = f"/shops/{world.shop_id}"
        self.people: dict[str, uuid.UUID] = {}
        with psycopg.connect(admin_url) as admin:
            for name, role in (("lakshmi", "owner"), ("beena", "pharmacist"), ("manu", "cashier"), ("devi", "cashier")):  # fmt: skip
                row = admin.execute("INSERT INTO people (display_name) VALUES (%s) RETURNING person_id", (name.title(),)).fetchone()  # fmt: skip
                assert row is not None
                self.people[name] = row[0]
                # Every test has its own logins.
                add_login(admin, self.issuer.address, f"{name}-{world.shop_id}", row[0])
                hire(admin, world, row[0], role)

    def actor(self, name: str) -> str:
        """As the API writes this person into a bill."""
        return f"{name.title()} ({self.people[name]})"

    def ask(self, name: str, method: str, path: str, **arguments: Any) -> httpx.Response:
        """One request; the owner on the phone, everybody else at the counter."""
        app = "owner" if name == "lakshmi" else "desktop"
        client = AppClient(self.api, self.issuer, f"{name}-{self.history.world.shop_id}", app)
        return client.call(method, path, **arguments)

    def get(self, name: str, path: str, **arguments: Any) -> Any:
        """The content of an answer that must be a success."""
        answer = self.ask(name, "GET", self.path + path, **arguments)
        assert answer.status_code == 200, answer.text
        return answer.json()


@pytest.fixture
def shop(migrated_url: str, app_url: str, tmp_path: Path) -> Shop:
    """A new pharmacy."""
    rotate_key(tmp_path, datetime.now(UTC), timedelta(hours=12))
    return Shop(migrated_url, app_url, tmp_path)


def many_returns(shop: Shop) -> None:
    """Manu has no returns on 10 days, and then 4 yesterday. Devi sells the same without any."""
    product = shop.history.world.add_medicine({}, "Tablets")
    shop.history.deliver(product, 90, TODAY - timedelta(days=30), expires_on=FAR)
    for days in range(12, 1, -1):
        for name in ("manu", "devi"):
            shop.history.sell(
                at(TODAY - timedelta(days=days)), WantedLine(product, 5), actor=shop.actor(name)
            )
    yesterday = TODAY - timedelta(days=1)
    for number in range(5):
        bill = shop.history.sell(at(yesterday, 10 + number), WantedLine(product, 5), actor=shop.actor("manu"))
        if number:
            shop.history.give_back(bill.bill_id, {1: 5}, at(yesterday, 18), actor=shop.actor("manu"))


def test_staff_see_the_same_alert_as_the_owner_and_can_answer(shop: Shop) -> None:
    """The promise on the page: "Staff see the same list about themselves"."""
    many_returns(shop)
    (alert,) = shop.get("lakshmi", "/team")["alerts"]
    assert (alert["kind"], alert["count"], alert["usual"], alert["name"]) == ("returns", 4, 0, "Manu")
    assert shop.get("manu", "/my-work")["alerts"] == [alert]
    assert shop.get("devi", "/my-work")["alerts"] == []

    question = {"key": alert["key"], "kind": "question", "note": "What happened on that day?"}
    assert shop.ask("lakshmi", "POST", f"{shop.path}/team/notes", json=question).status_code == 201
    # Somebody else can neither read nor answer it.
    answer = {"key": alert["key"], "note": "A tour group changed their mind"}
    assert shop.ask("devi", "POST", f"{shop.path}/my-work/answers", json=answer).status_code == 409
    assert shop.ask("manu", "POST", f"{shop.path}/my-work/answers", json=answer).status_code == 201
    assert shop.ask("manu", "POST", f"{shop.path}/team/notes", json=question | {"kind": "fine"}).status_code == 403  # fmt: skip
    (after,) = shop.get("lakshmi", "/team")["alerts"]
    assert [(note["kind"], note["author"]) for note in after["notes"]] == [("question", "Lakshmi"), ("answer", "Manu")]  # fmt: skip
    assert after["is_settled"] is False
    fine = {"key": alert["key"], "kind": "fine"}
    assert shop.ask("lakshmi", "POST", f"{shop.path}/team/notes", json=fine).status_code == 201
    assert shop.get("manu", "/my-work")["alerts"][0]["is_settled"] is True


def test_my_work_has_the_fields_of_the_screen(shop: Shop) -> None:
    """The counter's screen reads the types in owner.ts. The owner's pages are compared in owner/e2e-app/contract.spec.ts."""
    many_returns(shop)
    work = shop.get("manu", "/my-work")
    types = "desktop/src/cloud/owner.ts"
    assert fields_of(types, "MyWork") == work.keys()
    assert fields_of(types, "Week") == work["week"].keys()
    # Only missing stock has a list of products.
    assert fields_of(types, "Alert") - {"products"} <= work["alerts"][0].keys()
    assert {"day", "bills", "returns"} == work["week"]["days"][0].keys()


def test_a_note_needs_an_alert_and_a_person(shop: Shop) -> None:
    """Nobody can be asked about missing stock, and an empty question is refused."""
    product = shop.history.world.add_medicine({}, "Costly")
    batch = shop.history.deliver(product, 10, TODAY - timedelta(days=9), expires_on=FAR, price=9_000)
    shop.history.correct(product, batch, -40, at(TODAY - timedelta(days=1)))
    (alert,) = shop.get("lakshmi", "/team")["alerts"]
    assert (alert["kind"], alert["paise"], alert["person_id"]) == ("missing", 36_000, None)
    assert alert["products"] == [{"product": "Costly", "units": -40, "base_unit": "tablet", "paise": -36_000}]
    notes = f"{shop.path}/team/notes"
    assert shop.ask("lakshmi", "POST", notes, json={"key": alert["key"], "kind": "question", "note": "Who?"}).status_code == 409  # fmt: skip
    assert shop.ask("lakshmi", "POST", notes, json={"key": alert["key"], "kind": "question"}).status_code == 422  # fmt: skip
    assert shop.ask("lakshmi", "POST", notes, json={"key": alert["key"], "kind": "fine"}).status_code == 201


def test_a_birthday_needs_the_person_themselves(shop: Shop) -> None:
    """Shared by Devi, seen by the owner, invisible for Manu, and gone when Devi changes her mind."""
    soon = TODAY + timedelta(days=3)
    body = {"month": soon.month, "day": soon.day}
    assert shop.ask("devi", "PUT", "/my-birthday", json={"month": 6, "day": 31}).status_code == 422
    assert shop.ask("devi", "PUT", "/my-birthday", json=body).status_code == 200
    (birthday,) = shop.get("lakshmi", "/team")["birthdays"]
    assert (birthday["name"], birthday["day"]) == ("Devi", soon.isoformat())
    assert shop.get("devi", "/my-work")["birthday"] == body
    assert "birthdays" not in shop.get("manu", "/my-work") and shop.get("manu", "/my-work")["birthday"] is None  # fmt: skip
    world = shop.history.world
    # Not even the owner can agree for somebody else, also not with SQL.
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        shop.history.do(
            lambda connection: connection.execute(
                "INSERT INTO staff_birthdays (tenant_id, person_id, birth_month, birth_day) VALUES (%s, %s, 1, 1)",
                (world.tenant_id, shop.people["manu"]),
            ),
            by=ActingAs("owner", shop.people["lakshmi"]),
        )
    assert shop.ask("devi", "DELETE", "/my-birthday").status_code == 204
    assert shop.get("lakshmi", "/team")["birthdays"] == []


def test_the_owner_asks_and_the_counter_sees_it(shop: Shop) -> None:
    """Sell first: only what expires soon, and only once. Then the counter closes it like any other task."""
    product = shop.history.world.add_medicine({}, "Cetirizine 10")
    soon = shop.history.deliver(product, 3, TODAY - timedelta(days=9), expires_on=TODAY + timedelta(days=20))
    far = shop.history.deliver(product, 3, TODAY - timedelta(days=9), expires_on=FAR)
    requests = f"{shop.path}/owner/requests"
    assert shop.ask("lakshmi", "POST", requests, json={"kind": "sell_first", "batch_id": str(far)}).status_code == 409  # fmt: skip
    assert shop.ask("lakshmi", "POST", requests, json={"kind": "print_papers", "batch_id": str(far)}).status_code == 422  # fmt: skip
    for _ in range(2):
        assert shop.ask("lakshmi", "POST", requests, json={"kind": "sell_first", "batch_id": str(soon)}).status_code == 201  # fmt: skip
        assert shop.ask("lakshmi", "POST", requests, json={"kind": "print_papers"}).status_code == 201
    tasks = shop.get("beena", "/tasks")
    assert sorted(task["kind"] for task in tasks) == ["print_papers", "sell_first"]
    assert [row["is_asked"] for row in shop.get("lakshmi", "/owner/risk")["batches"]] == [True]
    task = next(task for task in tasks if task["kind"] == "sell_first")
    done = shop.ask("beena", "POST", f"{shop.path}/tasks/{task['task_id']}/solution", json={"solution": "in front now"})  # fmt: skip
    assert done.status_code == 201, done.text
    assert [win["kind"] for win in shop.get("manu", "/my-work")["wins"]] == ["saved_from_expiry"]


def test_the_inbox_collects_what_waits(shop: Shop) -> None:
    """A count with a difference, and a draft of an order. The owner's own count is shown, but somebody else has to decide."""
    history, world = shop.history, shop.history.world
    product = world.add_medicine({}, "Counted")
    batch = history.deliver(product, 5, TODAY - timedelta(days=3), expires_on=FAR)
    for name in ("manu", "lakshmi"):
        person = shop.people[name]
        by = ActingAs("cashier" if name == "manu" else "owner", person, world.shop_id if name == "manu" else None)  # fmt: skip
        count = history.do(
            counts.start_count, world.tenant_id, world.shop_id, person, shop.actor(name), by=by
        )
        history.do(counts.count_batch, world.tenant_id, count, batch, 48, "broken strip", by=by)
        history.do(counts.submit_count, count, shop.actor(name), by=by)
    order = {
        "supplier_id": str(world.billing.pharmacy.supplier_id),
        "lines": [{"product_id": str(product), "units": 30, "pack_price_paise": 8_000}],
    }
    assert shop.ask("beena", "POST", f"{shop.path}/orders", json=order).status_code == 201
    cards = shop.get("lakshmi", "/owner/inbox")
    assert [(card["kind"], card["who"], card["paise"]) for card in cards] == [
        ("count", "Manu", -1_600), ("count", "Lakshmi", -1_600), ("order", "Beena", 24_000),
    ]  # fmt: skip
    assert [card["may_decide"] for card in cards[:2]] == [True, False]
    assert shop.get("lakshmi", "/owner/home")["waiting"] == 3
    decided = shop.ask(
        "lakshmi", "POST", f"/stock-counts/{cards[0]['id']}/decision", json={"is_approved": True}
    )
    assert decided.status_code == 200, decided.text
    assert shop.get("lakshmi", "/owner/home")["waiting"] == 2


def test_the_papers_for_the_inspector(shop: Shop) -> None:
    """All three registers in one document, with the antibiotic of today, and an entry in the audit log."""
    world = shop.history.world
    medicine = world.add_medicine({"Cefixime": "200 mg"}, "Taxim-O 200")
    world.stock(medicine)
    world.sell(medicine, prescription=new_prescription(patient_name="Ravi <b>Kumar</b>"))
    answer = shop.ask("lakshmi", "GET", f"{shop.path}/inspection-papers/print")
    assert answer.status_code == 200
    page = answer.text
    for wanted in ("Schedule H1 register", "Schedule X register", "Antibiotic ledger", "Operation AMRITH", "Beena", "Nothing is missing"):  # fmt: skip
        assert wanted in page, wanted
    # Once in the H1 register and once in the ledger. The name cannot contain commands for the browser.
    assert page.count("Ravi &lt;b&gt;Kumar&lt;/b&gt;") == 2 and "<b>Kumar" not in page
    log = shop.ask("lakshmi", "GET", "/audit-log", params={"action": "register.exported"}).json()
    assert "all papers" in json.dumps(log)


def test_the_first_screen_has_no_names_of_patients_or_customers(shop: Shop) -> None:
    """The phone keeps the last answer for times without internet. So it must not contain anything private."""
    many_returns(shop)
    home = shop.get("lakshmi", "/owner/home")
    assert set(home) == {"shop", "made_at", "settings", "today", "risk", "refills", "inspection", "safety", "waiting"}  # fmt: skip
    assert home["refills"] == [0] * 7 and home["safety"]["is_live"] is False
    texts = shop.get("lakshmi", "/owner/messages")
    assert texts["morning"].startswith("Good morning, Lakshmi.") and "There is no fresh backup." in texts["close"]  # fmt: skip


def test_health_value_goals_and_settings(shop: Shop) -> None:
    """The slower answers, and what the owner stores."""
    many_returns(shop)
    health = shop.get("lakshmi", "/owner/health")
    assert health["score"] is None and health["days_with_sales"] == 12 and health["is_provisional"] is True
    assert len(health["trend"]) == 6 and health["trend"][-1]["day"] == TODAY.isoformat()
    month = {"month": f"{TODAY:%Y-%m}"}
    value = shop.get("lakshmi", "/owner/value", params=month)
    assert value["is_checked"] is True and value["total_paise"] == 0 and "in total" in value["message"]
    assert shop.ask("lakshmi", "GET", f"{shop.path}/owner/value", params={"month": "2099-01"}).status_code == 422  # fmt: skip
    goals = f"{shop.path}/owner/goals"
    saved = shop.ask("lakshmi", "PUT", f"{goals}/sales", params=month, json={"target": 5_000_000})
    assert saved.status_code == 200 and saved.json()[0]["progress"]["target"] == 5_000_000
    assert shop.ask("lakshmi", "PUT", f"{goals}/complete_days", params=month, json={"target": 32}).status_code == 422  # fmt: skip
    assert shop.ask("lakshmi", "PUT", f"{goals}/sales", params={"month": "2025-01"}, json={"target": 1}).status_code == 422  # fmt: skip
    choice = {"shows_health": False, "shows_goals": True}
    assert shop.ask("lakshmi", "PUT", f"{shop.path}/owner/settings", json=choice).status_code == 200
    assert shop.get("lakshmi", "/owner/home")["settings"] == choice


def test_wrong_numbers_are_never_shown(shop: Shop, monkeypatch: pytest.MonkeyPatch) -> None:
    """If the check finds a difference, the answer has no amount at all."""
    monkeypatch.setattr("cloud.api.owner_routes.check_report", lambda *_: ["something is wrong"])
    value = shop.get("lakshmi", "/owner/value", params={"month": f"{TODAY:%Y-%m}"})
    assert value == {"month": TODAY.replace(day=1).isoformat(), "is_checked": False, "problems": 1}


def test_a_counter_is_heard_and_reports_its_backup(shop: Shop) -> None:
    """Asking for changes shows the owner that the counter is connected."""
    counter = str(uuid.uuid4())
    assert shop.ask("manu", "POST", f"{shop.path}/counters", json={"counter_id": counter, "letter": "A"}).status_code == 201  # fmt: skip
    shop.history.move("UPDATE counters SET last_seen_at = now() - interval '1 hour' WHERE counter_id = %s", uuid.UUID(counter))  # fmt: skip
    safety = shop.get("lakshmi", "/owner/home")["safety"]
    assert (safety["is_live"], safety["is_backed_up"]) == (False, False)
    shop.get("manu", "/sync/changes", params={"counter_id": counter})
    assert shop.ask("manu", "POST", f"{shop.path}/counters/{counter}/backup").status_code == 201
    assert shop.ask("manu", "POST", f"{shop.path}/counters/{uuid.uuid4()}/backup").status_code == 404
    safety = shop.get("lakshmi", "/owner/home")["safety"]
    assert (safety["is_live"], safety["is_backed_up"]) == (True, True)


def test_another_pharmacy_sees_nothing(shop: Shop, migrated_url: str, app_url: str, tmp_path: Path) -> None:
    """Every page of the owner app answers 404 for the shop of somebody else."""
    other_folder = tmp_path / "other"
    other_folder.mkdir()
    rotate_key(other_folder, datetime.now(UTC), timedelta(hours=12))
    stranger = Shop(migrated_url, app_url, other_folder)
    month = {"month": f"{TODAY:%Y-%m}"}
    for path in ("/owner/home", "/owner/risk", "/owner/refills", "/owner/health", "/owner/value", "/owner/goals", "/owner/messages", "/owner/inbox", "/inspection-papers/print", "/team", "/my-work"):  # fmt: skip
        assert stranger.ask("lakshmi", "GET", shop.path + path, params=month if path in ("/owner/value", "/owner/goals") else None).status_code == 404, path  # fmt: skip
