"""Lets the flaw tests of Phase 0 (tests/v1_flaws) ask our new supplier score instead of v1's.

The tests import a module named `scorecard_adapter` with OrderSpec, ScorecardResult and score_supplier. This file has the same three.
"""

from __future__ import annotations

import dataclasses
from datetime import date
from decimal import Decimal

from cloud.purchasing.scores import (
    GOOD,
    Delivery,
    level,
    lost_margin_paise,
    recent_failures,
    success_percent,
)
from cloud.purchasing.scores import score_supplier as new_score


@dataclasses.dataclass(frozen=True)
class OrderSpec:
    """One order, as the flaw tests describe it."""

    tenant_id: str
    ordered_qty: int
    delivered_qty: int
    cost_price: Decimal
    expected_mrp: Decimal
    order_date: date
    expected_delivery_date: date
    actual_delivery_date: date | None
    status: str


@dataclasses.dataclass(frozen=True)
class ScorecardResult:
    """What the flaw tests look at."""

    financial_loss: Decimal
    financial_loss_python_type: str
    delivery_success_rate: int | None
    trust_score: int
    risk_level: str
    recent_failures: int


def score_supplier(orders: list[OrderSpec], viewer_tenant: str, as_of: date) -> ScorecardResult:
    """Score with cloud/purchasing/scores.py.

    In the real program the database hands out only the orders of the own pharmacy (tests/integration/test_supplier_facts.py proves that).
    Here, without a database, the same filter stands in one line.
    """
    own = [order for order in orders if order.tenant_id == viewer_tenant]
    deliveries = [
        Delivery(
            order.order_date,
            order.expected_delivery_date,
            order.actual_delivery_date,
            order.ordered_qty,
            order.delivered_qty,
        )
        for order in own
    ]
    loss = sum(
        lost_margin_paise(
            order.ordered_qty,
            order.delivered_qty,
            1,
            int(order.expected_mrp * 100),
            int(order.cost_price * 100),
        )
        for order in own
    )
    result = new_score(deliveries, as_of)
    return ScorecardResult(
        financial_loss=Decimal(loss) / 100,
        financial_loss_python_type=type(loss).__name__,
        delivery_success_rate=success_percent(deliveries, as_of),
        trust_score=result.score or 0,
        risk_level="TRUSTED" if level(result.score) == GOOD else level(result.score),
        recent_failures=recent_failures(deliveries, as_of),
    )
