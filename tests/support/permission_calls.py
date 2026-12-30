"""Every endpoint of the API with a valid request, for the permission grid in the tests and in the showcase."""

from __future__ import annotations

import dataclasses
import uuid

from tests.support.pharmacy_world import World, movement_body
from tools.testing.identity import AppClient


@dataclasses.dataclass(frozen=True)
class Call:
    """One endpoint with a request that is valid apart from permissions.

    Attributes:
        method: HTTP method.
        route: The route as written in the code.
        action: The action it needs; None if every signed-in person may use it.
        expected: The status when it is allowed. 404 and 409 are used where success would change the test world.
        body: Name of the JSON to send, see body_of.
        params: What stands behind the "?" of the address.
    """

    method: str
    route: str
    action: str | None
    expected: int
    body: str | None = None
    params: dict[str, str] | None = None

    def path(self, **known: object) -> str:
        """The address with IDs filled in. Parts that are not given get an ID that does not exist."""
        parts = {
            name: uuid.uuid4()
            for name in (
                "shop_id",
                "product_id",
                "membership_id",
                "request_id",
                "bill_id",
                "customer_id",
                "order_id",
                "claim_id",
                "credit_id",
                "count_id",
                "batch_id",
                "job_id",
                "counter_id",
            )
        }
        return self.route.format(
            **parts
            | {
                "register": "schedule_h1",
                "hold_id": 2**40,
                "task_id": 2**40,
                "row_number": 1,
                "what": "stock",
                "name": "sales",
                "table": "hsn",
                "kind": "sales",
            }
            | known
        )


