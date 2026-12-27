"""Recalls: which batches are frozen, that no recalled unit is sold, and what the shop records about it."""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest

from cloud.billing.fefo import BatchChoiceError
from cloud.billing.storage import WantedLine, create_bill
from cloud.compliance.facts import SaleBlockedError
from cloud.compliance.pages import ShopHeader, recall_page
from cloud.database.connection import ActingAs, connect_as_app
from cloud.recalls.__main__ import main
from cloud.recalls.inbox import (
    ImportResult,
    RecallError,
    decide,
    import_alerts,
    note_step,
    open_recalls,
    read_hold,
    return_deadline,
    return_to_supplier,
    store_alerts,
)
from cloud.recalls.readers import Alert
from tests.recalls.test_alert_lists import NSQ_TITLES, make_csv, nsq_row
from tests.support.compliance_world import (
    ComplianceShop,
    load_rules_into,
    make_compliance_shop,
    new_prescription,
)

pytestmark = pytest.mark.integration
EXPIRY = date(2029, 1, 31)


@pytest.fixture(scope="module")
def loaded(migrated_url: str) -> str:
    """A database with the real laws."""
    load_rules_into(migrated_url)
    return migrated_url


@pytest.fixture
def shop(loaded: str, app_url: str) -> ComplianceShop:
    """A new pharmacy."""
    return make_compliance_shop(loaded, app_url)


def new_batch_number() -> str:
    """A batch number that no other test uses, without characters that look alike."""
    return "".join("ACEFHJKMNP"[int(digit)] for digit in str(uuid.uuid4().int)[:10]) + "7"


def alert(batch_number: str, **changes: Any) -> Alert:
    """An alert about Telmisartan tablets."""
    values: dict[str, Any] = {
        "source": "cdsco",
        "kind": "nsq",
        "product_name": "Telmisartan Tablets IP 40 mg",
        "batch_number": batch_number,
        "manufacturer": "Bennet Pharmaceuticals Ltd, Baddi",
        "manufactured_on": None,
        "expires_on": EXPIRY,
        "reason": "fails Dissolution",
        "reference": f"test {uuid.uuid4()}",
        "source_url": None,
        "published_on": date(2026, 11, 30),
    } | changes
    return Alert(**values)


def publish(shop: ComplianceShop, *alerts: Alert) -> ImportResult:
    """Import public alerts, as the import program does."""
    with psycopg.connect(shop.billing.admin_url) as admin:
        return import_alerts(admin, alerts)


def state_of(shop: ComplianceShop, batch_id: UUID) -> str | None:
    """The state that counts now, as the shop sees it."""
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        row = connection.execute("SELECT state FROM batch_recall(%s)", (batch_id,)).fetchone()
    return None if row is None else str(row[0])


def hold_of(shop: ComplianceShop, batch_id: UUID) -> int:
    """The number of the only hold of a batch."""
    return int(shop.ask("SELECT hold_id FROM batch_holds WHERE batch_id = %s", batch_id))


# --- What is frozen


