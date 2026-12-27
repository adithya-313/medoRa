"""Web addresses (routes) for bills, returns, customers and credit.

As in data_routes.py, every route names the action it needs; the work is done in cloud/billing. Errors that the counter can
correct are answered with 422 and a short code, for example {"code": "payment_mismatch", "payable_paise": 9500}.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from cloud.audit.log import append_entry
from cloud.billing.customers import (
    AccountEvent,
    CustomerDetails,
    add_customer,
    balance,
    record_event,
    set_credit_limit,
)
from cloud.billing.documents import DocumentError, is_valid_gstin
from cloud.billing.fefo import BatchChoiceError
from cloud.billing.finding import find_bills, find_customers
from cloud.billing.pricing import MAX_LINES, PricingError
from cloud.billing.reading import e_invoice_for, read_bill
from cloud.billing.returns import return_goods
from cloud.billing.storage import BillingError, NewBill, NewReturn, WantedLine, create_bill
from cloud.compliance.facts import CheckedLine, NoRulesError, Prescription, SaleBlockedError
from cloud.identity.access import Access, Allow
from cloud.stock.ledger import IdempotencyConflictError

Paise = Annotated[int, Field(ge=1, le=10**12)]
Text = Annotated[str, Field(min_length=1, max_length=200)]
RefundMethod = Literal["cash", "upi", "card"]


class StrictModel(BaseModel):
    """An unknown or misspelt field is refused instead of being ignored."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class LineRequest(StrictModel):
    """One product of a bill. See WantedLine for the meaning."""

    product_id: UUID
    units: Annotated[int, Field(ge=1)]
    discount_basis_points: Annotated[int, Field(ge=0, le=10_000)] = 0
    pack_price_paise: Annotated[int, Field(ge=0)] | None = None
    batch_id: UUID | None = None
    override_reason: Text | None = None
    scanned_code: Annotated[str, Field(max_length=7_089)] | None = None


class PrescriptionRequest(StrictModel):
    """What was copied from a prescription. Everything may be left out; the answer then says what is needed."""

    prescriber_name: Text | None = None
    prescriber_address: Text | None = None
    prescriber_registration: Text | None = None
    patient_name: Text | None = None
    patient_address: Text | None = None
    reference: Text | None = None
    prescribed_on: date | None = None
    repeats_allowed: Annotated[int, Field(ge=0, le=50)] = 0
    copy_kept: bool = False


class BillRequest(StrictModel):
    """A sale. See NewBill for the meaning. The time comes from the server, so nobody can sell in the past."""

    idempotency_key: UUID
    lines: Annotated[list[LineRequest], Field(min_length=1, max_length=MAX_LINES)]
    payments: dict[Literal["cash", "upi", "card", "credit"], Paise]
    bill_discount_paise: Annotated[int, Field(ge=0)] = 0
    customer_id: UUID | None = None
    is_business_sale: bool = False
    price_includes_tax: bool = True
    prescription: PrescriptionRequest | None = None
    approval_id: UUID | None = None


class ReturnedLine(StrictModel):
    """Units of one line that come back."""

    line_number: Annotated[int, Field(ge=1)]
    units: Annotated[int, Field(ge=1)]


class ReturnRequest(StrictModel):
    """Goods that come back. See NewReturn for the meaning."""

    idempotency_key: UUID
    lines: Annotated[list[ReturnedLine], Field(min_length=1, max_length=MAX_LINES)]
    reason: Text
    refund_method: RefundMethod = "cash"
    goes_back_to_stock: bool


class CustomerRequest(StrictModel):
    """A new customer."""

    name: Text
    phone: Text | None = None
    gstin: Text | None = None
    address: Text | None = None
    place: Text | None = None
    pin_code: Annotated[int, Field(ge=100_000, le=999_999)] | None = None


class SearchRequest(StrictModel):
    """What somebody typed. It is sent in the body and not in the address, because addresses are written into logs."""

    text: Text


class PaymentRequest(StrictModel):
    """Money a customer pays for old debts."""

    idempotency_key: UUID
    amount_paise: Paise
    method: RefundMethod


class CorrectionRequest(StrictModel):
    """A change of the account that is neither sale nor payment, such as a debt that is given up."""

    idempotency_key: UUID
    amount_paise: Annotated[int, Field(ge=-(10**12), le=10**12)]
    reason: Text


class LimitRequest(StrictModel):
    """How much a customer may owe."""

    credit_limit_paise: Annotated[int, Field(ge=0, le=10**12)]


class ShopDetails(StrictModel):
    """What a bill to a business must say about the shop."""

    gstin: Text
    legal_name: Text
    address: Text
    place: Text
    pin_code: Annotated[int, Field(ge=100_000, le=999_999)]
    sends_e_invoices: bool


def describe_lines(lines: Sequence[CheckedLine]) -> list[dict[str, Any]]:
    """The answers of the rules in a form the counter can show. IDs and tuples become JSON by themselves."""
    return [dataclasses.asdict(line) | {"product_id": str(line.product_id)} for line in lines]


