"""ADR-008 benchmark: row lock, version number or reservation against selling too much.

    uv run python -m bench.adr008.run_benchmark                      proves the hard rules (any computer)
    uv run python -m bench.adr008.run_benchmark --machine laptop     also stores the speed; only on the owner's laptop

The rules are in docs/adr/ADR-008-criteria.md. It starts its own PostgreSQL in Docker, or uses MEDORA_TEST_POSTGRES_URL.

All three candidates write the same rows into the real ledger with its audit chain. They differ only in how they make sure
that nobody else sells the same units at the same time.
"""

from __future__ import annotations

import argparse
import random
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from bench.postgres_tools import describe_environment, percentile, update_json
from cloud.billing.storage import lock_stock
from cloud.database.connection import Connection
from cloud.database.migrate import upgrade
from cloud.stock.ledger import NewMovement, record_movement
from tests.support.billing_world import SALE_TIME, BillingShop, make_billing_shop
from tools.testing.postgres import create_app_login, empty_database, postgres_server

RESULTS_PATH = Path("bench/adr008/results/results.json")
CASHIERS, UNITS = 50, 10
RACES, MIXED_RACES = 200, 50
MOST_ATTEMPTS = 50
SELLERS, SELLING_SECONDS = 8, 10.0

# Only for the benchmark; the winner's tables are created by a migration.
SCHEMA = """
CREATE TABLE stock_versions (product_id uuid PRIMARY KEY, version bigint NOT NULL);
CREATE TABLE stock_free (product_id uuid PRIMARY KEY, units bigint NOT NULL);
CREATE TABLE reservations (reservation_id uuid PRIMARY KEY, product_id uuid NOT NULL, units bigint NOT NULL);
GRANT ALL ON stock_versions, stock_free, reservations TO medora_app;
"""
# One basket: product -> its batch. Every product has exactly one batch here.
Basket = dict[UUID, UUID]


class CrashError(Exception):
    """Stands for a power cut in the middle of a sale."""


def left(connection: Connection, shop: BillingShop, product: UUID) -> int:
    """Units in the ledger, read inside the running transaction."""
    row = connection.execute(
        "SELECT coalesce(sum(quantity), 0) FROM stock_movements WHERE shop_id = %s AND product_id = %s",
        (shop.pharmacy.shop_id, product),
    ).fetchone()
    assert row is not None  # an aggregate always returns one row
    return int(row[0])


def write_sale(connection: Connection, shop: BillingShop, basket: Basket) -> None:
    """Take one unit of every product out of the ledger."""
    for product, batch in sorted(basket.items()):
        movement = NewMovement(
            shop.pharmacy.shop_id, product, batch, "sold", -1, "bench", SALE_TIME, uuid.uuid4()
        )
        record_movement(connection, shop.pharmacy.tenant_id, movement)


def sell_with_row_lock(connection: Connection, shop: BillingShop, basket: Basket, crashes: bool) -> bool:
    """Lock, look, sell. Whoever comes second waits and then sees what is really left."""
    with shop.work(connection):
        lock_stock(connection, shop.pharmacy.shop_id, list(basket))
        if any(left(connection, shop, product) < 1 for product in basket):
            return False
        write_sale(connection, shop, basket)
        if crashes:
            raise CrashError
    return True


def sell_with_version(connection: Connection, shop: BillingShop, basket: Basket, crashes: bool) -> bool:
    """Look without waiting. At the end, raise the version only if nobody else did; otherwise start again."""
    products = sorted(basket)
    for _ in range(MOST_ATTEMPTS):
        with shop.work(connection):
            seen = dict(
                connection.execute(
                    "SELECT product_id, version FROM stock_versions WHERE product_id = ANY (%s)", (products,)
                ).fetchall()
            )
            if any(left(connection, shop, product) < 1 for product in products):
                return False
            changed = [
                connection.execute(
                    "UPDATE stock_versions SET version = version + 1 WHERE product_id = %s AND version = %s",
                    (product, seen[product]),
                ).rowcount
                for product in products
            ]
            if all(changed):
                write_sale(connection, shop, basket)
                if crashes:
                    raise CrashError
                return True
            raise psycopg.Rollback  # leaves the with block, undoes everything, and the loop starts again
    raise RuntimeError(f"no success after {MOST_ATTEMPTS} attempts")


def sell_with_reservation(connection: Connection, shop: BillingShop, basket: Basket, crashes: bool) -> bool:
    """First take the units aside and commit; then write the sale in a second transaction."""
    products = sorted(basket)
    reservation_ids = [uuid.uuid4() for _ in products]
    taken = False
    with shop.work(connection):
        counts = [
            connection.execute(
                "UPDATE stock_free SET units = units - 1 WHERE product_id = %s AND units >= 1", (product,)
            ).rowcount
            for product in products
        ]
        taken = all(counts)
        if not taken:
            raise psycopg.Rollback
        for reservation_id, product in zip(reservation_ids, products, strict=True):
            connection.execute("INSERT INTO reservations VALUES (%s, %s, 1)", (reservation_id, product))
    if not taken:
        return False
    if crashes:
        raise CrashError
    with shop.work(connection):
        write_sale(connection, shop, basket)
        connection.execute("DELETE FROM reservations WHERE reservation_id = ANY (%s)", (reservation_ids,))
    return True


Seller = Callable[[Connection, BillingShop, Basket, bool], bool]
CANDIDATES: dict[str, Seller] = {
    "row_lock": sell_with_row_lock,
    "version": sell_with_version,
    "reservation": sell_with_reservation,
}