@pytest.mark.parametrize(
    ("shelf", "changes", "expected"),
    [
        # Our product is a brand; the alert names the ingredient.
        ({}, {}, "frozen"),
        ({}, {"batch_number": lambda number: f"{number[:4].lower()}-{number[4:]} "}, "frozen"),
        ({}, {"expires_on": None, "manufacturer": None}, "frozen"),
        ({"expires_on": None}, {}, "frozen"),
        # Brand in the alert, and nobody has entered our ingredients.
        ({"strengths": {}, "name": "Telma 40"}, {"product_name": "Tablets (Telma 40)"}, "frozen"),
        # Another expiry: perhaps a misprint, perhaps another medicine. A person looks.
        ({}, {"expires_on": date(2027, 5, 31)}, "possible"),
        # A scanned list: O instead of 0 and the like. Never frozen by a computer.
        ({}, {"was_read_exactly": False}, "possible"),
        ({"suffix": "10"}, {"batch_number": lambda number: number[:-2] + "IO"}, "possible"),
        # Same number, but another medicine.
        ({"strengths": {"Paracetamol": "500 mg"}, "name": "Dolo 650"}, {}, "possible"),
        (
            {"strengths": {"Paracetamol": "500 mg"}, "name": "Dolo 650"},
            {"expires_on": date(2027, 5, 31)},
            None,
        ),
        ({}, {"batch_number": lambda number: number + "X"}, None),
    ],
)
def test_which_batches_an_alert_hits(
    shop: ComplianceShop, shelf: dict[str, Any], changes: dict[str, Any], expected: str | None
) -> None:
    """The alert may come before or after the batch; the answer is the same."""
    for alert_first in (False, True):
        number = new_batch_number() + shelf.get("suffix", "")
        product = shop.add_medicine(
            shelf.get("strengths", {"Telmisartan": "40 mg"}), shelf.get("name", f"Telma {uuid.uuid4()}")
        )
        changed = {name: value(number) if callable(value) else value for name, value in changes.items()}
        warning = alert(**{"batch_number": number} | changed)
        if alert_first:
            publish(shop, warning)
        batch = shop.stock(product, batch_number=number, expires_on=shelf.get("expires_on", EXPIRY))
        if not alert_first:
            result = publish(shop, warning)
            assert (result.frozen_batches, result.possible_batches) == (
                expected == "frozen",
                expected == "possible",
            )
        assert state_of(shop, batch) == expected


def test_the_maker_and_the_expiry_are_enough_together(shop: ComplianceShop) -> None:
    """The alert says "Folic Acid", our product is called "FA 5" and has no ingredients entered."""
    with psycopg.connect(shop.billing.admin_url) as admin:
        row = admin.execute(
            "INSERT INTO manufacturers (name) VALUES (%s) RETURNING manufacturer_id",
            (f"Unicure Limited {uuid.uuid4().int}",),
        ).fetchone()
        assert row is not None
    for expiry, expected in ((EXPIRY, "frozen"), (None, "possible")):
        number = new_batch_number()
        batch = shop.stock(shop.add_medicine({}, "FA 5"), batch_number=number, manufacturer_id=row[0])
        publish(
            shop,
            alert(
                number,
                product_name="Folic Acid Tablets",
                manufacturer="Unicure India Ltd., Haridwar",
                expires_on=expiry,
            ),
        )
        assert state_of(shop, batch) == expected


def test_very_short_numbers_hit_nothing_by_themselves(shop: ComplianceShop) -> None:
    """In November 2026 a soap with the batch number "01" was on the list."""
    batch = shop.stock(shop.add_medicine({"Paracetamol": "500 mg"}), batch_number="01")
    publish(shop, alert("01", product_name="Herbal Soap", manufacturer=None, expires_on=None))
    assert state_of(shop, batch) is None


def test_one_alert_reaches_every_pharmacy_and_reading_twice_adds_nothing(loaded: str, app_url: str) -> None:
    """Exit gate: frozen in every affected shop, in the same moment."""
    shops = [make_compliance_shop(loaded, app_url) for _ in range(5)]
    product = shops[0].add_medicine({"Telmisartan": "40 mg"})
    number = new_batch_number()
    affected = [shop.stock(product, batch_number=number) for shop in shops[:4]]
    spared = shops[4].stock(product, batch_number=new_batch_number())
    warning = alert(number)
    assert publish(shops[0], warning) == ImportResult(1, 0, 4, 0)
    assert [state_of(shop, batch) for shop, batch in zip(shops[:4], affected, strict=True)] == ["frozen"] * 4
    assert state_of(shops[4], spared) is None
    assert state_of(shops[1], affected[0]) is None  # a pharmacy learns nothing about another one
    assert publish(shops[0], warning) == ImportResult(0, 1, 0, 0)


# --- Nothing recalled is sold


