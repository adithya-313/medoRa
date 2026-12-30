"""The numbers of the owner app against bills, invoices and the ledger: day, risk, score, goals and the value report."""

from __future__ import annotations

import dataclasses
import random
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg
import pytest

from cloud.api.owner_routes import inspection_period
from cloud.billing.customers import CustomerDetails, add_customer
from cloud.billing.storage import WantedLine
from cloud.compliance.facts import INDIA
from cloud.owner import plans, readiness
from cloud.owner.customers import by_day, due_refills, with_names
from cloud.owner.day import day_numbers
from cloud.owner.facts import health_facts
from cloud.owner.risk import money_at_risk
from cloud.owner.value import Proof, value_report
from cloud.owner.value_check import check_report
from cloud.purchasing.claims import add_credit, create_claim, near_expiry, send_claim
from cloud.reports.sales import margin_report, sales_report
from tests.support.compliance_world import make_compliance_shop, new_prescription
from tools.trial.history import History, at

pytestmark = pytest.mark.integration
# A day in the middle of a month that is over, so that nothing depends on the time at which the tests run.
DAY = (datetime.now(INDIA).date().replace(day=1) - timedelta(days=1)).replace(day=20)
MONTH = DAY.replace(day=1)
FAR = DAY + timedelta(days=700)


def before(days: int) -> date:
    """A day before DAY."""
    return DAY - timedelta(days=days)


@pytest.fixture
def shop(migrated_url: str, app_url: str) -> History:
    """A new pharmacy."""
    return History(make_compliance_shop(migrated_url, app_url))


def otc(shop: History, name: str = "Tablets") -> UUID:
    """A product without prescription."""
    return shop.world.add_medicine({}, name)


def test_the_day_agrees_with_the_reports(shop: History) -> None:
    """Two days with sales, odd prices and returns. Until midnight, the owner's numbers are those of the sales and margin reports."""
    chance = random.Random(21)  # noqa: S311  # Only test data.
    products = [otc(shop, f"P{number}") for number in range(3)]
    for product in products:
        shop.deliver(
            product, 90, before(20), expires_on=FAR, price=chance.randint(5_000, 9_000), free_packs=7
        )
    for day in (before(7), DAY):
        for _ in range(12):
            line = WantedLine(chance.choice(products), chance.randint(1, 20), chance.choice([0, 0, 750]))
            bill = shop.sell(at(day, chance.randint(8, 21), 30), line, pay=chance.choice(["cash", "upi"]))
            if chance.random() < 0.3:
                shop.give_back(bill.bill_id, {1: 1}, at(day, 22))
    last_moment = at(DAY, 23, 59)
    found = shop.do(day_numbers, shop.world.shop_id, last_moment)
    for prefix, day in (("", DAY), ("last_week_", before(7))):
        sales = shop.do(sales_report, shop.world.shop_id, day, day)
        margin = shop.do(margin_report, shop.world.shop_id, day, day)
        assert found[f"{prefix}sold_paise"] == sales["payable_paise"] > 0
        assert found[f"{prefix}profit_paise"] == margin["margin_paise"]
    assert found["bills"] == 12
    assert [one["day"] for one in found["week"]] == [before(days) for days in range(6, -1, -1)]
    assert [one["profit_paise"] for one in found["week"]] == [0] * 6 + [found["profit_paise"]]
    assert sum(hour["paise"] for hour in found["hours"]) == found["sold_paise"]
    upi = [way["amount_paise"] for way in shop.do(sales_report, shop.world.shop_id, DAY, DAY)["payments"] if way["method"] == "upi"]  # fmt: skip
    assert found["upi_paise"] == sum(upi)


def test_today_is_compared_with_last_week_until_the_same_time(shop: History) -> None:
    """At 3 pm, last week's evening does not count, but is drawn."""
    product = otc(shop)
    shop.deliver(product, 90, before(20), expires_on=FAR)
    for day, hour in ((before(7), 10), (before(7), 19), (DAY, 11)):
        shop.sell(at(day, hour), WantedLine(product, 10))
    found = shop.do(day_numbers, shop.world.shop_id, at(DAY, 15))
    assert found["sold_paise"] == found["last_week_sold_paise"]
    assert [hour["hour"] for hour in found["hours"]] == list(range(10, 20))
    assert found["hours"][-1]["last_week_paise"] == found["sold_paise"]