def prepare_products(shop: BillingShop, number: int, units: int) -> list[tuple[UUID, UUID]]:
    """Add products with stock, a version and a free counter. Returns (product, batch) pairs."""
    products = shop.add_many_products(number, units)
    with psycopg.connect(shop.admin_url) as admin:
        admin.execute("INSERT INTO stock_versions SELECT unnest(%s::uuid[]), 1", (products,))
        admin.execute("INSERT INTO stock_free SELECT unnest(%s::uuid[]), %s", (products, units))
        return admin.execute(
            "SELECT product_id, batch_id FROM batches WHERE product_id = ANY (%s)", (products,)
        ).fetchall()


def run_races(shop: BillingShop, sell: Seller, baskets: Sequence[Sequence[Basket]]) -> dict[str, Any]:
    """Let all cashiers sell at the same moment, race after race.

    Args:
        shop: Where.
        sell: The candidate.
        baskets: For every race, one basket per cashier.

    Returns:
        Outcomes and the times of all sales in milliseconds.
    """
    start = threading.Barrier(CASHIERS)
    outcomes: Counter[str] = Counter()
    times: list[float] = []

    def cashier(number: int) -> None:
        with psycopg.connect(shop.app_url) as connection:
            for race in baskets:
                start.wait(timeout=120)
                began = time.perf_counter()
                try:
                    outcome = "sold" if sell(connection, shop, race[number], False) else "refused"
                except (psycopg.Error, RuntimeError) as error:
                    connection.rollback()
                    outcome = type(error).__name__
                times.append((time.perf_counter() - began) * 1000)
                outcomes[outcome] += 1

    with ThreadPoolExecutor(CASHIERS) as pool:
        list(pool.map(cashier, range(CASHIERS)))
    return {"outcomes": dict(outcomes), "times": times}


def units_left(shop: BillingShop, products: Sequence[UUID]) -> dict[int, int]:
    """How many products have how many units left: {0: 200} means that all 200 are sold out exactly."""
    with psycopg.connect(shop.admin_url) as admin:
        rows = admin.execute(
            "SELECT units, count(*) FROM (SELECT sum(quantity)::bigint AS units FROM stock_movements "
            "WHERE product_id = ANY (%s) GROUP BY product_id) AS sums GROUP BY units",
            (list(products),),
        ).fetchall()
    return dict(rows)


def survives_a_crash(shop: BillingShop, sell: Seller) -> bool:
    """H4: the connection breaks in the middle of selling the last unit; the next customer must get it."""
    basket = dict(prepare_products(shop, 1, 1))
    try:
        with psycopg.connect(shop.app_url) as connection:
            sell(connection, shop, basket, True)
    except CrashError:
        pass
    with psycopg.connect(shop.app_url) as connection:
        return sell(connection, shop, basket, False)


def sales_per_second(shop: BillingShop, sell: Seller) -> float:
    """M2: eight cashiers, each with an own product, sell for ten seconds."""
    pairs = prepare_products(shop, SELLERS, 1_000_000)
    start = threading.Barrier(SELLERS)

    def cashier(number: int) -> int:
        basket = dict([pairs[number]])
        count = 0
        with psycopg.connect(shop.app_url) as connection:
            start.wait(timeout=60)
            end = time.perf_counter() + SELLING_SECONDS
            while time.perf_counter() < end:
                sell(connection, shop, basket, False)
                count += 1
        return count

    with ThreadPoolExecutor(SELLERS) as pool:
        return round(sum(pool.map(cashier, range(SELLERS))) / SELLING_SECONDS, 1)


def measure(shop: BillingShop, sell: Seller, is_laptop: bool) -> dict[str, Any]:
    """Prove the hard rules for one candidate and, on the laptop, measure its speed."""
    pairs = prepare_products(shop, RACES, UNITS)
    race = run_races(shop, sell, [[dict([pair])] * CASHIERS for pair in pairs])
    mixed_products = prepare_products(shop, 5, 10**6)
    chance = random.Random(8)
    mixed = run_races(
        shop,
        sell,
        [[dict(chance.sample(mixed_products, 3)) for _ in range(CASHIERS)] for _ in range(MIXED_RACES)],
    )
    remaining = units_left(shop, [product for product, _ in pairs])
    errors = {
        name: number
        for part in (race, mixed)
        for name, number in part["outcomes"].items()
        if name not in ("sold", "refused")
    }
    result: dict[str, Any] = {
        "races": RACES,
        "sold": race["outcomes"].get("sold", 0),
        "units_left_per_race": {str(units): number for units, number in sorted(remaining.items())},
        "errors": errors,
        "H1_no_oversell": all(units >= 0 for units in remaining),
        "H2_all_units_sold": remaining == {0: RACES},
        "H3_no_errors": not errors and mixed["outcomes"].get("sold") == MIXED_RACES * CASHIERS,
        "H4_survives_a_crash": survives_a_crash(shop, sell),
    }
    if is_laptop:
        result["p95_ms"] = round(percentile(race["times"], 95), 1)
        result["sales_per_second"] = sales_per_second(shop, sell)
    return result


def main() -> None:
    """Run all candidates, or the one that is named."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--machine", choices=["laptop"])
    parser.add_argument("--candidate", choices=list(CANDIDATES), action="append")
    options = parser.parse_args()
    with postgres_server() as server_url:
        for name in options.candidate or CANDIDATES:
            with empty_database(server_url) as admin_url:
                upgrade(admin_url)
                with psycopg.connect(admin_url) as admin:
                    admin.execute(SCHEMA)
                    if options.machine:
                        update_json(
                            RESULTS_PATH, ["environment"], describe_environment(admin, options.machine)
                        )
                shop = make_billing_shop(admin_url, create_app_login(admin_url))
                result = measure(shop, CANDIDATES[name], options.machine is not None)
            print(name, result)
            update_json(RESULTS_PATH, ["candidates", name], result)


if __name__ == "__main__":
    main()
