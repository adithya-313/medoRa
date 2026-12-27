"""Write cases for the comparison of the Python rules with the TypeScript rules of the counter.

    python -m tools.compliance.write_shared_cases

Two parts: all legal rules with 1,500 random sales and the answers of the Python code, and 1,500 pack codes, many of them damaged, with
what Python reads. The numbers come from a fixed seed, so the file only changes when a rule changes. A test writes it again and compares.
"""

from __future__ import annotations

import dataclasses
import json
import random
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from cloud.catalogue.pack_codes import ExpectedPack, check_scan, read_pack_code
from cloud.compliance.rules import FACTS, Fact, RuleError, decide, read_condition, rule_from_texts
from data.master.curated import read_curated
from data.master.tables import split_list

FILE = Path("tests/fixtures/compliance_cases.json")
SEED = 20261228
SALES = 1_500
CODES = 1_500
FIRST_DAY = date(2026, 6, 1)
CHOICES = {
    "prescription_class": ("none", "schedule_h", "schedule_h1", "schedule_x", "antibiotic"),
    "ban": ("none", "none", "check", "banned"),
    "recall": ("none", "none", "possible", "frozen"),
    "pack_code": ("not_scanned", "unreadable", "mismatch", "matches"),
}
# Right and wrong conditions. Both programs must agree on which ones they refuse.
CONDITIONS = (
    "ban is banned", "ban is not none", "ban in check, banned", "packs above 10", "days_to_expiry below -3", "patient_name is given",
    "patient_name is missing", " packs  above 3 ", "", "ban", "ban is", "ban is ", "ban are x", "bann is x", "ban above 3",
    "ban is a, b", "ban in a,,b", "packs is 3", "packs above three", "packs above 3.5", "packs above --3", "packs above +3",
    "pharmacist_approval is true", "patient_name is Ravi", "pharmacist_approval in yes, no", "toString is x", "ban isbanned",
)  # fmt: skip


def random_fact(chance: random.Random, name: str) -> Fact:
    """One fact of a random sale. Missing and blank values are common, because the rules are about them."""
    kind = FACTS[name][0]
    if name in CHOICES:
        return chance.choice(CHOICES[name])
    if kind == "yes_no":
        return chance.choice([True, False, None])
    if kind == "number":
        return chance.choice([None, 0, 1, chance.randint(-5, 120)])
    return chance.choice([None, "", "  ", "x", "0", "ഡോ. അനു"])


def random_sale(chance: random.Random, rules: list[Any]) -> dict[str, Any]:
    """The facts of a sale, the day, and what every rule says."""
    facts = {name: random_fact(chance, name) for name in FACTS}
    day = FIRST_DAY + timedelta(days=chance.randint(0, 900))
    details = {"ban": "S.O. 1", "recall": "alert 7"} if chance.random() < 0.5 else {}
    answers = decide(rules, facts, day, details)
    return {
        "facts": facts,
        "day": day.isoformat(),
        "details": details,
        # Only name, outcome and detail: the sentences are the same for every case and would make the file ten times as big.
        "answers": [[answer.rule_key, answer.outcome, answer.detail] for answer in answers],
    }


def random_date_text(chance: random.Random) -> str:
    """A date as a maker might print it, sometimes an impossible one."""
    day, month, year = chance.randint(0, 31), chance.randint(0, 13), chance.randint(2024, 2031)
    name = ("JAN", "Feb", "march", "Sept", "DEC")[chance.randint(0, 4)]
    return chance.choice(
        [f"{month:02}/{year}", f"{day}-{month}-{year % 100}", f"{year}-{month:02}-{day:02}", f"{name}-{year}", f"{name} {year % 100}",
         f"{year}/{month}", "NA", str(year)]
    )  # fmt: skip