def prescription_from(body: PrescriptionRequest | None) -> Prescription | None:
    """Turn the JSON into what cloud/compliance works with."""
    return None if body is None else Prescription(**body.model_dump())


@contextmanager
def answers_for_errors() -> Generator[None, None, None]:
    """Translate the errors of cloud/billing into answers a counter can act on."""
    try:
        yield
    except IdempotencyConflictError as error:
        raise HTTPException(status_code=409, detail={"code": "key_reused", "message": str(error)}) from error
    except BillingError as error:
        status = 404 if error.code == "unknown_bill" else 422
        raise HTTPException(status, {"code": error.code, "message": str(error), **error.details}) from error
    except NoRulesError as error:
        # 503: the request was fine, the server is not ready. Selling without the laws would be worse than not selling.
        not_ready = {"code": "rules_missing", "message": str(error)}
        raise HTTPException(status_code=503, detail=not_ready) from error
    except SaleBlockedError as error:
        blocked = {"code": "sale_blocked", "message": str(error), "lines": describe_lines(error.lines)}
        raise HTTPException(status_code=422, detail=blocked) from error
    except BatchChoiceError as error:
        detail = {"code": error.code, "message": str(error), "available": error.available}
        raise HTTPException(status_code=422, detail=detail) from error
    except PricingError as error:
        raise HTTPException(status_code=422, detail={"code": error.code, "message": str(error)}) from error
    except DocumentError as error:
        raise HTTPException(status_code=422, detail={"code": "document", "message": str(error)}) from error
    except (psycopg.IntegrityError, psycopg.DataError) as error:
        # The name of the broken rule helps the sender. The full message could contain other values.
        rule = error.diag.constraint_name or "invalid value"
        raise HTTPException(
            status_code=422, detail={"code": rule, "message": "refused by the database"}
        ) from error


router = APIRouter()


@router.post("/shops/{shop_id}/bills", status_code=201)
def post_bill(
    access: Annotated[Access, Depends(Allow("sale.record", "batch.override"))],
    shop_id: UUID,
    body: BillRequest,
) -> dict[str, Any]:
    """Sell. Sending the same request again is safe and gives the same bill."""
    access.require("sale.record")
    if any(line.batch_id or line.override_reason for line in body.lines):
        access.require("batch.override")
    new = NewBill(
        shop_id=shop_id,
        lines=tuple(WantedLine(**line.model_dump()) for line in body.lines),
        payments={str(method): amount for method, amount in body.payments.items()},
        idempotency_key=body.idempotency_key,
        billed_at=datetime.now(UTC),
        actor=access.signed_in.actor,
        bill_discount_paise=body.bill_discount_paise,
        customer_id=body.customer_id,
        is_business_sale=body.is_business_sale,
        price_includes_tax=body.price_includes_tax,
        prescription=prescription_from(body.prescription),
        approval_id=body.approval_id,
    )
    with answers_for_errors():
        try:
            with access.transaction() as connection:
                bill = create_bill(connection, access.tenant, new)
        except SaleBlockedError as error:
            note_refusal(access, new, error)
            raise
    warnings = [{"line_number": line, **dataclasses.asdict(found)} for line, found in bill.warnings]
    return dataclasses.asdict(bill) | {"warnings": warnings}


def note_refusal(access: Access, new: NewBill, error: SaleBlockedError) -> None:
    """Write a refused sale into the audit log, so that the shop can show an inspector that it refuses.

    The sale's own transaction has been undone, so this needs a new one. Names of patients are left out on purpose: nothing was sold,
    so there is no reason to keep them.
    """
    details: dict[str, Any] = {
        "shop_id": str(new.shop_id),
        "rules": error.broken_rules(),
        "products": sorted({str(line.product_id) for line in error.lines}),
    }
    with access.transaction() as connection:
        append_entry(connection, new.actor, "sale.refused", "shop", str(new.shop_id), details)


@router.get("/bills/{bill_id}")
def get_bill(access: Annotated[Access, Depends(Allow("bill.read"))], bill_id: UUID) -> dict[str, Any]:
    """Show a bill. A bill of another shop gives the same answer as one that never existed."""
    with access.transaction() as connection:
        bill = read_bill(connection, bill_id)
    if bill is None:
        raise HTTPException(status_code=404, detail="no such bill")
    return bill


@router.get("/bills/{bill_id}/e-invoice")
def get_e_invoice(access: Annotated[Access, Depends(Allow("bill.read"))], bill_id: UUID) -> dict[str, Any]:
    """Give the file for the government's e-invoice portal."""
    with answers_for_errors(), access.transaction() as connection:
        return e_invoice_for(connection, bill_id)


