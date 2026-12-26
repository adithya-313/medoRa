"""Write 1,000 random carts with the prices the Python code calculates, for the comparison with the TypeScript code.

    python -m tools.billing.write_random_carts

The golden bills are written by hand; these carts are meant to be ugly: tiny amounts, odd pack sizes, strange rates. The numbers
come from a fixed seed, so the file only changes when a rule changes. A test writes them again and compares.
"""

from __future__ import annotations

import dataclasses
import json
import random
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from cloud.billing.fefo import BatchChoiceError, BatchStock, choose_batches
from cloud.billing.pricing import Cart, CartLine, PricingError, price_cart

FILE = Path("tests/fixtures/random_carts.json")
SEED = 20261227
CARTS = 1_000
FIRST_DAY = date(2026, 12, 27)


def random_line(chance: random.Random) -> CartLine:
    """One line. Small numbers are more likely, because rounding errors show up there."""
    pack = chance.choice([1, 1, 3, 7, 10, 15, 100])
    mrp = chance.choice([chance.randint(1, 300), chance.randint(100, 50_000), chance.randint(1, 90_000_000)])
    return CartLine(
        units=chance.choice([1, 2, chance.randint(1, 40)]),
        units_per_pack=pack,
        pack_price_paise=chance.choice([mrp, mrp * 3 // 4, mrp + chance.randint(0, 1)]),
        mrp_paise=mrp,
        gst_rate_basis_points=chance.choice([0, 500, 1800, 4000, chance.randint(0, 3000)]),
        discount_basis_points=chance.choice([0, 0, 1000, chance.randint(0, 10_000)]),
    )


def random_cart(chance: random.Random) -> Cart:
    """One cart with 1 to 6 lines."""
    return Cart(
        lines=tuple(random_line(chance) for _ in range(chance.randint(1, 6))),
        bill_discount_paise=chance.choice([0, 0, 1, chance.randint(0, 5_000)]),
        price_includes_tax=chance.random() < 0.7,
        is_inter_state=chance.random() < 0.3,
        rounds_to_rupee=chance.random() < 0.8,
    )


def outcome(cart: Cart) -> dict[str, Any]:
    """The priced bill, or the code of the refusal."""
    try:
        return dataclasses.asdict(price_cart(cart))
    except PricingError as error:
        return {"error": error.code}


def random_choice(chance: random.Random) -> dict[str, Any]:
    """One question about batches with its answer."""
    batches = [
        BatchStock(
            f"batch-{number}",
            chance.randint(-3, 30),
            chance.choice([None, FIRST_DAY + timedelta(days=chance.randint(-5, 200))]),
        )
        for number in range(chance.randint(0, 5))
    ]
    question: dict[str, Any] = {
        "units": chance.randint(0, 50),
        "chosen_batch": chance.choice([None, None, f"batch-{chance.randint(0, 5)}"]),
        "reason": chance.choice(["", "in the drawer"]),
    }
    answer: dict[str, Any]
    try:
        picks = choose_batches(batches, today=FIRST_DAY, **question)
        answer = {"picks": [dataclasses.asdict(pick) for pick in picks]}
    except BatchChoiceError as error:
        answer = {"error": error.code, "available": error.available}
    stock = [
        {"batch_id": b.batch_id, "units": b.units, "expires_on": b.expires_on and b.expires_on.isoformat()}
        for b in batches
    ]
    return {"batches": stock, "today": FIRST_DAY.isoformat(), **question, "answer": answer}


def make_file() -> str:
    """The whole file as text. One line per case keeps it small and changes readable."""
    chance = random.Random(SEED)
    carts = [random_cart(chance) for _ in range(CARTS)]
    lines = [
        json.dumps({"cart": dataclasses.asdict(cart), "expected": outcome(cart)}, separators=(",", ":"))
        for cart in carts
    ]
    choices = [json.dumps(random_choice(chance), separators=(",", ":")) for _ in range(CARTS // 2)]
    return '{"carts":[\n' + ",\n".join(lines) + '\n],"batch_choices":[\n' + ",\n".join(choices) + "\n]}\n"


if __name__ == "__main__":
    FILE.write_text(make_file(), encoding="utf-8", newline="\n")
    print(f"Wrote {FILE}")
