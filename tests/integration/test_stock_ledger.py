"""The stock ledger: correct for any sequence of movements, never editable, safe to send twice."""

from __future__ import annotations

import dataclasses
import threading
import uuid
from collections.abc import Generator
from contextlib import nullcontext
from datetime import datetime

import psycopg
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from cloud.audit.log import AuditFilter, read_page
from cloud.database.connection import Connection, connect_as_app, tenant_transaction
from cloud.stock.ledger import (
    IdempotencyConflictError,
    NewMovement,
    current_stock,
    record_movement,
    record_movements,
    record_transfer,
)
from tests.support.stock_reference import calculate_stock
from tests.support.store_data import OWNER, Pharmacy, add_pharmacy, add_product
from tools.testing.postgres import fetch_value

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def pharmacy(migrated_url: str) -> Pharmacy:
    """One pharmacy for the whole file. Most tests undo their own movements."""
    with psycopg.connect(migrated_url) as admin:
        return add_pharmacy(admin, "Ledger", add_product(admin, "Ledger product"))


@pytest.fixture
def app(app_url: str) -> Generator[Connection, None, None]:
    """A connection with the API's low-privilege login."""
    with connect_as_app(app_url) as connection:
        yield connection


# What can happen in a store: (kind, which shop, which batch, how much).
STORE_EVENTS = st.lists(
    st.tuples(
        st.sampled_from(
            ["received", "sold", "expired", "returned_in", "returned_out", "adjusted", "correct", "transfer"]
        ),
        st.sampled_from([0, 1]),
        st.sampled_from([0, 1]),
        st.integers(min_value=1, max_value=10**12),
    ),
    max_size=30,
)


def apply_event(
    connection: Connection, pharmacy: Pharmacy, event: tuple[str, int, int, int]
) -> list[NewMovement]:
    """Record one made-up event through the real program code and return the movements it stands for."""
    kind, shop_number, batch_number, amount = event
    shops = [pharmacy.shop_id, pharmacy.other_shop_id]
    if batch_number == 0:
        product_id, batch_id = pharmacy.shared_product_id, pharmacy.shared_batch_id
    else:
        product_id, batch_id = pharmacy.private_product_id, pharmacy.private_batch_id
    leaves_the_shop = kind in ("sold", "expired", "returned_out", "transfer")
    movement = dataclasses.replace(
        pharmacy.movement(),
        shop_id=shops[shop_number],
        product_id=product_id,
        batch_id=batch_id,
        quantity=-amount if leaves_the_shop else amount,
        movement_type={"returned_in": "returned", "returned_out": "returned", "transfer": "transferred"}.get(
            kind, kind
        ),
    )
    if kind == "transfer":
        other_shop = shops[1 - shop_number]
        record_transfer(connection, pharmacy.tenant_id, movement, other_shop)
        return [movement, dataclasses.replace(movement, shop_id=other_shop, quantity=amount)]
    if kind == "adjusted":
        movement = dataclasses.replace(movement, reason="stock count")
    if kind == "correct":
        # First a wrong movement, then the row that takes it back.
        wrong = dataclasses.replace(movement, movement_type="received")
        recorded = record_movement(connection, pharmacy.tenant_id, wrong)
        undo = dataclasses.replace(
            wrong,
            movement_type="adjusted",
            quantity=-amount,
            reason="typing mistake",
            corrects_movement_id=recorded.movement_id,
            idempotency_key=uuid.uuid4(),
        )
        record_movement(connection, pharmacy.tenant_id, undo)
        return [wrong, undo]
    record_movement(connection, pharmacy.tenant_id, movement)
    return [movement]


# The fixtures are shared by all examples on purpose: every example is undone at its end.
@settings(max_examples=150, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
@given(events=STORE_EVENTS)
def test_stock_equals_an_independent_calculation(
    app: Connection, pharmacy: Pharmacy, events: list[tuple[str, int, int, int]]
) -> None:
    """Property test: for any random sequence of events, the database and the reference calculator agree.

    Hypothesis invents 150 sequences and, if one fails, shortens it to the smallest one that still fails.
    """
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER), app.transaction(force_rollback=True):
        movements: list[NewMovement] = []
        for event in events:
            movements.extend(apply_event(app, pharmacy, event))
        expected = calculate_stock((m.shop_id, m.batch_id, m.quantity) for m in movements)
        actual: dict[tuple[uuid.UUID, uuid.UUID], int] = {}
        for shop_id in (pharmacy.shop_id, pharmacy.other_shop_id):
            for level in current_stock(app, shop_id):
                actual[(shop_id, level.batch_id)] = level.quantity
        assert actual == expected


