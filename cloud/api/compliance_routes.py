"""Web addresses (routes) for the legal rules, registers, recalls and the preview of coming laws.

As in the other files, every route names the action it needs; the work is done in cloud/compliance and cloud/recalls.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, Response
from pydantic import Field

from cloud.api.billing_routes import (
    LineRequest,
    PrescriptionRequest,
    StrictModel,
    Text,
    answers_for_errors,
    describe_lines,
    prescription_from,
)
from cloud.audit.log import append_entry
from cloud.billing.pricing import MAX_LINES
from cloud.billing.storage import NewBill, WantedLine, check_before_sale
from cloud.compliance.approvals import approve, content_fingerprint
from cloud.compliance.facts import INDIA, refuse_if_blocked
from cloud.compliance.pages import (
    ANTIBIOTIC_ADVICE,
    ShopHeader,
    antibiotic_notice,
    recall_page,
    register_page,
)
from cloud.compliance.preview import preview
from cloud.compliance.registers import as_csv, check_completeness, read_received, read_register
from cloud.compliance.rules import worst
from cloud.database.connection import Connection
from cloud.identity.access import Access, Allow
from cloud.recalls.inbox import (
    RecallError,
    decide,
    note_step,
    open_recalls,
    read_hold,
    return_to_supplier,
    store_alerts,
)
from cloud.recalls.readers import Alert

RegisterName = Literal["schedule_h1", "schedule_x", "antibiotic"]
# An inspector asks for a month or a year. A longer period would only make one request very slow.
LONGEST_PERIOD = timedelta(days=366)
ReadRegister = Annotated[Access, Depends(Allow("register.read"))]
ReadRecalls = Annotated[Access, Depends(Allow("recall.read"))]
HandleRecalls = Annotated[Access, Depends(Allow("recall.handle"))]


class CartRequest(StrictModel):
    """Medicines and prescription without payment, to ask the rules."""

    lines: Annotated[list[LineRequest], Field(min_length=1, max_length=MAX_LINES)]
    prescription: PrescriptionRequest | None = None


class DecisionRequest(StrictModel):
    """What a person found out about a held batch."""

    decision: Literal["frozen", "released"]
    reason: Text


class RecallReturnRequest(StrictModel):
    """The stock of a frozen batch goes back. note: supplier and number of the delivery note."""

    idempotency_key: UUID
    note: Text


class NoticeRequest(StrictModel):
    """Who was informed. note: how, and under which number."""

    step: Literal["supplier_informed", "inspector_informed"]
    note: Text


class LetterRequest(StrictModel):
    """A recall letter that a manufacturer or supplier sent to this pharmacy."""

    product_name: Text
    batch_number: Text
    manufacturer: Text | None = None
    expires_on: date | None = None
    recall_class: Annotated[int, Field(ge=1, le=3)] | None = None
    reason: Text
    reference: Text
    written_on: date


router = APIRouter()


def period(
    first_day: Annotated[date, Query(alias="from")], last_day: Annotated[date, Query(alias="to")]
) -> tuple[date, date]:
    """Read a period from the address: ?from=2027-01-01&to=2027-01-31. Both days are included."""
    if not timedelta(0) <= last_day - first_day <= LONGEST_PERIOD:
        raise HTTPException(status_code=422, detail="the period must be between one day and one year")
    return first_day, last_day


Period = Annotated[tuple[date, date], Depends(period)]


def shop_header(connection: Connection, shop_id: UUID) -> ShopHeader:
    """Read what stands at the top of a printed page.

    Raises:
        HTTPException: 404 if there is no such shop for this person.
    """
    row = connection.execute(
        "SELECT coalesce(legal_name, name), drug_licence_number, concat_ws(', ', address, place, pin_code::text) "
        "FROM shops WHERE shop_id = %s",
        (shop_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no such shop")
    return ShopHeader(*row)


def sale_to_check(access: Access, shop_id: UUID, body: CartRequest) -> NewBill:
    """A sale without payment. Its key is never used, because it is never stored."""
    return NewBill(
        shop_id=shop_id,
        lines=tuple(WantedLine(**line.model_dump()) for line in body.lines),
        payments={},
        idempotency_key=UUID(int=0),
        billed_at=datetime.now(UTC),
        actor=access.signed_in.actor,
        prescription=prescription_from(body.prescription),
    )


def answer_recall_error(error: RecallError) -> HTTPException:
    """Unknown recalls are 404, impossible steps 422."""
    status = 404 if error.code == "unknown_hold" else 422
    return HTTPException(status_code=status, detail={"code": error.code, "message": str(error)})


@router.post("/shops/{shop_id}/sale-checks")
def post_sale_check(
    access: Annotated[Access, Depends(Allow("sale.record"))], shop_id: UUID, body: CartRequest
) -> dict[str, Any]:
    """Ask the rules before a sale. Nothing is stored."""
    with answers_for_errors(), access.transaction() as connection:
        lines = check_before_sale(connection, sale_to_check(access, shop_id, body))
    outcome = worst(decision for line in lines for decision in line.decisions)
    has_antibiotic = any(
        line.prescription_class == "antibiotic"
        or any(found.rule_key == "prescription.antibiotic" for found in line.decisions)
        for line in lines
    )
    return {
        "outcome": outcome,
        "lines": describe_lines(lines),
        "advice": list(ANTIBIOTIC_ADVICE) if has_antibiotic else [],
    }


@router.post("/shops/{shop_id}/sale-approvals", status_code=201)
def post_approval(
    access: Annotated[Access, Depends(Allow("sale.approve"))], shop_id: UUID, body: CartRequest
) -> dict[str, Any]:
    """The pharmacist on duty approves exactly these medicines with this prescription. Good for one bill and 15 minutes."""
    new = sale_to_check(access, shop_id, body)
    content = content_fingerprint(
        shop_id, [(line.product_id, line.units) for line in new.lines], new.prescription
    )
    with answers_for_errors(), access.transaction() as connection:
        # Written first: the database refuses it if this pharmacist is not on duty here.
        approval_id = approve(connection, access.tenant, shop_id, content, access.signed_in.actor)
        # An approval cannot heal what is missing or forbidden. If something is, the approval is undone together with the error.
        refuse_if_blocked(check_before_sale(connection, dataclasses.replace(new, approval_id=approval_id)))
    return {"approval_id": approval_id, "valid_minutes": 15}


@router.get("/shops/{shop_id}/registers/{register}")
def get_register(access: ReadRegister, shop_id: UUID, register: RegisterName, days: Period) -> dict[str, Any]:
    """Show a register as data."""
    with access.transaction() as connection:
        rows = read_register(connection, shop_id, register, *days)
        received = read_received(connection, shop_id, *days) if register == "schedule_x" else []
    return {
        "rows": [dataclasses.asdict(row) for row in rows],
        "received": [dataclasses.asdict(row) for row in received],
    }


def note_export(connection: Connection, access: Access, shop_id: UUID, what: str, days: tuple[date, date]) -> None:  # fmt: skip
    """Printed pages and files leave the program, and they contain names of patients. So it is written down who made them."""
    details = {"register": what, "from": days[0].isoformat(), "to": days[1].isoformat()}
    append_entry(connection, access.signed_in.actor, "register.exported", "shop", str(shop_id), details)


@router.get("/shops/{shop_id}/registers/{register}/print", response_class=HTMLResponse)
def print_register(access: ReadRegister, shop_id: UUID, register: RegisterName, days: Period) -> str:
    """Show a register as a page for A4 paper."""
    with access.transaction() as connection:
        shop = shop_header(connection, shop_id)
        rows = read_register(connection, shop_id, register, *days)
        received = read_received(connection, shop_id, *days) if register == "schedule_x" else []
        note_export(connection, access, shop_id, f"{register}, printed", days)
    return register_page(shop, register, rows, received, *days)


@router.get("/shops/{shop_id}/registers/{register}/export")
def export_register(access: ReadRegister, shop_id: UUID, register: RegisterName, days: Period) -> Response:
    """Give a register as a CSV file, for example the antibiotics of a month."""
    with access.transaction() as connection:
        shop_header(connection, shop_id)
        rows = read_register(connection, shop_id, register, *days)
        note_export(connection, access, shop_id, f"{register}, file", days)
    name = f"{register}-{days[0]}-{days[1]}.csv"
    # The mark in front tells Excel that the file is UTF-8. Without it, Malayalam names become unreadable.
    return Response(
        "\ufeff" + as_csv(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{name}"'},
    )


@router.get("/shops/{shop_id}/register-audit")
def get_register_audit(access: ReadRegister, shop_id: UUID, days: Period) -> dict[str, Any]:
    """Go through every prescription sale and report what an inspector would miss."""
    with access.transaction(frozen_view=True) as connection:
        report = check_completeness(connection, shop_id, *days)
    return dataclasses.asdict(report) | {"is_complete": not report.problems}


@router.get("/shops/{shop_id}/rule-preview")
def get_rule_preview(
    access: Annotated[Access, Depends(Allow("stock.read"))], shop_id: UUID, day: date
) -> dict[str, Any]:
    """Show what changes for the medicines in stock from today to another day."""
    today = datetime.now(INDIA).date()
    if day <= today:
        raise HTTPException(status_code=422, detail="choose a day in the future")
    with access.transaction(frozen_view=True) as connection:
        changes = preview(connection, shop_id, today, day)
    return {
        "products": [dataclasses.asdict(change) for change in changes["products"]],
        "rules": {
            when: [
                {"rule": rule.key, "outcome": rule.outcome, "reason": rule.reason, "citation": rule.citation}
                for rule in rules
            ]
            for when, rules in changes["rules"].items()
        },
    }


@router.get("/notices/antibiotics", response_class=HTMLResponse)
def get_antibiotic_notice(_: Annotated[Access, Depends(Allow("shop.read"))]) -> str:
    """The notice for the wall, in English and Malayalam."""
    return antibiotic_notice()


@router.get("/shops/{shop_id}/recalls")
def get_recalls(access: ReadRecalls, shop_id: UUID) -> list[dict[str, Any]]:
    """The inbox: held batches of which the shop still has stock."""
    with access.transaction() as connection:
        return open_recalls(connection, shop_id)


@router.get("/shops/{shop_id}/recalls/{hold_id}/print", response_class=HTMLResponse)
def print_recall(access: ReadRecalls, shop_id: UUID, hold_id: int) -> str:
    """The papers for one recalled batch."""
    try:
        with access.transaction() as connection:
            shop = shop_header(connection, shop_id)
            hold = read_hold(connection, shop_id, hold_id)
    except RecallError as error:
        raise answer_recall_error(error) from error
    return recall_page(shop, hold, datetime.now(UTC))


@router.post("/recalls/{hold_id}/decisions", status_code=201)
def post_decision(access: HandleRecalls, hold_id: int, body: DecisionRequest) -> dict[str, Any]:
    """Freeze or release a held batch after comparing pack and alert."""
    try:
        with answers_for_errors(), access.transaction() as connection:
            decide(connection, access.tenant, hold_id, body.decision, body.reason, access.signed_in.actor)
    except RecallError as error:
        raise answer_recall_error(error) from error
    return {"hold_id": hold_id, "state": body.decision}


@router.post("/shops/{shop_id}/recalls/{hold_id}/return", status_code=201)
def post_recall_return(
    access: HandleRecalls, shop_id: UUID, hold_id: int, body: RecallReturnRequest
) -> dict[str, Any]:
    """Send the whole stock of a frozen batch back to the supplier."""
    try:
        with answers_for_errors(), access.transaction() as connection:
            units = return_to_supplier(
                connection,
                access.tenant,
                hold_id,
                shop_id,
                body.note,
                body.idempotency_key,
                access.signed_in.actor,
            )
    except RecallError as error:
        raise answer_recall_error(error) from error
    return {"hold_id": hold_id, "units_returned": units}


@router.post("/shops/{shop_id}/recalls/{hold_id}/notices", status_code=201)
def post_recall_notice(
    access: HandleRecalls, shop_id: UUID, hold_id: int, body: NoticeRequest
) -> dict[str, Any]:
    """Record that the supplier or the Drugs Inspector was informed."""
    try:
        with answers_for_errors(), access.transaction() as connection:
            note_step(
                connection, access.tenant, hold_id, shop_id, body.step, body.note, access.signed_in.actor
            )
    except RecallError as error:
        raise answer_recall_error(error) from error
    return {"hold_id": hold_id, "step": body.step}


@router.post("/safety-alerts", status_code=201)
def post_letter(access: HandleRecalls, body: LetterRequest) -> dict[str, Any]:
    """Enter a manufacturer's recall letter. Matching batches of this pharmacy are frozen at once."""
    alert = Alert(
        source="manufacturer",
        kind="recall",
        product_name=body.product_name,
        batch_number=body.batch_number,
        manufacturer=body.manufacturer,
        manufactured_on=None,
        expires_on=body.expires_on,
        reason=body.reason,
        reference=body.reference,
        source_url=None,
        published_on=body.written_on,
        recall_class=body.recall_class,
    )
    with answers_for_errors(), access.transaction() as connection:
        new_ids = store_alerts(connection, [alert], access.tenant)
        if new_ids:
            details = {"product": body.product_name, "batch": body.batch_number, "reference": body.reference}
            append_entry(
                connection,
                access.signed_in.actor,
                "recall.letter_entered",
                "safety_alert",
                str(new_ids[0]),
                details,
            )
    return {"is_new": bool(new_ids)}
