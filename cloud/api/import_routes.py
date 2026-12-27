"""Routes for files that come in and go out: e-invoices, supplier files, product lists, opening stock."""

from __future__ import annotations

import base64
import binascii
import dataclasses
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response
from pydantic import Field

from cloud.api.billing_routes import StrictModel, Text
from cloud.api.purchase_routes import ManagePurchases, ReadPurchases, answer_purchase_errors
from cloud.audit.log import append_entry
from cloud.importing import jobs
from cloud.importing.export import export_products, export_stock
from cloud.importing.jobs import Choice, NewJob

router = APIRouter()


class ImportRequest(StrictModel):
    """A file. JSON can only carry text, so the content is written as Base64. The last three belong to a supplier's file."""

    kind: Literal["e_invoice", "supplier_file", "products", "opening_stock"]
    file_name: Text
    content_base64: Annotated[str, Field(min_length=1)]
    supplier_id: UUID | None = None
    invoice_number: Annotated[str, Field(min_length=1, max_length=40)] | None = None
    invoice_date: date | None = None


class RowRequest(StrictModel):
    """A person's answer for one line. Neither a product nor is_new: the line is left out."""

    product_id: UUID | None = None
    is_new: bool = False
    corrections: dict[str, Annotated[str, Field(max_length=200)] | int] = {}


class BookingRequest(StrictModel):
    """For a delivery: the order that it answers, and the day of its arrival."""

    order_id: UUID | None = None
    received_on: date | None = None


@router.get("/shops/{shop_id}/imports")
def get_imports(access: ReadPurchases, shop_id: UUID) -> list[dict[str, Any]]:
    """The files of a shop, open ones first."""
    with access.transaction() as connection:
        return jobs.list_jobs(connection, shop_id)


@router.post("/shops/{shop_id}/imports", status_code=201)
def post_import(access: ManagePurchases, shop_id: UUID, body: ImportRequest) -> dict[str, Any]:
    """Read a file. Nothing is booked yet; the answer shows every line and what is unclear."""
    try:
        content = base64.b64decode(body.content_base64, validate=True)
    except binascii.Error as error:
        raise HTTPException(422, detail={"code": "table", "message": "the file arrived damaged"}) from error
    new = NewJob(
        shop_id, body.kind, body.file_name, content, access.signed_in.actor, body.supplier_id, body.invoice_number, body.invoice_date
    )  # fmt: skip
    with answer_purchase_errors(), access.transaction() as connection:
        job_id = jobs.start_job(connection, access.tenant, new)
        return jobs.read_job(connection, job_id)


@router.get("/imports/{job_id}")
def get_import(access: ReadPurchases, job_id: UUID, only_open_rows: bool = False) -> dict[str, Any]:
    """One file with its lines."""
    with answer_purchase_errors(), access.transaction() as connection:
        return jobs.read_job(connection, job_id, only_open_rows)


@router.put("/imports/{job_id}/rows/{row_number}")
def put_row(access: ManagePurchases, job_id: UUID, row_number: int, body: RowRequest) -> dict[str, Any]:
    """Clear one line."""
    choice = Choice(body.product_id, body.is_new, dict(body.corrections))
    with answer_purchase_errors(), access.transaction() as connection:
        jobs.resolve_row(connection, access.tenant, job_id, row_number, choice, access.signed_in.actor)
        return jobs.read_job(connection, job_id)


@router.post("/imports/{job_id}/new-products")
def post_new_products(access: ManagePurchases, job_id: UUID) -> dict[str, Any]:
    """Add all clear new products of a list at once."""
    with answer_purchase_errors(), access.transaction() as connection:
        jobs.accept_new_products(connection, access.tenant, job_id, access.signed_in.actor)
        return jobs.read_job(connection, job_id)


@router.post("/imports/{job_id}/booking")
def post_booking(access: ManagePurchases, job_id: UUID, body: BookingRequest) -> dict[str, Any]:
    """Book what is clear."""
    with answer_purchase_errors(), access.transaction() as connection:
        done = jobs.finish_job(
            connection, access.tenant, job_id, access.signed_in.actor, body.order_id, body.received_on
        )
    return dataclasses.asdict(done)


@router.delete("/imports/{job_id}", status_code=204)
def delete_import(access: ManagePurchases, job_id: UUID) -> None:
    """Forget a file that was not booked."""
    with answer_purchase_errors(), access.transaction() as connection:
        jobs.cancel_job(connection, job_id, access.signed_in.actor)


@router.get("/shops/{shop_id}/exports/{what}")
def get_export(access: ManagePurchases, shop_id: UUID, what: Literal["products", "stock"]) -> Response:
    """Give products or stock as a CSV file. The data belong to the pharmacy, so it can take them along at any time."""
    with access.transaction() as connection:
        content = (export_products if what == "products" else export_stock)(connection, shop_id)
        append_entry(
            connection, access.signed_in.actor, "data.exported", "shop", str(shop_id), {"what": what}
        )
    return Response(
        "\ufeff" + content,  # The mark tells Excel that the text is UTF-8.
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{what}.csv"'},
    )
