"""Routes for buying: orders, deliveries, suppliers, claims for goods that expire, and counting the shelves."""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from datetime import date, datetime
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, PlainTextResponse
from pydantic import Field

from cloud.api.billing_routes import Paise, StrictModel, Text
from cloud.api.compliance_routes import shop_header
from cloud.billing.documents import is_valid_gstin
from cloud.compliance.facts import INDIA
from cloud.identity.access import Access, Allow
from cloud.importing.jobs import add_supplier
from cloud.importing.tables import TableError
from cloud.purchasing import claims, orders
from cloud.purchasing.facts import reorder_list, scoreboard
from cloud.purchasing.invoices import InvoiceLine, NewPurchase, list_purchases, store_purchase
from cloud.purchasing.orders import OrderLine, PurchaseError
from cloud.purchasing.pages import order_page, return_note_page
from cloud.stock import counts
from cloud.stock.counts import CountError
from cloud.stock.ledger import IdempotencyConflictError

ReadPurchases = Annotated[Access, Depends(Allow("purchase.read"))]
ManagePurchases = Annotated[Access, Depends(Allow("purchase.manage"))]
RecordCounts = Annotated[Access, Depends(Allow("count.record"))]
ApproveCounts = Annotated[Access, Depends(Allow("count.approve"))]
Units = Annotated[int, Field(ge=1, le=1_000_000)]
Amount = Annotated[int, Field(ge=0, le=10**12)]
MAX_LINES = 500
router = APIRouter()

# Words that mean "there is no such thing", and words that mean "too late, or done already". Everything else can be corrected by the person.
MISSING = {"no_order", "no_claim", "no_count", "no_job", "no_row", "no_batch", "no_credit"}
TOO_LATE = {"wrong_step", "known_file", "job_closed"}


def today() -> date:
    """The day in India."""
    return datetime.now(INDIA).date()


@contextmanager
def answer_purchase_errors() -> Generator[None, None, None]:
    """Turn refusals into answers with a short word for the program and a text for the person."""
    try:
        yield
    except (PurchaseError, CountError) as error:
        status = 404 if error.code in MISSING else 409 if error.code in TOO_LATE else 422
        raise HTTPException(status, detail={"code": error.code, "message": str(error)}) from error
    except TableError as error:
        raise HTTPException(422, detail={"code": "table", "message": str(error)}) from error
    except IdempotencyConflictError as error:
        raise HTTPException(409, detail={"code": "key_used", "message": str(error)}) from error
    except psycopg.errors.UniqueViolation as error:
        # The name of the rule says which paper it was: invoices and credit notes have a number of the supplier.
        known = {"code": "known_paper", "message": "this paper of this supplier is booked already"}
        raise HTTPException(409, detail=known) from error
    except psycopg.errors.ForeignKeyViolation as error:
        unknown = {"code": "unknown", "message": "no such product, supplier or shop"}
        raise HTTPException(422, detail=unknown) from error


# --- Orders


class OrderLineRequest(StrictModel):
    """One product. Tablets, not strips."""

    product_id: UUID
    units: Units
    pack_price_paise: Amount | None = None


class OrderRequest(StrictModel):
    """A new order. It stays a draft until it is sent."""

    supplier_id: UUID
    lines: Annotated[list[OrderLineRequest], Field(min_length=1, max_length=MAX_LINES)]
    expected_on: date | None = None


class StepRequest(StrictModel):
    """The next state of an order. received and part_received are not here: only goods can bring an order there."""

    state: Literal["sent", "closed"]
    expected_on: date | None = None
    through: Literal["printed", "file"] | None = None
    reason: Text | None = None


@router.get("/shops/{shop_id}/orders")
def get_orders(access: ReadPurchases, shop_id: UUID, only_open: bool = False) -> list[dict[str, Any]]:
    """The orders of a shop, overdue ones first."""
    with access.transaction() as connection:
        return orders.list_orders(connection, shop_id, today(), only_open)


@router.post("/shops/{shop_id}/orders", status_code=201)
def post_order(access: ManagePurchases, shop_id: UUID, body: OrderRequest) -> dict[str, Any]:
    """Write an order."""
    lines = [OrderLine(line.product_id, line.units, line.pack_price_paise) for line in body.lines]
    with answer_purchase_errors(), access.transaction() as connection:
        order_id = orders.create_order(
            connection,
            access.tenant,
            shop_id,
            body.supplier_id,
            lines,
            body.expected_on,
            access.signed_in.actor,
        )
        return orders.read_order(connection, order_id, today())


