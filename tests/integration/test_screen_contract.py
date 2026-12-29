"""The counter's screens and the API must mean the same fields.

The browser tests use a pretended cloud (desktop/app/demo/cloud.ts). A field that is renamed only in the API would not be noticed there. So
this file reads the types in desktop/src/cloud/cloud.ts, asks the real API, and compares the names.
"""

from __future__ import annotations

import dataclasses
import json
import re
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from cloud.compliance.preview import ProductChange
from cloud.compliance.registers import RegisterRow
from cloud.identity.offline_pass import rotate_key
from tests.support.pharmacy_world import World, make_world, movement_body

pytestmark = pytest.mark.integration
TYPES = Path("desktop/src/cloud/cloud.ts").read_text(encoding="utf-8")


def fields_of(name: str) -> set[str]:
    """The fields of one TypeScript type, for example fields_of("Duty") -> {"person_id", ...}. Fields of inner objects do not count."""
    # A long type ends with a brace at the beginning of a line, a short one stands in one line.
    long = re.search(rf"^export type {name} = \{{\n(.*?)^\}}", TYPES, re.DOTALL | re.MULTILINE)
    short = re.search(rf"^export type {name} = \{{ (.*) \}}", TYPES, re.MULTILINE)
    found = long or short
    assert found is not None, name
    outer = found.group(1)
    while re.search(r"\{[^{}]*\}", outer):
        outer = re.sub(r"\{[^{}]*\}", "", outer)
    return set(re.findall(r"(\w+)\??:", outer))


@pytest.fixture(scope="module")
def world(migrated_url: str, app_url: str, tmp_path_factory: pytest.TempPathFactory) -> Generator[World]:
    """A pharmacy with stock, a customer, a bill and a recalled batch."""
    folder: Path = tmp_path_factory.mktemp("offline-keys")
    rotate_key(folder, datetime.now(UTC), timedelta(hours=12))
    world = make_world(migrated_url, app_url, folder)
    delivery = movement_body(world.asha, quantity=100)
    assert ask(world, "POST", "/stock-movements", delivery)
    yield world


def ask(world: World, method: str, path: str, body: Any = None) -> Any:
    """Ask as the pharmacist at the counter, and expect success."""
    options = {} if body is None else {"json": body}
    answer = world.client("pharmacist", "desktop").call(method, path, **options)
    assert answer.status_code in (200, 201), answer.text
    return answer.json()


def test_people(world: World) -> None:
    me = ask(world, "GET", "/me")
    assert fields_of("Me") <= me.keys()
    assert fields_of("Job") <= me["jobs"][0].keys()
    shop = f"/shops/{world.asha.shop_id}"
    ask(world, "POST", f"{shop}/duty")
    assert fields_of("Duty") <= ask(world, "GET", f"{shop}/duty")["on_duty"].keys()
    offline = ask(world, "POST", "/offline-passes")
    assert {"offline_pass", "keys"} <= offline.keys()
    # The app looks for the key inside of this list. When it expected the list one level higher, no real counter could be opened, and only
    # the robot in the real app (desktop/e2e-app) noticed it.
    [key] = offline["keys"]["keys"]
    assert {"kid", "kty", "crv", "x", "y"} <= key.keys()


def test_bills_and_returns(world: World) -> None:
    shop = f"/shops/{world.asha.shop_id}"
    customer = ask(world, "POST", "/customers", {"name": "Meera", "phone": "9000000000"})["customer_id"]
    assert fields_of("Customer") <= ask(world, "POST", "/customers/search", {"text": "Meera"})[0].keys()
    body = {
        "idempotency_key": str(uuid.uuid4()),
        "lines": [{"product_id": str(world.asha.shared_product_id), "units": 20}],
        "payments": {"cash": 3_000},
        "customer_id": customer,
    }
    bill_id = ask(world, "POST", f"{shop}/bills", body)["bill_id"]
    assert fields_of("FoundBill") <= ask(world, "POST", f"{shop}/bills/search", {"text": "Meera"})[0].keys()
    bill = ask(world, "GET", f"/bills/{bill_id}")
    assert fields_of("Bill") <= bill.keys()
    assert fields_of("BillLine") <= bill["lines"][0].keys()
    goods = {
        "idempotency_key": str(uuid.uuid4()),
        "lines": [{"line_number": 1, "units": 10}],
        "reason": "Bought too many",
        "refund_method": "cash",
        "goes_back_to_stock": True,
    }
    assert goods.keys() == fields_of("NewReturn")
    note = ask(world, "POST", f"/bills/{bill_id}/returns", goods)
    assert fields_of("CreditNote") <= note.keys()
    # What the printed credit note shows without a minus comes with one.
    stored = ask(world, "GET", f"/bills/{note['bill_id']}")
    assert (stored["payable_paise"], stored["lines"][0]["units"], stored["payments"]) == (
        -1_500,
        -10,
        {"cash": -1_500},
    )


