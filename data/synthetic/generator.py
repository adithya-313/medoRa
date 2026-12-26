"""Simulate a year in made-up Kerala medical stores and write down every stock movement.

    dataset = generate(SyntheticConfig())

The same settings always give exactly the same dataset, down to the last ID. Later tests and benchmarks can
therefore be compared with each other. For that reason nothing here looks at the clock or uses Python's shared
random generator.

What happens on every simulated day, in every shop:
1. Batches that have expired are taken off the shelf (expired).
2. Batches that expire soon are sent back to the supplier, if he accepts them (returned, negative).
3. Products that run low are ordered and arrive the same morning (received).
4. Customers come. The season, pay day and outbreaks decide how many and why; the reason decides what they buy.
   The batch that expires first is sold first (sold). If a shop runs out, it asks a sister shop (transferred).
5. A few customers bring something back; it is put on the shelf in the evening (returned, positive).
6. On the last day of the month the shelves are counted, and small differences are corrected (adjusted).
"""

from __future__ import annotations

import dataclasses
import hashlib
import math
import random
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid5

from cloud.stock.ledger import NewMovement
from data.synthetic.catalogue import PRODUCTS, PRODUCTS_BY_KEY, VISIT_REASONS, DemoProduct, VisitReason

# All IDs are calculated from this fixed value plus a readable name, so they are the same in every run.
NAMESPACE = UUID("6d65646f-7261-4000-8000-73796e746865")

OPENING_MINUTE, CLOSING_MINUTE = 8 * 60, 21 * 60
INDIA_OFFSET = timedelta(hours=5, minutes=30)
PAY_DAY_FACTOR, REST_OF_MONTH_FACTOR = 1.9, 0.75
PAY_DAY_LAST_DAY = 7

REORDER_DAYS, DELIVERY_DAYS = 4, 30
SHORT_DATED_CHANCE = 0.12
SUPPLIER_RETURN_DAYS, SUPPLIER_RETURN_CHANCE = 45, 0.5
CUSTOMER_RETURN_CHANCE = 0.006
COUNT_DIFFERENCE_CHANCE = 0.03


@dataclasses.dataclass(frozen=True)
class SyntheticConfig:
    """Settings of a simulation.

    Attributes:
        seed: Starting value of the random numbers. Another seed gives another, equally realistic year.
        first_day: First simulated day.
        days: Number of simulated days.
        shops_per_tenant: One number per tenant: how many shops it owns.
        outbreaks_per_monsoon: Outbreaks of fever and stomach infections per rainy season, one week each.
    """

    seed: int = 20260101
    first_day: date = date(2025, 1, 1)
    days: int = 365
    shops_per_tenant: tuple[int, ...] = (2, 1)
    outbreaks_per_monsoon: int = 2


@dataclasses.dataclass
class DemoBatch:
    """One delivery batch of a tenant. The attributes mean the same as in the batches table."""

    tenant_id: UUID
    batch_id: UUID
    product: DemoProduct
    batch_number: str
    manufactured_on: date
    expires_on: date | None
    purchase_price_paise: int


@dataclasses.dataclass(frozen=True)
class DemoShop:
    """One shop and the tenant that owns it."""

    tenant_id: UUID
    shop_id: UUID
    name: str


@dataclasses.dataclass
class Dataset:
    """The result: shops, batches, and all movements in the order in which they happened."""

    shops: list[DemoShop]
    batches: list[DemoBatch]
    movements: list[tuple[UUID, NewMovement]]

    def fingerprint(self) -> str:
        """Return one SHA-256 value for the whole dataset. Equal datasets have equal fingerprints."""
        digest = hashlib.sha256()
        for batch in self.batches:
            digest.update(repr((batch.batch_id, batch.product.key, batch.expires_on)).encode())
        for tenant_id, movement in self.movements:
            digest.update(repr((tenant_id, dataclasses.astuple(movement))).encode())
        return digest.hexdigest()


def product_id(product: DemoProduct) -> UUID:
    """The fixed ID of a demo product."""
    return uuid5(NAMESPACE, f"product {product.key}")