def random_code(chance: random.Random) -> str:
    """A code in one of the four ways, often damaged afterwards."""
    batch = "".join(chance.choices("ABXYZ0123-/ ", k=chance.randint(1, 8)))
    gtin = "".join(chance.choices("0123456789", k=14))
    digits = f"{chance.randint(24, 31)}{chance.randint(0, 13):02}{chance.randint(0, 31):02}"
    text = chance.choice(
        [
            f"01{gtin}17{digits}10{batch}",
            f"]d2\x1d01{gtin}10{batch}\x1d11{digits}",
            f"(01){gtin}(17){digits}(21)77(10){batch}",
            f"https://id.example.org/01/{gtin}/10/{batch.replace(' ', '%20')}?17={digits}&x=1",
            f"https://check.example.in/p?batch={batch.replace(' ', '+')}&exp={random_date_text(chance)}#top",
            json.dumps(
                {"Batch No.": batch, "Expiry Date": random_date_text(chance), "Brand Name": "Azee 500"}
            ),
            f"Batch No : {batch}\nEXP: {random_date_text(chance)}\r\nMfg. By = Cipla Ltd, Goa",
            f"BRAND NAME: Dolo 650 | B.No: {batch} | Exp. Date: {random_date_text(chance)} | Mfd: {random_date_text(chance)}",
        ]
    )
    if chance.random() < 0.3:  # damage: cut something out, or put something in
        place = chance.randint(0, len(text))
        text = (
            text[:place]
            + chance.choice(["", "%", "9", ":", "\x1d", "é"])
            + text[place + chance.randint(0, 3) :]
        )
    return text


def random_scan(chance: random.Random) -> dict[str, Any]:
    """A code, what we expect on the pack, what Python reads, and the result."""
    text = random_code(chance)
    code = read_pack_code(text)
    # Half of the time we expect just what the code says, so that matches occur as well.
    fits = code is not None and code.batch_number is not None and chance.random() < 0.5
    expected = ExpectedPack(
        batch_number=code.batch_number if fits and code and code.batch_number else "AB12",
        expires_on=code.expires_on if fits and code else chance.choice([None, date(2027, 8, 31)]),
        gtins=(code.gtin,) if fits and code and code.gtin else chance.choice([(), ("8901234567894",)]),
        product_name=chance.choice([None, "Azee 500 Tablet", "Dolo"]),
        manufacturer=chance.choice([None, "Cipla Limited", "X Ltd"]),
    )
    return {
        "text": text,
        "expected": dataclasses.asdict(expected),
        "code": None if code is None else dataclasses.asdict(code),
        "check": dataclasses.asdict(check_scan(text, expected)),
    }


def is_understood(text: str) -> bool:
    """Whether Python accepts a condition."""
    try:
        read_condition(text)
    except RuleError:
        return False
    return True


def make_file() -> str:
    """The content of the file, always the same for the same rules."""
    chance = random.Random(SEED)
    rows = [
        {name: text or None for name, text in row.items()}
        | {name: split_list(row[name]) for name in ("applies_to", "broken_if")}
        for row in read_curated()["compliance_rules"]
    ]
    rules = [rule_from_texts(row) for row in rows]
    content: dict[str, list[Any]] = {
        # The counter does not need the name of the document. Next to the word "key" the secret scan would take it for a password.
        "rules": [{name: value for name, value in row.items() if name != "document_key"} for row in rows],
        "conditions": [[text, is_understood(text)] for text in CONDITIONS],
        "sales": [random_sale(chance, rules) for _ in range(SALES)],
        "codes": [random_scan(chance) for _ in range(CODES)],
    }
    # One line per case, so that a change shows up in git as single lines.
    parts = [
        f"{json.dumps(name)}: [\n" + ",\n".join(json.dumps(item, default=str) for item in items) + "\n]"
        for name, items in content.items()
    ]
    return "{\n" + ",\n".join(parts) + "\n}\n"


if __name__ == "__main__":
    FILE.write_text(make_file(), encoding="utf-8")
    print(f"wrote {FILE}")
