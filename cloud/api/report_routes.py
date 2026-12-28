"""Routes for reports. They only read; every number is made from bills, invoices and the stock ledger at the moment of the question."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response

from cloud.api.compliance_routes import Period
from cloud.api.purchase_routes import today
from cloud.audit.log import append_entry
from cloud.database.connection import Connection
from cloud.identity.access import Access, Allow
from cloud.reports.gst import as_csv, gstr1, gstr3b
from cloud.reports.sales import margin_report, sales_report, shelf_report

ReadReports = Annotated[Access, Depends(Allow("report.read"))]
Report = Callable[[Connection, UUID, date, date], dict[str, Any]]
REPORTS: dict[str, Report] = {
    "sales": sales_report,
    "margin": margin_report,
    "gstr1": gstr1,
    "gstr3b": gstr3b,
}
router = APIRouter()


@router.get("/shops/{shop_id}/reports/shelf")
def get_shelf(
    access: ReadReports, shop_id: UUID, days: Annotated[int, Query(ge=7, le=730)] = 90
) -> dict[str, Any]:
    """Dead stock and slow movers."""
    with access.transaction(frozen_view=True) as connection:
        return shelf_report(connection, shop_id, today(), days)


@router.get("/shops/{shop_id}/reports/{name}")
def get_report(
    access: ReadReports, shop_id: UUID, name: Literal["sales", "margin", "gstr1", "gstr3b"], days: Period
) -> dict[str, Any]:
    """One report. A frozen view, because its parts are several questions, and a sale in between would make them disagree."""
    with access.transaction(frozen_view=True) as connection:
        return REPORTS[name](connection, shop_id, *days)


@router.get("/shops/{shop_id}/reports/gstr1/{table}")
def get_gstr1_file(
    access: ReadReports,
    shop_id: UUID,
    table: Literal["b2b", "credit_notes", "b2cs", "hsn", "documents"],
    days: Period,
) -> Response:
    """One table of GSTR-1 as a CSV file for the accountant."""
    with access.transaction(frozen_view=True) as connection:
        rows = gstr1(connection, shop_id, *days)[table]
    # A second transaction, because the audit log needs to see its newest entry and not a frozen one.
    with access.transaction() as connection:
        details = {"what": f"gstr1 {table}", "from": days[0].isoformat(), "to": days[1].isoformat()}
        append_entry(connection, access.signed_in.actor, "data.exported", "shop", str(shop_id), details)
    return Response(
        "\ufeff" + as_csv(rows),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="gstr1-{table}-{days[0]}.csv"'},
    )
