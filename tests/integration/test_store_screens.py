"""The screens for running the store and the API must mean the same fields (see test_screen_contract.py, which does this for the counter).

Everything here goes the whole way through the API, by the person who may do it.
"""

from __future__ import annotations

import base64
import re
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from cloud.identity.offline_pass import rotate_key
from tests.support.pharmacy_world import World, make_world
from tests.support.purchase_world import as_file, as_table, e_invoice

pytestmark = pytest.mark.integration
TYPES = Path("desktop/src/cloud/store.ts").read_text(encoding="utf-8")
TODAY = (datetime.now(UTC) + timedelta(hours=5, minutes=30)).date()  # the day in India


def fields_of(name: str) -> set[str]:
    """The names in one TypeScript type. The fields of objects inside it are left out."""
    found = re.search(rf"^export type {name} = (.*?);\n(?=[^\s}}]|\Z)", TYPES, re.DOTALL | re.MULTILINE)
    assert found is not None, name
    outer = found.group(1).split("{", 1)[1].rsplit("}", 1)[0]
    while re.search(r"\{[^{}]*\}", outer):
        outer = re.sub(r"\{[^{}]*\}", "", outer)
    return set(re.findall(r"(\w+)\??:", outer))


@pytest.fixture(scope="module")
def world(migrated_url: str, app_url: str, tmp_path_factory: pytest.TempPathFactory) -> Generator[World]:
    """A pharmacy with everybody hired."""
    folder: Path = tmp_path_factory.mktemp("offline-keys")
    rotate_key(folder, datetime.now(UTC), timedelta(hours=12))
    yield make_world(migrated_url, app_url, folder)


def ask(world: World, method: str, path: str, body: Any = None, role: str = "pharmacist", status: int | None = None) -> Any:  # fmt: skip
    """Ask at the counter and expect success, or a certain status."""
    options = {} if body is None else {"json": body}
    answer = world.client(role, "desktop").call(method, path, **options)
    assert answer.status_code in ((200, 201, 204) if status is None else (status,)), answer.text
    is_json = answer.headers.get("content-type", "").startswith("application/json")
    return answer.json() if is_json and answer.content else answer.text


def test_from_the_order_to_the_report(world: World) -> None:
    """Order, delivery, claim, credit note, count, reports: every answer has the fields that the screens read."""
    shop = f"/shops/{world.asha.shop_id}"
    product = str(world.asha.shared_product_id)
    supplier = ask(world, "POST", "/suppliers", {"name": "Contract Traders"})["supplier_id"]
    ask(world, "POST", "/suppliers", {"name": "x", "gstin": "32AAACS1234F1Z9"}, status=422)

    order = ask(world, "POST", f"{shop}/orders", {"supplier_id": supplier, "lines": [{"product_id": product, "units": 100}]})  # fmt: skip
    assert fields_of("OrderDetails") <= order.keys() and fields_of("OrderLine") <= order["lines"][0].keys()
    sent = {"state": "sent", "expected_on": TODAY.isoformat(), "through": "printed"}
    ask(world, "POST", f"/orders/{order['order_id']}/steps", sent)
    ask(world, "POST", f"/orders/{order['order_id']}/steps", sent, status=409)
    assert fields_of("Order") <= ask(world, "GET", f"{shop}/orders")[0].keys()
    assert "Purchase order 1" in ask(world, "GET", f"/orders/{order['order_id']}/print")
    assert ask(world, "GET", f"/orders/{order['order_id']}/file").startswith("Order,Product")

    line = {
        "product_id": product, "batch_number": "SOON", "expires_on": (TODAY + timedelta(days=40)).isoformat(), "mrp_paise": 10_500, "units_per_pack": 10,
        "packs": 10, "free_packs": 0, "pack_price_paise": 8_000, "hsn_code": "3004", "gst_rate_basis_points": 500,
    }  # fmt: skip
    assert fields_of("NewLine") == line.keys()
    invoice = {
        "supplier_id": supplier, "invoice_number": "C-1", "invoice_date": TODAY.isoformat(), "lines": [line], "idempotency_key": str(uuid.uuid4()),
        "order_id": order["order_id"],
    }  # fmt: skip
    assert fields_of("NewInvoice") == invoice.keys()
    booked = ask(world, "POST", f"{shop}/purchases", invoice)
    assert fields_of("Booked") <= booked.keys() and booked["order_state"] == "received"
    ask(
        world,
        "POST",
        f"{shop}/purchases",
        invoice | {"idempotency_key": str(uuid.uuid4()), "order_id": None},
        status=409,
    )
    assert ask(world, "GET", f"{shop}/purchases")[0]["invoice_number"] == "C-1"
    board = ask(world, "GET", "/suppliers")
    assert fields_of("Supplier") - board[0].keys() == set()

    expiring = ask(world, "GET", f"{shop}/near-expiry")
    assert fields_of("Expiring") <= expiring[0].keys()
    claim = ask(world, "POST", f"{shop}/claims", {"batch_ids": [expiring[0]["batch_id"]]})
    assert fields_of("Claim") <= claim.keys()
    assert "Return note 1" in ask(world, "GET", f"/claims/{claim['claim_id']}/print")
    assert ask(world, "POST", f"/claims/{claim['claim_id']}/sending")["state"] == "sent"
    credit = {
        "supplier_id": supplier,
        "note_number": "CN",
        "credited_on": TODAY.isoformat(),
        "amount_paise": 100,
    }
    credited = ask(world, "POST", f"{shop}/supplier-credits", credit)
    assert credited["claim_id"] is None
    paid = ask(
        world, "POST", f"/supplier-credits/{credited['credit_id']}/match", {"claim_id": claim["claim_id"]}
    )
    assert (paid["state"], paid["missing_paise"]) == ("part_credited", 83_900)

    period = f"?from={TODAY.replace(day=1).isoformat()}&to={TODAY.isoformat()}"
    for name, report in (("SalesReport", "sales"), ("MarginReport", "margin"), ("TaxReport", "gstr3b")):
        assert fields_of(name) <= ask(world, "GET", f"{shop}/reports/{report}{period}", role="owner").keys()
    assert fields_of("ShelfReport") <= ask(world, "GET", f"{shop}/reports/shelf", role="owner").keys()
    assert ask(world, "GET", f"{shop}/reports/gstr1/hsn{period}", role="owner") is not None