def test_a_letter_and_the_recall_that_follows(world: World) -> None:
    shop = f"/shops/{world.asha.shop_id}"
    batch = next(iter(ask(world, "GET", f"{shop}/stock")))
    data = ask(world, "GET", f"{shop}/sync/changes?counter_id={uuid.uuid4()}")
    known = next(one for one in data["batches"] if one["batch_id"] == batch["batch_id"])
    product = next(one for one in data["products"] if one["product_id"] == known["product_id"])
    letter = {
        "product_name": product["name"],
        "batch_number": known["batch_number"],
        "manufacturer": None,
        "expires_on": None,
        "recall_class": 1,
        "reason": "Too weak",
        "reference": "PX/44",
        "written_on": "2026-12-01",
    }
    assert letter.keys() == fields_of("Letter")
    assert ask(world, "POST", "/safety-alerts", letter) == {"is_new": True}
    [recall] = ask(world, "GET", f"{shop}/recalls")
    assert fields_of("Recall") <= recall.keys()
    path = f"{shop}/recalls/{recall['hold_id']}"
    returned = ask(
        world, "POST", f"{path}/return", {"idempotency_key": str(uuid.uuid4()), "note": "All counted"}
    )
    assert returned["units_returned"] == recall["units_in_stock"]
    # The batch has left the inbox, but the last step can still be recorded.
    assert ask(world, "GET", f"{shop}/recalls") == []
    ask(world, "POST", f"{path}/notices", {"step": "inspector_informed", "note": "called at 10:30"})


def test_registers_and_coming_laws(world: World) -> None:
    shop = f"/shops/{world.asha.shop_id}"
    days = "from=2026-12-01&to=2026-12-31"
    assert ask(world, "GET", f"{shop}/registers/antibiotic?{days}")["rows"] == []
    assert fields_of("RegisterRow") <= {field.name for field in dataclasses.fields(RegisterRow)}
    assert {"is_complete", "problems"} <= ask(world, "GET", f"{shop}/register-audit?{days}").keys()
    later = (datetime.now(UTC) + timedelta(days=60)).date()
    preview = ask(world, "GET", f"{shop}/rule-preview?day={later}")
    assert fields_of("Preview") <= preview.keys()
    shown = set(re.findall(r"(\w+):", TYPES.split("products: {", 1)[1].split("}", 1)[0]))
    assert shown <= {field.name for field in dataclasses.fields(ProductChange)}


def test_a_counter_sends_and_asks(world: World) -> None:
    """The worker of the counter (desktop/src/sync/worker.ts) with the real API, up to the task that a broken event leaves."""
    shop, counter_id = f"/shops/{world.asha.shop_id}", str(uuid.uuid4())
    registered = {"counter_id": counter_id, "letter": "W"}
    assert ask(world, "POST", f"{shop}/counters", registered) == registered
    changes = ask(world, "GET", f"{shop}/sync/changes?counter_id={counter_id}")
    # What DataFile in desktop/core/src/store.rs reads. A missing name would be taken for "nothing" there.
    assert {
        "cursor",
        "is_full",
        "gone",
        "seen",
        "own_serials",
        "open_tasks",
        "hlc",
        "lan_key",
    } <= changes.keys()
    event = {
        "counter_id": counter_id,
        "sequence": 1,
        "event_id": str(uuid.uuid4()),
        "kind": "bill.sold",
        "hlc": "1798423200123-0000-x",
        # As long as a hundred bills together: more than any other route takes.
        "content": json.dumps({"filler": "x" * 200_000}),
    }
    assert event.keys() == fields_of("SyncEvent")
    assert ask(world, "POST", f"{shop}/sync/events", {"events": [event]})["last"] == {counter_id: 1}
    missing = world.client("pharmacist", "desktop").call(
        "POST", f"{shop}/sync/events", json={"events": [event | {"sequence": 3}]}
    )
    detail = missing.json()["detail"]
    assert (missing.status_code, detail["code"], detail["counter_id"], detail["expected"]) == (
        409,
        "missing_event",
        counter_id,
        2,
    )
    [task] = ask(world, "GET", f"{shop}/tasks")
    assert fields_of("ShopTask") <= task.keys()
    solved = ask(world, "POST", f"{shop}/tasks/{task['task_id']}/solution", {"solution": "Called medoRa"})
    assert solved == {"task_id": task["task_id"], "units_in_stock": None}
    assert ask(world, "GET", f"{shop}/tasks") == []