@router.get("/orders/{order_id}")
def get_order(access: ReadPurchases, order_id: UUID) -> dict[str, Any]:
    """One order. Late ones have a text for the supplier."""
    with answer_purchase_errors(), access.transaction() as connection:
        return orders.read_order(connection, order_id, today())


@router.post("/orders/{order_id}/steps")
def post_order_step(access: ManagePurchases, order_id: UUID, body: StepRequest) -> dict[str, Any]:
    """Send or close an order."""
    with answer_purchase_errors(), access.transaction() as connection:
        orders.step_to(
            connection, order_id, body.state, access.signed_in.actor, expected_on=body.expected_on, through=body.through, reason=body.reason
        )  # fmt: skip
        return orders.read_order(connection, order_id, today())


@router.get("/orders/{order_id}/print", response_class=HTMLResponse)
def print_order(access: ReadPurchases, order_id: UUID) -> str:
    """The order as a page for A4 paper."""
    with answer_purchase_errors(), access.transaction() as connection:
        order = orders.read_order(connection, order_id, today())
        return order_page(shop_header(connection, order["shop_id"]), order)


@router.get("/orders/{order_id}/file", response_class=PlainTextResponse)
def get_order_file(access: ReadPurchases, order_id: UUID) -> str:
    """The order as a CSV file for the supplier's program."""
    with answer_purchase_errors(), access.transaction() as connection:
        return orders.order_file(orders.read_order(connection, order_id, today()))


@router.get("/shops/{shop_id}/reorder-list")
def get_reorder_list(access: ReadPurchases, shop_id: UUID) -> list[dict[str, Any]]:
    """What should be ordered now, and from whom."""
    with access.transaction() as connection:
        return reorder_list(connection, shop_id, today())


# --- Suppliers


class SupplierRequest(StrictModel):
    """A new supplier."""

    name: Text
    gstin: Annotated[str, Field(max_length=15)] | None = None


@router.get("/suppliers")
def get_suppliers(access: ReadPurchases) -> list[dict[str, Any]]:
    """All suppliers with their score, the best one first."""
    with access.transaction() as connection:
        return scoreboard(connection, today())


@router.post("/suppliers", status_code=201)
def post_supplier(access: ManagePurchases, body: SupplierRequest) -> dict[str, Any]:
    """Add a supplier. A known GSTIN or, without one, a known name gives the supplier that is there."""
    if body.gstin is not None and not is_valid_gstin(body.gstin):
        raise HTTPException(422, detail={"code": "gstin", "message": "this GSTIN has a typing mistake"})
    with access.transaction() as connection:
        return {
            "supplier_id": add_supplier(
                connection, access.tenant, body.name, body.gstin, access.signed_in.actor
            )
        }


# --- Deliveries


class InvoiceLineRequest(StrictModel):
    """One line of a supplier's invoice, as it is printed there. See InvoiceLine."""

    product_id: UUID
    batch_number: Annotated[str, Field(min_length=1, max_length=50)]
    expires_on: date | None = None
    mrp_paise: Paise
    units_per_pack: Annotated[int, Field(ge=1, le=10_000)]
    packs: Annotated[int, Field(ge=0, le=100_000)]
    free_packs: Annotated[int, Field(ge=0, le=100_000)] = 0
    pack_price_paise: Amount
    discount_paise: Amount = 0
    hsn_code: Annotated[str, Field(pattern=r"^[0-9]{4,8}$")]
    gst_rate_basis_points: Annotated[int, Field(ge=0, le=10_000)]
    received_units: Annotated[int, Field(ge=0, le=10_000_000)] | None = None


class PurchaseRequest(StrictModel):
    """A supplier's invoice that somebody has typed."""

    supplier_id: UUID
    invoice_number: Annotated[str, Field(min_length=1, max_length=40)]
    invoice_date: date
    received_on: date | None = None
    lines: Annotated[list[InvoiceLineRequest], Field(min_length=1, max_length=MAX_LINES)]
    idempotency_key: UUID
    order_id: UUID | None = None
    is_inter_state: bool = False
    other_paise: Annotated[int, Field(ge=-(10**12), le=10**12)] = 0
    total_paise: Amount | None = None


