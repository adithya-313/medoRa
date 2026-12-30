"""Read the registers that an inspector may ask for, and check that they are complete.

    schedule_h1    Drugs Rules, rule 65(3)(1)(h): separate register, kept three years
    schedule_x     rule 65(21): separate pages for each drug, with what came in and what went out
    antibiotic     Operation AMRITH: every antibiotic that was sold, with its prescription

The entries are written by the database while a bill is stored (migration 0015). Here they are only read. A return is shown in the
line of the sale, because the serial numbers belong to the sales.

Read next: pages.py, which turns the rows into printable pages.
"""

from __future__ import annotations

import csv
import dataclasses
import io
from datetime import date, datetime
from uuid import UUID

from cloud.database.connection import Connection

REGISTERS = ("schedule_h1", "schedule_x", "antibiotic")
# Longer than any law asks for: H1 three years, prescriptions for Schedule X two years. Nothing is ever deleted, so this number is only
# printed on the pages and compared with the age of the oldest entry.
RETENTION_YEARS = 5


@dataclasses.dataclass(frozen=True)
class RegisterRow:
    """One sold line in a register, with everything the law asks for."""

    serial: int
    sold_at: datetime
    bill_number: str
    product: str
    units: int
    returned_units: int
    base_unit: str
    manufacturer: str | None
    batch_number: str
    expires_on: date | None
    prescriber_name: str
    prescriber_address: str
    prescriber_registration: str
    patient_name: str
    patient_address: str
    prescription_reference: str
    prescribed_on: date
    prescription_serial: int
    pharmacist_name: str
    council_number: str


@dataclasses.dataclass(frozen=True)
class ReceivedRow:
    """A delivery of a Schedule X medicine; rule 65(21)(b)(ii) wants it in the same register."""

    received_at: datetime
    product: str
    units: int
    base_unit: str
    supplier: str
    supplier_licence: str | None
    manufacturer: str | None
    batch_number: str
    reference: str | None


@dataclasses.dataclass(frozen=True)
class CompletenessReport:
    """The result of an audit.

    Attributes:
        lines_checked: Sold lines that needed a prescription.
        register_entries: Entries found for them.
        problems: One sentence for everything that is missing. Empty: complete.
    """

    lines_checked: int
    register_entries: int
    problems: tuple[str, ...]


# A day in Kerala, as two moments. Example: 5 January is from 4 January 18:30 UTC to 5 January 18:30 UTC.
PERIOD = (
    "bills.billed_at >= (%(first)s::date)::timestamp AT TIME ZONE 'Asia/Kolkata' "
    "AND bills.billed_at < (%(last)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata'"
)


def read_register(
    connection: Connection, shop_id: UUID, register: str, first_day: date, last_day: date
) -> list[RegisterRow]:
    """Read one register for some days, in the order of the serial numbers, which is also the order in time.

    Args:
        connection: Inside tenant_transaction, for a role that may read registers.
        shop_id: The shop; every shop has its own registers.
        register: One of REGISTERS.
        first_day: First day in India.
        last_day: Last day, included.
    """
    rows = connection.execute(
        f"""
        SELECT entry.serial, bills.billed_at, bills.number, products.name, line.units,
               coalesce((SELECT -sum(back.units) FROM bills note JOIN bill_lines back USING (tenant_id, bill_id)
                         WHERE note.tenant_id = bills.tenant_id AND note.original_bill_id = bills.bill_id
                           AND back.returned_line = line.line_number), 0)::integer,
               products.base_unit, manufacturers.name, batches.batch_number, batches.expires_on,
               given.prescriber_name, given.prescriber_address, given.prescriber_registration,
               given.patient_name, given.patient_address, given.reference, given.prescribed_on, given.serial,
               shift.pharmacist_name, shift.council_number
        FROM register_entries entry
        JOIN bills USING (tenant_id, bill_id)
        JOIN bill_lines line USING (tenant_id, bill_id, line_number)
        JOIN prescriptions given USING (tenant_id, bill_id)
        JOIN products USING (product_id)
        JOIN batches ON batches.tenant_id = line.tenant_id AND batches.batch_id = line.batch_id
        LEFT JOIN manufacturers
          ON manufacturers.manufacturer_id = coalesce(batches.manufacturer_id, products.manufacturer_id)
        JOIN sale_approvals approval ON approval.tenant_id = bills.tenant_id AND approval.approval_id = bills.approval_id
        JOIN duty_shifts shift ON shift.tenant_id = approval.tenant_id AND shift.shift_id = approval.shift_id
        WHERE entry.shop_id = %(shop)s AND entry.register = %(register)s AND {PERIOD}
        ORDER BY entry.serial
        """,
        {"shop": shop_id, "register": register, "first": first_day, "last": last_day},
    ).fetchall()
    return [RegisterRow(*row) for row in rows]


def read_received(
    connection: Connection, shop_id: UUID, first_day: date, last_day: date
) -> list[ReceivedRow]:
    """Read the deliveries of Schedule X medicines for some days, sorted by medicine and time."""
    rows = connection.execute(
        """
        SELECT movement.occurred_at, products.name, movement.quantity, products.base_unit, suppliers.name,
               coalesce(batches.supplier_licence_number, suppliers.licence_number), manufacturers.name,
               batches.batch_number, movement.reference
        FROM stock_movements movement
        JOIN products USING (product_id)
        JOIN batches ON batches.tenant_id = movement.tenant_id AND batches.batch_id = movement.batch_id
        JOIN suppliers ON suppliers.tenant_id = batches.tenant_id AND suppliers.supplier_id = batches.supplier_id
        LEFT JOIN manufacturers
          ON manufacturers.manufacturer_id = coalesce(batches.manufacturer_id, products.manufacturer_id)
        WHERE movement.shop_id = %(shop)s AND movement.movement_type = 'received'
          AND movement.occurred_at >= (%(first)s::date)::timestamp AT TIME ZONE 'Asia/Kolkata'
          AND movement.occurred_at < (%(last)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata'
          AND prescription_class(movement.product_id, (movement.occurred_at AT TIME ZONE 'Asia/Kolkata')::date) = 'schedule_x'
        ORDER BY products.name, movement.occurred_at, movement.movement_id
        """,
        {"shop": shop_id, "first": first_day, "last": last_day},
    ).fetchall()
    return [ReceivedRow(*row) for row in rows]