@router.post("/bills/{bill_id}/returns", status_code=201)
def post_return(
    access: Annotated[Access, Depends(Allow("sale.return"))], bill_id: UUID, body: ReturnRequest
) -> dict[str, Any]:
    """Take goods back and write a credit note."""
    units_by_line = {line.line_number: line.units for line in body.lines}
    if len(units_by_line) != len(body.lines):
        raise HTTPException(
            status_code=422, detail={"code": "line_twice", "message": "a line is named twice"}
        )
    new = NewReturn(
        bill_id=bill_id,
        units_by_line=units_by_line,
        reason=body.reason,
        refund_method=body.refund_method,
        goes_back_to_stock=body.goes_back_to_stock,
        idempotency_key=body.idempotency_key,
        billed_at=datetime.now(UTC),
        actor=access.signed_in.actor,
    )
    with answers_for_errors(), access.transaction() as connection:
        note = return_goods(connection, access.tenant, new)
    return dataclasses.asdict(note)


@router.post("/customers", status_code=201)
def post_customer(
    access: Annotated[Access, Depends(Allow("customer.write"))], body: CustomerRequest
) -> dict[str, Any]:
    """Add a customer, without credit."""
    with answers_for_errors(), access.transaction() as connection:
        details = CustomerDetails(**body.model_dump())
        customer_id = add_customer(connection, access.tenant, details, access.signed_in.actor)
    return {"customer_id": customer_id}


@router.post("/customers/search")
def search_customers(
    access: Annotated[Access, Depends(Allow("customer.read"))], body: SearchRequest
) -> list[dict[str, Any]]:
    """Find customers by name or by the end of their phone number."""
    with access.transaction() as connection:
        return find_customers(connection, body.text)


@router.post("/shops/{shop_id}/bills/search")
def search_bills(
    access: Annotated[Access, Depends(Allow("bill.read"))], shop_id: UUID, body: SearchRequest
) -> list[dict[str, Any]]:
    """Find sales by bill number or customer."""
    with access.transaction() as connection:
        return find_bills(connection, shop_id, body.text)


@router.get("/customers/{customer_id}")
def get_customer(
    access: Annotated[Access, Depends(Allow("customer.read"))], customer_id: UUID
) -> dict[str, Any]:
    """Show a customer with limit and debt."""
    with access.transaction() as connection:
        row = connection.execute(
            "SELECT name, phone, gstin, credit_limit_paise FROM customers WHERE customer_id = %s",
            (customer_id,),
        ).fetchone()
        owed = balance(connection, customer_id)
    if row is None:
        raise HTTPException(status_code=404, detail="no such customer")
    names = ("name", "phone", "gstin", "credit_limit_paise")
    return {"customer_id": customer_id, **dict(zip(names, row, strict=True)), "owed_paise": owed}


@router.post("/customers/{customer_id}/payments", status_code=201)
def post_payment(
    access: Annotated[Access, Depends(Allow("credit.collect"))], customer_id: UUID, body: PaymentRequest
) -> dict[str, Any]:
    """Record that a customer paid."""
    event = AccountEvent(
        customer_id,
        "payment",
        -body.amount_paise,
        body.idempotency_key,
        access.signed_in.actor,
        method=body.method,
    )
    with answers_for_errors(), access.transaction() as connection:
        return {"owed_paise": record_event(connection, access.tenant, event)}


@router.post("/customers/{customer_id}/corrections", status_code=201)
def post_correction(
    access: Annotated[Access, Depends(Allow("credit.set_limit"))], customer_id: UUID, body: CorrectionRequest
) -> dict[str, Any]:
    """Correct a customer's account."""
    event = AccountEvent(
        customer_id,
        "correction",
        body.amount_paise,
        body.idempotency_key,
        access.signed_in.actor,
        reason=body.reason,
    )
    with answers_for_errors(), access.transaction() as connection:
        return {"owed_paise": record_event(connection, access.tenant, event)}


@router.put("/customers/{customer_id}/credit-limit")
def put_credit_limit(
    access: Annotated[Access, Depends(Allow("credit.set_limit"))], customer_id: UUID, body: LimitRequest
) -> dict[str, Any]:
    """Decide how much a customer may owe."""
    with answers_for_errors(), access.transaction() as connection:
        set_credit_limit(connection, customer_id, body.credit_limit_paise, access.signed_in.actor)
    return {"credit_limit_paise": body.credit_limit_paise}


@router.put("/shops/{shop_id}/tax-details")
def put_shop_details(
    access: Annotated[Access, Depends(Allow("shop.manage"))], shop_id: UUID, body: ShopDetails
) -> dict[str, Any]:
    """Store what a bill to a business must say about the shop."""
    if not is_valid_gstin(body.gstin):
        raise HTTPException(
            status_code=422, detail={"code": "gstin_invalid", "message": "this GSTIN is not valid"}
        )
    values = body.model_dump()
    with answers_for_errors(), access.transaction() as connection:
        changed = connection.execute(
            f"UPDATE shops SET {', '.join(f'{name} = %({name})s' for name in values)} WHERE shop_id = %(shop_id)s",
            values | {"shop_id": shop_id},
        )
        if changed.rowcount == 0:
            raise HTTPException(status_code=404, detail="no such shop")
        append_entry(connection, access.signed_in.actor, "shop.details_changed", "shop", str(shop_id), values)
    return values