@router.post("/shops/{shop_id}/purchases", status_code=201)
def post_purchase(access: ManagePurchases, shop_id: UUID, body: PurchaseRequest) -> dict[str, Any]:
    """Book a delivery. Safe to repeat with the same key."""
    if (body.received_on or today()) > today():
        raise HTTPException(422, detail={"code": "dates", "message": "goods cannot arrive tomorrow"})
    values = body.model_dump(exclude={"lines", "received_on"})
    new = NewPurchase(
        shop_id=shop_id,
        lines=tuple(InvoiceLine(**line.model_dump()) for line in body.lines),
        received_on=body.received_on or today(),
        actor=access.signed_in.actor,
        **values,
    )
    with answer_purchase_errors(), access.transaction() as connection:
        stored = store_purchase(connection, access.tenant, new)
    return {
        "purchase_id": stored.purchase_id,
        "total_paise": stored.total_paise,
        "mismatches": stored.mismatches,
        "order_state": stored.order_state,
    }


@router.get("/shops/{shop_id}/purchases")
def get_purchases(access: ReadPurchases, shop_id: UUID) -> list[dict[str, Any]]:
    """The last deliveries."""
    with access.transaction() as connection:
        return list_purchases(connection, shop_id)


# --- Claims


class ClaimRequest(StrictModel):
    """Batches of one supplier that go back."""

    batch_ids: Annotated[list[UUID], Field(min_length=1, max_length=MAX_LINES)]


class ReasonRequest(StrictModel):
    """Why."""

    reason: Text


class CreditRequest(StrictModel):
    """A supplier's credit note."""

    supplier_id: UUID
    note_number: Annotated[str, Field(min_length=1, max_length=40)]
    credited_on: date
    amount_paise: Paise


class MatchRequest(StrictModel):
    """Which claim a credit note pays."""

    claim_id: UUID


@router.get("/shops/{shop_id}/near-expiry")
def get_near_expiry(
    access: ReadPurchases, shop_id: UUID, days: Annotated[int, Query(ge=0, le=730)] = claims.USUAL_DAYS
) -> list[dict[str, Any]]:
    """What expires within some days, with its purchase value."""
    with access.transaction() as connection:
        return claims.near_expiry(connection, shop_id, today(), days)


@router.get("/shops/{shop_id}/claims")
def get_claims(access: ReadPurchases, shop_id: UUID) -> list[dict[str, Any]]:
    """The claims, the longest wait first."""
    with access.transaction() as connection:
        return claims.list_claims(connection, shop_id, today())


@router.post("/shops/{shop_id}/claims", status_code=201)
def post_claim(access: ManagePurchases, shop_id: UUID, body: ClaimRequest) -> dict[str, Any]:
    """Write a return note."""
    with answer_purchase_errors(), access.transaction() as connection:
        claim_id = claims.create_claim(
            connection, access.tenant, shop_id, body.batch_ids, today(), access.signed_in.actor
        )
        return claims.read_claim(connection, claim_id, today())


@router.get("/claims/{claim_id}")
def get_claim(access: ReadPurchases, claim_id: UUID) -> dict[str, Any]:
    """One claim with its credit notes."""
    with answer_purchase_errors(), access.transaction() as connection:
        return claims.read_claim(connection, claim_id, today())


@router.get("/claims/{claim_id}/print", response_class=HTMLResponse)
def print_claim(access: ReadPurchases, claim_id: UUID) -> str:
    """The return note as a page for A4 paper."""
    with answer_purchase_errors(), access.transaction() as connection:
        claim = claims.read_claim(connection, claim_id, today())
        row = connection.execute(
            "SELECT shop_id FROM expiry_claims WHERE claim_id = %s", (claim_id,)
        ).fetchone()
        assert row is not None  # read_claim has just found it.
        return return_note_page(shop_header(connection, row[0]), claim)


@router.post("/claims/{claim_id}/sending")
def post_claim_sending(access: ManagePurchases, claim_id: UUID) -> dict[str, Any]:
    """The goods leave the shop."""
    with answer_purchase_errors(), access.transaction() as connection:
        claims.send_claim(connection, access.tenant, claim_id, access.signed_in.actor)
        return claims.read_claim(connection, claim_id, today())


