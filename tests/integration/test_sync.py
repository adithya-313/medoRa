"""What counters did without internet arrives in the cloud: once, in order, and nothing is lost."""

from __future__ import annotations

import dataclasses
import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.pq import Trace

from cloud.database.connection import ActingAs, Connection, connect_as_app
from cloud.identity.offline_pass import rotate_key
from cloud.stock.ledger import record_movement
from cloud.sync import sales
from cloud.sync.events import Event, EventConflictError, MissingEventError
from cloud.sync.tasks import TaskError, open_tasks, solve_task
from tests.support.compliance_world import ComplianceShop, load_rules_into, make_compliance_shop
from tests.support.synced_counter import SyncedCounter, changed

pytestmark = pytest.mark.integration
GIVEN = {
    "prescriber_name": "Dr Anu",
    "prescriber_address": "Punalur",
    "prescriber_registration": "TCMC 1",
    "patient_name": "Ravi",
    "patient_address": "MG Road 1",
    "reference": "OP 1",
    "prescribed_on": "2026-12-20",
    "repeats_allowed": 0,
    "copy_kept": False,
}


@pytest.fixture
def shop(migrated_url: str, app_url: str) -> ComplianceShop:
    """A new pharmacy with a pharmacist on duty and a cashier."""
    load_rules_into(migrated_url)
    return make_compliance_shop(migrated_url, app_url)


@pytest.fixture
def counter(shop: ComplianceShop, tmp_path: Path) -> SyncedCounter:
    """Counter A."""
    return SyncedCounter(shop, "A", tmp_path)


def tasks(shop: ComplianceShop) -> list[dict[str, Any]]:
    """The open tasks."""
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        return open_tasks(connection, shop.shop_id)


def stock(shop: ComplianceShop, batch_id: uuid.UUID) -> int:
    """The sum of the movements."""
    return int(
        shop.ask("SELECT coalesce(sum(quantity), 0) FROM stock_movements WHERE batch_id = %s", batch_id)
    )


def test_a_sale_arrives_once_with_its_printed_number(shop: ComplianceShop, counter: SyncedCounter) -> None:
    product, batch = shop.billing.add_batch(100)
    sale = counter.sell(product, batch, 10, by=shop.cashier)
    assert counter.send(sale) == ["stored"]
    assert counter.send(sale, sale) == ["known", "known"]
    bill_id = json.loads(sale.content)["bill_id"]
    number, actor = (
        shop.ask(f"SELECT {column} FROM bills WHERE bill_id = %s", bill_id) for column in ("number", "actor")
    )
    assert number.endswith("A/2627/000001") or number.endswith("A/2728/000001")
    assert str(shop.cashier.person_id) in actor
    assert stock(shop, batch) == 90
    assert tasks(shop) == []


def test_numbers_of_counters_and_cloud_do_not_disturb_each_other(
    shop: ComplianceShop, counter: SyncedCounter, tmp_path: Path
) -> None:
    product, batch = shop.billing.add_batch(100)
    other = SyncedCounter(shop, "B", tmp_path)
    online = shop.sell(product)
    counter.send(counter.sell(product, batch, 1), counter.sell(product, batch, 1))
    other.send(other.sell(product, batch, 1))
    assert int(shop.sell(product).number[-6:]) == int(online.number[-6:]) + 1
    numbers = shop.ask(
        "SELECT array_agg(right(number, 13) ORDER BY number) FROM bills WHERE counter_letter <> '' AND shop_id = %s",
        shop.shop_id,
    )
    assert [number[0] + number[-1] for number in numbers] == ["A1", "A2", "B1"]


def test_a_missing_event_stops_the_ones_behind_it(shop: ComplianceShop, counter: SyncedCounter) -> None:
    product, batch = shop.billing.add_batch(100)
    first, second, third = (counter.sell(product, batch, 1) for _ in range(3))
    with pytest.raises(MissingEventError) as error:
        counter.send(first, third)
    assert error.value.expected == 2
    assert counter.send(first, second, third) == ["known", "stored", "stored"]


def test_two_computers_with_the_same_identity_are_noticed(
    shop: ComplianceShop, counter: SyncedCounter
) -> None:
    product, batch = shop.billing.add_batch(100)
    sale = counter.sell(product, batch, 1)
    counter.send(sale)
    with pytest.raises(EventConflictError):
        counter.send(changed(sale, bill_id=str(uuid.uuid4())))