def test_money_at_risk_is_the_value_of_the_claims(shop: History) -> None:
    """Week by week, expired apart, and the same total as the return notes would ask for."""
    product = otc(shop)
    batches = {
        days: shop.deliver(product, 2 + days % 3, before(30), expires_on=DAY + timedelta(days=days))
        for days in (0, 6, 7, 55, 56)
    }
    gone = shop.deliver(product, 1, before(30), expires_on=before(2))
    found = shop.do(money_at_risk, shop.world.shop_id, DAY)
    rows = {row["batch_id"]: row["value_paise"] for row in shop.do(near_expiry, shop.world.shop_id, DAY, 55)}
    assert batches[56] not in rows
    assert found["expired_paise"] == rows.pop(gone)
    assert found["risk_paise"] == sum(rows.values()) == sum(found["weeks"])
    assert [week > 0 for week in found["weeks"]] == [True, True, False, False, False, False, False, True]
    assert found["weeks"][0] == rows[batches[0]] + rows[batches[6]]


def test_waste_is_counted_whether_it_lies_there_or_was_thrown_away(shop: History) -> None:
    """Three batches expired: one is still on the shelf, one was thrown away, one went back to the supplier in time."""
    product = otc(shop)
    batches = [shop.deliver(product, 1, before(60), expires_on=before(5)) for _ in range(3)]
    shop.correct(product, batches[1], -10, at(before(3)), kind="expired")
    shop.correct(product, batches[2], -10, at(before(10)), kind="returned")
    facts = shop.do(health_facts, shop.world.shop_id, DAY)
    assert facts.lost_paise == 2 * 8_000
    assert shop.do(plans.wasted, shop.world.shop_id, MONTH, DAY) == 2 * 8_000
    # On its last day a batch is not lost yet.
    assert shop.do(plans.wasted, shop.world.shop_id, MONTH, before(5)) == 0


def test_the_facts_of_the_score_by_hand(shop: History) -> None:
    """A small shop of which every number can be counted on paper."""
    pills = otc(shop, "Pills")
    first = shop.deliver(pills, 3, before(29), expires_on=FAR)  # 30 tablets, gone after 6 sales of 5
    for days in (28, 26, 24, 22, 20, 18):
        shop.sell(at(before(days)), WantedLine(pills, 5))
    shop.deliver(pills, 2, before(8), expires_on=FAR)
    facts = shop.do(health_facts, shop.world.shop_id, DAY)
    assert (facts.days_with_sales, facts.prescription_sales, facts.late_recalls) == (6, 0, 0)
    # 30 evenings, of which the 10 from the 18th day before to the 9th day before were empty.
    assert (facts.wanted_days, facts.stocked_days, facts.empty_now) == (30, 20, 0)
    assert facts.shelf_paise == 2 * 8_000 and facts.risk_paise == 0
    # Three strips: sold for ₹105.00 with 5% GST inside, bought for ₹80.00.
    assert (facts.sales_paise, facts.margin_paise) == (30_000, 30_000 - 24_000)
    assert shop.world.ask("SELECT count(*) FROM stock_movements WHERE batch_id = %s", first) == 7


def test_the_past_stays_as_it_was(shop: History) -> None:
    """The score of an earlier evening does not change when something happens later. Otherwise the trend would be worthless."""
    pills = otc(shop)
    shop.deliver(pills, 30, before(40), expires_on=DAY + timedelta(days=30))
    for days in range(30, 9, -1):
        shop.sell(at(before(days)), WantedLine(pills, 3))
    earlier = shop.do(health_facts, shop.world.shop_id, before(9))
    shop.sell(at(before(8)), WantedLine(pills, 100))
    shop.deliver(pills, 5, before(7), expires_on=FAR)
    assert shop.do(health_facts, shop.world.shop_id, before(9)) == earlier
    assert shop.do(health_facts, shop.world.shop_id, DAY) != earlier


