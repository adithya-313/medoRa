"""What the owner stores: goals of a month, and what the app shows. The arithmetic is in goals.py."""

from __future__ import annotations

import dataclasses
from datetime import date
from typing import Any
from uuid import UUID

from cloud.audit.log import append_entry
from cloud.database.connection import Connection
from cloud.owner.facts import STOCK
from cloud.owner.goals import COMPLETE_DAYS, SALES, WASTE, last_day, month_before, progress_of
from cloud.owner.value import complete_days
from cloud.reports.sales import sales_report

MONTHS_SHOWN = 6


def read_settings(connection: Connection, shop_id: UUID) -> dict[str, bool]:
    """What the owner wants to see. Without a row: everything."""
    row = connection.execute(
        "SELECT shows_health, shows_goals FROM owner_settings WHERE shop_id = %s", (shop_id,)
    ).fetchone()
    shows_health, shows_goals = row or (True, True)
    return {"shows_health": shows_health, "shows_goals": shows_goals}


def save_settings(
    connection: Connection, tenant_id: UUID, shop_id: UUID, settings: dict[str, bool], actor: str
) -> None:
    """Store the choice."""
    connection.execute(
        "INSERT INTO owner_settings (tenant_id, shop_id, shows_health, shows_goals) VALUES (%s, %s, %s, %s) "
        "ON CONFLICT (tenant_id, shop_id) DO UPDATE SET shows_health = EXCLUDED.shows_health, "
        "shows_goals = EXCLUDED.shows_goals, changed_at = now()",
        (tenant_id, shop_id, settings["shows_health"], settings["shows_goals"]),
    )
    append_entry(connection, actor, "owner.settings_changed", "shop", str(shop_id), settings)


def save_goal(
    connection: Connection,
    tenant_id: UUID,
    shop_id: UUID,
    month: date,
    kind: str,
    target: int | None,
    actor: str,
) -> None:
    """Set a goal, change it, or with None take it away.

    Raises:
        psycopg.errors.CheckViolation: If the goal is impossible, for example 40 complete days.
    """
    if target is None:
        connection.execute(
            "DELETE FROM shop_goals WHERE shop_id = %s AND month = %s AND kind = %s", (shop_id, month, kind)
        )
    else:
        connection.execute(
            "INSERT INTO shop_goals (tenant_id, shop_id, month, kind, target, actor) VALUES (%s, %s, %s, %s, %s, %s) "
            "ON CONFLICT (tenant_id, shop_id, month, kind) DO UPDATE SET target = EXCLUDED.target, actor = EXCLUDED.actor, changed_at = now()",
            (tenant_id, shop_id, month, kind, target, actor),
        )
    details = {"month": month.isoformat(), "kind": kind, "target": target}
    append_entry(connection, actor, "goal.changed", "shop", str(shop_id), details)


def wasted(connection: Connection, shop_id: UUID, month: date, today: date) -> int:
    """Purchase value of what expired in a month until today: still in the stock after its last day, or thrown away."""
    last = min(last_day(month), today)
    # On the last day itself a batch may still be sold. It is lost from the next day on.
    rows = connection.execute(STOCK, {"shop": shop_id, "day": today}).fetchall()
    return sum(
        max(0, value) + thrown
        for _, expires_on, _, _, value, thrown in rows
        if expires_on is not None and month <= expires_on <= last and expires_on < today
    )


def reached(connection: Connection, shop_id: UUID, kind: str, month: date, today: date) -> int:
    """What a month has brought until today."""
    last = min(last_day(month), today)
    if last < month:
        return 0
    if kind == SALES:
        return int(sales_report(connection, shop_id, month, last)["payable_paise"])
    if kind == WASTE:
        return wasted(connection, shop_id, month, today)
    assert kind == COMPLETE_DAYS, kind
    return complete_days(connection, shop_id, month, last)[0]


def read_goals(connection: Connection, shop_id: UUID, month: date, today: date) -> list[dict[str, Any]]:
    """The goals of a month with their progress, and what the months before have brought, so that a goal can be chosen well."""
    rows = connection.execute(
        "SELECT kind, target FROM shop_goals WHERE shop_id = %s AND month = %s", (shop_id, month)
    ).fetchall()
    targets = dict(rows)
    earlier = [month]
    while len(earlier) < MONTHS_SHOWN:
        earlier.append(month_before(earlier[-1]))
    goals = []
    for kind in (SALES, WASTE, COMPLETE_DAYS):
        history: list[dict[str, Any]] = [{"month": one, "reached": reached(connection, shop_id, kind, one, today)} for one in reversed(earlier)]  # fmt: skip
        target = targets.get(kind)
        progress = (
            None
            if target is None
            else dataclasses.asdict(progress_of(kind, target, history[-1]["reached"], month, today))
        )
        goals.append({"kind": kind, "progress": progress, "history": history})
    return goals
