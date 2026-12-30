"""Fills the trial shop with seven weeks of the past, so that the owner app has something to show.

What happens in it is written down below as small stories, one function each: an ordinary day, an order that came in time, a batch that was sold before it expired, goods
that went back to the supplier, a customer who comes every month, a day with many returned bills, and things that wait for the owner. Everything goes through the real
functions of the program (history.py), so ledger, bills and registers agree as in a real shop. The same seed gives the same shop, counted from the day on which it is made.

TO CHANGE THE SHOP: change a story or add one, and call it in write_past.
"""

from __future__ import annotations

import dataclasses
import random
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from cloud.billing.customers import CustomerDetails, add_customer
from cloud.billing.storage import WantedLine
from cloud.compliance.facts import INDIA
from cloud.database.connection import ActingAs
from cloud.owner import plans
from cloud.purchasing.claims import add_credit, create_claim, send_claim
from cloud.purchasing.orders import OrderLine, create_order
from cloud.stock import counts
from tests.support.compliance_world import new_prescription
from tools.trial.history import History, at, days_before
from tools.trial.shop import MEDICINES, TrialShop, last_day_of_month

SEED = 10
DAYS = 49
# Bills on a usual day. A real shop has twenty times as many, but then the trial would need half an hour to start.
USUAL_BILLS = (3, 6)
# Things that anybody may buy without a prescription, with the units a customer usually takes.
EVERY_DAY = {"Dolo 650": 15, "Dolo 500": 15, "Ascoril syrup": 100, "Hot water bottle": 1}
ANTIBIOTIC, ANTIBIOTIC_UNITS = "Azithral 500", 5
# Name -> units in a pack and printed price, from the list of the trial shop.
PACKS = {name: (int(changes["units_per_pack"]), mrp) for name, _, changes, mrp in MEDICINES}
# What a pharmacy pays of the printed price, in percent.
COST_PERCENT = 72


@dataclasses.dataclass(frozen=True)
class Past:
    """The shop while its past is written."""

    shop: TrialShop
    history: History
    now: datetime
    chance: random.Random

    @property
    def today(self) -> date:
        """The day on which the trial starts, in Kerala."""
        return self.now.astimezone(INDIA).date()

    def ago(self, days: int) -> date:
        """An earlier day."""
        return days_before(self.today, days)

    def actor(self, name: str) -> str:
        """As the API writes a person into a bill."""
        world = self.shop.world
        person = {"Beena": world.on_duty.person_id, "Manu": world.cashier.person_id}[name]
        return f"{name} ({person})"

    def medicine(self, name: str, **changes: Any) -> UUID:
        """A medicine that only the stories need, so that the amounts of one story never depend on another."""
        return self.shop.world.add_medicine({}, name, **changes)

    def sell(self, when: datetime, product_id: UUID, units: int, name: str = "Manu", **changes: Any) -> UUID | None:  # fmt: skip
        """Sell something, unless the moment has not come yet. Returns the bill."""
        if when >= self.now:
            return None
        pay = "upi" if self.chance.random() < 0.6 else "cash"
        bill = self.history.sell(
            when, WantedLine(product_id, units), actor=self.actor(name), pay=pay, **changes
        )
        return bill.bill_id


def make_first_stock_old(past: Past) -> None:
    """The trial shop's own stock arrived "now" and cost nothing. Here it came before everything else, for a usual price."""
    shop_id = past.shop.world.shop_id
    past.history.move(
        "UPDATE batches SET purchase_price_paise = mrp_paise * %s / 100 WHERE tenant_id = %s",
        COST_PERCENT, past.shop.world.tenant_id,
    )  # fmt: skip
    past.history.move(
        "UPDATE stock_movements SET occurred_at = %s WHERE shop_id = %s", at(past.ago(DAYS + 5), 9), shop_id
    )
    past.history.move("UPDATE shops SET drug_licence_number = 'KL-EKM-20B-1001' WHERE shop_id = %s", shop_id)