def test_a_frozen_batch_is_skipped_and_never_sold(shop: ComplianceShop) -> None:
    """The next good batch is taken by itself. Without one, the sale is refused, also by the database."""
    product = shop.add_medicine({"Paracetamol": "500 mg"})
    number = new_batch_number()
    bad = shop.stock(product, 30, batch_number=number, expires_on=date(2028, 1, 31))
    good = shop.stock(product, 10, expires_on=date(2029, 1, 31))
    publish(shop, alert(number, product_name="Paracetamol Tablets", expires_on=None))
    bill = shop.sell(product)
    assert shop.ask("SELECT batch_id FROM bill_lines WHERE bill_id = %s", bill.bill_id) == good
    with pytest.raises(BatchChoiceError):
        shop.sell(product)
    with pytest.raises(BatchChoiceError):
        shop.sell(WantedLine(product, 10, batch_id=bad, override_reason="customer wants it"))
    with (
        connect_as_app(shop.billing.app_url) as connection,
        pytest.raises(psycopg.errors.CheckViolation, match="recalled"),
        shop.work(connection),
    ):
        connection.execute(
            "INSERT INTO stock_movements (tenant_id, shop_id, product_id, batch_id, movement_type, quantity, actor, "
            "idempotency_key, occurred_at) VALUES (%s, %s, %s, %s, 'sold', -1, 'x', gen_random_uuid(), now())",
            (shop.tenant_id, shop.shop_id, product, bad),
        )


def test_a_possible_recall_only_warns(shop: ComplianceShop) -> None:
    product = shop.add_medicine({"Paracetamol": "500 mg"})
    number = new_batch_number()
    shop.stock(product, batch_number=number)
    publish(shop, alert(number, was_read_exactly=False, product_name="Paracetamol Tablets"))
    ((_, found),) = shop.sell(product).warnings
    assert found.rule_key == "recall.possible"
    assert found.detail is not None
    assert "fails Dissolution" in found.detail


def test_selling_and_freezing_at_the_same_moment(shop: ComplianceShop) -> None:
    """Cashiers sell without a break while the alert comes in. Every sale that was stored after the freeze would be a failure."""
    product = shop.add_medicine({"Paracetamol": "500 mg"})
    number = new_batch_number()
    batch = shop.stock(product, 5_000, batch_number=number)
    stop = threading.Event()
    failures: list[BaseException] = []

    def keep_selling() -> None:
        while not stop.is_set():
            try:
                shop.sell(product)
            except (BatchChoiceError, SaleBlockedError, psycopg.errors.CheckViolation):
                continue
            except BaseException as error:  # a deadlock, for example
                failures.append(error)
                return

    cashiers = [threading.Thread(target=keep_selling) for _ in range(6)]
    for cashier in cashiers:
        cashier.start()
    time.sleep(0.5)
    publish(shop, alert(number, product_name="Paracetamol Tablets"))
    sold_when_frozen = shop.ask(
        "SELECT count(*) FROM stock_movements WHERE batch_id = %s AND movement_type = 'sold'", batch
    )
    time.sleep(0.5)
    stop.set()
    for cashier in cashiers:
        cashier.join()
    assert failures == []
    assert sold_when_frozen > 0
    assert (
        shop.ask("SELECT count(*) FROM stock_movements WHERE batch_id = %s AND movement_type = 'sold'", batch)
        == sold_when_frozen
    )


def test_a_sale_and_a_freeze_wait_for_each_other(shop: ComplianceShop) -> None:
    """The same as above, step by step and without luck: whoever comes second waits until the first one has finished."""
    product = shop.add_medicine({"Paracetamol": "500 mg"})
    number = new_batch_number()
    shop.stock(product, batch_number=number)
    warning = alert(number, product_name="Paracetamol Tablets")
    with connect_as_app(shop.billing.app_url) as cashier:
        with shop.work(cashier):
            create_bill(cashier, shop.tenant_id, shop.bill(product))
            freezing = threading.Thread(target=publish, args=(shop, warning))
            freezing.start()
            freezing.join(0.5)
            assert freezing.is_alive()  # the sale is not finished yet, so the alert has to wait
        freezing.join(10)
        assert not freezing.is_alive()
    with pytest.raises(BatchChoiceError):
        shop.sell(product)

    second = new_batch_number()
    batch = shop.stock(product, batch_number=second)
    refused: list[str | None] = []

    def sell_around_the_program() -> None:
        with psycopg.connect(shop.billing.admin_url) as admin:
            try:
                admin.execute("SELECT set_config('app.tenant_id', %s, true)", (str(shop.tenant_id),))
                admin.execute(
                    "INSERT INTO stock_movements (tenant_id, shop_id, product_id, batch_id, movement_type, quantity, actor, "
                    "idempotency_key, occurred_at) VALUES (%s, %s, %s, %s, 'sold', -1, 'x', gen_random_uuid(), now())",
                    (shop.tenant_id, shop.shop_id, product, batch),
                )
            except psycopg.errors.CheckViolation as error:
                refused.append(error.diag.constraint_name)
                admin.rollback()

    with psycopg.connect(shop.billing.admin_url) as importer:
        import_alerts(importer, [alert(second, product_name="Paracetamol Tablets")])
        selling = threading.Thread(target=sell_around_the_program)
        selling.start()
        selling.join(0.5)
        assert selling.is_alive()
        importer.commit()
        selling.join(10)
    assert refused == ["stock_movements_batch_not_recalled"]