@pytest.mark.parametrize(
    ("movement_type", "quantity", "changes", "broken_rule"),
    [
        ("received", -1, {}, "stock_movements_direction"),
        ("sold", 1, {}, "stock_movements_direction"),
        ("expired", 1, {}, "stock_movements_direction"),
        ("returned", 0, {}, "stock_movements_direction"),
        ("stolen", -1, {}, "stock_movements_direction"),
        ("adjusted", 5, {}, "stock_movements_adjustment_needs_reason"),
        ("adjusted", 5, {"reason": "  "}, "stock_movements_adjustment_needs_reason"),
        ("transferred", -5, {}, "stock_movements_transfer_link"),
        ("sold", -5, {"transfer_id": uuid.uuid4()}, "stock_movements_transfer_link"),
        ("sold", -5, {"corrects_movement_id": 1}, "stock_movements_correction_is_adjustment"),
        ("received", 5, {"actor": " "}, "stock_movements_actor_not_blank"),
    ],
)
def test_impossible_movements_are_refused(
    app: Connection,
    pharmacy: Pharmacy,
    movement_type: str,
    quantity: int,
    changes: dict[str, object],
    broken_rule: str,
) -> None:
    """Each movement breaks exactly one rule, and the database names that rule."""
    movement = pharmacy.movement(movement_type, quantity, **changes)
    with pytest.raises(psycopg.errors.CheckViolation) as error:
        with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
            record_movement(app, pharmacy.tenant_id, movement)
    assert error.value.diag.constraint_name == broken_rule


def test_half_a_transfer_is_refused(app: Connection, pharmacy: Pharmacy) -> None:
    """Stock that leaves one shop must arrive in the other; the check runs when the transaction ends."""
    half = pharmacy.movement("transferred", -5, transfer_id=uuid.uuid4())
    with pytest.raises(psycopg.errors.CheckViolation, match="does not add up to zero"):
        with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
            record_movement(app, pharmacy.tenant_id, half)


@pytest.mark.parametrize("statement", ["UPDATE {} SET actor = 'x'", "DELETE FROM {}", "TRUNCATE {} CASCADE"])
@pytest.mark.parametrize("table", ["stock_movements", "audit_log"])
def test_even_the_administrator_cannot_change_history_by_accident(
    app: Connection, migrated_url: str, pharmacy: Pharmacy, table: str, statement: str
) -> None:
    """The append-only triggers also stop accounts that are allowed to do everything."""
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        record_movement(app, pharmacy.tenant_id, pharmacy.movement())
    with psycopg.connect(migrated_url) as admin:
        with pytest.raises(psycopg.errors.RestrictViolation, match="only accepts new rows"):
            admin.execute(statement.format(table))


def test_sending_a_movement_twice_stores_it_once(app: Connection, pharmacy: Pharmacy) -> None:
    """The second copy gets the same number back and adds neither stock nor an audit entry."""
    movement = pharmacy.movement("received", 7)
    count = "SELECT (SELECT count(*) FROM stock_movements) + (SELECT count(*) FROM audit_log)"
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        first = record_movement(app, pharmacy.tenant_id, movement)
        rows_after_first = fetch_value(app, count)
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        second = record_movement(app, pharmacy.tenant_id, movement)
        assert fetch_value(app, count) == rows_after_first
    assert (first.already_recorded, second.already_recorded) == (False, True)
    assert first.movement_id == second.movement_id


def test_sending_a_transfer_twice_stores_it_once(app: Connection, pharmacy: Pharmacy) -> None:
    """Both halves of a repeated transfer are recognised."""
    outgoing = pharmacy.movement("transferred", -3)
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        first = record_transfer(app, pharmacy.tenant_id, outgoing, pharmacy.other_shop_id)
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        second = record_transfer(app, pharmacy.tenant_id, outgoing, pharmacy.other_shop_id)
    assert [half.movement_id for half in first] == [half.movement_id for half in second]
    assert all(half.already_recorded for half in second)