def weekly_delivery(past: Past, day: date) -> None:
    """On Mondays the supplier brings as much as a week usually needs."""
    for name in (*EVERY_DAY, ANTIBIOTIC):
        units, mrp = PACKS[name]
        far = last_day_of_month(day + timedelta(days=600))
        past.history.deliver(past.shop.products[name], 18, day, expires_on=far, price=mrp * COST_PERCENT // 100, mrp=mrp, units_per_pack=units)  # fmt: skip


def ordinary_day(past: Past, day: date) -> None:
    """Some bills between 9 am and 9 pm, most of them in the evening, and one antibiotic with its prescription."""
    products = past.shop.products
    if day.weekday() == 0:
        weekly_delivery(past, day)
    for _ in range(past.chance.randint(*USUAL_BILLS)):
        name = past.chance.choice(list(EVERY_DAY))
        hour = past.chance.choice([9, 10, 11, 12, 16, 17, 18, 18, 19, 19, 20])
        who = past.chance.choice(["Manu", "Beena"])
        past.sell(at(day, hour, past.chance.randint(0, 59)), products[name], EVERY_DAY[name], who)
    paper = new_prescription(prescribed_on=days_before(day, 1), patient_name=past.chance.choice(["Ravi Kumar", "Anitha S", "Thomas K"]))  # fmt: skip
    past.sell(at(day, 11, 30), products[ANTIBIOTIC], ANTIBIOTIC_UNITS, "Beena", prescription=paper)


def order_in_time(past: Past) -> None:
    """Shelcal: two strips were left when the order came. Without it the shelf would have been empty."""
    shelcal = past.medicine("Shelcal 500")
    far = past.today + timedelta(days=500)
    past.history.deliver(shelcal, 6, past.ago(40), expires_on=far, price=9_000, mrp=12_500)
    past.sell(at(past.ago(20), 17), shelcal, 40)
    past.history.deliver(shelcal, 20, past.ago(12), expires_on=far + timedelta(days=30), price=9_000, mrp=12_500, ordered=True)  # fmt: skip
    for days in (11, 10, 9):
        past.sell(at(past.ago(days), 18), shelcal, 20)


def sold_before_it_expired(past: Past) -> None:
    """Cough lozenges: the owner asked the counter to sell them first, and it did."""
    lozenges = past.medicine("Cough lozenges")
    batch = past.history.deliver(lozenges, 8, past.ago(45), expires_on=past.today + timedelta(days=25), price=3_800, mrp=5_500)  # fmt: skip
    past.history.ask_to_sell_first(batch, at(past.ago(14), 9))
    for days in (13, 11, 8, 6):
        past.sell(at(past.ago(days), 19), lozenges, 10)


def returned_to_the_supplier(past: Past) -> None:
    """Eye drops: they went back in time, and a credit note came for them."""
    world, history = past.shop.world, past.history
    drops = past.medicine("Eye drops", dosage_form="oral_liquid", base_unit="ml", units_per_pack=10)
    batch = history.deliver(drops, 12, past.ago(47), expires_on=past.today + timedelta(days=12), price=6_500, mrp=9_000)  # fmt: skip
    claim = history.do(create_claim, world.tenant_id, world.shop_id, [batch], past.ago(18), past.actor("Beena"))  # fmt: skip
    asked = history.do(send_claim, world.tenant_id, claim, past.actor("Beena"))
    supplier = world.billing.pharmacy.supplier_id
    history.do(add_credit, world.tenant_id, world.shop_id, supplier, "CN-118", past.ago(8), asked, "Lakshmi")


def still_at_risk(past: Past) -> None:
    """What the owner can still save today: one batch of this week, two of the next weeks."""
    for name, packs, days, price in (("Vitamin C 500", 4, 5, 3_000), ("Baby cereal", 3, 22, 21_000), ("Insulin syringes", 10, 40, 1_800)):  # fmt: skip
        product = past.medicine(name)
        past.history.deliver(product, packs, past.ago(30), expires_on=past.today + timedelta(days=days), price=price, mrp=price * 5 // 4)  # fmt: skip


def monthly_customers(past: Past) -> None:
    """Three customers buy the same medicine again and again: every 16, 18 and 16 days. One is expected yesterday, one in two days, one in four."""
    calcium = past.medicine("Calcimax 500")
    past.history.deliver(calcium, 60, past.ago(65), expires_on=past.today + timedelta(days=600), price=6_000, mrp=8_400)  # fmt: skip
    for name, visits in (("Joseph P", (49, 33, 17)), ("Mary Kutty", (52, 34, 16)), ("Abdul Rahman", (60, 44, 28, 12))):  # fmt: skip
        customer = past.history.do(add_customer, past.shop.world.tenant_id, CustomerDetails(name), past.actor("Beena"))  # fmt: skip
        for days in visits:
            past.sell(at(past.ago(days), 10, 15), calcium, 10, "Beena", customer_id=customer)


def many_returned_bills(past: Past) -> None:
    """Yesterday a tour group brought things back at Manu's counter: the owner sees it, and so does Manu."""
    masks = past.medicine("Travel masks", base_unit="piece")
    past.history.deliver(masks, 20, past.ago(20), expires_on=past.today + timedelta(days=700), price=4_000, mrp=6_000)  # fmt: skip
    for number in range(4):
        bill = past.sell(at(past.ago(1), 15, 10 * number), masks, 10)
        if bill is not None:
            past.history.give_back(bill, {1: 10}, at(past.ago(1), 18, 10 * number), actor=past.actor("Manu"))


def waits_for_the_owner(past: Past) -> None:
    """A count that found less than expected, a draft of an order, and a goal for the month."""
    world, history = past.shop.world, past.history
    plasters = past.medicine("Plasters", base_unit="piece")
    batch = history.deliver(plasters, 5, past.ago(25), expires_on=past.today + timedelta(days=800), price=2_500, mrp=3_500)  # fmt: skip
    counter = ActingAs("cashier", world.cashier.person_id, world.shop_id)
    count = history.do(counts.start_count, world.tenant_id, world.shop_id, world.cashier.person_id, past.actor("Manu"), by=counter)  # fmt: skip
    history.do(counts.count_batch, world.tenant_id, count, batch, 46, "torn box", by=counter)
    history.do(counts.submit_count, count, past.actor("Manu"), by=counter)
    lines = [OrderLine(past.shop.products["Dolo 650"], 300, 2_420)]
    history.do(create_order, world.tenant_id, world.shop_id, world.billing.pharmacy.supplier_id, lines, past.today, past.actor("Beena"))  # fmt: skip
    month = past.today.replace(day=1)
    history.do(plans.save_goal, world.tenant_id, world.shop_id, month, "sales", 2_500_000, "Lakshmi")
    history.do(plans.save_goal, world.tenant_id, world.shop_id, month, "waste", 100_000, "Lakshmi")


def write_past(shop: TrialShop, now: datetime | None = None) -> Past:
    """Write everything. Takes about a minute.

    Args:
        shop: The trial shop (shop.py), in which nothing was sold yet.
        now: Nothing is sold after this moment.
    """
    past = Past(shop, History(shop.world), now or datetime.now(INDIA), random.Random(SEED))  # noqa: S311  # Only invented data.
    make_first_stock_old(past)
    for days in range(DAYS, -1, -1):
        ordinary_day(past, past.ago(days))
    for story in (order_in_time, sold_before_it_expired, returned_to_the_supplier, still_at_risk, monthly_customers, many_returned_bills, waits_for_the_owner):  # fmt: skip
        story(past)
    return past
