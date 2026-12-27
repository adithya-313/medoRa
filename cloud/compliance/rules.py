"""Decide whether something may be sold: block, warn or allow, always with the reason and the paragraph of the law.

The rules themselves are not in this file. They are rows of data (data/master/curated/compliance_rules.yaml, loaded into the
table compliance_rules). This file only knows how to read a rule and compare it with the facts of a sale. So a new law needs a new
row and no new program (ADR-009).

A RULE has two lists of conditions, and all conditions of a list must be true:

    applies_to   whom the rule concerns     ["prescription_class in schedule_h, schedule_h1, schedule_x"]
    broken_if    when it is broken          ["patient_address is missing"]

    not concerned             -> no answer for this rule
    concerned, not broken     -> allow
    concerned and broken      -> the rule's outcome: block or warn

A CONDITION is a short text: <fact> <comparison> <value>. The facts are listed in FACTS below, the comparisons in COMPARISONS.

Read next: facts.py, which collects the facts of a sale. The counter has the same rules in desktop/src/compliance/rules.ts.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any

# What a fact can be. None means "not known" or "not given".
Fact = str | int | bool | None
Facts = Mapping[str, Fact]

BLOCK, WARN, ALLOW = "block", "warn", "allow"
YES, NO = "yes", "no"
MISSING, GIVEN = "missing", "given"
# The kinds of facts. "choice" is one word out of a few, "text" is free text, "number" a whole number, "yes_no" true or false.
CHOICE, TEXT, NUMBER, YES_NO = "choice", "text", "number", "yes_no"

# Every fact a rule may name, with its kind and meaning. A rule that names anything else is refused when it is read.
# TO ADD A FACT: add it here, in desktop/src/compliance/rules.ts, and let facts.py fill it.
FACTS: dict[str, tuple[str, str]] = {
    "prescription_class": (
        CHOICE,
        "why a prescription is needed: schedule_x, schedule_h1, schedule_h, antibiotic or none",
    ),
    "ban": (CHOICE, "none, check (a person has to look) or banned"),
    "recall": (CHOICE, "of this batch: none, possible or frozen"),
    "pack_code": (CHOICE, "the scanned code: not_scanned, unreadable, mismatch or matches"),
    "needs_pack_code": (YES_NO, "the pack must carry a code (Schedule H2)"),
    "days_to_expiry": (NUMBER, "0: today is the last day; negative: expired; missing: cannot expire"),
    "price_above_ceiling": (YES_NO, "the printed price is above the government's price ceiling"),
    "alcohol_unknown": (YES_NO, "a law depends on the alcohol content, and nobody has entered it"),
    "prescriber_name": (TEXT, "the doctor"),
    "prescriber_address": (TEXT, "address of the doctor"),
    "prescriber_registration": (TEXT, "registration number of the doctor"),
    "patient_name": (TEXT, "the patient"),
    "patient_address": (TEXT, "address of the patient"),
    "prescription_reference": (TEXT, "number or file name under which the prescription can be found again"),
    "prescribed_on": (TEXT, "date on the prescription"),
    "prescription_uses_left": (NUMBER, "how often this prescription may still be used, this sale included"),
    "prescription_copy_kept": (YES_NO, "the shop keeps the second copy of the prescription"),
    "pharmacist_approval": (YES_NO, "the pharmacist on duty has approved this sale"),
    "packs": (NUMBER, "packs of this medicine on the bill, rounded up"),
    "earlier_sales": (NUMBER, "sales of the same medicine to this patient in the last 30 days"),
}
# comparison -> the kinds of facts it fits
COMPARISONS: dict[str, tuple[str, ...]] = {
    "is": (CHOICE, YES_NO),
    "is not": (CHOICE,),
    "in": (CHOICE,),
    "above": (NUMBER,),
    "below": (NUMBER,),
}


class RuleError(ValueError):
    """A rule is written wrongly. It is refused when it is read, so that it cannot be ignored silently during a sale."""


@dataclasses.dataclass(frozen=True)
class Condition:
    """One comparison, such as fact "days_to_expiry", comparison "below", values ("0",).

    Attributes:
        fact: Name of a fact.
        comparison: One of COMPARISONS, or "missing" or "given" for "<fact> is missing" and "<fact> is given".
        values: The words to compare with; several only for "in".
    """

    fact: str
    comparison: str
    values: tuple[str, ...]


@dataclasses.dataclass(frozen=True)
class Rule:
    """One row of the rule table.

    Attributes:
        key: Short unique name, such as "prescription.patient_address".
        outcome: What happens if it is broken: "block" or "warn".
        applies_to: Whom it concerns; empty: every sale.
        broken_if: When it is broken.
        reason: One sentence for the counter.
        remedy: What the counter can do now.
        citation: The paragraph, such as "Drugs Rules 1945, rule 65(3)(1)(d)".
        document_key: The document in which it can be read.
        starts_on: First day.
        ends_on: First day without the rule; None: still in force.
    """

    key: str
    outcome: str
    applies_to: tuple[Condition, ...]
    broken_if: tuple[Condition, ...]
    reason: str
    remedy: str
    citation: str
    document_key: str
    starts_on: date
    ends_on: date | None = None

    def is_active(self, day: date) -> bool:
        """Say whether the rule is in force on a day."""
        return self.starts_on <= day and (self.ends_on is None or day < self.ends_on)


@dataclasses.dataclass(frozen=True)
class Decision:
    """The answer of one rule for one line of a bill.

    detail names the special case, such as the number of the notification that bans this very combination.
    """

    rule_key: str
    outcome: str
    reason: str
    remedy: str
    citation: str
    detail: str | None = None


def split_condition(text: str) -> Condition:
    """Take a condition apart.

    Examples:
        "patient_name is missing"             -> fact patient_name, comparison missing
        "ban is not none"                     -> fact ban, comparison "is not", value none
        "prescription_class in schedule_h, antibiotic"  -> comparison in, two values
    """
    fact, _, rest = text.strip().partition(" ")
    rest = rest.strip()
    if rest in (f"is {MISSING}", f"is {GIVEN}"):
        return Condition(fact, rest.removeprefix("is "), ())
    # The longest comparison is tried first, because "is not" also begins with "is".
    for comparison in sorted(COMPARISONS, key=len, reverse=True):
        if rest.startswith(comparison + " "):
            words = rest.removeprefix(comparison + " ").split(",")
            return Condition(fact, comparison, tuple(word.strip() for word in words))
    raise RuleError(f"cannot understand the condition {text!r}")


def is_whole_number(text: str) -> bool:
    """True for "30" and "-5"."""
    return text.removeprefix("-").isdecimal() and text.isascii()


def read_condition(text: str) -> Condition:
    """Read a condition and refuse what makes no sense.

    Raises:
        RuleError: For an unknown fact, a comparison that does not fit the fact, or a missing or wrong value.
    """
    condition = split_condition(text)
    if condition.fact not in FACTS:
        raise RuleError(f"unknown fact in {text!r}")
    if condition.comparison in (MISSING, GIVEN):
        return condition
    kind = FACTS[condition.fact][0]
    if kind not in COMPARISONS[condition.comparison]:
        raise RuleError(f"{condition.comparison!r} does not fit the fact in {text!r}")
    if not all(condition.values) or (condition.comparison != "in" and len(condition.values) != 1):
        raise RuleError(f"needs exactly one value, or a list after 'in': {text!r}")
    value = condition.values[0]
    if kind == NUMBER and not is_whole_number(value):
        raise RuleError(f"needs a whole number: {text!r}")
    if kind == YES_NO and value not in (YES, NO):
        raise RuleError(f"needs yes or no: {text!r}")
    return condition


def is_missing(fact: Fact) -> bool:
    """A fact is missing if it was not given or is only blank space."""
    return fact is None or (isinstance(fact, str) and not fact.strip())


def is_true(condition: Condition, facts: Facts) -> bool:
    """Compare one condition with the facts.

    A missing fact makes only "is missing" true, never a comparison. Example: a hot water bottle has no expiry date, so "days_to_expiry below 0" is
    false for it. A rule that must not pass without the fact therefore needs its own row with "is missing".

    Raises:
        KeyError: If facts.py forgot a fact. That is a mistake in the program and must not look like an allowed sale.
    """
    fact = facts[condition.fact]
    if condition.comparison == MISSING:
        return is_missing(fact)
    if condition.comparison == GIVEN:
        return not is_missing(fact)
    if fact is None:
        return False
    if condition.comparison == "above":
        return int(fact) > int(condition.values[0])
    if condition.comparison == "below":
        return int(fact) < int(condition.values[0])
    # True and False are written "yes" and "no" in a rule.
    word = (YES if fact else NO) if isinstance(fact, bool) else str(fact)
    if condition.comparison == "is not":
        return word != condition.values[0]
    return word in condition.values


def read_conditions(texts: Iterable[str]) -> tuple[Condition, ...]:
    """Read a list of conditions."""
    return tuple(read_condition(text) for text in texts)


def check_rule(rule: Rule) -> Rule:
    """Refuse a rule that could never do what its author meant.

    Raises:
        RuleError: If the outcome is unknown, the rule could never be broken, a sentence is empty, or it ends before it starts.
    """
    if rule.outcome not in (BLOCK, WARN):
        raise RuleError(f"{rule.key}: the outcome must be block or warn, not {rule.outcome!r}")
    if not rule.broken_if:
        raise RuleError(f"{rule.key}: broken_if is empty, so it would stop every sale")
    sentences = (rule.key, rule.reason, rule.remedy, rule.citation, rule.document_key)
    if not all(sentence.strip() for sentence in sentences):
        raise RuleError(f"{rule.key}: name, reason, remedy, citation and document are all needed")
    if rule.ends_on is not None and rule.ends_on <= rule.starts_on:
        raise RuleError(f"{rule.key}: ends before it starts")
    return rule


def rule_from_texts(row: Mapping[str, Any]) -> Rule:
    """Build a rule from a row of the rule table, where dates may be text and conditions are lists of texts.

    Raises:
        RuleError: If the row is not a valid rule.
    """
    ends_on = row.get("ends_on") or None
    rule = Rule(
        key=row["rule_key"],
        outcome=row["outcome"],
        applies_to=read_conditions(row["applies_to"]),
        broken_if=read_conditions(row["broken_if"]),
        reason=row["reason"],
        remedy=row["remedy"],
        citation=row["citation"],
        document_key=row["document_key"],
        starts_on=date.fromisoformat(str(row["starts_on"])),
        ends_on=None if ends_on is None else date.fromisoformat(str(ends_on)),
    )
    return check_rule(rule)


def decide(
    rules: Sequence[Rule], facts: Facts, day: date, details: Mapping[str, str] | None = None
) -> list[Decision]:
    """Ask all rules that are in force about one line of a bill.

    Args:
        rules: The rule table.
        facts: Everything named in FACTS.
        day: Day of the sale in India.
        details: For some facts a text that explains them, such as {"ban": "S.O. 254(E): Nimesulide + Caffeine"}. It is added to
            the decisions of rules that are broken because of that fact.

    Returns:
        One decision per rule that concerns this line, in the order of the table. Rules that do not concern it are left out.

    Example: an expired strip of a medicine without prescription gives [expiry.expired -> block]. The prescription rules do not
    concern it, so they are not in the list.
    """
    decisions: list[Decision] = []
    for rule in rules:
        if not rule.is_active(day):
            continue
        if not all(is_true(condition, facts) for condition in rule.applies_to):
            continue
        is_broken = all(is_true(condition, facts) for condition in rule.broken_if)
        outcome = rule.outcome if is_broken else ALLOW
        explained = [
            details[part.fact] for part in rule.broken_if if is_broken and details and part.fact in details
        ]
        detail = "; ".join(explained) or None
        decisions.append(Decision(rule.key, outcome, rule.reason, rule.remedy, rule.citation, detail))
    return decisions


def worst(decisions: Iterable[Decision]) -> str:
    """The outcome for a whole bill: one block blocks it; otherwise one warning makes it a warning."""
    outcomes = {decision.outcome for decision in decisions}
    if BLOCK in outcomes:
        return BLOCK
    return WARN if WARN in outcomes else ALLOW
