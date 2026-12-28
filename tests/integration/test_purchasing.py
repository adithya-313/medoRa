"""Orders, deliveries, claims, stock counts and supplier facts with a real database."""

from __future__ import annotations

import itertools
import uuid
from datetime import date, timedelta
from typing import Any

import psycopg
import pytest

from cloud.database.connection import ActingAs
from cloud.purchasing import claims, orders
from cloud.purchasing.claims import (
    add_credit,
    close_claim,
    create_claim,
    list_claims,
    match_credit,
    near_expiry,
    read_claim,
    send_claim,
)
from cloud.purchasing.facts import deliveries_by_supplier, reorder_list, scoreboard
from cloud.purchasing.invoices import store_purchase
from cloud.purchasing.orders import (
    CLOSED,
    DRAFT,
    PART_RECEIVED,
    RECEIVED,
    SENT,
    OrderLine,
    PurchaseError,
    create_order,
    list_orders,
    read_order,
    step_to,
)
from cloud.stock.counts import (
    CountError,
    count_batch,
    decide_count,
    list_counts,
    read_count,
    start_count,
    submit_count,
)
from cloud.stock.ledger import record_movement
from tests.support.billing_world import make_billing_shop
from tests.support.purchase_world import TODAY, Buyer

pytestmark = pytest.mark.integration
PHARMACIST = ActingAs("pharmacist")


@pytest.fixture
def buyer(migrated_url: str, app_url: str) -> Buyer:
    """A new pharmacy."""
    return Buyer(make_billing_shop(migrated_url, app_url))


# --- Orders


def bring_to(buyer: Buyer, product: uuid.UUID, state: str) -> uuid.UUID:
    """An order in a certain state, reached only with allowed steps."""
    if state == DRAFT:
        order: uuid.UUID = buyer.do(
            create_order,
            buyer.tenant_id,
            buyer.shop_id,
            buyer.supplier_id,
            [OrderLine(product, 100, 8000)],
            TODAY,
            "test",
        )
        return order
    order = buyer.order((product, 100))
    if state in (PART_RECEIVED, RECEIVED):
        buyer.buy(buyer.line(product, 5 if state == PART_RECEIVED else 10), order_id=order)
    if state == CLOSED:
        buyer.do(step_to, order, CLOSED, "test", reason="cancelled")
    return order


@pytest.mark.parametrize(("start", "wanted"), list(itertools.product(orders.STEPS, repeat=2)))
def test_every_step_of_an_order(buyer: Buyer, start: str, wanted: str) -> None:
    """All 25 pairs: the program and, asked directly, the database allow the same steps and no others."""
    order = bring_to(buyer, buyer.product(), start)
    arguments: dict[str, Any] = {"through": "file", "reason": "because"}
    if orders.may_step(start, wanted):
        buyer.do(step_to, order, wanted, "test", **arguments)
        assert buyer.shop.ask("SELECT state FROM purchase_orders WHERE order_id = %s", (order,)) == wanted
        return
    with pytest.raises(PurchaseError) as error:
        buyer.do(step_to, order, wanted, "test", **arguments)
    assert error.value.code == "wrong_step"
    if start != wanted:
        with pytest.raises(psycopg.errors.CheckViolation):
            buyer.do(
                lambda connection: connection.execute(
                    "UPDATE purchase_orders SET state = %s WHERE order_id = %s", (wanted, order)
                )
            )


def test_what_a_step_needs(buyer: Buyer) -> None:
    """A day and a way for sending; a reason for giving up on goods."""
    product = buyer.product()
    order = buyer.do(
        create_order,
        buyer.tenant_id,
        buyer.shop_id,
        buyer.supplier_id,
        [OrderLine(product, 100)],
        None,
        "test",
    )
    for arguments in (
        {"through": "printed"},
        {"expected_on": TODAY},
        {"expected_on": TODAY, "through": "marg"},
    ):
        with pytest.raises(PurchaseError, match="agreed day"):
            buyer.do(step_to, order, SENT, "test", **arguments)
    buyer.do(step_to, order, SENT, "test", through="printed", expected_on=TODAY)
    with pytest.raises(PurchaseError, match="say why"):
        buyer.do(step_to, order, CLOSED, "test", reason="  ")