def test_a_count_by_the_cashier_and_the_pharmacist(world: World) -> None:
    """The cashier counts, the pharmacist approves; the other way round it is refused."""
    shop, product = f"/shops/{world.asha.shop_id}", str(world.asha.shared_product_id)
    movement = {
        "shop_id": str(world.asha.shop_id), "product_id": product, "batch_id": str(world.asha.shared_batch_id), "movement_type": "received",
        "quantity": 50, "occurred_at": datetime.now(UTC).isoformat(), "idempotency_key": str(uuid.uuid4()),
    }  # fmt: skip
    ask(world, "POST", "/stock-movements", movement)
    count = ask(world, "POST", f"{shop}/stock-counts", role="cashier")
    assert fields_of("CountDetails") <= count.keys()
    batch = next(row for row in count["to_count"] if row["batch_id"] == str(world.asha.shared_batch_id))
    # The number in the books must not be told, or people would write it down without counting.
    assert fields_of("ToCount") <= batch.keys() and "expected_units" not in batch
    address = f"/stock-counts/{count['count_id']}"
    refused = ask(
        world,
        "PUT",
        f"{address}/batches/{batch['batch_id']}",
        {"counted_units": 47},
        role="cashier",
        status=422,
    )
    assert refused["detail"]["code"] == "no_reason"
    ask(
        world,
        "PUT",
        f"{address}/batches/{batch['batch_id']}",
        {"counted_units": 47, "reason": "torn"},
        role="cashier",
    )
    submitted = ask(world, "POST", f"{address}/submission", role="cashier")
    assert fields_of("Counted") <= submitted["lines"][0].keys()
    assert fields_of("Count") <= ask(world, "GET", f"{shop}/stock-counts", role="cashier")[0].keys()
    ask(world, "POST", f"{address}/decision", {"is_approved": True}, role="cashier", status=403)
    assert ask(world, "POST", f"{address}/decision", {"is_approved": True}) == {"corrected_batches": 1}


def test_a_file_through_the_api(world: World) -> None:
    """An e-invoice as the screen sends it: a line is cleared, then it is booked, and the same file is refused afterwards."""
    shop = f"/shops/{world.asha.shop_id}"
    text = as_file(e_invoice("API/1", [{"name": "UNHEARD OF 5", "packs": 2, "price": 1_000}]))
    body = {
        "kind": "e_invoice",
        "file_name": "a.json",
        "content_base64": base64.b64encode(text.encode()).decode(),
    }
    assert body.keys() <= fields_of("NewFile")
    job = ask(world, "POST", f"{shop}/imports", body)
    assert fields_of("ImportJob") <= job.keys() and fields_of("ImportRow") <= job["rows"][0].keys()
    address = f"/imports/{job['job_id']}"
    ask(world, "POST", f"{address}/booking", {"order_id": None}, status=422)
    answer = {"product_id": str(world.asha.shared_product_id), "corrections": {"mrp_paise": 1_500}}
    assert ask(world, "PUT", f"{address}/rows/1", answer)["waiting"] == 0
    assert ask(world, "POST", f"{address}/booking", {"order_id": None})["waiting"] == 0
    assert ask(world, "POST", f"{shop}/imports", body, status=409)["detail"]["code"] == "known_file"
    broken = body | {"content_base64": base64.b64encode(b"hello").decode()}
    assert ask(world, "POST", f"{shop}/imports", broken, status=422)["detail"]["code"] == "unreadable"


def test_a_large_file_fits_and_a_huge_one_does_not(world: World) -> None:
    """10,000 products are about 1 MB. The limit for all other requests stays at 64 KB."""
    shop = f"/shops/{world.asha.shop_id}"
    rows = [
        [f"Someveryunusualname {number}", "3004", "5", "10", "none", "x" * 4_500] for number in range(200)
    ]
    text = as_table(["Name", "HSN", "GST", "Pack", "Schedule", "Remark"], *rows)
    body = {
        "kind": "products",
        "file_name": "marg.csv",
        "content_base64": base64.b64encode(text.encode()).decode(),
    }
    job = ask(world, "POST", f"{shop}/imports", body)
    assert job["lines"] == 200
    ask(world, "DELETE", f"/imports/{job['job_id']}")
    huge = body | {"content_base64": "A" * 1_600_000}
    ask(world, "POST", f"{shop}/imports", huge, status=413)
    ask(world, "POST", "/suppliers", {"name": "A" * 70_000}, status=413)


def test_the_owner_reads_the_log_at_the_counter(world: World) -> None:
    """The screen "Who did what"."""
    entries = ask(world, "GET", "/audit-log", role="owner")
    assert fields_of("LogEntry") <= entries[0].keys()
    assert ask(world, "GET", "/audit-log/verification", role="owner")["is_intact"]
    ask(world, "GET", "/audit-log", role="pharmacist", status=403)