def test_an_incomplete_sale_costs_points_and_a_day(shop: History) -> None:
    """The pharmacist comes at 8. One antibiotic is sold at 7:30, one at noon on another day."""
    medicine = shop.world.add_medicine({"Azithromycin": "500 mg"})
    shop.deliver(medicine, 5, before(12), expires_on=FAR)
    for days, hour, minute in ((10, 7, 30), (5, 12, 0)):
        written = new_prescription(prescribed_on=before(days + 1))
        shop.sell(at(before(days), hour, minute), WantedLine(medicine, 5), prescription=written)
    facts = shop.do(health_facts, shop.world.shop_id, DAY)
    assert (facts.prescription_sales, facts.incomplete_sales) == (2, 1)
    assert shop.do(plans.complete_days, shop.world.shop_id, MONTH, DAY) == (1, 2)
    assert shop.do(plans.complete_days, shop.world.shop_id, before(9), DAY) == (1, 1)
    light = shop.do(readiness.inspection_light, shop.world.shop_id, DAY)
    assert "the approval does not belong to the time of the sale" in str(light["points"])


def test_the_light_says_what_is_wrong_and_how_to_put_it_right(shop: History) -> None:
    """From red to green, one thing after the other."""

    def codes() -> tuple[str, list[str]]:
        found = shop.do(readiness.inspection_light, shop.world.shop_id, DAY)
        assert all(point["fix"] and point["problem"] for point in found["points"])
        return found["light"], [point["code"] for point in found["points"]]

    product = otc(shop)
    batch = shop.deliver(product, 1, before(30), expires_on=before(1))
    assert codes() == ("red", ["licence", "expired"])
    shop.move("UPDATE shops SET drug_licence_number = 'KL-1' WHERE shop_id = %s", shop.world.shop_id)
    assert codes() == ("red", ["expired"])
    shop.correct(product, batch, -10, at(DAY), kind="expired")
    assert codes() == ("green", [])
    # Nobody has ended the shift, but after 14 hours it is over.
    shop.move(
        "UPDATE duty_shifts SET started_at = now() - interval '15 hours' WHERE shop_id = %s",
        shop.world.shop_id,
    )
    assert codes() == ("amber", ["duty"])


def test_a_silent_counter_and_an_old_backup(shop: History) -> None:
    """Live only if every counter in use was heard; safe only if each has a fresh backup. A counter of last year does not matter."""
    now = at(DAY)

    def counter(letter: str, seen: datetime, backup: datetime | None) -> None:
        shop.move(
            "INSERT INTO counters (tenant_id, counter_id, shop_id, letter, last_seen_at, last_backup_at) VALUES (%s, gen_random_uuid(), %s, %s, %s, %s)",
            shop.world.tenant_id, shop.world.shop_id, letter, seen, backup,
        )  # fmt: skip

    def state() -> tuple[bool, bool, datetime | None]:
        found = shop.do(readiness.data_safety, shop.world.shop_id, now)
        return found["is_live"], found["is_backed_up"], found["seen_at"]

    assert state() == (False, False, None)
    counter("A", now - timedelta(minutes=1), now - timedelta(hours=20))
    counter("Z", now - timedelta(days=90), None)
    assert state() == (True, True, now - timedelta(minutes=1))
    counter("B", now - timedelta(minutes=30), None)
    assert state() == (False, False, now - timedelta(minutes=30))


def test_refills_that_are_due(shop: History) -> None:
    """A customer with a rhythm of 30 days is on the list; one who came once, and an anonymous one, are not."""
    medicine = otc(shop, "Telma")
    shop.deliver(medicine, 50, before(120), expires_on=FAR)
    regular, once = (shop.do(add_customer, shop.world.tenant_id, CustomerDetails(name), "test") for name in ("Joseph", "Mary"))  # fmt: skip
    for days in (88, 58, 28):
        shop.sell(at(before(days)), WantedLine(medicine, 10), customer_id=regular)
        shop.sell(at(before(days), 13), WantedLine(medicine, 10))
    shop.sell(at(before(28), 14), WantedLine(medicine, 10), customer_id=once)
    found = shop.do(with_names, shop.do(due_refills, shop.world.shop_id, DAY))
    assert [(row["customer"], row["product"][:5], row["expected_on"]) for row in found] == [("Joseph", "Telma", DAY + timedelta(days=2))]  # fmt: skip


