"""Gives an invented shop a past: deliveries, sales, returns, counts and claims on earlier days.

Everything is written with the real functions of the program, so that bills, ledger, registers and audit log belong together as in a real shop. Only deliveries, counts and
requests need a trick, because the program always books them "now": right afterwards their time is moved into the past, as administrator. That is possible only in a
database that was made for a trial or a test, and never with the login of the API.

Used by tools/trial/owner_shop.py, showcase/phase10.py and the tests of the owner app.
"""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from uuid import UUID

import psycopg

from cloud.billing.returns import return_goods
from cloud.billing.storage import BillingError, NewReturn, StoredBill, WantedLine, create_bill
from cloud.compliance.facts import INDIA
from cloud.database.connection import ActingAs, connect_as_app
from cloud.owner.inbox import ask_to_sell_first
from cloud.purchasing.invoices import InvoiceLine, NewPurchase, store_purchase
from cloud.purchasing.orders import SENT, OrderLine, create_order, step_to
from cloud.stock.ledger import NewMovement, record_movement
from tests.support.compliance_world import ComplianceShop

OWNER = ActingAs("owner")


def at(day: date, hour: int = 12, minute: int = 0) -> datetime:
    """A moment in Kerala."""
    return datetime.combine(day, time(hour, minute), INDIA)


