"""A pretended counter that has sold without internet. The real one is desktop/core/src/store.rs."""

from __future__ import annotations

import dataclasses
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

from cloud.billing.pricing import Cart, CartLine, price_cart
from cloud.database.connection import ActingAs, Connection, connect_as_app
from cloud.identity.offline_pass import OfflineKeys, rotate_key, sign_pass
from cloud.sync.changes import changes_since
from cloud.sync.clock import clock_at
from cloud.sync.events import Event, Receiver, register_counter
from tests.support.compliance_world import ComplianceShop

ISSUER = "https://api.example"
LINE_FIELDS = (
    "gross_paise",
    "discount_paise",
    "taxable_paise",
    "cgst_paise",
    "sgst_paise",
    "igst_paise",
    "total_paise",
)


class SyncedCounter:
    """One counter of a shop. `sell` and `edit_contact` only make events; `send` brings them to the cloud."""

    def __init__(self, shop: ComplianceShop, letter: str, folder: Path) -> None:
        """Register the counter."""
        self.shop, self.letter, self.counter_id = shop, letter, uuid.uuid4()
        self.keys = OfflineKeys(folder)
        if not self.keys.files():
            rotate_key(folder, datetime.now(UTC), timedelta(hours=12))
        self.sequence = self.serial = 0
        with connect_as_app(shop.billing.app_url) as connection, shop.work(connection):
            register_counter(connection, shop.tenant_id, shop.shop_id, self.counter_id, letter)

    def offline_pass(self, by: ActingAs, **changes: Any) -> str:
        """The signed pass of a person."""
        on_duty = {
            "person_id": str(self.shop.on_duty.person_id),
            "name": "Beena",
            "council_number": "KL-7001",
            "until": 0,
        }
        claims = {
            "sub": str(by.person_id),
            "name": "Somebody",
            "tenant_id": str(self.shop.tenant_id),
            "shop_id": str(self.shop.shop_id),
            "role": by.role,
            "on_duty": on_duty,
        } | changes
        return sign_pass(
            self.keys, ISSUER, claims, datetime.now(UTC) - timedelta(hours=20), timedelta(hours=12)
        )

    def event(self, kind: str, content: dict[str, Any], at: datetime | None = None) -> Event:
        """Number an event."""
        self.sequence += 1
        clock = clock_at(at or datetime.now(UTC), writer=self.counter_id.hex[:8])
        return Event(self.counter_id, self.sequence, uuid.uuid4(), kind, clock, json.dumps(content))

    def sell(
        self,
        product_id: UUID,
        batch_id: UUID,
        units: int,
        by: ActingAs | None = None,
        prescription: dict[str, Any] | None = None,
        **changes: Any,
    ) -> Event:
        """Sell units of one batch for cash."""
        row = self.shop.billing.ask(
            "SELECT array[units_per_pack, gst_rate_basis_points, mrp_paise, hsn_code::bigint] FROM products JOIN batches USING (product_id) "
            "WHERE batch_id = %s",
            (batch_id,),
        )
        pack, rate, mrp, hsn = (int(value) for value in row)
        priced = price_cart(Cart((CartLine(units, pack, mrp, mrp, rate),)))
        line = {
            "product_id": str(product_id),
            "batch_id": str(batch_id),
            "units": units,
            "units_per_pack": pack,
            "pack_price_paise": mrp,
            "mrp_paise": mrp,
            "gst_rate_basis_points": rate,
            "hsn_code": str(hsn),
            "override_reason": None,
            "findings": [],
        } | {name: getattr(priced.lines[0], name) for name in LINE_FIELDS}
        self.serial += 1
        billed_at = datetime.now(UTC)
        year = self.shop.ask("SELECT financial_year(%s)", billed_at)
        prefix = self.shop.ask("SELECT bill_prefix FROM shops WHERE shop_id = %s", self.shop.shop_id)
        content = {
            "bill_id": str(uuid.uuid4()),
            "billed_at": billed_at.isoformat(),
            "serial": self.serial,
            "number": f"{prefix}{self.letter}/{year}/{self.serial:06d}",
            "request_sha256": "x",
            "total_paise": priced.total_paise,
            "round_off_paise": priced.round_off_paise,
            "payable_paise": priced.payable_paise,
            "lines": [line],
            "payments": {"cash": priced.payable_paise},
            "prescription": prescription,
            "pass": self.offline_pass(by or self.shop.on_duty),
        } | changes
        return self.event("bill.sold", content)

    def edit_contact(self, customer_id: UUID, name: str, at: datetime, by: ActingAs | None = None) -> Event:
        """Change a customer's name at a moment of the counter's clock."""
        content = {
            "customer_id": str(customer_id),
            "name": name,
            "pass": self.offline_pass(by or self.shop.cashier),
        }
        return self.event("contact.edited", content, at)

    def send(
        self,
        *events: Event,
        sender: ActingAs | None = None,
        prepare: Callable[[Connection], None] = lambda connection: None,
    ) -> list[str]:
        """Bring events to the cloud. The cashier sends, unless somebody else is named. `prepare` may do something with the connection first."""
        shop = self.shop
        with connect_as_app(shop.billing.app_url) as connection:
            prepare(connection)
            receiver = Receiver(
                connection,
                shop.tenant_id,
                shop.shop_id,
                sender or shop.cashier,
                self.keys,
                ISSUER,
                datetime.now(UTC),
            )
            return receiver.receive(events)

    def ask_for_changes(self, cursor: int | None = None) -> dict[str, Any]:
        """What is new."""
        shop = self.shop
        with (
            connect_as_app(shop.billing.app_url) as connection,
            shop.billing.work(connection, shop.cashier, frozen_view=True),
        ):
            return changes_since(connection, shop.shop_id, self.counter_id, cursor, datetime.now(UTC))


def changed(event: Event, **changes: Any) -> Event:
    """The same event with another content."""
    return dataclasses.replace(event, content=json.dumps(json.loads(event.content) | changes))
