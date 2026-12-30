"""Checks the value report against the ledger, before anybody sees it.

The report was made from bills, invoices and credit notes. This check goes another way: it takes every proof and looks for the same fact in the STOCK LEDGER and in the
AUDIT LOG, which can only be added to. It calculates every amount again from the supplier's invoice, with fractions and in plain Python instead of SQL.

    credit       the audit log has a "credit.added" for this note with the same amount
    sold_first   the ledger has the sale of this batch on this bill, and the owner had asked for it before
    stockout     the ledger has the sale; the profit fits to bill and invoice
    refill       the ledger has the sale; the price fits to the bill
    all          no line of a bill is counted twice, and the sums are right
    days         the ledger has sales on exactly as many days

An empty list means: everything agrees. Otherwise the owner app shows no number but "we are checking".
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from fractions import Fraction
from typing import Any
from uuid import UUID

from cloud.database.connection import Connection
from cloud.owner.value import CREDIT, REFILL, SOLD_FIRST, STOCKOUT, Proof

IN_LEDGER = """
SELECT reference, batch_id, -sum(quantity), min(occurred_at) FROM stock_movements
WHERE shop_id = %s AND movement_type = 'sold' AND reference = ANY(%s) GROUP BY reference, batch_id
"""
ASKED = "SELECT task_id, batch_id, created_at FROM pharmacist_tasks WHERE shop_id = %s AND task_id = ANY(%s)"
CREDITS_IN_LOG = """
SELECT entity_id, (details::jsonb->>'amount_paise')::bigint FROM audit_log WHERE action = 'credit.added' AND entity_id = ANY(%s)
"""
OF_BILLS = """
SELECT bill_id, line_number, units, taxable_paise, total_paise FROM bill_lines WHERE bill_id = ANY(%s)
"""
INVOICES = "SELECT batch_id, taxable_paise, packs, free_packs, units_per_pack FROM purchase_lines WHERE batch_id = ANY(%s)"
PRICES = "SELECT batch_id, purchase_price_paise, units_per_pack FROM batches JOIN products USING (product_id) WHERE batch_id = ANY(%s)"
LEDGER_DAYS = """
SELECT count(DISTINCT (occurred_at AT TIME ZONE 'Asia/Kolkata')::date) FROM stock_movements WHERE shop_id = %(shop)s AND movement_type = 'sold'
AND occurred_at >= %(month)s::date::timestamp AT TIME ZONE 'Asia/Kolkata' AND occurred_at < (%(until)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata'
"""


def unit_costs(connection: Connection, batches: list[UUID]) -> dict[UUID, Fraction]:
    """What one unit of every batch has cost, as an exact fraction: all invoices of the batch together, free goods included."""
    paid: Counter[UUID] = Counter()
    units: Counter[UUID] = Counter()
    for batch_id, taxable, packs, free, per_pack in connection.execute(INVOICES, (batches,)):
        paid[batch_id] += taxable
        units[batch_id] += (packs + free) * per_pack
    costs = {
        batch_id: Fraction(price, per_pack)
        for batch_id, price, per_pack in connection.execute(PRICES, (batches,))
    }
    return costs | {batch_id: Fraction(paid[batch_id], units[batch_id]) for batch_id in units}


def is_near(paise: int, exact: Fraction) -> bool:
    """Both steps of a profit are rounded, so up to one paisa may be between the two ways."""
    return abs(paise - exact) <= 1


def check_credits(connection: Connection, proofs: list[Proof]) -> list[str]:
    """Every credit note stands in the audit log with the same amount."""
    ids = [str(proof.source_id) for proof in proofs]
    logged = dict(connection.execute(CREDITS_IN_LOG, (ids,)).fetchall())
    return [f"credit note {proof.document}: the audit log says {logged.get(str(proof.source_id))}, the report {proof.paise}" for proof in proofs if logged.get(str(proof.source_id)) != proof.paise]  # fmt: skip


def check_sales(connection: Connection, shop_id: UUID, proofs: list[Proof]) -> list[str]:
    """Every sale is in the ledger, with at least as many units, and its amount can be calculated again."""
    batches = sorted({proof.batch_id for proof in proofs if proof.batch_id is not None}, key=str)
    ledger = {
        (reference, batch_id): (int(units), when)
        for reference, batch_id, units, when in connection.execute(
            IN_LEDGER, (shop_id, [proof.document for proof in proofs])
        )
    }
    bills = {
        (bill_id, line): (units, taxable, total)
        for bill_id, line, units, taxable, total in connection.execute(
            OF_BILLS, ([proof.source_id for proof in proofs],)
        )
    }
    asked = {
        task_id: (batch_id, when)
        for task_id, batch_id, when in connection.execute(
            ASKED, (shop_id, [proof.reason_id for proof in proofs if proof.reason_id is not None])
        )
    }
    costs = unit_costs(connection, batches)
    amount_of: dict[str, Callable[[Proof, int, int, int], Fraction]] = {
        SOLD_FIRST: lambda proof, units, taxable, total: proof.units * costs[proof.batch_id],  # type: ignore[index]
        STOCKOUT: lambda proof, units, taxable, total: proof.units * (Fraction(taxable, units) - costs[proof.batch_id]),  # type: ignore[index]
        REFILL: lambda proof, units, taxable, total: Fraction(proof.units * total, units),
    }  # fmt: skip
    problems = []
    for proof in proofs:
        where = f"bill {proof.document}, line {proof.line}"
        units, sold_at = ledger.get((proof.document, proof.batch_id), (0, None))
        if units < proof.units:
            problems.append(f"{where}: the ledger has {units} units, the report counts {proof.units}")
        elif not is_near(proof.paise, amount_of[proof.kind](proof, *bills[(proof.source_id, proof.line)])):
            problems.append(f"{where}: {proof.paise} paise cannot be calculated again")
        elif proof.kind == SOLD_FIRST:
            batch_id, asked_at = asked.get(proof.reason_id or 0, (None, None))
            if batch_id != proof.batch_id or asked_at is None or asked_at > sold_at:
                problems.append(f"{where}: nobody had asked to sell this batch first")
    return problems


def check_report(connection: Connection, shop_id: UUID, report: dict[str, Any]) -> list[str]:
    """Compare a report of value.py with ledger and audit log. Returns one sentence per difference."""
    proofs: list[Proof] = report["proofs"]
    sums: Counter[str] = Counter()
    for proof in proofs:
        sums[proof.kind] += proof.paise
    problems = []
    wanted = {
        "expiry_paise": sums[CREDIT] + sums[SOLD_FIRST],
        "stockout_paise": sums[STOCKOUT],
        "refill_paise": sums[REFILL],
        "total_paise": sums[CREDIT] + sums[SOLD_FIRST] + sums[STOCKOUT],
    }
    problems += [
        f"{name}: {report[name]} is not the sum of its proofs, {amount}"
        for name, amount in wanted.items()
        if report[name] != amount
    ]
    # Refills stand beside the total, so a refill may be the same sale as an avoided stockout. Within the total, nothing may be there twice.
    counted = Counter((proof.source_id, proof.line) for proof in proofs if proof.kind != REFILL)
    problems += [f"{line[0]}, line {line[1]}, is counted {times} times" for line, times in counted.items() if times > 1]  # fmt: skip
    problems += check_credits(connection, [proof for proof in proofs if proof.kind == CREDIT])
    problems += check_sales(connection, shop_id, [proof for proof in proofs if proof.kind != CREDIT])
    row = connection.execute(LEDGER_DAYS, {"shop": shop_id, "month": report["month"], "until": report["until"]}).fetchone()  # fmt: skip
    if (
        row is None
        or row[0] != report["open_days"]
        or not 0 <= report["complete_days"] <= report["open_days"]
    ):
        problems.append(
            f"the ledger has sales on {row and row[0]} days, the report says {report['open_days']}"
        )
    return problems