# --- What people do with a recall


def test_from_the_alert_to_the_empty_shelf(shop: ComplianceShop) -> None:
    """Sell 10, freeze, inform supplier and inspector, return 90, and print the record."""
    product = shop.add_medicine({"Cefixime": "200 mg"}, "Taxim-O <200>")
    number = new_batch_number()
    batch = shop.stock(product, 100, batch_number=number)
    shop.sell(product, prescription=new_prescription())
    publish(shop, alert(number, product_name="Cefixime Tablets", recall_class=2))
    hold = hold_of(shop, batch)
    key = uuid.uuid4()
    with connect_as_app(shop.billing.app_url) as connection:
        with shop.work(connection):
            (row,) = open_recalls(connection, shop.shop_id)
            assert (row["hold_id"], row["state"], row["units_in_stock"], row["supplier"]) == (
                hold,
                "frozen",
                90,
                "Supplier",
            )
            assert row["return_until"] - row["held_since"] == timedelta(days=10)
            for step in ("supplier_informed", "inspector_informed"):
                note_step(connection, shop.tenant_id, hold, shop.shop_id, step, "phone call", "Beena")
        for _ in range(2):  # the second time is a repeated request: nothing more leaves the shop
            with shop.work(connection):
                units = return_to_supplier(
                    connection, shop.tenant_id, hold, shop.shop_id, "note 55", key, "Beena"
                )
                assert units == 90
        with shop.work(connection):
            assert open_recalls(connection, shop.shop_id) == []
            record = read_hold(connection, shop.shop_id, hold)
        with pytest.raises(RecallError, match="no units"), shop.work(connection):
            return_to_supplier(connection, shop.tenant_id, hold, shop.shop_id, "again", uuid.uuid4(), "Beena")
    assert [(step["step"], step["units"]) for step in record["steps"]] == [
        ("supplier_informed", 90),
        ("inspector_informed", 90),
        ("returned_to_supplier", 90),
    ]
    assert (record["units_in_stock"], record["units_sold"]) == (0, 10)
    page = recall_page(ShopHeader("Asha", None, None), record, datetime.now(UTC))
    for text in (
        "Taxim-O &lt;200&gt;",
        number,
        "fails Dissolution",
        "note 55",
        "0 / 10",
        "inspector informed",
    ):
        assert text in page


def test_a_person_can_release_and_freeze_again(shop: ComplianceShop) -> None:
    """The newest decision counts, and the reason stays."""
    product = shop.add_medicine({"Paracetamol": "500 mg"})
    number = new_batch_number()
    batch = shop.stock(product, batch_number=number)
    publish(shop, alert(number, product_name="Paracetamol Tablets"))
    hold = hold_of(shop, batch)
    for decision, expected in (("released", None), ("frozen", "frozen"), ("released", None)):
        with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
            decide(connection, shop.tenant_id, hold, decision, "compared the packs", "Beena")
        assert state_of(shop, batch) == expected
    shop.sell(product)
    with connect_as_app(shop.billing.app_url) as connection:
        with pytest.raises(RecallError, match="frozen"), shop.work(connection):
            return_to_supplier(connection, shop.tenant_id, hold, shop.shop_id, "x", uuid.uuid4(), "Beena")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), shop.work(connection, shop.cashier):
            decide(connection, shop.tenant_id, hold, "released", "I want to sell it", "Manu")