@dataclasses.dataclass(frozen=True)
class History:
    """One shop whose past can be written."""

    world: ComplianceShop

    def do(self, work: Any, *arguments: Any, by: ActingAs = OWNER, **named: Any) -> Any:
        """Run a function of the program in one transaction. It gets the connection first."""
        with connect_as_app(self.world.billing.app_url) as connection, self.world.work(connection, by):
            return work(connection, *arguments, **named)

    def move(self, statement: str, *values: object) -> None:
        """Change a time as administrator. "replica" switches off the triggers that otherwise forbid every change of ledger and log."""
        with psycopg.connect(self.world.billing.admin_url) as admin:
            admin.execute("SET LOCAL session_replication_role = replica")
            admin.execute(statement, values)

    def put_on_duty(self, bill_id: UUID, day: date) -> None:
        """Move the pharmacist's approval of a sale to its day: on duty from 8 am to 10 pm. A sale before 8 am is therefore incomplete, as it would be in a real shop."""
        world = self.world
        with psycopg.connect(world.billing.admin_url) as admin:
            admin.execute("SET LOCAL session_replication_role = replica")
            values = {
                "tenant": world.tenant_id, "shop": world.shop_id, "person": world.on_duty.person_id, "bill": bill_id,
                "start": at(day, 8), "end": at(day, 22),
            }  # fmt: skip
            admin.execute(
                "INSERT INTO duty_shifts (tenant_id, shop_id, person_id, pharmacist_name, council_number, started_at, ended_at) "
                "SELECT %(tenant)s, %(shop)s, %(person)s, 'Beena', 'KL-7001', %(start)s, %(end)s "
                "WHERE NOT EXISTS (SELECT 1 FROM duty_shifts WHERE shop_id = %(shop)s AND started_at = %(start)s)",
                values,
            )
            admin.execute(
                "UPDATE sale_approvals SET approved_at = bills.billed_at, shift_id = "
                "(SELECT shift_id FROM duty_shifts WHERE shop_id = %(shop)s AND started_at = %(start)s) "
                "FROM bills WHERE bills.bill_id = %(bill)s AND sale_approvals.approval_id = bills.approval_id",
                values,
            )

    def deliver(
        self,
        product_id: UUID,
        packs: int,
        day: date,
        *,
        expires_on: date,
        price: int = 8000,
        mrp: int = 10_500,
        units_per_pack: int = 10,
        ordered: bool = False,
        **line: Any,
    ) -> UUID:
        """Goods arrive on a day. ordered: they answer an order of the day before. Returns the batch."""
        tenant, shop = self.world.tenant_id, self.world.shop_id
        supplier = self.world.billing.pharmacy.supplier_id
        order_id = None
        if ordered:
            wanted = [OrderLine(product_id, packs * units_per_pack, price)]
            order_id = self.do(create_order, tenant, shop, supplier, wanted, day, "Beena")
            self.do(step_to, order_id, SENT, "Beena", through="printed")
        values: dict[str, Any] = {
            "batch_number": uuid.uuid4().hex[:8].upper(), "free_packs": 0, "discount_paise": 0, "hsn_code": "3004",
            "gst_rate_basis_points": 500,
        } | line  # fmt: skip
        goods = InvoiceLine(
            product_id=product_id, packs=packs, expires_on=expires_on, mrp_paise=mrp, units_per_pack=units_per_pack, pack_price_paise=price, **values
        )  # fmt: skip
        number = f"INV-{uuid.uuid4().hex[:8]}"
        self.do(
            store_purchase,
            tenant,
            NewPurchase(
                lines=(goods,), shop_id=shop, supplier_id=supplier, invoice_number=number, invoice_date=day, received_on=day,
                idempotency_key=uuid.uuid4(), actor="Beena", order_id=order_id,
            ),
        )  # fmt: skip
        self.move(
            "UPDATE stock_movements SET occurred_at = %s WHERE tenant_id = %s AND reference = %s AND movement_type = 'received'",
            at(day, 9), tenant, number,
        )  # fmt: skip
        batch: UUID = self.world.ask(
            "SELECT batch_id FROM batches WHERE tenant_id = %s AND product_id = %s AND batch_number = %s",
            tenant, product_id, values["batch_number"],
        )  # fmt: skip
        return batch

    def sell(self, when: datetime, *lines: WantedLine, by: ActingAs | None = None, actor: str = "test", pay: str = "cash", **changes: Any) -> StoredBill:  # fmt: skip
        """Sell at a moment. The first attempt pays nothing and learns the price; the second one pays it."""
        seller = by or self.world.on_duty
        fixed = {"billed_at": when.astimezone(UTC), "actor": actor} | changes
        try:
            self.do(
                create_bill,
                self.world.tenant_id,
                self.world.billing.bill(*lines, payments={pay: 1}, **fixed),
                by=seller,
            )
        except BillingError as error:
            if "payable_paise" not in error.details:
                raise
            amount = error.details["payable_paise"]
        bill: StoredBill = self.do(
            create_bill,
            self.world.tenant_id,
            self.world.billing.bill(*lines, payments={pay: amount}, **fixed),
            by=seller,
        )
        if "prescription" in changes:
            self.put_on_duty(bill.bill_id, when.astimezone(INDIA).date())
        return bill

    def give_back(self, bill_id: UUID, units: dict[int, int], when: datetime, actor: str = "test") -> None:
        """A customer brings something back."""
        new = NewReturn(
            bill_id, units, "changed mind", "cash", True, uuid.uuid4(), when.astimezone(UTC), actor
        )
        self.do(return_goods, self.world.tenant_id, new, by=self.world.on_duty)

    def correct(self, product_id: UUID, batch_id: UUID, units: int, when: datetime, kind: str = "adjusted") -> None:  # fmt: skip
        """Counting finds another number, or expired goods are thrown away (kind "expired")."""
        movement = NewMovement(
            self.world.shop_id, product_id, batch_id, kind, units, "Beena", when.astimezone(UTC), uuid.uuid4(), reason="counted"
        )  # fmt: skip
        self.do(record_movement, self.world.tenant_id, movement)

    def ask_to_sell_first(self, batch_id: UUID, when: datetime) -> None:
        """The owner asks the counter, seen from a day on which the batch was about to expire."""
        shop = self.world.shop_id
        day = when.astimezone(INDIA).date()
        self.do(ask_to_sell_first, self.world.tenant_id, shop, batch_id, "Lakshmi", day)
        self.move(
            "UPDATE pharmacist_tasks SET created_at = %s WHERE shop_id = %s AND batch_id = %s", when, shop, batch_id
        )  # fmt: skip


def days_before(day: date, count: int) -> date:
    """A day some days earlier."""
    return day - timedelta(days=count)
