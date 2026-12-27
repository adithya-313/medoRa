"""Collect the facts of a sale from the database and ask the rules about every line.

    lines + prescription + approval  ->  facts of each line  ->  rules.decide()  ->  CheckedLine

Used twice: before a sale, so that the counter can show what is missing, and again while the bill is stored.
Everything here expects to run inside tenant_transaction.

Read next: approvals.py (the pharmacist's approval), cloud/billing/storage.py (who calls this).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from cloud.catalogue.pack_codes import NOT_SCANNED, ExpectedPack, check_scan
from cloud.compliance.rules import BLOCK, Decision, Fact, Rule, decide, rule_from_texts, worst
from cloud.database.connection import Connection

INDIA = ZoneInfo("Asia/Kolkata")
NO_PRESCRIPTION_NEEDED = "none"


@dataclasses.dataclass(frozen=True)
class Prescription:
    """What the counter copied from a prescription. Everything may be missing; the rules then say what is needed.

    Attributes:
        reference: Number of the prescription, or the name of its scan.
        prescribed_on: Date on the prescription.
        repeats_allowed: How often the doctor allowed it to be used again. 0: only once.
        copy_kept: Schedule X only: the shop keeps the second copy.
    """

    prescriber_name: str | None = None
    prescriber_address: str | None = None
    prescriber_registration: str | None = None
    patient_name: str | None = None
    patient_address: str | None = None
    reference: str | None = None
    prescribed_on: date | None = None
    repeats_allowed: int = 0
    copy_kept: bool = False


@dataclasses.dataclass(frozen=True)
class LineToCheck:
    """One line of a bill: units of one batch of one product. scanned_code is the text of the pack's code, if it was scanned."""

    product_id: UUID
    batch_id: UUID
    units: int
    scanned_code: str | None = None


@dataclasses.dataclass(frozen=True)
class CheckedLine:
    """The answer for one line.

    Attributes:
        line_number: 1 for the first line.
        product_id: The product.
        prescription_class: Why a prescription is needed, or "none".
        decisions: One per rule that concerns the line, also those that allow it.
    """

    line_number: int
    product_id: UUID
    prescription_class: str
    decisions: tuple[Decision, ...]

    @property
    def needs_pharmacist(self) -> bool:
        """True if a pharmacist has to approve: for every prescription medicine, and if a ban may fit."""
        return self.prescription_class != NO_PRESCRIPTION_NEEDED or any(
            decision.rule_key == "ban.needs_a_look" for decision in self.decisions
        )


class SaleBlockedError(Exception):
    """The law does not allow this sale as it is. The lines say why, and what can be done."""

    def __init__(self, lines: Sequence[CheckedLine]) -> None:
        super().__init__("the sale is blocked")
        self.lines = tuple(lines)

    def broken_rules(self) -> list[str]:
        """The names of the rules that block, each once, in alphabetical order."""
        return sorted(
            {found.rule_key for line in self.lines for found in line.decisions if found.outcome == BLOCK}
        )


class NoRulesError(Exception):
    """Nobody has loaded the laws into this database (python -m data.master load)."""


def load_rules(connection: Connection, day: date) -> list[Rule]:
    """Read the rules that are in force on a day. They are read for every sale, so a new law works at once.

    Raises:
        NoRulesError: If there is not a single rule. Selling on would look as if everything had been checked and allowed.
    """
    columns = (
        "rule_key",
        "outcome",
        "applies_to",
        "broken_if",
        "reason",
        "remedy",
        "citation",
        "document_key",
        "starts_on",
        "ends_on",
    )
    rows = connection.execute(
        f"SELECT {', '.join(columns)} FROM compliance_rules "
        "WHERE starts_on <= %s AND (ends_on IS NULL OR %s < ends_on) ORDER BY rule_key",
        (day, day),
    ).fetchall()
    if not rows:
        raise NoRulesError(f"no legal rules are loaded for {day}")
    return [rule_from_texts(dict(zip(columns, row, strict=True))) for row in rows]


@dataclasses.dataclass(frozen=True)
class BatchFacts:
    """What the database knows about the product and batch of a line."""

    name: str
    units_per_pack: int
    gst_rate: int
    prescription_class: str
    flags: dict[str, str]
    batch_number: str
    expires_on: date | None
    manufactured_on: date | None
    mrp_paise: int
    gtins: tuple[str, ...]
    manufacturer: str | None