def test_an_order_is_complete_when_every_product_is(buyer: Buyer) -> None:
    """Free strips do not count, and too much of one product does not replace another one."""
    one, two = buyer.product(), buyer.product()
    order = buyer.order((one, 100), (two, 50))
    first = buyer.buy(buyer.line(one, 20), buyer.line(two, 4, free_packs=1), order_id=order)
    assert first.order_state == PART_RECEIVED
    second = buyer.buy(buyer.line(two, 1), order_id=order)
    assert second.order_state == RECEIVED
    found = buyer.do(read_order, order, TODAY)
    assert [line["received_units"] for line in found["lines"]] == [200, 50]


def test_overdue_orders_come_first_with_a_text(buyer: Buyer) -> None:
    """v1's notification, rebuilt: how many days, and a sentence for the supplier."""
    product = buyer.product()
    buyer.order((product, 10), expected_on=TODAY + timedelta(days=1))
    late = buyer.order((product, 10), expected_on=TODAY - timedelta(days=3))
    listed = buyer.do(list_orders, buyer.shop_id, TODAY, only_open=True)
    assert [(row["order_id"] == late, row["days_overdue"]) for row in listed] == [(True, 3), (False, 0)]
    assert "3 days late" in buyer.do(read_order, late, TODAY)["reminder"]


# --- Deliveries


def test_a_delivery_brings_stock_with_free_goods_and_what_was_missing(buyer: Buyer) -> None:
    """10 + 1 strips on the invoice, 105 tablets in the box."""
    product = buyer.product()
    stored = buyer.buy(buyer.line(product, 10, free_packs=1, received_units=105))
    assert (stored.total_paise, stored.mismatches) == (84_000, ("5 fewer in the box than on the invoice",))
    assert buyer.shop.stock_of(product) == 105
    assert (
        buyer.shop.ask("SELECT action FROM audit_log WHERE entity_id = %s", (str(stored.purchase_id),))
        == "purchase.booked"
    )


def test_the_same_delivery_twice_counts_once(buyer: Buyer) -> None:
    """Pressed twice gives the same answer; the same paper typed again is refused."""
    product = buyer.product()
    invoice = buyer.invoice(buyer.line(product), invoice_number="S-1")
    first = buyer.do(store_purchase, buyer.tenant_id, invoice)
    again = buyer.do(store_purchase, buyer.tenant_id, invoice)
    assert (again.purchase_id, again.was_repeated) == (first.purchase_id, True)
    with pytest.raises(psycopg.errors.UniqueViolation):
        buyer.buy(buyer.line(product), invoice_number="S-1")
    assert buyer.shop.stock_of(product) == 100


def test_a_known_batch_with_another_expiry_is_stopped(buyer: Buyer) -> None:
    """One of the two is a typing mistake, and nothing of the delivery is booked."""
    product, other = buyer.product(), buyer.product()
    buyer.buy(buyer.line(product))
    for change in ({"expires_on": date(2028, 7, 31)}, {"mrp_paise": 10_600}):
        with pytest.raises(PurchaseError) as error:
            buyer.buy(buyer.line(other), buyer.line(product, **change))
        assert error.value.code == "batch_differs"
    assert (buyer.shop.stock_of(product), buyer.shop.stock_of(other)) == (100, 0)


def test_goods_of_another_supplier_do_not_fill_an_order(buyer: Buyer) -> None:
    """And a closed order takes nothing any more."""
    product = buyer.product()
    order = buyer.order((product, 100))
    other = buyer.shop.ask(
        "INSERT INTO suppliers (tenant_id, name) VALUES (%s, 'Other') RETURNING supplier_id",
        (buyer.tenant_id,),
    )
    with pytest.raises(PurchaseError) as error:
        buyer.buy(buyer.line(product), order_id=order, supplier_id=other)
    assert error.value.code == "other_order"
    buyer.do(step_to, order, CLOSED, "test", reason="cancelled")
    with pytest.raises(PurchaseError) as error:
        buyer.buy(buyer.line(product), order_id=order)
    assert error.value.code == "wrong_step"


# --- Claims


def claim_of(buyer: Buyer, *expiries: int) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """A draft with one batch per number of days until the expiry, each 10 strips for ₹80 plus 5%."""
    products = [buyer.product() for _ in expiries]
    buyer.buy(
        *(
            buyer.line(product, expires_on=TODAY + timedelta(days=days))
            for product, days in zip(products, expiries, strict=True)
        )
    )
    listed = buyer.do(near_expiry, buyer.shop_id, TODAY)
    claim: uuid.UUID = buyer.do(
        create_claim, buyer.tenant_id, buyer.shop_id, [row["batch_id"] for row in listed], TODAY, "test"
    )
    return claim, products