PERIOD = {"from": "2026-12-01", "to": "2026-12-31"}
MONTH = {"month": "2026-12"}
CALLS = [
    Call("GET", "/me", None, 200),
    Call("PUT", "/me/pharmacist-profile", None, 200, "profile"),
    Call("POST", "/invitations/acceptance", None, 404, "wrong code"),
    Call("GET", "/shops", "shop.read", 200),
    Call("GET", "/shops/{shop_id}", "shop.read", 200),
    Call("GET", "/products/{product_id}", "product.read", 200),
    Call("GET", "/shops/{shop_id}/stock", "stock.read", 200),
    Call("POST", "/stock-movements", "sale.record", 201, "sold"),
    Call("POST", "/stock-movements", "stock.receive", 201, "received"),
    Call("POST", "/stock-movements", "stock.adjust", 201, "adjusted"),
    Call("GET", "/audit-log", "audit.read", 200),
    Call("GET", "/audit-log/verification", "audit.read", 200),
    Call("GET", "/members", "member.read", 200),
    Call("POST", "/invitations", "member.manage", 201, "invitation"),
    Call("DELETE", "/members/{membership_id}", "member.manage", 404),
    Call("GET", "/shops/{shop_id}/duty", "duty.read", 200),
    Call("POST", "/shops/{shop_id}/duty", "duty.take", 201),
    Call("DELETE", "/shops/{shop_id}/duty", "duty.take", 200),
    Call("POST", "/offline-passes", "offline_pass.issue", 201),
    Call("GET", "/access-requests", "consent.decide", 200),
    Call("POST", "/access-requests/{request_id}/decision", "consent.decide", 404, "decision"),
    Call("DELETE", "/access-requests/{request_id}", "consent.decide", 404),
    Call("POST", "/support/access-requests", "access.request", 201, "access request"),
    Call("GET", "/totals", "aggregate.read", 200),
    Call("POST", "/shops/{shop_id}/bills", "sale.record", 422, "bill for nobody"),
    Call("POST", "/shops/{shop_id}/bills", "batch.override", 422, "bill with chosen batch"),
    Call("GET", "/bills/{bill_id}", "bill.read", 404),
    Call("GET", "/bills/{bill_id}/e-invoice", "bill.read", 404),
    Call("POST", "/bills/{bill_id}/returns", "sale.return", 404, "return"),
    Call("POST", "/customers", "customer.write", 201, "customer"),
    Call("POST", "/customers/search", "customer.read", 200, "search"),
    Call("POST", "/shops/{shop_id}/bills/search", "bill.read", 200, "search"),
    Call("POST", "/shops/{shop_id}/counters", "sync.use", 201, "counter"),
    Call("POST", "/shops/{shop_id}/sync/events", "sync.use", 404, "event of nobody"),
    Call("GET", "/shops/{shop_id}/sync/changes", "sync.use", 200, params={"counter_id": str(uuid.uuid4())}),
    Call("GET", "/shops/{shop_id}/tasks", "task.read", 200),
    Call("POST", "/shops/{shop_id}/tasks/{task_id}/solution", "task.solve", 409, "solution"),
    Call("GET", "/customers/{customer_id}", "customer.read", 404),
    Call("POST", "/customers/{customer_id}/payments", "credit.collect", 422, "payment"),
    Call("POST", "/customers/{customer_id}/corrections", "credit.set_limit", 422, "correction"),
    Call("PUT", "/customers/{customer_id}/credit-limit", "credit.set_limit", 422, "limit"),
    Call("PUT", "/shops/{shop_id}/tax-details", "shop.manage", 422, "wrong tax number"),
    Call("POST", "/shops/{shop_id}/sale-checks", "sale.record", 422, "cart for nobody"),
    Call("POST", "/shops/{shop_id}/sale-approvals", "sale.approve", 422, "cart for nobody"),
    Call("GET", "/shops/{shop_id}/registers/{register}", "register.read", 200, params=PERIOD),
    Call("GET", "/shops/{shop_id}/registers/{register}/print", "register.read", 200, params=PERIOD),
    Call("GET", "/shops/{shop_id}/registers/{register}/export", "register.read", 200, params=PERIOD),
    Call("GET", "/shops/{shop_id}/register-audit", "register.read", 200, params=PERIOD),
    Call("GET", "/shops/{shop_id}/rule-preview", "stock.read", 200, params={"day": "2099-01-01"}),
    Call("GET", "/notices/antibiotics", "shop.read", 200),
    Call("GET", "/shops/{shop_id}/recalls", "recall.read", 200),
    Call("GET", "/shops/{shop_id}/recalls/{hold_id}/print", "recall.read", 404),
    Call("POST", "/recalls/{hold_id}/decisions", "recall.handle", 404, "recall decision"),
    Call("POST", "/shops/{shop_id}/recalls/{hold_id}/return", "recall.handle", 404, "recall return"),
    Call("POST", "/shops/{shop_id}/recalls/{hold_id}/notices", "recall.handle", 404, "recall notice"),
    Call("POST", "/safety-alerts", "recall.handle", 201, "recall letter"),
    Call("GET", "/shops/{shop_id}/orders", "purchase.read", 200),
    Call("POST", "/shops/{shop_id}/orders", "purchase.manage", 422, "order for nobody"),
    Call("GET", "/orders/{order_id}", "purchase.read", 404),
    Call("POST", "/orders/{order_id}/steps", "purchase.manage", 404, "order step"),
    Call("GET", "/orders/{order_id}/print", "purchase.read", 404),
    Call("GET", "/orders/{order_id}/file", "purchase.read", 404),
    Call("GET", "/shops/{shop_id}/reorder-list", "purchase.read", 200),
    Call("GET", "/suppliers", "purchase.read", 200),
    Call("POST", "/suppliers", "purchase.manage", 201, "supplier"),
    Call("GET", "/shops/{shop_id}/purchases", "purchase.read", 200),
    Call("POST", "/shops/{shop_id}/purchases", "purchase.manage", 422, "invoice for nobody"),
    Call("GET", "/shops/{shop_id}/near-expiry", "purchase.read", 200),
    Call("GET", "/shops/{shop_id}/claims", "purchase.read", 200),
    Call("POST", "/shops/{shop_id}/claims", "purchase.manage", 422, "claim for nobody"),
    Call("GET", "/claims/{claim_id}", "purchase.read", 404),
    Call("GET", "/claims/{claim_id}/print", "purchase.read", 404),
    Call("POST", "/claims/{claim_id}/sending", "purchase.manage", 404),
    Call("POST", "/claims/{claim_id}/closing", "purchase.manage", 404, "reason"),
    Call("POST", "/shops/{shop_id}/supplier-credits", "purchase.manage", 422, "credit note of nobody"),
    Call("POST", "/supplier-credits/{credit_id}/match", "purchase.manage", 404, "match"),
    Call("GET", "/shops/{shop_id}/stock-counts", "count.record", 200),
    Call("POST", "/shops/{shop_id}/stock-counts", "count.record", 201),
    Call("GET", "/stock-counts/{count_id}", "count.record", 404),
    Call("PUT", "/stock-counts/{count_id}/batches/{batch_id}", "count.record", 404, "counted"),
    Call("POST", "/stock-counts/{count_id}/submission", "count.record", 404),
    Call("POST", "/stock-counts/{count_id}/decision", "count.approve", 404, "count decision"),
    Call("GET", "/shops/{shop_id}/imports", "purchase.read", 200),
    Call("POST", "/shops/{shop_id}/imports", "purchase.manage", 422, "damaged file"),
    Call("GET", "/imports/{job_id}", "purchase.read", 404),
    Call("PUT", "/imports/{job_id}/rows/{row_number}", "purchase.manage", 404, "left out"),
    Call("POST", "/imports/{job_id}/new-products", "purchase.manage", 404),
    Call("POST", "/imports/{job_id}/booking", "purchase.manage", 404, "nothing"),
    Call("DELETE", "/imports/{job_id}", "purchase.manage", 404),
    Call("GET", "/shops/{shop_id}/exports/{what}", "purchase.manage", 200),
    Call("GET", "/shops/{shop_id}/reports/shelf", "report.read", 200),
    Call("GET", "/shops/{shop_id}/reports/{name}", "report.read", 200, params=PERIOD),
    Call("GET", "/shops/{shop_id}/reports/gstr1/{table}", "report.read", 200, params=PERIOD),
    Call("GET", "/shops/{shop_id}/owner/home", "report.read", 200),
    Call("GET", "/shops/{shop_id}/owner/risk", "report.read", 200),
    Call("GET", "/shops/{shop_id}/owner/refills", "customer.read", 200),
    Call("GET", "/shops/{shop_id}/owner/health", "report.read", 200),
    Call("GET", "/shops/{shop_id}/owner/value", "report.read", 200, params=MONTH),
    Call("PUT", "/shops/{shop_id}/owner/settings", "goal.manage", 200, "owner settings"),
    Call("GET", "/shops/{shop_id}/owner/goals", "report.read", 200, params=MONTH),
    Call(
        "PUT", "/shops/{shop_id}/owner/goals/{kind}", "goal.manage", 422, "goal", params={"month": "2024-01"}
    ),
    Call("GET", "/shops/{shop_id}/owner/messages", "report.read", 200),
    Call("GET", "/shops/{shop_id}/owner/inbox", "report.read", 200),
    Call("POST", "/shops/{shop_id}/owner/requests", "counter.ask", 409, "request for no batch"),
    Call("GET", "/shops/{shop_id}/inspection-papers/print", "register.read", 200),
    Call("GET", "/shops/{shop_id}/team", "team.read", 200),
    Call("POST", "/shops/{shop_id}/team/notes", "team.read", 409, "note about nothing"),
    Call("GET", "/shops/{shop_id}/my-work", "self.read", 200),
    Call("POST", "/shops/{shop_id}/my-work/answers", "self.read", 409, "answer to nothing"),
    Call("PUT", "/my-birthday", "self.read", 200, "birthday"),
    Call("DELETE", "/my-birthday", "self.read", 204),
    Call("POST", "/shops/{shop_id}/counters/{counter_id}/backup", "sync.use", 404),
]
# /sign-in only says where the login page is. An app has to know that before anybody is signed in.
PUBLIC_ROUTES = {("GET", "/health"), ("GET", "/sign-in")}


