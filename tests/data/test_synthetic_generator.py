"""The synthetic stores: always the same, physically possible, and shaped like Kerala's year."""

from __future__ import annotations

import dataclasses
from collections import Counter, defaultdict
from datetime import date, timedelta
from uuid import UUID

import pytest

from data.synthetic.catalogue import PRODUCTS, PRODUCTS_BY_KEY, VISIT_REASONS, demo_gtin
from data.synthetic.generator import INDIA_OFFSET, Dataset, SyntheticConfig, generate, product_id

pytestmark = pytest.mark.unit

# The fingerprint of the standard dataset. Benchmarks of later phases are only comparable while it stays the same.
# If the generator is changed on purpose, change it here in the same commit and say so in the pull request.
STANDARD_FINGERPRINT = "85448fc1310dd80219ed573f4e0b3448618dfc3bc3d5123470e91a61f62625ed"


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    """The standard dataset: one year, two pharmacies, three shops."""
    return generate(SyntheticConfig())


def sold_packs_by_month(dataset: Dataset, key: str) -> Counter[int]:
    """Count the sold packs of one product per calendar month."""
    product = PRODUCTS_BY_KEY[key]
    packs: Counter[int] = Counter()
    for _, movement in dataset.movements:
        if movement.movement_type == "sold" and movement.product_id == product_id(product):
            packs[movement.occurred_at.month] -= movement.quantity // product.units_per_pack
    return packs


def test_the_standard_dataset_never_changes(dataset: Dataset) -> None:
    """The same settings give the same data on every computer and every day."""
    assert dataset.fingerprint() == STANDARD_FINGERPRINT


def test_another_seed_gives_other_data() -> None:
    """The seed really is used, and repeating it repeats the data."""
    short = SyntheticConfig(days=20)
    first = generate(short).fingerprint()
    assert generate(short).fingerprint() == first
    assert generate(dataclasses.replace(short, seed=1)).fingerprint() != first


def test_stock_never_goes_below_zero_and_expired_batches_are_never_sold(dataset: Dataset) -> None:
    """A real shop cannot sell what is not there, and must not sell what has expired."""
    expiry = {batch.batch_id: batch.expires_on for batch in dataset.batches}
    stock: Counter[tuple[UUID, UUID]] = Counter()
    for _, movement in dataset.movements:
        key = (movement.shop_id, movement.batch_id)
        stock[key] += movement.quantity
        assert stock[key] >= 0
        day = (movement.occurred_at + INDIA_OFFSET).date()
        expires_on = expiry[movement.batch_id]
        if movement.movement_type == "sold" and expires_on is not None:
            assert day <= expires_on
        if movement.movement_type == "expired":
            assert expires_on is not None and day > expires_on


def test_everything_that_can_happen_happens(dataset: Dataset) -> None:
    """All movement types and all product types occur, and returns go in both directions."""
    types = {movement.movement_type for _, movement in dataset.movements}
    assert types == {"received", "sold", "returned", "expired", "adjusted", "transferred"}
    returns = {
        movement.quantity > 0 for _, movement in dataset.movements if movement.movement_type == "returned"
    }
    assert returns == {True, False}
    sold_products = {
        movement.product_id for _, movement in dataset.movements if movement.movement_type == "sold"
    }
    sold_types = {product.product_type for product in PRODUCTS if product_id(product) in sold_products}
    assert sold_types == {
        "rx", "otc", "wellness", "personal_care", "sexual_wellness", "device", "ayush", "cold_chain",
    }  # fmt: skip


def test_the_monsoon_can_be_seen_in_the_sales(dataset: Dataset) -> None:
    """Fever medicine sells at least twice as much in June to August as in January to March; diabetes does not."""
    fever = sold_packs_by_month(dataset, "paracetamol-650")
    diabetes = sold_packs_by_month(dataset, "metformin-500")
    fever_ratio = (fever[6] + fever[7] + fever[8]) / (fever[1] + fever[2] + fever[3])
    diabetes_ratio = (diabetes[6] + diabetes[7] + diabetes[8]) / (diabetes[1] + diabetes[2] + diabetes[3])
    assert fever_ratio > 2
    assert 0.8 < diabetes_ratio < 1.25


def test_customers_buy_several_different_things_at_once(dataset: Dataset) -> None:
    """Some bills contain more than one product."""
    products_by_bill: dict[str, set[UUID]] = defaultdict(set)
    for _, movement in dataset.movements:
        if movement.movement_type == "sold" and movement.reference is not None:
            products_by_bill[movement.reference].add(movement.product_id)
    assert sum(len(products) > 1 for products in products_by_bill.values()) > len(products_by_bill) / 4


def test_the_simulated_days_are_the_configured_ones() -> None:
    """Movements lie within the chosen period, counted in Indian time."""
    config = SyntheticConfig(first_day=date(2024, 2, 28), days=3, shops_per_tenant=(1,))
    days = {(movement.occurred_at + INDIA_OFFSET).date() for _, movement in generate(config).movements}
    assert days == {date(2024, 2, 28) + timedelta(days=number) for number in range(3)}


def test_the_catalogue_is_consistent() -> None:
    """Names, keys and barcodes are unique, every basket refers to a product, and barcodes are store-internal."""
    assert len(PRODUCTS_BY_KEY) == len(PRODUCTS) == len({product.name for product in PRODUCTS})
    gtins = [demo_gtin(number) for number in range(len(PRODUCTS))]
    assert len(set(gtins)) == len(gtins)
    assert all(gtin.startswith("02") for gtin in gtins)
    for reason in VISIT_REASONS:
        assert len(reason.monthly_factor) == 12
        for key, chance, fewest, most in reason.basket:
            assert key in PRODUCTS_BY_KEY
            assert 0 < chance <= 1
            assert 1 <= fewest <= most