def test_one_key_for_two_different_movements_is_an_error(app: Connection, pharmacy: Pharmacy) -> None:
    """Silently dropping the second one would lose stock, so it is reported."""
    movement = pharmacy.movement("received", 7)
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        record_movement(app, pharmacy.tenant_id, movement)
    with pytest.raises(IdempotencyConflictError):
        with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
            record_movement(app, pharmacy.tenant_id, dataclasses.replace(movement, quantity=8))


def test_the_same_movement_from_two_connections_at_once_is_stored_once(
    app_url: str, app: Connection, pharmacy: Pharmacy
) -> None:
    """Eight tills send the same movement at the same moment; exactly one of them stores it."""
    movement = pharmacy.movement("received", 11)
    barrier = threading.Barrier(8)
    stored: list[bool] = []

    def send() -> None:
        """Wait for the others, then send."""
        with connect_as_app(app_url) as connection:
            barrier.wait(timeout=30)
            with tenant_transaction(connection, pharmacy.tenant_id, acting_as=OWNER):
                recorded = record_movement(connection, pharmacy.tenant_id, movement)
            stored.append(not recorded.already_recorded)

    threads = [threading.Thread(target=send) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(stored) == [False] * 7 + [True]


def test_a_movement_and_its_audit_entry_are_saved_together(app: Connection, pharmacy: Pharmacy) -> None:
    """The entry names the movement, and if the transaction fails, both disappear."""
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        recorded = record_movement(app, pharmacy.tenant_id, pharmacy.movement("sold", -2, reference="BILL-1"))
        wanted = AuditFilter(entity_type="stock_movement", entity_id=str(recorded.movement_id))
        entries = read_page(app, wanted)
    assert [(entry.action, entry.actor) for entry in entries] == [("stock.sold", "test")]
    assert '"quantity": -2' in entries[0].details
    assert '"reference": "BILL-1"' in entries[0].details

    count = "SELECT (SELECT count(*) FROM stock_movements), (SELECT count(*) FROM audit_log)"
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        before = app.execute(count).fetchone()
    with pytest.raises(RuntimeError, match="power cut"):
        with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
            record_movement(app, pharmacy.tenant_id, pharmacy.movement())
            raise RuntimeError("power cut")
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        assert app.execute(count).fetchone() == before


@pytest.mark.parametrize("in_one_go", [False, True])
def test_several_movements_at_once_are_recorded_like_single_ones(
    app: Connection, pharmacy: Pharmacy, in_one_go: bool
) -> None:
    """The answers and the audit entries stand in the order of the movements, and one that was known already gets no second entry."""
    known, first, second = pharmacy.movement(), pharmacy.movement("sold", -3), pharmacy.movement("sold", -4)
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        earlier = record_movement(app, pharmacy.tenant_id, known)
        with app.pipeline() if in_one_go else nullcontext():
            answers = record_movements(app, pharmacy.tenant_id, [first, known, second])
        entries = read_page(app, AuditFilter(entity_type="stock_movement"))
    assert [answer.already_recorded for answer in answers] == [False, True, False]
    assert answers[1].movement_id == earlier.movement_id
    # Newest first.
    wanted = [answers[2].movement_id, answers[0].movement_id, earlier.movement_id]
    assert [entry.entity_id for entry in entries[:3]] == [str(number) for number in wanted]
    assert ['"quantity": -4' in entries[0].details, '"quantity": -3' in entries[1].details] == [True, True]


def test_wrong_use_is_refused_before_it_reaches_the_database(app: Connection, pharmacy: Pharmacy) -> None:
    """A time without a zone, and calls to record_transfer that do not describe a transfer."""
    with tenant_transaction(app, pharmacy.tenant_id, acting_as=OWNER):
        with pytest.raises(ValueError, match="time zone"):
            naive = pharmacy.movement(occurred_at=datetime(2026, 1, 1))
            record_movement(app, pharmacy.tenant_id, naive)
        for wrong in (
            pharmacy.movement("sold", -1),
            pharmacy.movement("transferred", 1),
            pharmacy.movement("transferred", -1, transfer_id=uuid.uuid4()),
        ):
            with pytest.raises(ValueError, match="outgoing must be"):
                record_transfer(app, pharmacy.tenant_id, wrong, pharmacy.other_shop_id)
        with pytest.raises(ValueError, match="two different shops"):
            same_shop = pharmacy.movement("transferred", -1)
            record_transfer(app, pharmacy.tenant_id, same_shop, pharmacy.shop_id)