def test_the_same_event_from_two_senders_at_once_is_stored_once(
    shop: ComplianceShop, counter: SyncedCounter
) -> None:
    product, batch = shop.billing.add_batch(100)
    sale = counter.sell(product, batch, 1)
    outcomes: list[str] = []
    senders = [threading.Thread(target=lambda: outcomes.extend(counter.send(sale))) for _ in range(6)]
    for sender in senders:
        sender.start()
    for sender in senders:
        sender.join()
    assert sorted(outcomes) == ["known"] * 5 + ["stored"]
    assert stock(shop, batch) == 99


def test_what_cannot_be_stored_is_kept_and_does_not_stop_the_rest(
    shop: ComplianceShop, counter: SyncedCounter
) -> None:
    product, batch = shop.billing.add_batch(100)
    sums = changed(counter.sell(product, batch, 1), payable_paise=1)
    # Every sum is wrong in another way, or something is missing or false.
    broken = [
        sums,
        changed(counter.sell(product, batch, 1), **{"pass": "nonsense"}),
        changed(
            counter.sell(product, batch, 1),
            **{"pass": counter.offline_pass(shop.cashier, shop_id=str(uuid.uuid4()))},
        ),
        changed(counter.sell(product, batch, 1), number="S9A/2627/000004"),
        changed(
            counter.sell(product, batch, 1), billed_at=(datetime.now(UTC) - timedelta(days=3)).isoformat()
        ),
        dataclasses.replace(counter.sell(product, batch, 1), content="{}"),
        dataclasses.replace(counter.sell(product, batch, 1), content="no JSON"),
        dataclasses.replace(counter.sell(product, batch, 1), kind="something.else"),
        dataclasses.replace(counter.sell(product, batch, 1), hlc="yesterday"),
    ]
    assert counter.send(*broken, counter.sell(product, batch, 1)) == ["parked"] * len(broken) + ["stored"]
    assert stock(shop, batch) == 99
    assert [task["kind"] for task in tasks(shop)] == ["parked"] * len(broken)
    kept = shop.ask(
        "SELECT content FROM parked_events WHERE counter_id = %s AND sequence = 1", counter.counter_id
    )
    assert kept == sums.content


def test_a_pass_of_another_pharmacy_proves_nothing(
    shop: ComplianceShop, counter: SyncedCounter, migrated_url: str, app_url: str
) -> None:
    product, batch = shop.billing.add_batch(100)
    stranger = make_compliance_shop(migrated_url, app_url)
    foreign = counter.offline_pass(
        stranger.on_duty, tenant_id=str(stranger.tenant_id), shop_id=str(stranger.shop_id)
    )
    assert counter.send(changed(counter.sell(product, batch, 1), **{"pass": foreign})) == ["parked"]


def test_a_pass_still_counts_after_its_key_was_deleted(
    shop: ComplianceShop, counter: SyncedCounter, tmp_path: Path
) -> None:
    product, batch = shop.billing.add_batch(100)
    sale = counter.sell(product, batch, 1)
    lifetime, later = timedelta(hours=12), datetime.now(UTC)
    rotate_key(tmp_path, later + timedelta(minutes=1), lifetime)
    _, deleted = rotate_key(tmp_path, later + timedelta(days=3), lifetime)
    assert deleted
    assert counter.send(sale) == ["stored"]


def test_overselling_is_stored_and_the_shelf_is_counted(
    shop: ComplianceShop, counter: SyncedCounter, tmp_path: Path
) -> None:
    product, batch = shop.billing.add_batch(10)
    other = SyncedCounter(shop, "B", tmp_path)
    counter.send(counter.sell(product, batch, 8))
    assert other.send(other.sell(product, batch, 8), other.sell(product, batch, 1)) == ["stored", "stored"]
    [task] = tasks(shop)
    assert (task["kind"], task["units_in_stock"], stock(shop, batch)) == ("oversold", -7, -7)

    def solve(**changes: Any) -> int | None:
        with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
            values: dict[str, Any] = {
                "solution": "Found a box",
                "actor": "Beena",
                "counted_units": 3,
            } | changes
            return solve_task(connection, shop.tenant_id, shop.shop_id, task["task_id"], **values)

    with pytest.raises(TaskError, match="count"):
        solve(counted_units=None)
    assert solve() == 3
    assert (stock(shop, batch), tasks(shop)) == (3, [])
    with pytest.raises(TaskError, match="no such"):
        solve()
    counter.send(counter.sell(product, batch, 4))
    assert [task["units_in_stock"] for task in tasks(shop)] == [-1], "a new shortage gets a new task"