def random_count(chooser: random.Random, average: float) -> int:
    """Draw a random whole number with the given average, the way customers arrive (a Poisson distribution).

    With an average of 9 customers a day, some days bring 5 and some 14. The method multiplies random numbers
    until the product becomes smaller than e to the power of minus the average, and counts how many it took.
    """
    limit = math.exp(-average)
    count = 0
    product = chooser.random()
    while product > limit:
        count += 1
        product *= chooser.random()
    return count


def choose_outbreak_days(config: SyntheticConfig) -> set[date]:
    """Choose the days on which fever and stomach infections spike: whole weeks between June and August."""
    chooser = random.Random(f"{config.seed} outbreaks")
    last_day = config.first_day + timedelta(days=config.days - 1)
    days: set[date] = set()
    for year in range(config.first_day.year, last_day.year + 1):
        for _ in range(config.outbreaks_per_monsoon):
            start = date(year, 6, 5) + timedelta(days=chooser.randrange(80))
            days.update(start + timedelta(days=number) for number in range(7))
    return days


def expected_visits(reason: VisitReason, day: date, is_outbreak: bool) -> float:
    """Calculate the average number of customers with one reason on one day."""
    visits = reason.visits_per_day * reason.monthly_factor[day.month - 1]
    if reason.refill:
        visits *= PAY_DAY_FACTOR if day.day <= PAY_DAY_LAST_DAY else REST_OF_MONTH_FACTOR
    if is_outbreak and reason.rises_in_outbreaks:
        visits *= 2.0
    return visits


def average_daily_packs() -> dict[str, float]:
    """Calculate how many packs of each product an average day sells. The shops order according to this."""
    packs: dict[str, float] = defaultdict(float)
    for reason in VISIT_REASONS:
        yearly_factor = sum(reason.monthly_factor) / 12
        for key, chance, fewest, most in reason.basket:
            packs[key] += reason.visits_per_day * yearly_factor * chance * (fewest + most) / 2
    return dict(packs)


