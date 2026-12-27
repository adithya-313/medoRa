"""The rule-coverage matrix: for every rule one sale that breaks it and one that respects it.

Written by hand and on purpose not derived from compliance_rules.yaml. If a rule is added, removed, or quietly changes its meaning, a test
compares it with this page and fails. The citations are repeated here for the same reason; they were compared with the official texts
(Drugs Rules 1945 as amended up to 1 July 2024) on 27 December 2026.

Only the facts that differ from an ordinary sale without problems are named.
"""

from __future__ import annotations

import dataclasses
from datetime import date

from cloud.compliance.rules import BLOCK, WARN, Fact

# An ordinary, harmless sale: two strips of a medicine without prescription.
ORDINARY: dict[str, Fact] = {
    "prescription_class": "none",
    "ban": "none",
    "recall": "none",
    "pack_code": "not_scanned",
    "needs_pack_code": False,
    "days_to_expiry": 400,
    "price_above_ceiling": None,
    "alcohol_unknown": False,
    "prescriber_name": None,
    "prescriber_address": None,
    "prescriber_registration": None,
    "patient_name": None,
    "patient_address": None,
    "prescription_reference": None,
    "prescribed_on": None,
    "prescription_uses_left": None,
    "prescription_copy_kept": False,
    "pharmacist_approval": False,
    "packs": 2,
    "earlier_sales": None,
}
# A complete prescription sale.
COMPLETE: dict[str, Fact] = {
    "prescription_class": "schedule_h",
    "prescriber_name": "Dr Anu Thomas",
    "prescriber_address": "Taluk Hospital, Punalur",
    "prescriber_registration": "TCMC 12345",
    "patient_name": "Ravi",
    "patient_address": "MG Road 1, Punalur",
    "prescription_reference": "OP 881",
    "prescribed_on": "2026-12-26",
    "prescription_uses_left": 1,
    "pharmacist_approval": True,
    "earlier_sales": 0,
}
ALL_CLASSES = ("schedule_h", "schedule_h1", "schedule_x", "antibiotic")
LISTED = ("schedule_h", "schedule_h1", "schedule_x")


@dataclasses.dataclass(frozen=True)
class RuleCase:
    """One rule with both sales.

    Attributes:
        key: Name of the rule.
        outcome: What must happen when it is broken.
        citation: The paragraph it must name.
        broken: Facts of a sale that breaks it.
        kept: Facts of a sale that it concerns and that respects it.
        not_concerned: Facts of a sale that the rule must not talk about; None if it concerns every sale of its kind.
        classes: Prescription classes for which the rule must work, tried one by one.
        day: Day of the sale.
        never_broken_alone: True if the rule only applies where it is broken, so that there is no sale that keeps it.
    """

    key: str
    outcome: str
    citation: str
    broken: dict[str, Fact]
    kept: dict[str, Fact]
    not_concerned: dict[str, Fact] | None = None
    classes: tuple[str, ...] = ()
    day: date = date(2026, 12, 27)
    never_broken_alone: bool = False


def missing(
    fact: str, key: str, citation: str, classes: tuple[str, ...] = ALL_CLASSES, value: Fact = None
) -> RuleCase:
    """A prescription rule: the sale is complete except for one fact."""
    return RuleCase(key, BLOCK, citation, COMPLETE | {fact: value}, COMPLETE, {}, classes)