def test_a_prescription_medicine_stands_in_the_register(shop: ComplianceShop, counter: SyncedCounter) -> None:
    product = shop.add_medicine({"Cefixime": "200 mg"})
    batch = shop.stock(product)
    counter.send(counter.sell(product, batch, 1, prescription=GIVEN))
    entries = shop.ask("SELECT count(*) FROM register_entries WHERE shop_id = %s", shop.shop_id)
    assert (entries, tasks(shop)) == (2, []), "Schedule H1 and antibiotic"
    counter.send(counter.sell(product, batch, 1, prescription=GIVEN))
    assert [task["kind"] for task in tasks(shop)] == ["prescription_reused"]


def test_a_law_that_the_counter_did_not_know(shop: ComplianceShop, counter: SyncedCounter) -> None:
    product = shop.add_medicine({"Cefixime": "200 mg"})
    batch = shop.stock(product)
    assert counter.send(counter.sell(product, batch, 1)) == ["stored"]
    assert {task["kind"] for task in tasks(shop)} == {"prescription_missing"}


def test_a_shift_that_was_ended_elsewhere(shop: ComplianceShop, counter: SyncedCounter) -> None:
    product = shop.add_medicine({"Cefixime": "200 mg"})
    batch = shop.stock(product)
    with psycopg.connect(shop.billing.admin_url) as admin:
        admin.execute(
            "UPDATE duty_shifts SET ended_at = now() - interval '30 minutes' WHERE shop_id = %s",
            (shop.shop_id,),
        )
    assert counter.send(counter.sell(product, batch, 1, prescription=GIVEN)) == ["stored"]
    assert [task["kind"] for task in tasks(shop)] == ["approved_off_duty"]


def test_a_recall_that_came_too_late(shop: ComplianceShop, counter: SyncedCounter) -> None:
    product, batch = shop.billing.add_batch(100)
    sale = counter.sell(product, batch, 1)
    freeze(shop, batch)
    assert counter.send(sale) == ["stored"]
    [task] = tasks(shop)
    assert task["kind"] == "recalled_sold"
    assert task["bill_number"] == json.loads(sale.content)["number"]


def freeze(shop: ComplianceShop, batch: uuid.UUID) -> None:
    """Recall a batch, as an administrator."""
    with psycopg.connect(shop.billing.admin_url) as admin:
        alert = admin.execute(
            "INSERT INTO safety_alerts (alert_key, source, kind, product_name, batch_number, reason, reference, published_on, owner_tenant_id) "
            "VALUES (gen_random_uuid()::text, 'manufacturer', 'recall', 'x', %s, 'x', 'x', '2026-12-01', %s) RETURNING alert_id",
            (uuid.uuid4().hex, shop.tenant_id),
        ).fetchone()
        assert alert is not None
        admin.execute(
            "INSERT INTO batch_holds (tenant_id, batch_id, alert_id, state) VALUES (%s, %s, %s, 'frozen')",
            (shop.tenant_id, batch, alert[0]),
        )


def test_the_last_change_of_a_customer_wins(
    shop: ComplianceShop, counter: SyncedCounter, tmp_path: Path
) -> None:
    customer, now = uuid.uuid4(), datetime.now(UTC)
    other = SyncedCounter(shop, "B", tmp_path)

    def name() -> str:
        return str(shop.ask("SELECT name FROM customers WHERE customer_id = %s", customer))

    newer = other.edit_contact(customer, "Anu Suresh", now - timedelta(minutes=5))
    older = counter.edit_contact(customer, "Anu S", now - timedelta(minutes=9))
    assert (other.send(newer), counter.send(older), name()) == (["stored"], ["superseded"], "Anu Suresh")
    far_ahead = counter.edit_contact(customer, "From tomorrow", now + timedelta(days=1))
    assert (counter.send(far_ahead), name()) == (["stored"], "From tomorrow")
    after = other.edit_contact(customer, "Anu", datetime.now(UTC) + timedelta(minutes=2))
    # Both clocks were cut to "one minute ahead"; the later one is a little newer. A day ahead does not win for a day.
    assert (other.send(after), name()) == (["stored"], "Anu")
    entries = shop.ask(
        "SELECT array_agg(action ORDER BY sequence) FROM audit_log WHERE entity_id = %s", str(customer)
    )
    assert entries == ["customer.edited", "customer.edit_superseded", "customer.edited", "customer.edited"]


