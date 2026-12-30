"""Printable pages: registers, the inspector's antibiotic ledger, the notice for the wall, and the papers for a recall.

Plain HTML for A4 paper, without scripts and without anything loaded from the internet, so a page looks the same in ten years. The columns
follow the wording of the Drugs Rules, so that an inspector finds what he knows from a paper register.

Every text that comes from a person goes through escape(). Otherwise a patient's name could contain commands for the browser.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable, Mapping, Sequence
from datetime import date, datetime
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

from cloud.compliance.registers import RETENTION_YEARS, ReceivedRow, RegisterRow

INDIA = ZoneInfo("Asia/Kolkata")
TITLES = {
    "schedule_h1": ("Schedule H1 register", "Drugs Rules 1945, rule 65(3)(1)(h)"),
    "schedule_x": ("Schedule X register", "Drugs Rules 1945, rule 65(21)"),
    "antibiotic": ("Antibiotic ledger", "Operation AMRITH, Drugs Control Department, Kerala"),
}
# TO CHANGE THE LOOK of all printed pages: change it here.
STYLE = """
@page { size: A4 landscape; margin: 12mm; }
body { font: 10pt/1.35 "Noto Sans", "Noto Sans Malayalam", Arial, sans-serif; color: #000; margin: 0; }
h1 { font-size: 15pt; margin: 0; } h2 { font-size: 12pt; margin: 6mm 0 2mm; } p { margin: 1mm 0; }
table { border-collapse: collapse; width: 100%; } thead { display: table-header-group; } tr { break-inside: avoid; }
th, td { border: 0.3mm solid #000; padding: 1mm 1.5mm; text-align: left; vertical-align: top; } td.number { text-align: right; }
.paper, .drug { break-before: page; } .drug:first-of-type { break-before: auto; } .sign { margin-top: 14mm; }
.notice { text-align: center; padding: 20mm 10mm; } .notice p { font-size: 34pt; line-height: 1.3; margin: 10mm 0; font-weight: 700; }
"""
# The poster that every pharmacy in Kerala has to show. The second line is the same sentence in Malayalam.
ANTIBIOTIC_NOTICE = (
    "Antibiotics are not sold without a doctor's prescription",
    "ഡോക്ടറുടെ കുറിപ്പടി ഇല്ലാതെ ആന്റിബയോട്ടിക്കുകൾ വിൽക്കുന്നതല്ല",
)
# What the counter tells the patient. It names the doctor's decision on purpose: "finish the course" is no longer right for every
# infection, and only the doctor knows how long.
ANTIBIOTIC_ADVICE = (
    "Take it for as long as your doctor prescribed.",
    "ഡോക്ടർ നിർദ്ദേശിച്ച കാലയളവ് മുഴുവൻ മരുന്ന് കഴിക്കുക.",
)


@dataclasses.dataclass(frozen=True)
class ShopHeader:
    """What stands at the top of every page."""

    name: str
    drug_licence_number: str | None
    address: str | None


def text(value: object) -> str:
    """Make a value safe for a page; an empty one becomes a dash, so that nobody takes it for a printing mistake."""
    return "–" if value is None or value == "" else escape(str(value))


def day(value: date | datetime | None) -> str:
    """Write a day the Indian way: 05-01-2027. A moment is first turned into Indian time."""
    if isinstance(value, datetime):
        value = value.astimezone(INDIA)
    return "–" if value is None else value.strftime("%d-%m-%Y")


def table(titles: Sequence[str], rows: Iterable[Sequence[str]]) -> str:
    """An HTML table. The cells must already be safe."""
    head = "".join(f"<th>{escape(title)}</th>" for title in titles)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def page(title: str, body: str) -> str:
    """A complete HTML document."""
    return (
        f'<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>{escape(title)}</title>'
        f"<style>{STYLE}</style></head><body>{body}</body></html>"
    )


def header(shop: ShopHeader, title: str, legal_basis: str, period: str) -> str:
    """Name of the shop, licence, title of the page and the law it follows."""
    return (
        f"<h1>{escape(title)}</h1><p><b>{text(shop.name)}</b>, {text(shop.address)}. "
        f"Drug licence: {text(shop.drug_licence_number)}</p>"
        f"<p>{escape(legal_basis)}. {escape(period)}. Kept for at least {RETENTION_YEARS} years.</p>"
    )


def quantity(row: RegisterRow) -> str:
    """Units sold, and what came back, such as "10 tablet (3 returned)"."""
    returned = f" ({row.returned_units} returned)" if row.returned_units else ""
    return f"{row.units} {text(row.base_unit)}{returned}"


def supply_cells(row: RegisterRow) -> list[str]:
    """The cells of one sale. The last one is left wide enough for the signature."""
    return [
        str(row.serial),
        day(row.sold_at),
        text(row.bill_number),
        f"{text(row.prescriber_name)}<br>{text(row.prescriber_address)}<br>Reg. {text(row.prescriber_registration)}",
        f"{text(row.patient_name)}<br>{text(row.patient_address)}",
        text(row.product),
        quantity(row),
        text(row.manufacturer),
        f"{text(row.batch_number)}<br>{day(row.expires_on)}",
        f"{text(row.prescription_reference)}, {day(row.prescribed_on)}<br>No. {row.prescription_serial}",
        f"{text(row.pharmacist_name)}<br>Reg. {text(row.council_number)}",
    ]


SUPPLY_TITLES = (
    "No.",
    "Date",
    "Bill",
    "Prescriber",
    "Patient",
    "Medicine",
    "Quantity",
    "Manufacturer",
    "Batch, expiry",
    "Prescription, register no.",
    "Pharmacist, signature",
)


def register_body(
    shop: ShopHeader,
    register: str,
    rows: Sequence[RegisterRow],
    received: Sequence[ReceivedRow],
    first_day: date,
    last_day: date,
) -> str:
    """One register with its heading, without the page around it. Schedule X starts a new page for every medicine, as the law asks."""
    title, legal_basis = TITLES[register]
    top = header(shop, title, legal_basis, f"{day(first_day)} to {day(last_day)}")
    if register != "schedule_x":
        body = table(SUPPLY_TITLES, (supply_cells(row) for row in rows)) if rows else "<p>No sales.</p>"
        return top + body
    medicines = sorted({row.product for row in rows} | {row.product for row in received})
    parts = [top] if medicines else [top, "<p>No sales and no deliveries.</p>"]
    for medicine in medicines:
        parts.append(f'<section class="drug"><h2>{text(medicine)}</h2>')
        deliveries = [row for row in received if row.product == medicine]
        if deliveries:
            parts.append(
                table(
                    ("Date", "Received", "Supplier, licence", "Manufacturer", "Batch", "Invoice"),
                    (
                        [
                            day(row.received_at),
                            f"{row.units} {text(row.base_unit)}",
                            f"{text(row.supplier)}<br>{text(row.supplier_licence)}",
                            text(row.manufacturer),
                            text(row.batch_number),
                            text(row.reference),
                        ]
                        for row in deliveries
                    ),
                )
            )
        sales = [row for row in rows if row.product == medicine]
        if sales:
            parts.append(table(SUPPLY_TITLES, (supply_cells(row) for row in sales)))
        parts.append("</section>")
    return "".join(parts)


def register_page(
    shop: ShopHeader,
    register: str,
    rows: Sequence[RegisterRow],
    received: Sequence[ReceivedRow],
    first_day: date,
    last_day: date,
) -> str:
    """Build one register for printing."""
    return page(TITLES[register][0], register_body(shop, register, rows, received, first_day, last_day))


def inspection_page(
    shop: ShopHeader,
    registers: Mapping[str, tuple[Sequence[RegisterRow], Sequence[ReceivedRow]]],
    pharmacist: str | None,
    problems: Sequence[str],
    first_day: date,
    last_day: date,
) -> str:
    """All papers for an inspector in one document: a cover, then every register on its own page.

    The cover also says what is not complete. Hiding it would only make things worse when the inspector finds it.
    """
    summary = table(
        ("Register", "Sales", "Law"),
        [[text(TITLES[name][0]), str(len(rows)), text(TITLES[name][1])] for name, (rows, _) in registers.items()],
    )  # fmt: skip
    found = "".join(f"<li>{escape(problem)}</li>" for problem in problems)
    checked = f"<h2>Not complete</h2><ul>{found}</ul>" if problems else "<p>medoRa has checked every sale of this time. Nothing is missing.</p>"  # fmt: skip
    cover = (
        header(shop, "Papers for the inspection", "Drugs Rules 1945 and Operation AMRITH", f"{day(first_day)} to {day(last_day)}")
        + f"<p>Pharmacist on duty: <b>{text(pharmacist)}</b></p>{summary}{checked}"
    )  # fmt: skip
    parts = [
        f'<section class="paper">{register_body(shop, name, rows, received, first_day, last_day)}</section>'
        for name, (rows, received) in registers.items()
    ]
    return page("Papers for the inspection", cover + "".join(parts))


def antibiotic_notice() -> str:
    """The notice for the wall, in English and Malayalam."""
    lines = "".join(f"<p>{escape(line)}</p>" for line in ANTIBIOTIC_NOTICE)
    return page(ANTIBIOTIC_NOTICE[0], f'<div class="notice">{lines}</div>')


def recall_page(shop: ShopHeader, hold: dict[str, Any], printed_at: datetime) -> str:
    """The papers for one recalled batch: the alert, the stock, the decisions, and what was done.

    hold comes from cloud/recalls/inbox.py, read_hold(). The page is what the area Drugs Inspector verifies (CDSCO guidelines on
    recall, section 9): the notice, the stock at that time, how it was frozen, and the return.
    """
    top = header(
        shop, "Recall record", "CDSCO guidelines on recall, 18 July 2024", f"Printed {day(printed_at)}"
    )
    alert = table(
        ("Alert", ""),
        [
            ["Medicine", text(hold["alert_product"])],
            ["Batch, expiry", f"{text(hold['alert_batch'])}, {day(hold['alert_expires_on'])}"],
            ["Manufacturer", text(hold["alert_manufacturer"])],
            ["Reason", text(hold["reason"])],
            ["Source", f"{text(hold['reference'])}, {day(hold['published_on'])}"],
            ["Class of recall", text(hold["recall_class"] or "not stated; treated like class 1")],
        ],
    )
    stock = table(
        ("Batch in this shop", ""),
        [
            ["Medicine", text(hold["product"])],
            ["Batch, expiry", f"{text(hold['batch_number'])}, {day(hold['expires_on'])}"],
            ["Supplier", text(hold["supplier"])],
            ["Held since", day(hold["held_since"])],
            ["State now", text(hold["state"])],
            ["Units left / sold before", f"{hold['units_in_stock']} / {hold['units_sold']}"],
            ["Return until", day(hold["return_until"])],
        ],
    )
    history = [
        [day(row["decided_at"]), text(row["decision"]), "–", text(row["reason"]), text(row["actor"])]
        for row in hold["decisions"]
    ] + [
        [
            day(row["recorded_at"]),
            text(row["step"].replace("_", " ")),
            str(row["units"]),
            text(row["note"]),
            text(row["actor"]),
        ]
        for row in hold["steps"]
    ]
    done = (
        table(("Date", "What was done", "Units", "Note", "By"), history) if history else "<p>Nothing yet.</p>"
    )
    sign = '<p class="sign">Signature and stamp: ______________________</p>'
    return page(
        "Recall record", f"{top}<h2>Alert</h2>{alert}<h2>Stock</h2>{stock}<h2>Record</h2>{done}{sign}"
    )