@router.post("/claims/{claim_id}/closing")
def post_claim_closing(access: ManagePurchases, claim_id: UUID, body: ReasonRequest) -> dict[str, Any]:
    """No more money is expected."""
    with answer_purchase_errors(), access.transaction() as connection:
        claims.close_claim(connection, claim_id, body.reason, access.signed_in.actor)
        return claims.read_claim(connection, claim_id, today())


@router.post("/shops/{shop_id}/supplier-credits", status_code=201)
def post_credit(access: ManagePurchases, shop_id: UUID, body: CreditRequest) -> dict[str, Any]:
    """Write down a credit note. `claim_id` is set if it is clear which claim it pays."""
    with answer_purchase_errors(), access.transaction() as connection:
        credit_id, claim_id = claims.add_credit(
            connection, access.tenant, shop_id, body.supplier_id, body.note_number, body.credited_on, body.amount_paise, access.signed_in.actor
        )  # fmt: skip
    return {"credit_id": credit_id, "claim_id": claim_id}


@router.post("/supplier-credits/{credit_id}/match")
def post_credit_match(access: ManagePurchases, credit_id: UUID, body: MatchRequest) -> dict[str, Any]:
    """Say which claim a credit note pays."""
    with answer_purchase_errors(), access.transaction() as connection:
        claims.match_credit(connection, credit_id, body.claim_id, access.signed_in.actor)
        return claims.read_claim(connection, body.claim_id, today())


# --- Counting the shelves


class CountedRequest(StrictModel):
    """What lies on the shelf."""

    counted_units: Annotated[int, Field(ge=0, le=10_000_000)]
    reason: Text | None = None


class DecisionRequest(StrictModel):
    """Whether the differences go into the books."""

    is_approved: bool


@router.get("/shops/{shop_id}/stock-counts")
def get_counts(access: RecordCounts, shop_id: UUID) -> list[dict[str, Any]]:
    """The counts of a shop, open ones first."""
    with access.transaction() as connection:
        return counts.list_counts(connection, shop_id)


@router.post("/shops/{shop_id}/stock-counts", status_code=201)
def post_count(access: RecordCounts, shop_id: UUID) -> dict[str, Any]:
    """Begin a count."""
    with answer_purchase_errors(), access.transaction() as connection:
        person = access.signed_in.person.person_id
        count_id = counts.start_count(connection, access.tenant, shop_id, person, access.signed_in.actor)
        return counts.read_count(connection, count_id)


@router.get("/stock-counts/{count_id}")
def get_count(
    access: RecordCounts, count_id: UUID, typed: Annotated[str, Query(max_length=100)] = ""
) -> dict[str, Any]:
    """One count, and what could be counted next."""
    with answer_purchase_errors(), access.transaction() as connection:
        return counts.read_count(connection, count_id, typed)


@router.put("/stock-counts/{count_id}/batches/{batch_id}")
def put_counted(access: RecordCounts, count_id: UUID, batch_id: UUID, body: CountedRequest) -> dict[str, int]:
    """Write down how much of a batch there is."""
    with answer_purchase_errors(), access.transaction() as connection:
        difference = counts.count_batch(
            connection, access.tenant, count_id, batch_id, body.counted_units, body.reason
        )
    return {"difference": difference}


@router.post("/stock-counts/{count_id}/submission")
def post_submission(access: RecordCounts, count_id: UUID) -> dict[str, Any]:
    """The count is complete."""
    with answer_purchase_errors(), access.transaction() as connection:
        counts.submit_count(connection, count_id, access.signed_in.actor)
        return counts.read_count(connection, count_id)


@router.post("/stock-counts/{count_id}/decision")
def post_count_decision(access: ApproveCounts, count_id: UUID, body: DecisionRequest) -> dict[str, int]:
    """Approve or reject somebody else's count."""
    with answer_purchase_errors(), access.transaction() as connection:
        person = access.signed_in.person.person_id
        corrected = counts.decide_count(
            connection, access.tenant, count_id, body.is_approved, person, access.signed_in.actor
        )
    return {"corrected_batches": corrected}