def test_a_second_alert_freezes_again_after_a_release(shop: ComplianceShop) -> None:
    """Released means "this alert is about something else". A new alert is a new question."""
    number = new_batch_number()
    batch = shop.stock(shop.add_medicine({"Telmisartan": "40 mg"}), batch_number=number)
    publish(shop, alert(number))
    with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
        decide(connection, shop.tenant_id, hold_of(shop, batch), "released", "other maker", "Beena")
    assert state_of(shop, batch) is None
    publish(shop, alert(number, reason="fails Assay"))
    assert state_of(shop, batch) == "frozen"


def test_a_letter_only_concerns_the_pharmacy_that_got_it(loaded: str, app_url: str) -> None:
    """A pharmacy cannot freeze the shelves of its competitors, or publish an alert for everybody."""
    mine, other = make_compliance_shop(loaded, app_url), make_compliance_shop(loaded, app_url)
    product, number = mine.add_medicine({"Telmisartan": "40 mg"}), new_batch_number()
    batches = [shop.stock(product, batch_number=number) for shop in (mine, other)]
    letter = alert(number, source="manufacturer", kind="recall")
    with connect_as_app(app_url) as connection:
        with mine.work(connection):
            assert len(store_alerts(connection, [letter], mine.tenant_id)) == 1
        for owner in (None, other.tenant_id):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), mine.work(connection):
                store_alerts(connection, [alert(number)], owner)
        with other.work(connection):
            seen = connection.execute(
                "SELECT count(*) FROM safety_alerts WHERE reference = %s", (letter.reference,)
            ).fetchone()
            assert seen == (0,)
    assert [state_of(shop, batch) for shop, batch in zip((mine, other), batches, strict=True)] == [
        "frozen",
        None,
    ]


def test_holds_cannot_be_written_or_deleted_by_the_api(shop: ComplianceShop) -> None:
    number = new_batch_number()
    batch = shop.stock(shop.add_medicine({"Telmisartan": "40 mg"}), batch_number=number)
    publish(shop, alert(number))
    for statement in (
        "DELETE FROM batch_holds",
        "UPDATE batch_holds SET state = 'possible'",
        "DELETE FROM safety_alerts",
    ):
        with (
            connect_as_app(shop.billing.app_url) as connection,
            pytest.raises(psycopg.Error),
            shop.work(connection, ActingAs("owner")),
        ):
            connection.execute(statement)
    assert state_of(shop, batch) == "frozen"


def test_deadlines_follow_the_guidelines() -> None:
    """72 hours, 10 days, 30 days; without a class the shortest."""
    start = datetime(2026, 12, 1, tzinfo=UTC)
    assert [(return_deadline(start, group) - start).days for group in (1, 2, 3, None)] == [3, 10, 30, 3]


def test_the_import_command(shop: ComplianceShop, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A saved list goes in; rows that could not be used are named and change the exit code."""
    number = new_batch_number()
    batch = shop.stock(
        shop.add_medicine({"Letrozole": "2.5 mg"}), batch_number=number, expires_on=date(2028, 4, 30)
    )
    file = tmp_path / "november.csv"
    file.write_text(
        make_csv(NSQ_TITLES, nsq_row(batch=number), nsq_row("Soap", "Not Mentioned")), encoding="utf-8"
    )
    command = ["import", str(file), "--database", shop.billing.admin_url]
    assert main(command) == 3
    output = capsys.readouterr().out
    assert "november.csv: 1 new, 0 known, 1 batches frozen, 0 to look at" in output
    assert "left out: row 2 (Soap)" in output
    assert state_of(shop, batch) == "frozen"
    file.write_text(make_csv(NSQ_TITLES, nsq_row(batch=number)), encoding="utf-8")
    assert main(command) == 0
    assert "0 new, 1 known" in capsys.readouterr().out
