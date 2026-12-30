"""Unusual things at the counter, one's own work, the wall of wins, and birthdays.

FAIR: staff see exactly the same alerts about themselves as the owner does (my_work), and can answer. An alert about missing stock names nobody, because nobody knows who it was.

An alert is not stored. It is calculated again from the bills, and always gets the same key, so notes stay connected with it:

    returns:2026-12-25:<person>      discount:2026-12-25:<person>      missing:2026-12-25

A bill cannot be cancelled in medoRa, only returned. So "voided bills" are returned bills here.

Read next: unusual.py, which decides what is unusual.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from cloud.compliance.registers import check_lines
from cloud.database.connection import Connection
from cloud.owner.numbers import NUMBERS
from cloud.owner.unusual import discount_is_unusual, returns_are_unusual
from cloud.reports.sales import BATCH_COST

RULES: dict[str, Any] = NUMBERS["team"]
DAYS_SHOWN = 7
BIRTHDAY_DAYS = 14
# The actor of a bill is written as "Rahul (3f2c...)": name and ID (cloud/identity/access.py, SignedIn.actor).
PERSON = re.compile(r"^(?P<name>.*) \((?P<id>[0-9a-f-]{36})\)$")

BY_PERSON = """
SELECT actor, (billed_at AT TIME ZONE 'Asia/Kolkata')::date AS day,
       count(*) FILTER (WHERE bills.kind = 'sale')::integer AS bills, count(*) FILTER (WHERE bills.kind = 'return')::integer AS returns,
       coalesce(sum(payable_paise), 0)::bigint AS sold_paise,
       coalesce(sum(line.gross) FILTER (WHERE bills.kind = 'sale'), 0)::bigint AS gross_paise,
       coalesce(sum(line.discount) FILTER (WHERE bills.kind = 'sale'), 0)::bigint AS discount_paise