def bill_body(**line: object) -> dict[str, object]:
    """A bill with an unknown product: who may sell gets as far as "no such product", and nothing is stored."""
    wanted = {"product_id": str(uuid.uuid4()), "units": 1, **line}
    return {"idempotency_key": str(uuid.uuid4()), "lines": [wanted], "payments": {"cash": 100}}


GRID_COUNTER = str(uuid.uuid4())


def body_of(name: str, world: World) -> dict[str, object]:
    """Build the JSON for a call. Every call gets new keys and codes."""
    shop, key = world.asha, str(uuid.uuid4())
    tax_details = {
        "gstin": "x",
        "legal_name": "x",
        "address": "MG Road 1",
        "place": "Punalur",
        "pin_code": 691305,
    }
    bodies: dict[str, dict[str, object]] = {
        "sold": movement_body(shop, movement_type="sold", quantity=-1),
        "owner settings": {"shows_health": True, "shows_goals": True},
        "goal": {"target": 100},
        "request for no batch": {"kind": "sell_first", "batch_id": key},
        "note about nothing": {"key": "returns:x", "kind": "fine"},
        "answer to nothing": {"key": "returns:x", "note": "x"},
        "birthday": {"month": 2, "day": 29},
        "received": movement_body(shop),
        "adjusted": movement_body(shop, movement_type="adjusted", quantity=1, reason="count"),
        "profile": {"council_number": f"KL-{uuid.uuid4().hex[:8]}"},
        "wrong code": {"code": "wrong"},
        "search": {"text": "nobody"},
        "invitation": {"role": "auditor"},
        "decision": {"approve": True},
        "access request": {
            "tenant_id": str(shop.tenant_id),
            "shop_id": str(shop.shop_id),
            "reason": "grid",
            "minutes": 5,
        },
        "bill for nobody": bill_body(),
        "cart for nobody": {"lines": [{"product_id": str(uuid.uuid4()), "units": 1}]},
        "recall decision": {"decision": "frozen", "reason": "x"},
        "recall return": {"idempotency_key": key, "note": "x"},
        "recall notice": {"step": "supplier_informed", "note": "x"},
        "recall letter": {
            "product_name": "Grid tablets",
            "batch_number": uuid.uuid4().hex,
            "reason": "x",
            "reference": "x",
            "written_on": "2026-12-01",
        },
        "bill with chosen batch": bill_body(batch_id=str(shop.shared_batch_id), override_reason="x"),
        "return": {
            "idempotency_key": key,
            "lines": [{"line_number": 1, "units": 1}],
            "reason": "x",
            "goes_back_to_stock": True,
        },
        "customer": {"name": "Grid"},
        "counter": {"counter_id": GRID_COUNTER, "letter": "Z"},
        "event of nobody": {
            "events": [
                {
                    "counter_id": key,
                    "sequence": 1,
                    "event_id": key,
                    "kind": "bill.sold",
                    "hlc": "1798423200123-0000-x",
                    "content": "{}",
                }
            ]
        },
        "solution": {"solution": "x"},
        "payment": {"idempotency_key": key, "amount_paise": 100, "method": "cash"},
        "correction": {"idempotency_key": key, "amount_paise": 100, "reason": "x"},
        "limit": {"credit_limit_paise": 100},
        "order for nobody": {"supplier_id": key, "lines": [{"product_id": key, "units": 1}]},
        "order step": {"state": "closed", "reason": "x"},
        "supplier": {"name": "Grid supplier"},
        "invoice for nobody": {
            "supplier_id": key,
            "invoice_number": "x",
            "invoice_date": "2026-12-01",
            "idempotency_key": key,
            "lines": [
                {
                    "product_id": key,
                    "batch_number": "x",
                    "mrp_paise": 1,
                    "units_per_pack": 1,
                    "packs": 1,
                    "pack_price_paise": 1,
                    "hsn_code": "3004",
                    "gst_rate_basis_points": 0,
                }
            ],
        },
        "claim for nobody": {"batch_ids": [key]},
        "reason": {"reason": "x"},
        "credit note of nobody": {
            "supplier_id": key,
            "note_number": "x",
            "credited_on": "2026-12-01",
            "amount_paise": 1,
        },
        "match": {"claim_id": key},
        "counted": {"counted_units": 1},
        "count decision": {"is_approved": False},
        "damaged file": {"kind": "products", "file_name": "x", "content_base64": "?"},
        "left out": {},
        "nothing": {},
        "wrong tax number": {**tax_details, "sends_e_invoices": False},
    }
    return bodies[name]


def make_call(world: World, client: AppClient, call: Call) -> int:
    """Send the call and return the status."""
    path = call.path(shop_id=world.asha.shop_id, product_id=world.asha.shared_product_id)
    body = None if call.body is None else body_of(call.body, world)
    return client.call(call.method, path, json=body, params=call.params).status_code