def test_refills_are_spread_over_the_days() -> None:
    """Late ones stand under today, and the 7th day shares the last place."""
    refills = [{"expected_on": DAY + timedelta(days=days)} for days in (-7, -1, 0, 3, 6, 7)]
    assert by_day(refills, DAY) == [3, 0, 0, 1, 0, 0, 2]


def busy_month(shop: History) -> dict[str, Any]:
    """A month in which medoRa helped in every way, and some things that must not be counted."""
    world = shop.world
    strips, syrup, old = otc(shop, "Strips"), otc(shop, "Syrup"), otc(shop, "Old")
    # 1. Money back for goods that expire. The credit note of the month before does not count.
    claimed = [shop.deliver(old, 2, before(60), expires_on=DAY + timedelta(days=20 + place)) for place in range(2)]  # fmt: skip
    for batch, day in zip(claimed, (before(3), before(25)), strict=True):
        claim = shop.do(create_claim, world.tenant_id, world.shop_id, [batch], before(30), "test")
        asked = shop.do(send_claim, world.tenant_id, claim, "test")
        shop.do(add_credit, world.tenant_id, world.shop_id, world.billing.pharmacy.supplier_id, f"CN-{day}", day, asked, "test")  # fmt: skip
    # 2. The owner asks to sell a batch first: one strip was sold before that, two after it.
    soon = shop.deliver(syrup, 5, before(40), expires_on=DAY + timedelta(days=10), free_packs=1)
    shop.sell(at(before(12)), WantedLine(syrup, 10))
    shop.ask_to_sell_first(soon, at(before(10)))
    for days in (8, 4):
        shop.sell(at(before(days)), WantedLine(syrup, 10))
    # 3. An order comes while two strips are left. The shelf would have been empty from the 5th day before on.
    shop.deliver(strips, 4, before(30), expires_on=FAR)
    shop.sell(at(before(15)), WantedLine(strips, 20))
    shop.deliver(strips, 10, before(9), expires_on=FAR + timedelta(days=1), price=7_000, ordered=True)
    kept = shop.sell(at(before(7)), WantedLine(strips, 25))  # 20 could come from the old stock, 5 are saved
    shop.sell(at(before(5)), WantedLine(strips, 10))  # 10 saved
    shop.sell(at(before(2)), WantedLine(strips, 10))  # after the wait: not saved
    # 4. A customer who comes back every 30 days.
    joseph = shop.do(add_customer, world.tenant_id, CustomerDetails("Joseph"), "test")
    telma = otc(shop, "Telma")
    shop.deliver(telma, 50, before(110), expires_on=FAR)
    for days in (100, 70, 40, 10):
        shop.sell(at(before(days)), WantedLine(telma, 10), customer_id=joseph)
    return {"kept": kept, "soon": soon, "strips": strips}


def report_of(shop: History) -> dict[str, Any]:
    """The report of the month until DAY."""
    report: dict[str, Any] = shop.do(value_report, shop.world.shop_id, MONTH, DAY)
    return report


def test_the_value_report_by_hand(shop: History) -> None:
    """Every amount calculated on paper."""
    busy_month(shop)
    report = report_of(shop)
    amounts: dict[str, list[tuple[int, int]]] = {}
    for proof in report["proofs"]:
        amounts.setdefault(proof.kind, []).append((proof.units, proof.paise))
    # Two strips for ₹80.00 with 5% GST = ₹168.00.
    assert amounts["credit"] == [(0, 16_800)]
    # 5 + 1 strips for ₹400.00, so a strip has cost ₹66.67; two strips were sold after the request.
    assert amounts["sold_first"] == [(10, 6_667), (10, 6_667)]
    # A strip sells for ₹100.00 without GST and has cost ₹70.00 in the new batch.
    assert amounts["stockout"] == [(5, 1_500), (10, 3_000)]
    assert amounts["refill"] == [(10, 10_500)]
    assert (report["expiry_paise"], report["stockout_paise"], report["total_paise"]) == (
        30_134,
        4_500,
        34_634,
    )
    assert (report["complete_days"], report["open_days"]) == (8, 8)
    assert shop.do(check_report, shop.world.shop_id, report) == []