def load_batch(connection: Connection, line: LineToCheck, day: date) -> BatchFacts:
    """Read product, batch and all legal flags of one line."""
    row = connection.execute(
        "SELECT products.name, units_per_pack, gst_rate_basis_points, prescription_class(product_id, %(day)s), "
        "batch_number, expires_on, manufactured_on, mrp_paise, products.gtin, batches.gtin, manufacturers.name "
        "FROM batches JOIN products USING (product_id) "
        "LEFT JOIN manufacturers ON manufacturers.manufacturer_id = coalesce(batches.manufacturer_id, products.manufacturer_id) "
        "WHERE batch_id = %(batch)s AND product_id = %(product)s",
        {"day": day, "batch": line.batch_id, "product": line.product_id},
    ).fetchone()
    if row is None:
        raise ValueError(f"no batch {line.batch_id} of product {line.product_id}")
    flags: dict[str, list[str]] = {}
    for flag, detail in connection.execute(
        "SELECT flag, detail FROM product_flags(%s, %s) ORDER BY flag, detail", (line.product_id, day)
    ):
        flags.setdefault(flag, []).append(detail or "")
    name, pack, gst, needs, batch_number, expires_on, made_on, mrp, product_gtin, batch_gtin, maker = row
    return BatchFacts(
        name=name,
        units_per_pack=pack,
        gst_rate=gst,
        prescription_class=needs,
        flags={flag: "; ".join(details) for flag, details in flags.items()},
        batch_number=batch_number,
        expires_on=expires_on,
        manufactured_on=made_on,
        mrp_paise=mrp,
        gtins=tuple(gtin for gtin in (product_gtin, batch_gtin) if gtin),
        manufacturer=maker,
    )


def is_above_ceiling(mrp_paise: int, units_per_pack: int, gst_rate: int, ceilings: str | None) -> bool | None:
    """Compare the printed price of one unit with the government's ceiling, to which GST is added.

    If several ceilings fit (the official list can name a strength twice), the highest one counts, to avoid a false alarm.
    Everything is multiplied out, so nothing is lost by dividing.

    Example: ceiling ₹2.00 per tablet, 5% GST: allowed are ₹2.10. A strip of 10 for ₹21.00 is fine, for ₹21.01 it is not.

    Args:
        ceilings: Prices in paise per unit without GST, such as "200; 215"; None if there is no ceiling.
    """
    if ceilings is None:
        return None
    ceiling = max(int(price) for price in ceilings.split("; "))
    return mrp_paise * 10_000 > ceiling * units_per_pack * (10_000 + gst_rate)


def must_carry_code(connection: Connection, product_id: UUID, made_on: date | None, day: date) -> bool:
    """Schedule H2 asks for a code only on packs made while the rule was in force (CDSCO, FAQ of 21 July 2023, question 6).

    So the question is not "is there a rule today?" but "was there a rule for this medicine on the day it was made?". A batch
    without a manufacturing date is treated like one made today: asking for a scan once too often is safer.
    """
    row = connection.execute(
        "SELECT EXISTS (SELECT 1 FROM active_schedule_rules(%s, %s) WHERE flag = 'qr_code')",
        (product_id, made_on or day),
    ).fetchone()
    return bool(row and row[0])


def contains_antibiotic(connection: Connection, product_ids: Sequence[UUID]) -> bool:
    """True if one of the products is an antibiotic for the whole body. Then the patient gets the advice of Operation AMRITH.

    The prescription class cannot answer this: Cefixime is an antibiotic, but its class is schedule_h1, the stricter one.
    """
    row = connection.execute(
        "SELECT coalesce(bool_or(is_systemic_antibiotic(wanted)), false) FROM unnest(%s::uuid[]) AS wanted",
        (list(product_ids),),
    ).fetchone()
    return bool(row and row[0])


def recall_state(connection: Connection, batch_id: UUID) -> tuple[str, str | None]:
    """Whether a batch is recalled: none, possible or frozen, with the alert that says so."""
    row = connection.execute("SELECT state, alert FROM batch_recall(%s)", (batch_id,)).fetchone()
    return ("none", None) if row is None else (row[0], row[1])


def prescription_facts(connection: Connection, prescription: Prescription) -> dict[str, Fact]:
    """The facts that are the same for every line of the bill."""
    given = prescription
    uses_left: int | None = None
    if given.prescriber_registration and given.reference and given.prescribed_on:
        row = connection.execute(
            "SELECT prescription_uses_left(%s, %s, %s, %s)",
            (given.prescriber_registration, given.reference, given.prescribed_on, given.repeats_allowed),
        ).fetchone()
        uses_left = row[0] if row else None
    return {
        "prescriber_name": given.prescriber_name,
        "prescriber_address": given.prescriber_address,
        "prescriber_registration": given.prescriber_registration,
        "patient_name": given.patient_name,
        "patient_address": given.patient_address,
        "prescription_reference": given.reference,
        "prescribed_on": given.prescribed_on.isoformat() if given.prescribed_on else None,
        "prescription_uses_left": uses_left,
        "prescription_copy_kept": given.copy_kept,
    }