def test_from_near_expiry_to_the_credit_note(buyer: Buyer) -> None:
    """The whole way with real amounts: two batches are claimed, the supplier pays in two parts."""
    far = buyer.product()
    buyer.buy(buyer.line(far))
    claim, products = claim_of(buyer, 30, 60)
    assert (
        buyer.do(near_expiry, buyer.shop_id, TODAY) == []
    )  # Both are on the draft; the third one is good for years.
    assert buyer.do(send_claim, buyer.tenant_id, claim, "test") == 2 * 84_000
    assert [buyer.shop.stock_of(product) for product in (*products, far)] == [0, 0, 100]

    later = TODAY + timedelta(days=45)
    (listed,) = buyer.do(list_claims, buyer.shop_id, later)
    assert (listed["age_group"], listed["missing_paise"]) == ("31 to 60 days", 168_000)
    credit, matched = buyer.do(
        add_credit, buyer.tenant_id, buyer.shop_id, buyer.supplier_id, "CN-1", later, 100_000, "test"
    )
    assert matched is None  # Another amount: a person decides.
    assert buyer.do(match_credit, credit, claim, "test") == claims.PART_CREDITED
    _, matched = buyer.do(
        add_credit, buyer.tenant_id, buyer.shop_id, buyer.supplier_id, "CN-2", later, 68_000, "test"
    )
    assert matched == claim  # Exactly what was missing.
    # A third note for a claim that is paid in full belongs to something else.
    third, _ = buyer.do(
        add_credit, buyer.tenant_id, buyer.shop_id, buyer.supplier_id, "CN-3", later, 500, "test"
    )
    with pytest.raises(PurchaseError) as error:
        buyer.do(match_credit, third, claim, "test")
    assert error.value.code == "wrong_step"
    found = buyer.do(read_claim, claim, later)
    assert (found["state"], found["missing_paise"], sum(note["is_used"] for note in found["credits"])) == (
        claims.CREDITED,
        0,
        2,
    )


def test_what_cannot_be_claimed(buyer: Buyer) -> None:
    """Sold since the draft; twice; used credit notes; a close without a reason."""
    claim, products = claim_of(buyer, 30)
    batch = buyer.shop.ask(
        "SELECT batch_id FROM batches WHERE batch_number = 'B1' AND product_id = %s", (products[0],)
    )
    with pytest.raises(PurchaseError) as error:
        buyer.do(create_claim, buyer.tenant_id, buyer.shop_id, [batch], TODAY, "test")
    assert error.value.code == "lines"
    count = buyer.do(start_count, buyer.tenant_id, buyer.shop_id, uuid.uuid4(), "one")
    buyer.do(count_batch, buyer.tenant_id, count, batch, 90, "broken")
    buyer.do(submit_count, count, "one")
    buyer.do(decide_count, buyer.tenant_id, count, True, uuid.uuid4(), "two")
    with pytest.raises(PurchaseError) as error:
        buyer.do(send_claim, buyer.tenant_id, claim, "test")
    assert error.value.code == "not_enough"
    with pytest.raises(PurchaseError) as error:
        buyer.do(close_claim, claim, "", "test")
    assert error.value.code == "no_reason"
    buyer.do(close_claim, claim, "written again", "test")
    credit, _ = buyer.do(
        add_credit, buyer.tenant_id, buyer.shop_id, buyer.supplier_id, "CN-1", TODAY, 100, "test"
    )
    with pytest.raises(PurchaseError) as error:
        buyer.do(match_credit, credit, claim, "test")
    assert error.value.code == "wrong_step"


@pytest.mark.parametrize(("start", "wanted"), list(itertools.product(claims.STEPS, repeat=2)))
def test_every_step_of_a_claim_in_the_database(buyer: Buyer, start: str, wanted: str) -> None:
    """The database refuses the same steps as the program, even if somebody writes the state directly."""
    claim, _ = claim_of(buyer, 30)
    if start != claims.DRAFT and start != claims.CLOSED:
        buyer.do(send_claim, buyer.tenant_id, claim, "test")
    if start in (claims.PART_CREDITED, claims.CREDITED):
        amount = 100 if start == claims.PART_CREDITED else 84_000
        credit, matched = buyer.do(
            add_credit, buyer.tenant_id, buyer.shop_id, buyer.supplier_id, "CN", TODAY, amount, "test"
        )
        if matched is None:
            buyer.do(match_credit, credit, claim, "test")
    if start == claims.CLOSED:
        buyer.do(close_claim, claim, "no", "test")
    statement = "UPDATE expiry_claims SET state = %s, sent_at = coalesce(sent_at, now()), claimed_paise = coalesce(claimed_paise, 1), closed_at = now(), close_reason = 'x' WHERE claim_id = %s"
    if start == wanted:
        return
    if wanted in claims.STEPS[start]:
        buyer.do(lambda connection: connection.execute(statement, (wanted, claim)))
    else:
        with pytest.raises(psycopg.errors.CheckViolation):
            buyer.do(lambda connection: connection.execute(statement, (wanted, claim)))