RULES = "Drugs Rules 1945, rule "
ACT = "Drugs and Cosmetics Act 1940, section "
CASES = [
    RuleCase("ban.forbidden", BLOCK, ACT + "26A", {"ban": "banned", "pharmacist_approval": True}, {"ban": "check"}, {}),
    RuleCase(
        "ban.needs_a_look", BLOCK, ACT + "26A", {"ban": "check"}, {"ban": "check", "pharmacist_approval": True}, {}
    ),
    RuleCase(
        "recall.frozen", BLOCK, ACT + "18(a)(i)", {"recall": "frozen", "pharmacist_approval": True}, {"recall": "possible"}, {}
    ),
    RuleCase("recall.possible", WARN, ACT + "18(a)(i)", {"recall": "possible"}, {"recall": "frozen"}, {}),
    RuleCase(
        "expiry.expired",
        BLOCK,
        RULES + "65(17)",
        {"days_to_expiry": -1, "pharmacist_approval": True},
        {"days_to_expiry": 0},  # the printed day itself is the last day on which it may be sold
        {"days_to_expiry": None},
    ),
    RuleCase(
        "expiry.soon",
        WARN,
        "medoRa's own rule; the law (rule 65(17)) only forbids expired medicine",
        {"days_to_expiry": 89},
        {"days_to_expiry": 90},
        {"days_to_expiry": -1},
    ),
    missing("prescription_reference", "prescription.reference", RULES + "65(9)(a)", LISTED),
    missing(
        "prescription_reference",
        "prescription.antibiotic",
        "Operation AMRITH, Kerala Drugs Control Department, January 2024",
        ("antibiotic",),
        "  ",
    ),
    missing("prescriber_name", "prescription.prescriber_name", RULES + "65(3)(1)(c)"),
    missing("prescriber_address", "prescription.prescriber_address", RULES + "65(3)(1)(c)"),
    missing(
        "prescriber_registration", "prescription.prescriber_registration", "Code of Medical Ethics Regulations 2002, 1.4.1"
    ),
    missing("patient_name", "prescription.patient_name", RULES + "65(3)(1)(d)", value=" "),
    missing("patient_address", "prescription.patient_address", RULES + "65(3)(1)(d)"),
    missing("prescribed_on", "prescription.date", RULES + "65(10)(a)"),
    missing("pharmacist_approval", "prescription.pharmacist", RULES + "65(2)", value=False),
    missing("prescription_uses_left", "prescription.used_up", RULES + "65(11)(a)", LISTED, 0),
    RuleCase(
        "prescription.second_copy",
        BLOCK,
        RULES + "65(9)(a)",
        COMPLETE | {"prescription_class": "schedule_x"},
        COMPLETE | {"prescription_class": "schedule_x", "prescription_copy_kept": True},
        COMPLETE | {"prescription_class": "schedule_h1"},
    ),
    RuleCase(
        "price.above_ceiling",
        WARN,
        "Drugs (Prices Control) Order 2013, paragraphs 14(1) and 26",
        {"price_above_ceiling": True},
        {"price_above_ceiling": False},
        {},
    ),
    RuleCase(
        "pack_code.mismatch", WARN, RULES + "96(6) and (7), Schedule H2", {"pack_code": "mismatch"}, {"pack_code": "matches"}, {}
    ),
    RuleCase(
        "pack_code.unreadable",
        WARN,
        RULES + "96(6) and (7), Schedule H2",
        {"pack_code": "unreadable"},
        {"pack_code": "matches"},
        {},
    ),
    RuleCase(
        "pack_code.not_scanned",
        WARN,
        RULES + "96(6), Schedule H2 Table 2",
        {"needs_pack_code": True},
        {"needs_pack_code": True, "pack_code": "matches"},
        {},
        day=date(2027, 7, 1),
    ),
    RuleCase(
        "alcohol.unknown",
        WARN,
        "G.S.R. 607(E) of 2026, Schedule H1 entry 52",
        {"alcohol_unknown": True},
        {},
        {},
        day=date(2027, 1, 9),
        never_broken_alone=True,
    ),
    RuleCase(
        "pattern.large_quantity",
        WARN,
        "medoRa's own rule; the prescription must state the total amount (Drugs Rules 1945, rule 65(10)(c))",
        COMPLETE | {"packs": 11},
        COMPLETE | {"packs": 10},
        {"packs": 11},
        ALL_CLASSES,
    ),
    RuleCase(
        "pattern.frequent_repeats",
        WARN,
        "medoRa's own rule, to notice misuse early",
        COMPLETE | {"earlier_sales": 3},
        COMPLETE | {"earlier_sales": 2},
        COMPLETE | {"earlier_sales": 3, "prescription_class": "schedule_h"},
        ("schedule_x", "schedule_h1", "antibiotic"),
    ),
]  # fmt: skip