def test_only_what_has_changed_is_sent(shop: ComplianceShop, counter: SyncedCounter) -> None:
    product, batch = shop.billing.add_batch(10)
    shop.billing.add_batch(10)
    everything = counter.ask_for_changes()
    assert (everything["is_full"], len(everything["batches"])) == (True, 2)
    nothing = counter.ask_for_changes(everything["cursor"])
    # Other tests may load new laws at the same time, but here nobody does.
    assert (nothing["is_full"], nothing["batches"], nothing["products"]) == (False, [], [])
    counter.send(counter.sell(product, batch, 10))
    changes = counter.ask_for_changes(nothing["cursor"])
    assert [(one["batch_id"], one["units"]) for one in changes["batches"]] == [(batch, 0)], (
        "sold out, but it can still be in a hand"
    )
    assert changes["seen"] == {str(counter.counter_id): 1}
    assert list(changes["own_serials"].values()) == [1]
    freeze(shop, batch)
    assert [one["recall"] for one in counter.ask_for_changes(changes["cursor"])["batches"]] == ["frozen"]


def test_a_slow_change_is_not_forgotten(shop: ComplianceShop, counter: SyncedCounter) -> None:
    """A delivery begins first and is finished last. A counter that asked in between must hear of it later."""
    product, batch = shop.billing.add_batch(10)
    _, quick_batch = shop.billing.add_batch(7)
    start = counter.ask_for_changes()["cursor"]
    with connect_as_app(shop.billing.app_url) as slow:
        with shop.work(slow):
            record_movement(
                slow,
                shop.tenant_id,
                shop.billing.pharmacy.movement(quantity=5, product_id=product, batch_id=batch),
            )
            freeze(shop, quick_batch)
            between = counter.ask_for_changes(start)
            assert quick_batch in [one["batch_id"] for one in between["batches"]]
            assert batch not in [one["batch_id"] for one in between["batches"]]
    after = counter.ask_for_changes(between["cursor"])
    assert (batch, 15) in [(one["batch_id"], one["units"]) for one in after["batches"]]


def test_a_sale_and_a_delivery_never_wait_for_each_other(shop: ComplianceShop) -> None:
    """The sale has the audit log and goes on to the batch that the delivery has just touched. The delivery wants the audit log."""
    (_, batch), (_, sold) = shop.billing.add_batch(10), shop.billing.add_batch(10)
    with psycopg.connect(shop.billing.admin_url) as delivery, psycopg.connect(shop.billing.admin_url) as sale:
        delivery.execute("SELECT touch_batch(%s, %s)", (shop.tenant_id, batch))
        sale.execute("SELECT touch_batch(%s, %s)", (shop.tenant_id, sold))
        sale.execute("SET LOCAL lock_timeout = '2s'")
        sale.execute("SELECT touch_batch(%s, %s)", (shop.tenant_id, batch))


def test_a_new_law_sends_everything_again(
    shop: ComplianceShop, counter: SyncedCounter, migrated_url: str
) -> None:
    shop.billing.add_batch(10)
    cursor = counter.ask_for_changes()["cursor"]
    with psycopg.connect(migrated_url) as admin:
        admin.execute("UPDATE compliance_rules SET ends_on = ends_on WHERE rule_key = 'expiry.expired'")
    assert counter.ask_for_changes(cursor)["is_full"] is True
    assert counter.ask_for_changes(2**62)["is_full"] is True, "the database was restored from a backup"


def test_expired_batches_without_stock_are_left_out(shop: ComplianceShop, counter: SyncedCounter) -> None:
    _, expired = shop.billing.add_batch(3, expires_on=date(2026, 1, 31))
    product, gone = shop.billing.add_batch(3, expires_on=date(2026, 1, 31))
    before = counter.ask_for_changes()["cursor"]
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        change = shop.billing.pharmacy.movement(
            movement_type="adjusted", quantity=-3, reason="thrown away", product_id=product, batch_id=gone
        )
        record_movement(connection, shop.tenant_id, change)
    assert [one["batch_id"] for one in counter.ask_for_changes()["batches"]] == [expired]
    # A counter that knows it with 3 units has to hear of the 0.
    assert [(one["batch_id"], one["units"]) for one in counter.ask_for_changes(before)["batches"]] == [
        (gone, 0)
    ]


def test_the_key_of_the_shop_is_only_for_its_own_people(shop: ComplianceShop, counter: SyncedCounter) -> None:
    assert len(counter.ask_for_changes()["lan_key"]) == 64
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection, ActingAs("auditor")):
        row = connection.execute("SELECT count(*) FROM shop_secrets").fetchone()
    assert row == (0,)