# --- Counting the shelf


def test_a_count_needs_two_people_and_changes_only_the_difference(buyer: Buyer) -> None:
    """The example of the description: the books say 100, 97 are there, 10 are sold in between. 87 are left."""
    product, batch = buyer.shop.add_batch(100)
    same, same_batch = buyer.shop.add_batch(50)
    one, two = uuid.uuid4(), uuid.uuid4()
    count = buyer.do(start_count, buyer.tenant_id, buyer.shop_id, one, "one")
    with pytest.raises(CountError, match="books say 100"):
        buyer.do(count_batch, buyer.tenant_id, count, batch, 97, None)
    assert buyer.do(count_batch, buyer.tenant_id, count, batch, 97, "strip torn") == -3
    assert buyer.do(count_batch, buyer.tenant_id, count, same_batch, 50, None) == 0
    buyer.do(submit_count, count, "one")
    with pytest.raises(CountError) as error:
        buyer.do(decide_count, buyer.tenant_id, count, True, one, "one")
    assert error.value.code == "own_count"
    assert buyer.shop.stock_of(product) == 100  # Nothing changes before the approval.
    movement = buyer.shop.pharmacy.movement(
        "adjusted", -10, product_id=product, batch_id=batch, idempotency_key=uuid.uuid4(), reason="x"
    )

    buyer.do(record_movement, buyer.tenant_id, movement)
    assert buyer.do(decide_count, buyer.tenant_id, count, True, two, "two") == 1
    assert (buyer.shop.stock_of(product), buyer.shop.stock_of(same)) == (87, 50)
    with pytest.raises(CountError, match="approved"):
        buyer.do(decide_count, buyer.tenant_id, count, True, two, "two")


def test_a_rejected_count_changes_nothing_and_can_be_seen(buyer: Buyer) -> None:
    """Also: what was never counted is proposed first."""
    _, batch = buyer.shop.add_batch(100)
    count = buyer.do(start_count, buyer.tenant_id, buyer.shop_id, uuid.uuid4(), "one")
    assert [row["batch_id"] for row in buyer.do(read_count, count)["to_count"]] == [batch]
    with pytest.raises(CountError) as error:
        buyer.do(submit_count, count, "one")
    assert error.value.code == "empty"
    buyer.do(count_batch, buyer.tenant_id, count, batch, 1, "?")
    buyer.do(submit_count, count, "one")
    assert buyer.do(decide_count, buyer.tenant_id, count, False, uuid.uuid4(), "two") == 0
    (listed,) = buyer.do(list_counts, buyer.shop_id)
    assert (listed["state"], listed["differences"]) == ("rejected", 1)
    assert buyer.shop.ask("SELECT count(*) FROM stock_movements WHERE batch_id = %s", (batch,)) == 1


# --- What we know about suppliers


def test_deliveries_become_facts(buyer: Buyer) -> None:
    """Days, amounts, expiry and mismatches of one order; ten strips too many of one do not replace the other."""
    one, two = buyer.product(), buyer.product()
    order = buyer.order((one, 100), (two, 100), expected_on=TODAY - timedelta(days=2))
    buyer.buy(
        buyer.line(one, 20, expires_on=TODAY + timedelta(days=365)),
        buyer.line(two, 5, received_units=45),
        order_id=order,
    )
    (fact,) = buyer.do(deliveries_by_supplier, TODAY - timedelta(days=100))[buyer.supplier_id]
    assert (fact.expected_on, fact.delivered_on) == (TODAY - timedelta(days=2), TODAY)
    assert (fact.ordered_units, fact.received_units, fact.has_mismatch) == (200, 145, True)
    assert fact.months_left == pytest.approx(12, abs=0.1)