def as_csv(rows: list[RegisterRow]) -> str:
    """Write register rows as a CSV file, for the monthly export.

    A text that begins with =, +, - or @ would be run as a formula by Excel. An apostrophe in front makes it plain text again.
    """
    output = io.StringIO()
    names = [field.name for field in dataclasses.fields(RegisterRow)]
    writer = csv.writer(output)
    writer.writerow(names)
    for row in rows:
        cells = ["" if value is None else str(value) for value in dataclasses.astuple(row)]
        writer.writerow([f"'{cell}" if cell.startswith(("=", "+", "-", "@")) else cell for cell in cells])
    return output.getvalue()


@dataclasses.dataclass(frozen=True)
class CheckedLine:
    """One sold line that needed a prescription, and what an inspector would miss about it.

    Attributes:
        day: The day of the sale in India.
        bill_number: The bill.
        entries: Register entries that were found.
        problems: One sentence for everything that is missing. Empty: complete.
    """

    day: date
    bill_number: str
    entries: int
    problems: tuple[str, ...]


CHECKED_LINES = f"""
SELECT bills.number, line.line_number, products.name, needs.class, is_systemic_antibiotic(line.product_id),
       given.bill_id IS NOT NULL, shift.shift_id IS NOT NULL,
       coalesce(shift.started_at <= bills.billed_at + interval '1 minute'
                AND approval.approved_at >= bills.billed_at - interval '15 minutes', false),
       array(SELECT register FROM register_entries entry
             WHERE entry.tenant_id = line.tenant_id AND entry.bill_id = line.bill_id
               AND entry.line_number = line.line_number ORDER BY register),
       (bills.billed_at AT TIME ZONE 'Asia/Kolkata')::date
FROM bills JOIN bill_lines line USING (tenant_id, bill_id) JOIN products USING (product_id)
CROSS JOIN LATERAL prescription_class(line.product_id, (bills.billed_at AT TIME ZONE 'Asia/Kolkata')::date)
  AS needs (class)
LEFT JOIN prescriptions given USING (tenant_id, bill_id)
LEFT JOIN sale_approvals approval ON approval.tenant_id = bills.tenant_id AND approval.approval_id = bills.approval_id
LEFT JOIN duty_shifts shift ON shift.tenant_id = approval.tenant_id AND shift.shift_id = approval.shift_id
WHERE bills.shop_id = %(shop)s AND bills.kind = 'sale' AND {PERIOD} AND needs.class <> 'none'
ORDER BY bills.number, line.line_number
"""


def check_lines(connection: Connection, shop_id: UUID, first_day: date, last_day: date) -> list[CheckedLine]:
    """Go through every sold line again and look for what an inspector would miss.

    This does not trust the registers: it starts from the bills, asks the law about every medicine on its day, and then looks whether
    prescription, approval and register entries are there. Also used by the owner app, which counts days without a problem.
    """
    rows = connection.execute(
        CHECKED_LINES, {"shop": shop_id, "first": first_day, "last": last_day}
    ).fetchall()
    checked = []
    for (
        number,
        line,
        name,
        needed,
        is_antibiotic,
        has_prescription,
        has_shift,
        is_approved_in_time,
        found,
        day,
    ) in rows:
        where = f"bill {number}, line {line} ({name})"
        problems = []
        wanted = {register for register in ("schedule_h1", "schedule_x") if register == needed}
        if is_antibiotic:
            wanted.add("antibiotic")
        if not has_prescription:
            problems.append(f"{where}: no prescription")
        if not has_shift:
            problems.append(f"{where}: no pharmacist has approved it")
        elif not is_approved_in_time:
            problems.append(f"{where}: the approval does not belong to the time of the sale")
        for register in sorted(wanted ^ set(found)):
            problems.append(
                f"{where}: {'missing in' if register in wanted else 'wrongly in'} the register {register}"
            )
        checked.append(CheckedLine(day, number, len(found), tuple(problems)))
    return checked


def check_completeness(
    connection: Connection, shop_id: UUID, first_day: date, last_day: date
) -> CompletenessReport:
    """Everything that check_lines finds, together with gaps in the serial numbers."""
    lines = check_lines(connection, shop_id, first_day, last_day)
    problems = [problem for line in lines for problem in line.problems]
    problems += missing_serials(connection, shop_id)
    return CompletenessReport(len(lines), sum(line.entries for line in lines), tuple(problems))


def missing_serials(connection: Connection, shop_id: UUID) -> list[str]:
    """Look for gaps in the serial numbers of all registers of a shop, from the first entry to the last."""
    rows = connection.execute(
        """
        WITH used AS (
            SELECT register, serial FROM register_entries WHERE shop_id = %(shop)s
            UNION ALL SELECT 'prescription', serial FROM prescriptions WHERE shop_id = %(shop)s
        )
        SELECT register, max(serial) - count(*) FROM used GROUP BY register HAVING max(serial) <> count(*) ORDER BY register
        """,
        {"shop": shop_id},
    ).fetchall()
    return [f"register {register}: {missing} serial number(s) are missing" for register, missing in rows]