def earlier_sales(
    connection: Connection, product_id: UUID, prescription: Prescription, moment: datetime
) -> int | None:
    """How often the patient bought the same medicine in the last 30 days; None without name and address."""
    if not prescription.patient_name or not prescription.patient_address:
        return None
    row = connection.execute(
        "SELECT earlier_sales(%s, %s, %s, %s)",
        (product_id, prescription.patient_name, prescription.patient_address, moment),
    ).fetchone()
    return row[0] if row else None


def check_sale(
    connection: Connection,
    lines: Sequence[LineToCheck],
    prescription: Prescription | None,
    is_approved: bool,
    moment: datetime,
) -> list[CheckedLine]:
    """Ask all rules about all lines of a bill.

    Args:
        connection: Inside tenant_transaction.
        lines: What is sold, one line per batch.
        prescription: What was copied from the prescription; None: there is none.
        is_approved: Whether the pharmacist on duty has approved this sale.
        moment: Time of the sale. Its day in India decides which rules are in force.

    Returns:
        One answer per line, in the same order.
    """
    day = moment.astimezone(INDIA).date()
    rules = load_rules(connection, day)
    shared = prescription_facts(connection, prescription or Prescription())
    shared["pharmacist_approval"] = is_approved
    # The same medicine can stand on two lines (two batches). For "unusually much" they are added up.
    units_of: dict[UUID, int] = {}
    for line in lines:
        units_of[line.product_id] = units_of.get(line.product_id, 0) + line.units

    checked: list[CheckedLine] = []
    for number, line in enumerate(lines, start=1):
        batch = load_batch(connection, line, day)
        facts, details = line_facts(connection, line, batch, units_of[line.product_id], day)
        needs_prescription = batch.prescription_class != NO_PRESCRIPTION_NEEDED
        facts["earlier_sales"] = (
            earlier_sales(connection, line.product_id, prescription, moment)
            if needs_prescription and prescription
            else None
        )
        decisions = decide(rules, shared | facts, day, details)
        checked.append(CheckedLine(number, line.product_id, batch.prescription_class, tuple(decisions)))
    return checked


def line_facts(
    connection: Connection, line: LineToCheck, batch: BatchFacts, units_on_bill: int, day: date
) -> tuple[dict[str, Any], dict[str, str]]:
    """The facts of one line, and texts that explain some of them."""
    details: dict[str, str] = {}
    ban = "banned" if "banned" in batch.flags else "check" if "check_ban" in batch.flags else "none"
    if ban != "none":
        details["ban"] = batch.flags["banned" if ban == "banned" else "check_ban"]
    recall, alert = recall_state(connection, line.batch_id)
    if alert:
        details["recall"] = alert
    code = check_scan(
        line.scanned_code,
        ExpectedPack(batch.batch_number, batch.expires_on, batch.gtins, batch.name, batch.manufacturer),
    )
    if code.differences:
        details["pack_code"] = "differs: " + ", ".join(code.differences)
    facts: dict[str, Any] = {
        "prescription_class": batch.prescription_class,
        "ban": ban,
        "recall": recall,
        "pack_code": code.result,
        "needs_pack_code": code.result == NOT_SCANNED
        and must_carry_code(connection, line.product_id, batch.manufactured_on, day),
        "days_to_expiry": None if batch.expires_on is None else (batch.expires_on - day).days,
        "price_above_ceiling": is_above_ceiling(
            batch.mrp_paise, batch.units_per_pack, batch.gst_rate, batch.flags.get("price_ceiling")
        ),
        "alcohol_unknown": "check_alcohol" in batch.flags,
        # Rounded up: 11 tablets out of strips of 10 are 2 packs.
        "packs": -(-units_on_bill // batch.units_per_pack),
    }
    return facts, details


def refuse_if_blocked(checked: Sequence[CheckedLine]) -> None:
    """Stop the sale if at least one rule blocks it.

    Raises:
        SaleBlockedError: With all lines, so the counter can show everything that is missing at once.
    """
    if worst(decision for line in checked for decision in line.decisions) == BLOCK:
        raise SaleBlockedError(checked)
