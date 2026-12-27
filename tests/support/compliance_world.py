"""A pharmacy with the real rules loaded, a pharmacist on duty and a cashier, for the tests of the legal rules."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from cloud.billing.storage import NewBill, StoredBill, WantedLine, create_bill
from cloud.compliance.facts import Prescription
from cloud.database.connection import ActingAs, Connection, connect_as_app
from tests.support.billing_world import BillingShop, make_billing_shop
from tests.support.master_world import add_medicine, load_rules_into
from tools.testing.postgres import fetch_value

__all__ = ["ComplianceShop", "load_rules_into", "make_compliance_shop", "new_prescription"]

MRP = 10_500  # one strip, in paise
STRIP = 10


def new_prescription(**changes: Any) -> Prescription:
    """A complete prescription with its own number, so that every sale has a new one."""
    values: dict[str, Any] = {
        "prescriber_name": "Dr Anu Thomas",
        "prescriber_address": "Taluk Hospital, Punalur",
        "prescriber_registration": "TCMC 12345",
        "patient_name": "Ravi Kumar",
        "patient_address": "MG Road 1, Punalur",
        "reference": f"OP {uuid.uuid4().hex[:10]}",
        "prescribed_on": datetime.now(UTC).date() - timedelta(days=1),
    }
    return Prescription(**values | changes)


@dataclasses.dataclass(frozen=True)
class ComplianceShop:
    """A pharmacy with its people. on_duty may approve, cashier may only sell."""

    billing: BillingShop
    on_duty: ActingAs
    cashier: ActingAs

    @property
    def tenant_id(self) -> UUID:
        """The pharmacy."""
        return self.billing.pharmacy.tenant_id

    @property
    def shop_id(self) -> UUID:
        """The shop where the pharmacist is on duty."""
        return self.billing.pharmacy.shop_id

    def add_medicine(self, strengths: dict[str, str], name: str | None = None, **changes: Any) -> UUID:
        """Add a medicine to the catalogue, such as {"Cefixime": "200 mg"}."""
        with psycopg.connect(self.billing.admin_url) as admin:
            return add_medicine(
                admin, name or f"{' '.join(strengths)} {uuid.uuid4().hex[:6]}", strengths, **changes
            )

    def stock(self, product_id: UUID, units: int = 100, **batch: Any) -> UUID:
        """Put a batch on the shelf. Its number and other values can be set, for example batch_number="AB12", or shop_id."""
        shop_id = batch.pop("shop_id", self.shop_id)
        values: dict[str, Any] = {
            "tenant_id": self.tenant_id,
            "product_id": product_id,
            "batch_number": uuid.uuid4().hex[:12].upper(),
            "supplier_id": self.billing.pharmacy.supplier_id,
            "purchase_price_paise": 1,
            "mrp_paise": MRP,
            "expires_on": date(2029, 1, 31),
        } | batch
        with psycopg.connect(self.billing.admin_url) as admin:
            batch_id: UUID = fetch_value(
                admin,
                f"INSERT INTO batches ({', '.join(values)}) VALUES ({', '.join(['%s'] * len(values))}) RETURNING batch_id",
                tuple(values.values()),
            )
            admin.execute(
                "INSERT INTO stock_movements (tenant_id, shop_id, product_id, batch_id, movement_type, quantity, actor, "
                "idempotency_key, occurred_at) VALUES (%s, %s, %s, %s, 'received', %s, 'test', gen_random_uuid(), now())",
                (self.tenant_id, shop_id, product_id, batch_id, units),
            )
        return batch_id

    def bill(self, *lines: WantedLine | UUID, **changes: Any) -> NewBill:
        """A sale of one strip each, paid in cash."""
        wanted = tuple(line if isinstance(line, WantedLine) else WantedLine(line, STRIP) for line in lines)
        total = sum(MRP * line.units // STRIP for line in wanted)
        values: dict[str, Any] = {
            "payments": {"cash": total},
            "idempotency_key": uuid.uuid4(),
            "billed_at": datetime.now(UTC),
            "actor": "test",
        } | changes
        return NewBill(shop_id=self.shop_id, lines=wanted, **values)

    def sell(self, *lines: WantedLine | UUID, by: ActingAs | None = None, **changes: Any) -> StoredBill:
        """Store a sale in its own transaction, by the pharmacist on duty unless somebody else is named."""
        new = self.bill(*lines, **changes)
        with connect_as_app(self.billing.app_url) as connection, self.work(connection, by):
            return create_bill(connection, self.tenant_id, new)

    def work(self, connection: Connection, by: ActingAs | None = None) -> Any:
        """A transaction in the name of a person."""
        return self.billing.work(connection, by or self.on_duty)

    def ask(self, query: str, *values: object) -> Any:
        """One value, read as administrator."""
        return self.billing.ask(query, values)


def add_person(admin: Connection, name: str) -> UUID:
    """Add somebody."""
    person_id: UUID = fetch_value(
        admin, "INSERT INTO people (display_name) VALUES (%s) RETURNING person_id", (name,)
    )
    return person_id


def make_compliance_shop(admin_url: str, app_url: str) -> ComplianceShop:
    """Create a new pharmacy. The rules must be loaded already (load_rules_into)."""
    billing = make_billing_shop(admin_url, app_url)
    with psycopg.connect(admin_url) as admin:
        pharmacist, cashier = add_person(admin, "Beena"), add_person(admin, "Manu")
        admin.execute(
            "INSERT INTO duty_shifts (tenant_id, shop_id, person_id, pharmacist_name, council_number, started_at) "
            "VALUES (%s, %s, %s, 'Beena', 'KL-7001', now() - interval '1 hour')",
            (billing.pharmacy.tenant_id, billing.pharmacy.shop_id, pharmacist),
        )
    return ComplianceShop(billing, ActingAs("pharmacist", pharmacist), ActingAs("cashier", cashier))