def test_a_repeated_request_waits_and_stores_nothing_twice(
    shop: ComplianceShop, counter: SyncedCounter
) -> None:
    """A line breaks, and the counter sends the same bills again while the first request still works. The second one waits, then knows them all."""
    product, batch = shop.billing.add_batch(100)
    events = [counter.sell(product, batch, 1) for _ in range(5)]
    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(lambda _: counter.send(*events), range(2)))
    assert sorted(answers) == [["known"] * 5, ["stored"] * 5]
    assert stock(shop, batch) == 95


def test_an_error_of_the_very_last_statement_undoes_the_whole_sale(
    shop: ComplianceShop, counter: SyncedCounter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody reads the answer of the last statement. Its error must still arrive before the sale is saved."""
    product, batch = shop.billing.add_batch(100)
    first, second = counter.sell(product, batch, 1), counter.sell(product, batch, 1)
    real = sales.append_entry

    def broken_entry(connection: Connection, *_: Any) -> None:
        monkeypatch.setattr(sales, "append_entry", real)  # Only the first sale fails.
        connection.execute("SELECT 1 / 0")

    monkeypatch.setattr(sales, "append_entry", broken_entry)
    assert counter.send(first, second) == ["parked", "stored"]
    assert stock(shop, batch) == 99
    assert shop.ask("SELECT count(*) FROM bills WHERE tenant_id = %s", shop.tenant_id) == 1
    problem = "SELECT problem FROM parked_events WHERE counter_id = %s AND sequence = 1"
    assert "division by zero" in shop.ask(problem, counter.counter_id)


def with_three_lines(sale: Event) -> Event:
    """The same sale, but with its line three times."""
    content = json.loads(sale.content)
    total = content["total_paise"] * 3
    payable = (total + 50) // 100 * 100
    return changed(
        sale,
        lines=content["lines"] * 3,
        total_paise=total,
        payable_paise=payable,
        round_off_paise=payable - total,
        payments={"cash": payable},
    )


def count_crossings(trace: Path) -> int:
    """How often the sender had to wait for the database. libpq marks every message: F goes to the database, B comes back."""
    directions = [
        line.split("\t")[0] for line in trace.read_text().splitlines() if line[:2] in ("F\t", "B\t")
    ]
    return sum(
        1 for before, after in zip(directions, directions[1:], strict=False) if (before, after) == ("F", "B")
    )


def test_a_waiting_bill_crosses_the_network_only_a_few_times(
    shop: ComplianceShop, counter: SyncedCounter, tmp_path: Path
) -> None:
    """Counted, not timed, so that the result is the same on every computer. Every crossing takes more than a millisecond on the owner's laptop."""
    product, batch = shop.billing.add_batch(1_000)
    crossings = []
    for bills in (1, 11):
        trace = tmp_path / f"{bills}.txt"
        events = [with_three_lines(counter.sell(product, batch, 1)) for _ in range(bills)]
        with trace.open("w") as file:

            def watch(connection: Connection, file: Any = file) -> None:
                connection.pgconn.trace(file.fileno())
                connection.pgconn.set_trace_flags(Trace.SUPPRESS_TIMESTAMPS)

            assert counter.send(*events, prepare=watch) == ["stored"] * bills
        crossings.append(count_crossings(trace))
    # The difference: what is needed once per request does not count.
    per_bill = (crossings[1] - crossings[0]) / 10
    assert 1 <= per_bill <= 16  # 23 before 28 December 2026. Without a new medicine: 15.


def test_every_trip_to_the_database_is_one_message(
    shop: ComplianceShop, counter: SyncedCounter, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Several small messages in a row are kept back by some forwarders, 40 ms each time (cloud/database/rows.py). psycopg sends them here only."""

    def refuse(*_: Any, **__: Any) -> None:
        raise AssertionError("sends several messages before it reads an answer")

    monkeypatch.setattr(psycopg.Connection, "pipeline", refuse)
    monkeypatch.setattr(psycopg.Cursor, "executemany", refuse)
    product, batch = shop.billing.add_batch(100)
    finding = {"rule_key": "batch_in_date", "outcome": "warn", "citation": "x", "detail": "y"}
    sale = counter.sell(product, batch, 1)
    line = json.loads(sale.content)["lines"][0] | {"findings": [finding]}
    assert counter.send(changed(sale, lines=[line])) == ["stored"]