FROM bills JOIN LATERAL (
    SELECT sum(gross_paise) AS gross, sum(discount_paise) AS discount FROM bill_lines
    WHERE bill_lines.tenant_id = bills.tenant_id AND bill_lines.bill_id = bills.bill_id
) AS line ON true
WHERE shop_id = %(shop)s AND billed_at >= %(since)s::date::timestamp AT TIME ZONE 'Asia/Kolkata'
  AND billed_at < (%(today)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata'
GROUP BY actor, day ORDER BY day, actor
"""
# Counting and other corrections that made the stock smaller, day by day. "adjusted" also contains corrections upwards; both are added up.
MISSING = f"""
WITH {BATCH_COST}
SELECT (occurred_at AT TIME ZONE 'Asia/Kolkata')::date AS day, products.name, sum(quantity)::integer AS units, products.base_unit,
       sum(round(quantity * batch_cost.paise::numeric / batch_cost.units))::bigint AS paise
FROM stock_movements JOIN batch_cost USING (tenant_id, batch_id) JOIN products USING (product_id)
WHERE shop_id = %(shop)s AND movement_type = 'adjusted' AND occurred_at >= %(first)s::date::timestamp AT TIME ZONE 'Asia/Kolkata'
  AND occurred_at < (%(today)s::date + 1)::timestamp AT TIME ZONE 'Asia/Kolkata'
GROUP BY day, products.name, products.base_unit HAVING sum(quantity) <> 0 ORDER BY day, paise
"""
MEMBERS = """
SELECT memberships.person_id, display_name AS name, role FROM memberships JOIN people USING (person_id)
WHERE ended_at IS NULL AND (shop_id IS NULL OR shop_id = %s) AND role IN ('owner', 'pharmacist', 'cashier') ORDER BY display_name
"""
NOTES = """
SELECT alert_key, kind, note, author, created_at FROM team_notes WHERE shop_id = %s AND alert_key = ANY(%s) ORDER BY note_id
"""
BIRTHDAYS = "SELECT person_id, display_name, birth_month, birth_day FROM staff_birthdays JOIN people USING (person_id)"


def person_of(actor: str) -> tuple[UUID | None, str]:
    """ "Rahul (3f2c...)" -> (ID, "Rahul"). Bills that were not made by a signed-in person have no ID."""
    found = PERSON.match(actor)
    return (None, actor) if found is None else (UUID(found["id"]), found["name"])


def work_by_person(connection: Connection, shop_id: UUID, today: date) -> dict[UUID, dict[str, Any]]:
    """Every person's days: {"name": ..., "days": {day: row}}. Somebody who changed the name keeps the newest one."""
    since = today - timedelta(days=RULES["history_days"] + DAYS_SHOWN)
    people: dict[UUID, dict[str, Any]] = {}
    with connection.cursor(row_factory=dict_row) as cursor:
        for row in cursor.execute(BY_PERSON, {"shop": shop_id, "since": since, "today": today}):
            person_id, name = person_of(row["actor"])
            if person_id is None:
                continue
            one = people.setdefault(person_id, {"days": defaultdict(lambda: defaultdict(int))})
            one["name"] = name
            for field in ("bills", "returns", "sold_paise", "gross_paise", "discount_paise"):
                one["days"][row["day"]][field] += row[field]
    return people


def total(days: Iterable[Mapping[str, int]], field: str) -> int:
    """The sum of one number over several days."""
    return sum(day[field] for day in days)


def alerts_of(person_id: UUID, person: dict[str, Any], day: date, shop: tuple[int, int]) -> list[dict[str, Any]]:  # fmt: skip
    """The alerts about one person on one day.

    Args:
        person_id, person: From work_by_person.
        day: The day.
        shop: Discount and gross amount of the whole shop in the weeks before.
    """
    now = person["days"][day]
    since = day - timedelta(days=RULES["history_days"])
    before = [numbers for other, numbers in person["days"].items() if since <= other < day]
    found = []
    earlier = total(before, "returns")
    if returns_are_unusual(now["returns"], earlier, len(before)):
        usual = round(earlier / len(before), 1)
        found.append({"kind": "returns", "count": now["returns"], "usual": usual, "paise": 0})
    if discount_is_unusual(now["discount_paise"], now["gross_paise"], *shop):
        found.append(
            {
                "kind": "discount",
                "count": round(100 * now["discount_paise"] / now["gross_paise"]),
                "usual": round(100 * shop[0] / shop[1], 1),
                "paise": now["discount_paise"],
            }
        )
    return [
        alert | {"key": f"{alert['kind']}:{day}:{person_id}", "day": day, "person_id": person_id, "name": person["name"]}
        for alert in found
    ]  # fmt: skip


def missing_stock(connection: Connection, shop_id: UUID, first: date, today: date) -> list[dict[str, Any]]:
    """Days on which counting has found clearly less than the ledger says."""
    by_day: dict[date, list[dict[str, Any]]] = defaultdict(list)
    values = {"shop": shop_id, "first": first, "today": today}
    for day, product, units, base_unit, paise in connection.execute(MISSING, values):
        by_day[day].append({"product": product, "units": units, "base_unit": base_unit, "paise": paise})
    alerts = []
    for day, products in by_day.items():
        paise = -sum(product["paise"] for product in products)
        if paise >= RULES["least_missing_paise"]:
            less = [product for product in products if product["units"] < 0]
            alerts.append(
                {"kind": "missing", "count": len(less), "usual": 0, "paise": paise, "key": f"missing:{day}", "day": day, "person_id": None, "name": None, "products": less[:5]}
            )  # fmt: skip
    return alerts


def with_notes(connection: Connection, shop_id: UUID, alerts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add questions and answers. is_settled: the owner has said that it is fine. The newest alert comes first."""
    notes: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for key, kind, note, author, created_at in connection.execute(
        NOTES, (shop_id, [alert["key"] for alert in alerts])
    ):
        notes[key].append(
            {"kind": kind, "note": note, "author": person_of(author)[1], "created_at": created_at}
        )
    full = [
        alert | {"notes": notes[alert["key"]], "is_settled": any(note["kind"] == "fine" for note in notes[alert["key"]])}
        for alert in alerts
    ]  # fmt: skip
    return sorted(full, key=lambda alert: alert["day"], reverse=True)


def shop_alerts(connection: Connection, shop_id: UUID, people: dict[UUID, dict[str, Any]], today: date, only: UUID | None = None) -> list[dict[str, Any]]:  # fmt: skip
    """The alerts of the last 7 days. `only`: those about one person; missing stock is about nobody and then left out."""
    first = today - timedelta(days=DAYS_SHOWN - 1)
    alerts = [] if only is not None else missing_stock(connection, shop_id, first, today)
    for back in range(DAYS_SHOWN):
        day = today - timedelta(days=back)
        since = day - timedelta(days=RULES["history_days"])
        before = [
            row for person in people.values() for other, row in person["days"].items() if since <= other < day
        ]
        shop = (total(before, "discount_paise"), total(before, "gross_paise"))
        for person_id, person in people.items():
            if day in person["days"] and only in (None, person_id):
                alerts += alerts_of(person_id, person, day, shop)
    return with_notes(connection, shop_id, alerts)


def week_of(person: dict[str, Any] | None, today: date) -> dict[str, Any]:
    """Bills, sales and returns of the last 7 days, and day by day."""
    days = [today - timedelta(days=back) for back in reversed(range(DAYS_SHOWN))]
    rows = [{} if person is None else person["days"].get(day, {}) for day in days]
    sums = {
        field: sum(row.get(field, 0) for row in rows)
        for field in ("bills", "returns", "sold_paise", "discount_paise")
    }
    by_day = [
        {"day": day, "bills": row.get("bills", 0), "returns": row.get("returns", 0)}
        for day, row in zip(days, rows, strict=True)
    ]
    return sums | {"days": by_day}


def next_birthday(month: int, day: int, today: date) -> date:
    """The next time this day comes, today included. In years without a 29th of February it is celebrated on the 28th."""
    for year in (today.year, today.year + 1):
        try:
            found = date(year, month, day)
        except ValueError:
            found = date(year, 2, 28)
        if found >= today:
            return found
    raise AssertionError("one of two years always has a later day")


def birthdays(connection: Connection, today: date) -> list[dict[str, Any]]:
    """Birthdays of the next two weeks. Only of people who agreed: there is no row for the others."""
    found = [
        {"person_id": person_id, "name": name, "day": next_birthday(month, day, today)}
        for person_id, name, month, day in connection.execute(BIRTHDAYS)
    ]
    return sorted((one for one in found if (one["day"] - today).days <= BIRTHDAY_DAYS), key=lambda one: one["day"])  # fmt: skip


def wins(connection: Connection, shop_id: UUID, people: dict[UUID, dict[str, Any]], today: date, sees_registers: bool) -> list[dict[str, Any]]:  # fmt: skip
    """What went well in the last 7 days, for the whole shop. No names: a wall with a "best seller" makes somebody the worst one.

    sees_registers: False for a cashier, who may not read prescriptions. For them the database would show every sale as incomplete, so this win is left out.
    """
    first = today - timedelta(days=DAYS_SHOWN - 1)
    found: list[dict[str, Any]] = []
    lines = check_lines(connection, shop_id, first, today) if sees_registers else []
    if lines and not any(line.problems for line in lines):
        found.append({"kind": "complete", "count": len(lines), "day": None})
    by_day: dict[date, int] = defaultdict(int)
    for person in people.values():
        for day, row in person["days"].items():
            by_day[day] += row["bills"]
    earlier = [bills for day, bills in by_day.items() if day < first]
    best = max((day for day in by_day if day >= first), key=lambda day: by_day[day], default=None)
    if best is not None and earlier and by_day[best] > max(earlier):
        found.append({"kind": "busiest_day", "count": by_day[best], "day": best})
    row = connection.execute(
        "SELECT count(*) FROM pharmacist_tasks WHERE shop_id = %s AND kind = 'sell_first' AND solved_at >= %s",
        (shop_id, first),
    ).fetchone()
    if row and row[0]:
        found.append({"kind": "saved_from_expiry", "count": row[0], "day": None})
    return found


def team_page(connection: Connection, shop_id: UUID, today: date) -> dict[str, Any]:
    """Everything for the owner."""
    people = work_by_person(connection, shop_id, today)
    with connection.cursor(row_factory=dict_row) as cursor:
        members = cursor.execute(MEMBERS, (shop_id,)).fetchall()
    return {
        "alerts": shop_alerts(connection, shop_id, people, today),
        "people": [member | week_of(people.get(member["person_id"]), today) for member in members],
        "wins": wins(connection, shop_id, people, today, sees_registers=True),
        "birthdays": birthdays(connection, today),
    }


def my_work(connection: Connection, shop_id: UUID, person_id: UUID, today: date, sees_registers: bool) -> dict[str, Any]:  # fmt: skip
    """The same for one person about themselves."""
    people = work_by_person(connection, shop_id, today)
    row = connection.execute(
        "SELECT birth_month, birth_day FROM staff_birthdays WHERE person_id = %s", (person_id,)
    ).fetchone()
    return {
        "week": week_of(people.get(person_id), today),
        "alerts": shop_alerts(connection, shop_id, people, today, only=person_id),
        "wins": wins(connection, shop_id, people, today, sees_registers),
        "birthday": None if row is None else {"month": row[0], "day": row[1]},
    }


class NoteError(Exception):
    """This note is not possible."""


def add_note(
    connection: Connection,
    tenant_id: UUID,
    shop_id: UUID,
    key: str,
    kind: str,
    note: str,
    author_id: UUID,
    author: str,
    today: date,
    only: UUID | None = None,
) -> None:
    """Store a question, an answer, or "it is fine".

    The alert is looked up first. So nobody can write to a person about something that does not exist, or about somebody else.

    Raises:
        NoteError: If there is no such alert now, or it is about nobody who could be asked.
    """
    people = work_by_person(connection, shop_id, today)
    alert = next((one for one in shop_alerts(connection, shop_id, people, today, only) if one["key"] == key), None)  # fmt: skip
    if alert is None:
        raise NoteError("this is no longer on the list")
    if kind == "question" and alert["person_id"] is None:
        raise NoteError("nobody can be asked about this")
    connection.execute(
        "INSERT INTO team_notes (tenant_id, shop_id, alert_key, about_person, kind, note, author_id, author) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
        (tenant_id, shop_id, key, alert["person_id"], kind, note, author_id, author),
    )
