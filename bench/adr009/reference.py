"""The simple reference of ADR-009: every legal rule written once more by hand, without the rule language.

It is slow to change and only covers the rules of 27 December 2026. That is its purpose: it shares no code with the candidates, so
the same mistake cannot be in both.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from cloud.compliance.rules import Facts

ALL_CLASSES = ("schedule_x", "schedule_h1", "schedule_h", "antibiotic")
COPY_OF_THE_LAW = date(2022, 11, 17)
FIRST_DAY_OF_MEDORA_RULES = date(2026, 12, 27)


def is_blank(value: Any) -> bool:
    """Not given, or only spaces."""
    return value is None or str(value).strip() == ""


def rules_for_everything(facts: Any) -> list[tuple[str, date, bool, bool, str]]:
    """Rules that do not depend on a prescription: name, first day, whom it concerns, whether it is broken, outcome."""
    days, code = facts["days_to_expiry"], facts["pack_code"]
    old, new = COPY_OF_THE_LAW, FIRST_DAY_OF_MEDORA_RULES
    return [
        ("ban.forbidden", old, facts["ban"] != "none", facts["ban"] == "banned", "block"),
        ("ban.needs_a_look", old, facts["ban"] == "check", facts["pharmacist_approval"] is False, "block"),
        ("recall.frozen", old, facts["recall"] != "none", facts["recall"] == "frozen", "block"),
        ("recall.possible", old, facts["recall"] != "none", facts["recall"] == "possible", "warn"),
        ("expiry.expired", old, days is not None, days is not None and days < 0, "block"),
        ("expiry.soon", new, days is not None and days >= 0, days is not None and days < 90, "warn"),
        (
            "price.above_ceiling",
            old,
            facts["price_above_ceiling"] is not None,
            facts["price_above_ceiling"] is True,
            "warn",
        ),
        ("pack_code.mismatch", date(2023, 8, 1), code != "not_scanned", code == "mismatch", "warn"),
        ("pack_code.unreadable", date(2023, 8, 1), code != "not_scanned", code == "unreadable", "warn"),
        (
            "pack_code.not_scanned",
            date(2027, 7, 1),
            facts["needs_pack_code"] is True,
            code == "not_scanned",
            "warn",
        ),
        ("alcohol.unknown", date(2027, 1, 9), facts["alcohol_unknown"] is True, True, "warn"),
    ]


def rules_for_prescriptions(facts: Any) -> list[tuple[str, date, bool, bool, str]]:
    """Rules for medicines that need a prescription, in the same form."""
    kind = facts["prescription_class"]
    is_listed = kind in ("schedule_x", "schedule_h1", "schedule_h")
    needs_one = kind in ALL_CLASSES
    uses, earlier, packs = facts["prescription_uses_left"], facts["earlier_sales"], facts["packs"]
    old, new = COPY_OF_THE_LAW, FIRST_DAY_OF_MEDORA_RULES
    missing_reference = is_blank(facts["prescription_reference"])
    fields = {
        "prescriber_name": "prescriber_name",
        "prescriber_address": "prescriber_address",
        "prescriber_registration": "prescriber_registration",
        "patient_name": "patient_name",
        "patient_address": "patient_address",
        "date": "prescribed_on",
    }
    texts = [
        (f"prescription.{name}", old, needs_one, is_blank(facts[fact]), "block")
        for name, fact in fields.items()
    ]
    return [
        *texts,
        ("prescription.reference", old, is_listed, missing_reference, "block"),
        ("prescription.antibiotic", date(2024, 1, 6), kind == "antibiotic", missing_reference, "block"),
        ("prescription.pharmacist", old, needs_one, facts["pharmacist_approval"] is False, "block"),
        (
            "prescription.used_up",
            old,
            is_listed and uses is not None,
            uses is not None and uses <= 0,
            "block",
        ),
        (
            "prescription.second_copy",
            old,
            kind == "schedule_x",
            facts["prescription_copy_kept"] is False,
            "block",
        ),
        ("pattern.large_quantity", new, needs_one, packs is not None and packs > 10, "warn"),
        (
            "pattern.frequent_repeats",
            new,
            kind in ("schedule_x", "schedule_h1", "antibiotic") and earlier is not None,
            earlier is not None and earlier > 2,
            "warn",
        ),
    ]


def expected_answers(facts: Facts, day: date) -> dict[str, str]:
    """What must come out for one line: rule -> block, warn or allow."""
    return {
        key: outcome if is_broken else "allow"
        for key, first_day, is_concerned, is_broken, outcome in [
            *rules_for_everything(facts),
            *rules_for_prescriptions(facts),
        ]
        if is_concerned and day >= first_day
    }