def test_the_scoreboard(buyer: Buyer) -> None:
    """A supplier without orders is unknown and stands last; the dearer one shows by how much; missing goods cost margin."""
    product = buyer.product()
    cheap = buyer.shop.ask(
        "INSERT INTO suppliers (tenant_id, name) VALUES (%s, 'A cheap one') RETURNING supplier_id",
        (buyer.tenant_id,),
    )
    buyer.shop.ask(
        "INSERT INTO suppliers (tenant_id, name) VALUES (%s, 'Never used') RETURNING supplier_id",
        (buyer.tenant_id,),
    )
    buyer.buy(buyer.line(product, pack_price_paise=10_000))
    buyer.buy(buyer.line(product, pack_price_paise=8000), supplier_id=cheap)
    buyer.order((product, 20), price=8000, expected_on=TODAY - timedelta(days=10))
    board = {row["supplier"]: row for row in buyer.do(scoreboard, TODAY)}
    assert board["Never used"]["score"] is None and board["Never used"]["level"] == "unknown"
    used = next(row for row in board.values() if row["supplier_id"] == buyer.supplier_id)
    assert (used["price_ratio"], board["A cheap one"]["price_ratio"]) == (1.25, 0.8)
    assert used["recent_failures"] == 1 and used["success_percent"] == 0
    assert used["lost_margin_paise"] == 2 * (10_500 - 8000)
    assert used["network"] is None  # Only one pharmacy: nothing is told about others.


def test_other_pharmacies_stay_invisible_and_the_network_only_speaks_for_five(
    migrated_url: str, app_url: str
) -> None:
    """The same supplier (GSTIN) sells to six pharmacies. Everybody sees own orders only; the sum appears from five on."""
    gstin = "32AAACN1234F1Z5"
    buyers = [Buyer(make_billing_shop(migrated_url, app_url)) for _ in range(5)]
    with psycopg.connect(migrated_url) as admin:
        for one in buyers:
            admin.execute("UPDATE suppliers SET gstin = %s WHERE supplier_id = %s", (gstin, one.supplier_id))

    def buy_late(one: Buyer) -> None:
        product = one.product()
        order = one.order((product, 100), expected_on=TODAY - timedelta(days=5))
        one.buy(one.line(product), order_id=order)

    for one in buyers[:4]:
        buy_late(one)

    def network() -> Any:
        return next(
            row["network"]
            for row in buyers[0].do(scoreboard, TODAY)
            if row["supplier_id"] == buyers[0].supplier_id
        )

    assert network() is None
    buy_late(buyers[4])
    assert network() == {"pharmacies": 5, "orders": 5, "late_share": 1.0, "days_late": 5.0, "fill_rate": 1.0}
    assert sum(len(found) for found in buyers[0].do(deliveries_by_supplier, date(2020, 1, 1)).values()) == 1


def test_what_to_order(buyer: Buyer) -> None:
    """10 tablets a day, 20 left, 4 days until goods come: order for 18 days, minus what is there, in whole strips."""
    product = buyer.product()
    buyer.buy(buyer.line(product, 32))
    with psycopg.connect(buyer.shop.admin_url) as admin, buyer.shop.work(admin):
        admin.execute("ALTER TABLE stock_movements DISABLE TRIGGER stock_movements_need_bill")
        admin.execute(
            "INSERT INTO stock_movements (tenant_id, shop_id, product_id, batch_id, movement_type, quantity, actor, idempotency_key, occurred_at) "
            "SELECT tenant_id, %s, product_id, batch_id, 'sold', -300, 'test', gen_random_uuid(), %s FROM batches WHERE batch_number = 'B1' AND product_id = %s",
            (buyer.shop_id, TODAY - timedelta(days=5), product),
        )
        admin.execute("ALTER TABLE stock_movements ENABLE TRIGGER stock_movements_need_bill")
    (wanted,) = buyer.do(reorder_list, buyer.shop_id, TODAY)
    assert (wanted["units_per_day"], wanted["days_left"], wanted["packs"], wanted["supplier_id"]) == (
        10.0,
        2.0,
        16,
        buyer.supplier_id,
    )
    buyer.order((product, 100))
    assert buyer.do(reorder_list, buyer.shop_id, TODAY) == []  # Enough is on the way.


def test_a_cashier_cannot_buy(buyer: Buyer) -> None:
    """The database itself refuses, whatever the program does."""
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        buyer.do(
            create_order,
            buyer.tenant_id,
            buyer.shop_id,
            buyer.supplier_id,
            [OrderLine(buyer.product(), 10)],
            TODAY,
            "test",
            acting_as=ActingAs("cashier"),
        )
