"""Decide whether a chaos run has lost, doubled or mixed up anything.

The judge gets the journal of the run (what the customers saw: bills with number and amount) and looks into the cloud's database. It uses
none of the counters' own calculations: the expected stock is counted here again from opening stock, deliveries and bills.

    rule                 what must be true at the end
    -------------------  ------------------------------------------------------------------------
    bills_lost           every bill that a customer got is in the cloud, with the same amount
    bills_doubled        no bill is there that nobody got, and none twice
    numbers_without_gaps the numbers of every counter are 1, 2, 3 ...
    stock_is_right       opening + deliveries - bills = stock, for every batch
    ledgers_equal        every counter has the same stock and money as the cloud (ledger hash)
    last_change_wins     every customer has the name that was typed last
    shortages_reported   every batch below zero has an open task for the pharmacist
    nothing_parked       the cloud understood every event
"""

from __future__ import annotations

import collections
import dataclasses
from typing import Any

import psycopg

from cloud.sync.ledger_hash import bill_lines, hash_lines, stock_lines


@dataclasses.dataclass(frozen=True)
class Verdict:
    """The result of one rule. `problems` holds a few examples, so that a failure can be understood."""

    rule: str
    problems: list[str]

    @property
    def is_good(self) -> bool:
        """True if the rule was never broken."""
        return not self.problems


def check_bills(journal: dict[str, Any], stored: list[tuple[str, int]]) -> list[Verdict]:
    """Compare the customers' bills with the cloud's."""
    wanted = {bill["number"]: bill["payable_paise"] for bill in journal["sold"]}
    found = dict(stored)
    lost = [
        f"{number}: {amount}, in the cloud {found.get(number)}"
        for number, amount in wanted.items()
        if found.get(number) != amount
    ]
    twice = [
        number for number, times in collections.Counter(number for number, _ in stored).items() if times > 1
    ]
    foreign = [number for number in found if number not in wanted]
    gaps = []
    for counter in journal["ledgers"]:
        serials = sorted(int(number[-6:]) for number in found if number[-13] == counter)
        if serials != list(range(1, len(serials) + 1)):
            gaps.append(f"counter {counter} has {len(serials)} bills up to number {serials[-1]}")
    return [
        Verdict("bills_lost", lost),
        Verdict("bills_doubled", twice + foreign),
        Verdict("numbers_without_gaps", gaps),
    ]


def check_stock(connection: psycopg.Connection[Any], shop_id: str, journal: dict[str, Any]) -> Verdict:
    """Count the stock again. Opening stock and deliveries come from the cloud, the sales from the journal."""
    expected: collections.Counter[str] = collections.Counter()
    rows = connection.execute(
        "SELECT batch_id, sum(quantity) FROM stock_movements WHERE shop_id = %s AND movement_type <> 'sold' GROUP BY batch_id",
        (shop_id,),
    ).fetchall()
    for batch_id, units in rows:
        expected[str(batch_id)] += int(units)
    for bill in journal["sold"]:
        for line in bill["lines"]:
            expected[line["batch_id"]] -= line["units"]
    stored = {
        str(batch_id): int(units)
        for batch_id, units in connection.execute(
            "SELECT batch_id, quantity FROM current_stock WHERE shop_id = %s", (shop_id,)
        )
    }
    wrong = [
        f"batch {batch_id}: {stored.get(batch_id, 0)} instead of {units}"
        for batch_id, units in expected.items()
        if stored.get(batch_id, 0) != units
    ]
    return Verdict("stock_is_right", wrong)


def check_ledgers(
    connection: psycopg.Connection[Any], shop_id: Any, journal: dict[str, Any]
) -> tuple[Verdict, dict[str, str]]:
    """Compare the hash of every counter with the cloud's. Returns the hashes as well, to show them."""
    problems, hashes = [], {}
    stock = stock_lines(connection, shop_id)
    for counter, lines in journal["ledgers"].items():
        cloud = hash_lines(stock + bill_lines(connection, shop_id, counter))
        hashes[f"counter {counter}"], hashes[f"cloud for {counter}"] = hash_lines(lines), cloud
        if hash_lines(lines) != cloud:
            different = sorted(set(lines) ^ set(stock + bill_lines(connection, shop_id, counter)))
            problems.append(f"counter {counter}: {different[:4]}")
    return Verdict("ledgers_equal", problems), hashes


def judge(admin_url: str, shop_id: str, journal: dict[str, Any]) -> tuple[list[Verdict], dict[str, str]]:
    """Apply all rules.

    Args:
        admin_url: The cloud's database.
        shop_id: The shop of the run.
        journal: What desktop/chaos/run.ts has written down.

    Returns:
        The verdicts, and the ledger hashes by name.
    """
    with psycopg.connect(admin_url) as connection:
        stored = connection.execute(
            "SELECT number, payable_paise FROM bills WHERE shop_id = %s AND counter_letter <> ''", (shop_id,)
        ).fetchall()
        ledgers, hashes = check_ledgers(connection, shop_id, journal)
        names = {contact["customer_id"]: contact["name"] for contact in journal["contacts"]}
        cloud_names = {
            str(customer_id): name
            for customer_id, name in connection.execute("SELECT customer_id, name FROM customers")
        }
        renamed = [
            f"{customer_id}: {cloud_names.get(customer_id)} instead of {name}"
            for customer_id, name in names.items()
            if cloud_names.get(customer_id) != name
        ]
        silent = connection.execute(
            "SELECT batch_id::text FROM current_stock WHERE shop_id = %s AND quantity < 0 AND NOT EXISTS (SELECT 1 FROM "
            "pharmacist_tasks task WHERE task.batch_id = current_stock.batch_id AND kind = 'oversold' AND solved_at IS NULL)",
            (shop_id,),
        ).fetchall()
        parked = connection.execute(
            "SELECT counter_id || ' ' || sequence || ': ' || problem FROM parked_events"
        ).fetchall()
        verdicts = [
            *check_bills(journal, [(str(number), int(amount)) for number, amount in stored]),
            check_stock(connection, shop_id, journal),
            ledgers,
            Verdict("last_change_wins", renamed),
            Verdict("shortages_reported", [row[0] for row in silent]),
            Verdict("nothing_parked", [row[0] for row in parked]),
        ]
    return verdicts, hashes