def test_goods_that_come_back_are_not_counted(shop: History) -> None:
    """The customer returns the strip that an order had made possible."""
    world = busy_month(shop)
    shop.give_back(world["kept"].bill_id, {1: 20, 2: 5}, at(before(6)))
    report = report_of(shop)
    # Now the old stock lasts for the other two sales, so the order has saved nothing.
    assert [proof for proof in report["proofs"] if proof.kind == "stockout"] == []
    assert shop.do(check_report, shop.world.shop_id, report) == []


def test_only_the_part_that_stayed_sold_is_counted(shop: History) -> None:
    """10 tablets are sold after the owner's request and 4 of them come back: 6 are saved."""
    syrup = otc(shop)
    batch = shop.deliver(syrup, 5, before(40), expires_on=DAY + timedelta(days=10))
    shop.ask_to_sell_first(batch, at(before(10)))
    bill = shop.sell(at(before(8)), WantedLine(syrup, 10))
    shop.give_back(bill.bill_id, {1: 4}, at(before(7)))
    report = report_of(shop)
    assert [(proof.units, proof.paise) for proof in report["proofs"]] == [(6, 4_800)]
    assert shop.do(check_report, shop.world.shop_id, report) == []


def test_one_sale_has_only_one_reason(shop: History) -> None:
    """An order came in time, and its goods expire soon and were sold first. The same sale must not earn twice."""
    pills = otc(shop)
    shop.deliver(pills, 1, before(30), expires_on=DAY + timedelta(days=5))
    batch = shop.deliver(pills, 9, before(9), expires_on=DAY + timedelta(days=6), ordered=True)
    shop.ask_to_sell_first(batch, at(before(8)))
    shop.sell(at(before(7)), WantedLine(pills, 10))
    shop.sell(at(before(6)), WantedLine(pills, 10))
    report = report_of(shop)
    assert [(proof.kind, proof.units) for proof in report["proofs"]] == [("sold_first", 10)]
    assert shop.do(check_report, shop.world.shop_id, report) == []


def test_a_request_after_the_sale_explains_nothing(shop: History) -> None:
    """The report was made, and then the time of the request turns out to be later than the sales."""
    world = busy_month(shop)
    report = report_of(shop)
    shop.move("UPDATE pharmacist_tasks SET created_at = %s WHERE batch_id = %s", at(DAY), world["soon"])
    problems = shop.do(check_report, shop.world.shop_id, report)
    assert len(problems) == 2 and all("nobody had asked" in problem for problem in problems)


def change(report: dict[str, Any], kind: str, **values: Any) -> dict[str, Any]:
    """The report with one wrong proof. The sums are made to fit, so that only the ledger can notice it."""
    proofs: list[Proof] = list(report["proofs"])
    place = next(number for number, proof in enumerate(proofs) if proof.kind == kind)
    before_paise = proofs[place].paise
    proofs[place] = dataclasses.replace(proofs[place], **values)
    more = proofs[place].paise - before_paise
    name = {"credit": "expiry_paise", "sold_first": "expiry_paise", "stockout": "stockout_paise", "refill": "refill_paise"}[kind]  # fmt: skip
    total = report["total_paise"] + (0 if kind == "refill" else more)
    return report | {"proofs": proofs, name: report[name] + more, "total_paise": total}


def test_the_check_finds_every_wrong_number(shop: History) -> None:
    """The exit gate only means something if the check can fail. Each kind of mistake is made once."""
    busy_month(shop)
    report = report_of(shop)
    first = next(proof for proof in report["proofs"] if proof.kind == "stockout")
    # A task about another batch.
    other = shop.deliver(otc(shop), 1, before(9), expires_on=DAY + timedelta(days=9))
    shop.ask_to_sell_first(other, at(before(9)))
    task = shop.world.ask("SELECT task_id FROM pharmacist_tasks WHERE batch_id = %s", other)
    wrong: dict[str, dict[str, Any]] = {
        "a credit note with another amount": change(report, "credit", paise=16_900),
        "more units than were sold": change(report, "sold_first", units=11, paise=7_333),
        "a wrong cost": change(report, "sold_first", paise=6_700),
        "nobody had asked": change(report, "sold_first", reason_id=task),
        "a wrong profit": change(report, "stockout", paise=1_600),
        "a wrong price": change(report, "refill", paise=10_600),
        "a bill that does not exist": change(report, "refill", document="K9/2627/999999"),
        "a wrong sum": report | {"expiry_paise": report["expiry_paise"] + 1},
        "a wrong total": report | {"total_paise": report["total_paise"] + 1},
        "a sale counted twice": report | {"proofs": [*report["proofs"], first], "stockout_paise": 6_000, "total_paise": report["total_paise"] + 1_500},
        "a day too much": report | {"open_days": 9},
    }  # fmt: skip
    missed = [name for name, bad in wrong.items() if not shop.do(check_report, shop.world.shop_id, bad)]
    assert missed == []


