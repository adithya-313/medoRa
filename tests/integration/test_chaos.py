"""The chaos run in small, and proof that its judge notices every kind of damage.

The full run with 10,000 operations is part of the nightly workflow (python -m tools.chaos.run --operations 10000).
"""

from __future__ import annotations

import copy
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
import pytest

from tests.support.compliance_world import ComplianceShop, load_rules_into, make_compliance_shop
from tests.support.synced_counter import SyncedCounter
from tools.chaos.judge import judge
from tools.chaos.run import PROGRAMS, run_chaos

pytestmark = pytest.mark.integration
Journal = dict[str, Any]
Damage = Callable[[Journal], object]


@pytest.fixture(scope="module")
def world(
    migrated_url: str, app_url: str, tmp_path_factory: pytest.TempPathFactory
) -> tuple[ComplianceShop, Journal]:
    """Two counters that have sold 14 of 10 units, and the journal that belongs to it."""
    load_rules_into(migrated_url)
    shop = make_compliance_shop(migrated_url, app_url)
    folder: Path = tmp_path_factory.mktemp("keys")
    product, batch = shop.billing.add_batch(10)
    sold: list[Journal] = []
    counters = {letter: SyncedCounter(shop, letter, folder) for letter in ("A", "B")}
    for letter, counter in counters.items():
        for units in (3, 4):
            counter.send(counter.sell(product, batch, units))
            number, payable = (
                shop.ask(
                    f"SELECT {column} FROM bills WHERE counter_letter = %s ORDER BY serial DESC LIMIT 1",
                    letter,
                )
                for column in ("number", "payable_paise")
            )
            lines = [{"batch_id": str(batch), "units": units}]
            sold.append({"counter": letter, "number": number, "payable_paise": payable, "lines": lines})
    ledgers = {
        letter: [f"stock {batch} -4"]
        + [f"bill {bill['number']} {bill['payable_paise']}" for bill in sold if bill["counter"] == letter]
        for letter in counters
    }
    return shop, {"sold": sold, "contacts": [], "ledgers": ledgers}


def broken_rules(shop: ComplianceShop, journal: Journal) -> set[str]:
    """The names of the rules that the judge calls broken."""
    verdicts, _ = judge(shop.billing.admin_url, str(shop.shop_id), journal)
    assert len(verdicts) == 8
    return {verdict.rule for verdict in verdicts if not verdict.is_good}


def test_the_judge_accepts_an_honest_run(world: tuple[ComplianceShop, Journal]) -> None:
    assert broken_rules(*world) == set()


@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        (
            lambda journal: journal["sold"].append(journal["sold"][0] | {"number": "S1A/2627/000003"}),
            {"bills_lost", "stock_is_right"},
        ),
        (lambda journal: journal["sold"].pop(), {"bills_doubled", "stock_is_right"}),
        (lambda journal: journal["sold"][0].update(payable_paise=1), {"bills_lost"}),
        (lambda journal: journal["sold"][0]["lines"][0].update(units=2), {"stock_is_right"}),
        (lambda journal: journal["ledgers"]["B"].pop(), {"ledgers_equal"}),
        (lambda journal: journal["ledgers"]["A"].__setitem__(0, "stock x 1"), {"ledgers_equal"}),
        (
            lambda journal: journal["contacts"].append({"customer_id": "x", "name": "Anu"}),
            {"last_change_wins"},
        ),
    ],
)
def test_the_judge_notices_damage(
    world: tuple[ComplianceShop, Journal], damage: Damage, expected: set[str]
) -> None:
    shop, journal = world
    damaged = copy.deepcopy(journal)
    damage(damaged)
    assert broken_rules(shop, damaged) == expected


def test_the_judge_looks_into_the_cloud_itself(world: tuple[ComplianceShop, Journal]) -> None:
    shop, journal = world
    with psycopg.connect(shop.billing.admin_url) as admin:
        admin.execute("UPDATE pharmacist_tasks SET solved_at = now(), solved_by = 'x', solution = 'x'")
        admin.commit()
        assert broken_rules(shop, journal) == {"shortages_reported"}
        admin.execute("UPDATE pharmacist_tasks SET solved_at = NULL, solved_by = NULL, solution = NULL")


def test_three_counters_survive_a_bad_day() -> None:
    """600 operations with cut lines, lost, doubled and late messages, and power cuts."""
    program = next((path for path in PROGRAMS if path.exists()), None)
    if program is None:
        pytest.fail("build it first: cd desktop && cargo build --release -p medora-core --bin drive")
    result = run_chaos(operations=600, seed=20261228, delay_bills=0, program=str(program.resolve()))
    assert {verdict.rule: verdict.problems[:3] for verdict in result.verdicts if not verdict.is_good} == {}
    counts = result.journal["counts"]
    # A run in which nothing went wrong would prove nothing.
    assert counts["bills"] > 300
    assert counts["lines cut"] > 3
    faults = [
        sum(line[kind] for line in result.journal["lines"].values())
        for kind in ("lost", "halfLost", "doubled")
    ]
    assert sum(faults) > 3