class StoreSimulation:
    """Runs the simulation and remembers what is on every shelf.

    Attributes:
        shelves: Stock by shop and product. Each shelf is a list of (batch, quantity in base units).
        brought_back: What customers returned today: (shop, batch, quantity, bill number).
    """

    def __init__(self, config: SyntheticConfig) -> None:
        """Create the shops with empty shelves."""
        self.config = config
        self.chooser = random.Random(f"{config.seed} days")
        self.outbreak_days = choose_outbreak_days(config)
        self.daily_packs = average_daily_packs()
        self.shops: list[DemoShop] = []
        for tenant_number, shop_count in enumerate(config.shops_per_tenant, start=1):
            tenant_id = uuid5(NAMESPACE, f"tenant {tenant_number}")
            for shop_number in range(1, shop_count + 1):
                name = f"Demo Medicals {tenant_number}-{shop_number}"
                self.shops.append(DemoShop(tenant_id, uuid5(NAMESPACE, f"shop {name}"), name))
        self.batches: list[DemoBatch] = []
        self.movements: list[tuple[UUID, NewMovement]] = []
        self.shelves: dict[tuple[UUID, str], list[tuple[DemoBatch, int]]] = defaultdict(list)
        self.brought_back: list[tuple[DemoShop, DemoBatch, int, str]] = []

    def run(self) -> Dataset:
        """Simulate all days and return everything that happened, sorted by time."""
        for number in range(self.config.days):
            day = self.config.first_day + timedelta(days=number)
            for shop in self.shops:
                self.clear_shelves(shop, day)
                self.restock(shop, day)
            self.serve_customers(day)
            self.take_returns(day)
            if (day + timedelta(days=1)).day == 1:
                for shop in self.shops:
                    self.count_shelves(shop, day)
        # Python's sort keeps the order of movements with equal times, so the result is always the same.
        self.movements.sort(key=lambda entry: entry[1].occurred_at)
        return Dataset(self.shops, self.batches, self.movements)

    def moment(self, day: date, minute: int) -> datetime:
        """Convert a minute of the day in India into a time in UTC."""
        midnight = datetime(day.year, day.month, day.day, tzinfo=UTC) - INDIA_OFFSET
        return midnight + timedelta(minutes=minute)

    def move(
        self,
        shop: DemoShop,
        batch: DemoBatch,
        movement_type: str,
        quantity: int,
        occurred_at: datetime,
        reference: str | None = None,
        reason: str | None = None,
        transfer_id: UUID | None = None,
    ) -> None:
        """Write one movement down and change the shelf accordingly."""
        key = uuid5(NAMESPACE, f"{self.config.seed} movement {len(self.movements)}")
        movement = NewMovement(
            shop_id=shop.shop_id,
            product_id=product_id(batch.product),
            batch_id=batch.batch_id,
            movement_type=movement_type,
            quantity=quantity,
            actor="synthetic",
            occurred_at=occurred_at,
            idempotency_key=key,
            reference=reference,
            reason=reason,
            transfer_id=transfer_id,
        )
        self.movements.append((shop.tenant_id, movement))
        shelf = self.shelves[(shop.shop_id, batch.product.key)]
        for position, (known_batch, amount) in enumerate(shelf):
            if known_batch is batch:
                if amount + quantity == 0:
                    del shelf[position]
                else:
                    shelf[position] = (batch, amount + quantity)
                return
        shelf.append((batch, quantity))
        # The batch that expires first stands in front and is sold first. Batches that never expire come last.
        shelf.sort(key=lambda entry: (entry[0].expires_on or date.max, entry[0].batch_number))

    def stock_of(self, shop: DemoShop, product: DemoProduct) -> int:
        """Return how many base units of a product are on the shelf."""
        return sum(amount for _, amount in self.shelves[(shop.shop_id, product.key)])

    def clear_shelves(self, shop: DemoShop, day: date) -> None:
        """Take expired batches off the shelf and send some of those that expire soon back to the supplier."""
        for product in PRODUCTS:
            for batch, amount in list(self.shelves[(shop.shop_id, product.key)]):
                if batch.expires_on is None:
                    continue
                days_left = (batch.expires_on - day).days
                if days_left < 0:
                    self.move(shop, batch, "expired", -amount, self.moment(day, OPENING_MINUTE))
                elif days_left == SUPPLIER_RETURN_DAYS and self.chooser.random() < SUPPLIER_RETURN_CHANCE:
                    self.move(
                        shop, batch, "returned", -amount, self.moment(day, OPENING_MINUTE + 5), "to supplier"
                    )

    def restock(self, shop: DemoShop, day: date) -> None:
        """Order every product that would run out within four days; the delivery lasts about a month."""
        for product in PRODUCTS:
            units_per_day = self.daily_packs[product.key] * product.units_per_pack
            # Slow products are kept too: at least one pack on the shelf, at least two per order.
            reorder_below = max(units_per_day * REORDER_DAYS, product.units_per_pack)
            if self.stock_of(shop, product) >= reorder_below:
                continue
            packs = max(math.ceil(self.daily_packs[product.key] * DELIVERY_DAYS), 2)
            batch = self.new_batch(shop.tenant_id, product, day)
            invoice = f"INV-{day:%Y%m%d}-{batch.batch_number}"
            quantity = packs * product.units_per_pack
            self.move(shop, batch, "received", quantity, self.moment(day, OPENING_MINUTE + 30), invoice)

    def new_batch(self, tenant_id: UUID, product: DemoProduct, day: date) -> DemoBatch:
        """Create the batch that a supplier delivers. Some deliveries have only a short time left."""
        batch_number = f"D{len(self.batches) + 1:06d}"
        if product.shelf_life_days is None:
            made_on, expires_on = day - timedelta(days=60), None
        else:
            is_short_dated = self.chooser.random() < SHORT_DATED_CHANCE
            days_left = self.chooser.randint(20, 90) if is_short_dated else self.chooser.randint(200, 700)
            days_left = min(days_left, product.shelf_life_days - 10)
            expires_on = day + timedelta(days=days_left)
            made_on = expires_on - timedelta(days=product.shelf_life_days)
        margin_percent = self.chooser.randint(12, 28)
        batch = DemoBatch(
            tenant_id=tenant_id,
            batch_id=uuid5(NAMESPACE, f"{self.config.seed} batch {batch_number}"),
            product=product,
            batch_number=batch_number,
            manufactured_on=made_on,
            expires_on=expires_on,
            # Whole paise: // is a division that drops the remainder.
            purchase_price_paise=product.mrp_paise * (100 - margin_percent) // 100,
        )
        self.batches.append(batch)
        return batch

    def serve_customers(self, day: date) -> None:
        """Let the day's customers of all shops buy, one after the other in the order in which they come in.

        The order matters: a shop that borrows from a sister shop must see what that shop has at this moment.
        """
        visits: list[tuple[int, int, DemoShop, VisitReason]] = []
        for shop in self.shops:
            for reason in VISIT_REASONS:
                average = expected_visits(reason, day, day in self.outbreak_days)
                for _ in range(random_count(self.chooser, average)):
                    minute = self.chooser.randrange(OPENING_MINUTE + 60, CLOSING_MINUTE)
                    visits.append((minute, len(visits), shop, reason))
        # The second number is different for every visit, so sorting never has to compare two shops.
        visits.sort()
        for bill_number, (minute, _, shop, reason) in enumerate(visits, start=1):
            bill = f"BILL-{day:%Y%m%d}-{bill_number:04d}"
            self.serve_customer(shop, reason, bill, self.moment(day, minute))

    def serve_customer(self, shop: DemoShop, reason: VisitReason, bill: str, occurred_at: datetime) -> None:
        """Fill one customer's basket. Every product is in it with its own chance."""
        for key, chance, fewest, most in reason.basket:
            if self.chooser.random() >= chance:
                continue
            product = PRODUCTS_BY_KEY[key]
            wanted = self.chooser.randint(fewest, most) * product.units_per_pack
            if self.stock_of(shop, product) < wanted:
                self.fetch_from_sister_shop(shop, product, wanted, occurred_at)
            self.sell(shop, product, wanted, bill, occurred_at)

    def take_returns(self, day: date) -> None:
        """Put what customers brought back during the day on the shelf again, after closing time."""
        for shop, batch, quantity, bill in self.brought_back:
            self.move(shop, batch, "returned", quantity, self.moment(day, CLOSING_MINUTE + 5), bill)
        self.brought_back.clear()

    def sell(
        self, shop: DemoShop, product: DemoProduct, wanted: int, bill: str, occurred_at: datetime
    ) -> None:
        """Sell up to the wanted amount, from the batch that expires first. A shop cannot sell what it lacks."""
        for batch, amount in list(self.shelves[(shop.shop_id, product.key)]):
            if wanted == 0:
                return
            sold = min(amount, wanted)
            wanted -= sold
            self.move(shop, batch, "sold", -sold, occurred_at, bill)
            if self.chooser.random() < CUSTOMER_RETURN_CHANCE:
                self.brought_back.append((shop, batch, sold, bill))

    def fetch_from_sister_shop(
        self, shop: DemoShop, product: DemoProduct, wanted: int, occurred_at: datetime
    ) -> None:
        """Bring one batch over from another shop of the same tenant, if one has at least twice what is needed."""
        for sister in self.shops:
            if sister.tenant_id != shop.tenant_id or sister is shop:
                continue
            for batch, amount in list(self.shelves[(sister.shop_id, product.key)]):
                if amount >= wanted * 2:
                    transfer_id = uuid5(NAMESPACE, f"{self.config.seed} transfer {len(self.movements)}")
                    self.move(sister, batch, "transferred", -wanted, occurred_at, transfer_id=transfer_id)
                    self.move(shop, batch, "transferred", wanted, occurred_at, transfer_id=transfer_id)
                    return

    def count_shelves(self, shop: DemoShop, day: date) -> None:
        """Count everything after closing time; here and there a few units are missing or too many."""
        for product in PRODUCTS:
            for batch, amount in list(self.shelves[(shop.shop_id, product.key)]):
                if self.chooser.random() < COUNT_DIFFERENCE_CHANCE:
                    # At most everything can be missing. A difference of 0 is no difference.
                    difference = max(self.chooser.choice([-3, -2, -1, 1, 2]), -amount)
                    occurred_at = self.moment(day, CLOSING_MINUTE + 15)
                    self.move(shop, batch, "adjusted", difference, occurred_at, reason="monthly stock count")


def generate(config: SyntheticConfig) -> Dataset:
    """Simulate the stores described by the settings. See the description at the top of this file."""
    return StoreSimulation(config).run()
