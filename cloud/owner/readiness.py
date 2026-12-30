"""Two questions of an owner who is not in the shop: could an inspector come now, and is the data safe?

THE LIGHT is red if an inspector would find something, amber if a person should look, otherwise green. Every point says what is wrong and the one thing that
puts it right. A thing that nobody can put right any more (a sale without prescription last week) says so honestly.

Read next: cloud/compliance/registers.py, which checks the sales.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID

from cloud.compliance.facts import INDIA
from cloud.compliance.registers import check_completeness
from cloud.database.connection import Connection
from cloud.owner.numbers import NUMBERS
from cloud.recalls.inbox import FROZEN, open_recalls
from cloud.sync.tasks import open_tasks

RED, AMBER, GREEN = "red", "amber", "green"
CHECKED_DAYS = timedelta(days=30)
SAFETY: dict[str, int] = NUMBERS["safety"]
# Tasks that came out of selling without internet and that an inspector would ask about (cloud/sync/tasks.py).
LEGAL_TASKS = frozenset(
    {"recalled_sold", "banned_sold", "prescription_missing", "prescription_reused", "approved_off_duty"}
)
# duty_shift_end: a shift that nobody has ended is over after 14 hours (migration 0008).
SHOP = """
SELECT drug_licence_number, (SELECT pharmacist_name FROM duty_shifts WHERE duty_shifts.shop_id = shops.shop_id
        AND started_at <= now() AND now() < duty_shift_end(started_at, ended_at) LIMIT 1)
FROM shops WHERE shop_id = %s
"""
EXPIRED_ON_SHELF = """
SELECT count(*) FROM current_stock JOIN batches USING (tenant_id, batch_id, product_id) WHERE shop_id = %s AND quantity > 0 AND expires_on < %s
"""


def point(level: str, code: str, problem: str, fix: str) -> dict[str, str]:
    """One thing that is not right."""
    return {"level": level, "code": code, "problem": problem, "fix": fix}


def plural(count: int, one: str, many: str) -> str:
    """(1, "batch is", "batches are") -> "1 batch is"."""
    return f"{count} {one if count == 1 else many}"


def paper_points(connection: Connection, shop_id: UUID, today: date) -> list[dict[str, str]]:
    """Licence, pharmacist and registers."""
    row = connection.execute(SHOP, (shop_id,)).fetchone()
    if row is None:
        raise LookupError("no such shop")
    licence, pharmacist = row
    points = []
    if not (licence or "").strip():
        points.append(
            point(RED, "licence", "The drug licence number is missing", "Give it to medoRa: it stands on every register")
        )  # fmt: skip
    report = check_completeness(connection, shop_id, today - CHECKED_DAYS, today)
    if report.problems:
        points.append(
            point(
                RED, "registers", f"{plural(len(report.problems), 'entry is', 'entries are')} not complete. The first: {report.problems[0]}",
                "Keep the paper prescription at hand and note the reason. A finished sale cannot be changed",
            )
        )  # fmt: skip
    if pharmacist is None:
        points.append(
            point(AMBER, "duty", "No pharmacist is on duty now", "The pharmacist goes on duty at the counter: Menu, This counter")
        )  # fmt: skip
    return points


def shelf_points(connection: Connection, shop_id: UUID, today: date) -> list[dict[str, str]]:
    """Recalled and expired goods, and what is left from selling without internet."""
    points = []
    recalls = open_recalls(connection, shop_id)
    frozen = [row for row in recalls if row["state"] == FROZEN]
    if frozen:
        first = frozen[0]["return_until"].astimezone(INDIA).date()
        points.append(
            point(RED, "recalled", f"{plural(len(frozen), 'recalled batch is', 'recalled batches are')} still in the shop", f"Send it back to the supplier: Menu, Recalls. The first by {first:%d %B}")
        )  # fmt: skip
    if len(recalls) > len(frozen):
        points.append(
            point(AMBER, "maybe_recalled", f"{plural(len(recalls) - len(frozen), 'batch', 'batches')} may be recalled", "Compare the pack with the alert: Menu, Recalls")
        )  # fmt: skip
    row = connection.execute(EXPIRED_ON_SHELF, (shop_id, today)).fetchone()
    expired = row[0] if row else 0
    if expired:
        points.append(
            point(RED, "expired", f"{plural(expired, 'expired batch is', 'expired batches are')} still in the stock", "Take it off the shelf and write a return note: Menu, Expiry claims")
        )  # fmt: skip
    tasks = sum(task["kind"] in LEGAL_TASKS for task in open_tasks(connection, shop_id))
    if tasks:
        points.append(
            point(RED, "tasks", f"{plural(tasks, 'sale has', 'sales have')} to be cleared up", "The pharmacist does it at the counter: Menu, To check")
        )  # fmt: skip
    return points


def inspection_light(connection: Connection, shop_id: UUID, today: date) -> dict[str, Any]:
    """The light and everything that is not green, red first.

    Raises:
        LookupError: If this person sees no such shop.
    """
    points = paper_points(connection, shop_id, today) + shelf_points(connection, shop_id, today)
    # sorted() keeps the order of equal ones. False comes before True, so red comes first.
    points = sorted(points, key=lambda one: one["level"] != RED)
    return {"light": points[0]["level"] if points else GREEN, "points": points}


COUNTERS = """
SELECT letter, last_seen_at, last_backup_at FROM counters WHERE shop_id = %s AND last_seen_at >= %s ORDER BY letter
"""


def data_safety(connection: Connection, shop_id: UUID, now: datetime) -> dict[str, Any]:
    """Are the counters connected, and when was the last backup?

    Returns:
        is_live: every counter that is in use has asked the cloud within the last minutes. seen_at: the oldest of these moments, so "numbers are complete until".
        is_backed_up: every counter has a fresh backup. backup_at: the oldest one; None if one has none. counters: letter by letter.
    """
    since = now - timedelta(days=SAFETY["forgotten_days"])
    rows = connection.execute(COUNTERS, (shop_id, since)).fetchall()
    seen = [row[1] for row in rows]
    backups = [row[2] for row in rows]
    has_all = bool(backups) and None not in backups
    return {
        "is_live": bool(seen) and min(seen) >= now - timedelta(minutes=SAFETY["live_minutes"]),
        "seen_at": min(seen) if seen else None,
        "is_backed_up": has_all and min(backups) >= now - timedelta(days=SAFETY["backup_days"]),
        "backup_at": min(backups) if has_all else None,
        "counters": [{"letter": row[0], "seen_at": row[1], "backup_at": row[2]} for row in rows],
    }