def test_random_months_always_agree_with_the_ledger(shop: History) -> None:
    """One wild month: 90 sales, orders, requests, returns. The report must agree with the ledger to the paisa, whatever comes out."""
    chance = random.Random(22)  # noqa: S311  # Only test data.
    products = [otc(shop, f"R{number}") for number in range(4)]
    for product in products:
        shop.deliver(product, 12, before(55), expires_on=DAY + timedelta(days=chance.randint(1, 50)), price=chance.randint(4_000, 9_500), free_packs=chance.randint(0, 3))  # fmt: skip
    customers = [shop.do(add_customer, shop.world.tenant_id, CustomerDetails(f"C{number}"), "test") for number in range(3)]  # fmt: skip
    for days in range(50, -1, -1):
        day = before(days)
        if chance.random() < 0.15:
            shop.deliver(chance.choice(products), chance.randint(1, 9), day, expires_on=DAY + timedelta(days=chance.randint(5, 400)), price=chance.randint(4_000, 9_500), ordered=chance.random() < 0.8)  # fmt: skip
        if chance.random() < 0.15:
            rows = [row for row in shop.do(near_expiry, shop.world.shop_id, day, 50) if row["days_left"] >= 0]
            if rows:
                shop.ask_to_sell_first(chance.choice(rows)["batch_id"], at(day, 9, 30))
        for hour in chance.sample(range(10, 21), 2):
            product = chance.choice(products)
            stock = shop.world.billing.stock_of(product)
            try:
                bill = shop.sell(at(day, hour), WantedLine(product, chance.randint(1, 14)), customer_id=chance.choice([None, *customers]))  # fmt: skip
            except Exception as error:  # noqa: BLE001  # Nothing left, or only expired goods: then this customer goes home.
                assert getattr(error, "code", None) in {"not_enough", "expired", "no_stock"}, (error, stock)
                continue
            if chance.random() < 0.1:
                shop.give_back(bill.bill_id, {1: 1}, at(day, 21))
    report = report_of(shop)
    assert {proof.kind for proof in report["proofs"]} >= {"sold_first", "stockout"}
    assert shop.do(check_report, shop.world.shop_id, report) == []
    sold = shop.do(margin_report, shop.world.shop_id, MONTH, DAY)
    assert report["stockout_paise"] < sold["margin_paise"]


def test_goals_are_measured_with_the_reports(shop: History) -> None:
    """Sales of the month so far, and an impossible goal."""
    product = otc(shop)
    shop.deliver(product, 9, before(40), expires_on=FAR)
    for days in (30, 3):
        shop.sell(at(before(days)), WantedLine(product, 10))
    shop.do(plans.save_goal, shop.world.tenant_id, shop.world.shop_id, MONTH, "sales", 21_000, "Lakshmi")
    found = {goal["kind"]: goal for goal in shop.do(plans.read_goals, shop.world.shop_id, MONTH, DAY)}
    assert found["sales"]["progress"]["reached"] == 10_500
    assert [month["reached"] for month in found["sales"]["history"][-2:]] == [10_500, 10_500]
    assert found["waste"]["progress"] is None
    with pytest.raises(psycopg.errors.CheckViolation):
        shop.do(plans.save_goal, shop.world.tenant_id, shop.world.shop_id, MONTH, "complete_days", 32, "Lakshmi")  # fmt: skip
    shop.do(plans.save_goal, shop.world.tenant_id, shop.world.shop_id, MONTH, "sales", None, "Lakshmi")
    assert shop.do(plans.read_goals, shop.world.shop_id, MONTH, DAY)[0]["progress"] is None


def test_the_papers_cover_the_month_before_and_this_one() -> None:
    """Also over New Year."""
    assert inspection_period(date(2027, 1, 5)) == (date(2026, 12, 1), date(2027, 1, 5))
