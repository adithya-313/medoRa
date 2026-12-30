"""Routes of the owner app, of "My performance" at the counter, and the counter's report of a backup.

The app asks for /owner/home first and shows it. Everything that needs longer (health score, value report) has its own route, so a slow connection shows the important
numbers early.

The work is done in cloud/owner. Read next: cloud/owner/README.md.
"""

from __future__ import annotations

import dataclasses
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import Field, model_validator

from cloud.api.billing_routes import StrictModel
from cloud.api.compliance_routes import note_export, shop_header
from cloud.api.purchase_routes import today
from cloud.compliance.pages import inspection_page
from cloud.compliance.registers import (
    REGISTERS,
    check_completeness,
    read_received,
    read_register,
)
from cloud.database.connection import Connection
from cloud.identity.access import Access, Allow
from cloud.owner import customers, inbox, messages, plans, readiness, team
from cloud.owner.day import WEEK, day_numbers, numbers_between
from cloud.owner.facts import end_of, health_facts
from cloud.owner.goals import month_before
from cloud.owner.health import HIGHEST, next_steps, score, total
from cloud.owner.risk import EXPIRED, money_at_risk
from cloud.owner.value import value_report
from cloud.owner.value_check import check_report

Reads = Annotated[Access, Depends(Allow("report.read"))]
Plans = Annotated[Access, Depends(Allow("goal.manage"))]
SeesTeam = Annotated[Access, Depends(Allow("team.read"))]
SeesSelf = Annotated[Access, Depends(Allow("self.read"))]
TREND_MONTHS = 5
# Proofs shown for each kind. The check always goes through all of them.
PROOFS_SHOWN = 20
router = APIRouter()


def read_month(month: Annotated[str, Field(pattern=r"^20\d\d-(0[1-9]|1[0-2])$")]) -> date:
    """?month=2026-12 -> 1 December 2026. Months of the future are refused."""
    first = date.fromisoformat(f"{month}-01")
    if first > today():
        raise HTTPException(status_code=422, detail="this month has not begun yet")
    return first


Month = Annotated[date, Depends(read_month)]


def need_shop(connection: Connection, shop_id: UUID) -> str:
    """The shop's name.

    Raises:
        HTTPException: 404 if this person sees no such shop.
    """
    row = connection.execute("SELECT name FROM shops WHERE shop_id = %s", (shop_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="no such shop")
    return str(row[0])


@router.get("/shops/{shop_id}/owner/home")
def get_home(access: Reads, shop_id: UUID) -> dict[str, Any]:
    """The first screen in one answer: sales, profit, risk, refills, inspection light, connection and backup, and how much waits."""
    now, day = datetime.now(UTC), today()
    with access.transaction(frozen_view=True) as connection:
        name = need_shop(connection, shop_id)
        risk = money_at_risk(connection, shop_id, day)
        return {
            "shop": name,
            "made_at": now,
            "settings": plans.read_settings(connection, shop_id),
            "today": day_numbers(connection, shop_id, now),
            "risk": {key: risk[key] for key in ("risk_paise", "expired_paise", "weeks")},
            "refills": customers.by_day(customers.due_refills(connection, shop_id, day), day),
            "inspection": readiness.inspection_light(connection, shop_id, day),
            "safety": readiness.data_safety(connection, shop_id, now),
            "waiting": len(inbox.waiting(connection, shop_id, access.signed_in.person.person_id)),
        }


@router.get("/shops/{shop_id}/owner/risk")
def get_risk(access: Reads, shop_id: UUID) -> dict[str, Any]:
    """Every batch that expires within 8 weeks, with advice."""
    with access.transaction(frozen_view=True) as connection:
        need_shop(connection, shop_id)
        asked = connection.execute(
            "SELECT batch_id FROM pharmacist_tasks WHERE shop_id = %s AND kind = %s AND solved_at IS NULL",
            (shop_id, inbox.SELL_FIRST),
        ).fetchall()
        batches = {row[0] for row in asked}
        found = money_at_risk(connection, shop_id, today())
    return found | {"batches": [batch | {"is_asked": batch["batch_id"] in batches} for batch in found["batches"]]}  # fmt: skip


@router.get("/shops/{shop_id}/owner/refills")
def get_refills(access: Annotated[Access, Depends(Allow("customer.read"))], shop_id: UUID) -> list[dict[str, Any]]:  # fmt: skip
    """Who may come for a refill, with names. An estimate."""
    with access.transaction(frozen_view=True) as connection:
        need_shop(connection, shop_id)
        return customers.with_names(connection, customers.due_refills(connection, shop_id, today()))


@router.get("/shops/{shop_id}/owner/health")
def get_health(access: Reads, shop_id: UUID) -> dict[str, Any]:
    """The Shop Health Score with every number behind it, the trend, and what would bring more points.

    score: None as long as the shop has sold on fewer than 14 days.
    """
    day = today()
    evenings = [day]
    month = day.replace(day=1)
    for _ in range(TREND_MONTHS):
        evenings.append(month - timedelta(days=1))
        month = month_before(month)
    with access.transaction(frozen_view=True) as connection:
        need_shop(connection, shop_id)
        facts = {evening: health_facts(connection, shop_id, evening) for evening in evenings}
    now = score(facts[day])
    trend = []
    for evening in reversed(evenings):
        pieces = score(facts[evening])
        trend.append({"day": evening, "score": None if pieces is None else total(pieces)})
    return {
        "score": None if now is None else total(now),
        "highest": HIGHEST,
        "is_provisional": True,
        "days_with_sales": facts[day].days_with_sales,
        "pieces": [dataclasses.asdict(piece) for piece in now or []],
        "next_steps": [dataclasses.asdict(step) for step in next_steps(facts[day])],
        "facts": dataclasses.asdict(facts[day]),
        "trend": trend,
    }


@router.get("/shops/{shop_id}/owner/value")
def get_value(access: Reads, shop_id: UUID, month: Month) -> dict[str, Any]:
    """What medoRa did in one month, checked against the ledger.

    is_checked: True only if value_check.py has found every number again. Otherwise the amounts are left out, so that no app can show them by mistake.
    """
    with access.transaction(frozen_view=True) as connection:
        name = need_shop(connection, shop_id)
        report = value_report(connection, shop_id, month, today())
        problems = check_report(connection, shop_id, report)
    if problems:
        return {"month": month, "is_checked": False, "problems": len(problems)}
    shown: Counter[str] = Counter()
    proofs = []
    for proof in sorted(report["proofs"], key=lambda one: -one.paise):
        shown[proof.kind] += 1
        if shown[proof.kind] <= PROOFS_SHOWN:
            proofs.append({field: getattr(proof, field) for field in ("kind", "document", "line", "title", "units", "paise")})  # fmt: skip
    counts = {kind: shown[kind] for kind in ("credit", "sold_first", "stockout", "refill")}
    message = messages.value_message(name, report)
    return report | {"is_checked": True, "proofs": proofs, "proof_counts": counts, "message": message}


# ---------- goals and settings ----------


class SettingsRequest(StrictModel):
    """What the owner wants to see."""

    shows_health: bool
    shows_goals: bool


class GoalRequest(StrictModel):
    """target: paise, for complete_days a number of days. None takes the goal away."""

    target: Annotated[int, Field(ge=1, le=10**12)] | None


@router.put("/shops/{shop_id}/owner/settings")
def put_settings(access: Plans, shop_id: UUID, body: SettingsRequest) -> dict[str, bool]:
    """Show or hide the health score and the goals."""
    settings = body.model_dump()
    with access.transaction() as connection:
        need_shop(connection, shop_id)
        plans.save_settings(connection, access.tenant, shop_id, settings, access.signed_in.actor)
    return settings


@router.get("/shops/{shop_id}/owner/goals")
def get_goals(access: Reads, shop_id: UUID, month: Month) -> list[dict[str, Any]]:
    """The goals of a month, and the months before."""
    with access.transaction(frozen_view=True) as connection:
        need_shop(connection, shop_id)
        return plans.read_goals(connection, shop_id, month, today())


@router.put("/shops/{shop_id}/owner/goals/{kind}")
def put_goal(
    access: Plans, shop_id: UUID, kind: Literal["sales", "waste", "complete_days"], month: Month, body: GoalRequest
) -> list[dict[str, Any]]:  # fmt: skip
    """Set, change or remove a goal of a month that is not over. Returns all goals."""
    if month != today().replace(day=1):
        raise HTTPException(status_code=422, detail="only the goals of this month can be changed")
    try:
        with access.transaction() as connection:
            need_shop(connection, shop_id)
            plans.save_goal(connection, access.tenant, shop_id, month, kind, body.target, access.signed_in.actor)  # fmt: skip
            return plans.read_goals(connection, shop_id, month, today())
    except psycopg.errors.CheckViolation as error:
        raise HTTPException(status_code=422, detail="this month does not have so many days") from error


# ---------- texts ----------


@router.get("/shops/{shop_id}/owner/messages")
def get_messages(access: Reads, shop_id: UUID) -> dict[str, str]:
    """The morning brief and the end of the day, as texts."""
    now, day = datetime.now(UTC), today()
    person = access.signed_in.person
    with access.transaction(frozen_view=True) as connection:
        shop = need_shop(connection, shop_id)
        start = end_of(day - timedelta(days=2))
        yesterday = numbers_between(connection, shop_id, start, start + timedelta(days=1))
        before = numbers_between(connection, shop_id, start - WEEK, start - WEEK + timedelta(days=1))
        soon = [batch for batch in money_at_risk(connection, shop_id, day)["batches"] if batch["advice"] != EXPIRED and batch["days_left"] < 7]  # fmt: skip
        waits = len(inbox.waiting(connection, shop_id, person.person_id))
        morning = messages.morning_brief(
            shop,
            person.name,
            {
                "day": day - timedelta(days=1),
                "sold_paise": yesterday["sold_paise"],
                "week_before_paise": before["sold_paise"],
            },
            {
                "refills": len(customers.due_refills(connection, shop_id, day)),
                "light": readiness.inspection_light(connection, shop_id, day)["light"],
                "waiting": waits,
                "next_expiry": soon[0] if soon else None,
            },
        )
        numbers = day_numbers(connection, shop_id, now)
        close = messages.day_close(shop, numbers, readiness.data_safety(connection, shop_id, now), waits)
    return {"morning": morning, "close": close}


# ---------- decisions and requests ----------


@router.get("/shops/{shop_id}/owner/inbox")
def get_inbox(access: Reads, shop_id: UUID) -> list[dict[str, Any]]:
    """What waits for a yes or no."""
    with access.transaction(frozen_view=True) as connection:
        need_shop(connection, shop_id)
        return inbox.waiting(connection, shop_id, access.signed_in.person.person_id)


class CounterRequest(StrictModel):
    """What the counter should do. sell_first needs the batch."""

    kind: Literal["sell_first", "print_papers"]
    batch_id: UUID | None = None

    @model_validator(mode="after")
    def batch_fits(self) -> CounterRequest:
        """A batch belongs to sell_first and to nothing else."""
        if (self.kind == inbox.SELL_FIRST) != (self.batch_id is not None):
            raise ValueError("sell_first needs a batch, print_papers has none")
        return self


@router.post("/shops/{shop_id}/owner/requests", status_code=201)
def post_request(
    access: Annotated[Access, Depends(Allow("counter.ask"))], shop_id: UUID, body: CounterRequest
) -> dict[str, str]:
    """Put a request on the counter's list "To check"."""
    actor = access.signed_in.actor
    try:
        with access.transaction() as connection:
            need_shop(connection, shop_id)
            if body.batch_id is not None:
                inbox.ask_to_sell_first(connection, access.tenant, shop_id, body.batch_id, actor, today())
            else:
                inbox.ask_to_print(connection, access.tenant, shop_id, actor)
    except inbox.AskError as error:
        raise HTTPException(status_code=409, detail={"code": "not_possible", "message": str(error)}) from error  # fmt: skip
    return {"kind": body.kind}


def inspection_period(day: date) -> tuple[date, date]:
    """The days on the papers for an inspector: the whole month before, and this month until today."""
    return month_before(day.replace(day=1)), day


@router.get("/shops/{shop_id}/inspection-papers/print", response_class=HTMLResponse)
def print_inspection_papers(access: Annotated[Access, Depends(Allow("register.read"))], shop_id: UUID) -> str:
    """Schedule H1, Schedule X and the antibiotic ledger of Operation AMRITH in one document. Written into the audit log, because it contains names of patients."""
    days = inspection_period(today())
    with access.transaction() as connection:
        shop = shop_header(connection, shop_id)
        registers = {
            name: (
                read_register(connection, shop_id, name, *days),
                read_received(connection, shop_id, *days) if name == "schedule_x" else [],
            )
            for name in REGISTERS
        }
        report = check_completeness(connection, shop_id, *days)
        row = connection.execute(
            "SELECT pharmacist_name FROM duty_shifts WHERE shop_id = %s AND started_at <= now() AND now() < duty_shift_end(started_at, ended_at)",
            (shop_id,),
        ).fetchone()
        note_export(connection, access, shop_id, "all papers for an inspection, printed", days)
    return inspection_page(shop, registers, row[0] if row else None, report.problems, *days)


# ---------- the team ----------


class NoteRequest(StrictModel):
    """A question to somebody, or "it is fine"."""

    key: Annotated[str, Field(min_length=1, max_length=100)]
    kind: Literal["question", "fine"]
    note: Annotated[str, Field(max_length=500)] = ""

    @model_validator(mode="after")
    def question_has_words(self) -> NoteRequest:
        """An empty question would only frighten somebody."""
        if self.kind == "question" and not self.note:
            raise ValueError("write a question")
        return self


class AnswerRequest(StrictModel):
    """An answer to the owner."""

    key: Annotated[str, Field(min_length=1, max_length=100)]
    note: Annotated[str, Field(min_length=1, max_length=500)]


class BirthdayRequest(StrictModel):
    """Day and month, never the year."""

    month: Annotated[int, Field(ge=1, le=12)]
    day: Annotated[int, Field(ge=1, le=31)]


@router.get("/shops/{shop_id}/team")
def get_team(access: SeesTeam, shop_id: UUID) -> dict[str, Any]:
    """Unusual things, everybody's week, wins and birthdays."""
    with access.transaction(frozen_view=True) as connection:
        need_shop(connection, shop_id)
        return team.team_page(connection, shop_id, today())


def store_note(access: Access, shop_id: UUID, key: str, kind: str, note: str, only: UUID | None) -> None:
    """Store a note, or answer 409 if its alert is not on the list."""
    person, actor = access.signed_in.person.person_id, access.signed_in.actor
    try:
        with access.transaction() as connection:
            need_shop(connection, shop_id)
            team.add_note(connection, access.tenant, shop_id, key, kind, note, person, actor, today(), only)
    except team.NoteError as error:
        raise HTTPException(status_code=409, detail={"code": "no_alert", "message": str(error)}) from error


@router.post("/shops/{shop_id}/team/notes", status_code=201)
def post_note(access: SeesTeam, shop_id: UUID, body: NoteRequest) -> dict[str, str]:
    """Ask somebody, or say that it is fine."""
    store_note(access, shop_id, body.key, body.kind, body.note, None)
    return {"key": body.key}


@router.get("/shops/{shop_id}/my-work")
def get_my_work(access: SeesSelf, shop_id: UUID) -> dict[str, Any]:
    """One's own week, and the same alerts about oneself that the owner sees."""
    sees_registers = access.refusal("register.read") is None
    with access.transaction(frozen_view=True) as connection:
        need_shop(connection, shop_id)
        return team.my_work(connection, shop_id, access.signed_in.person.person_id, today(), sees_registers)


@router.post("/shops/{shop_id}/my-work/answers", status_code=201)
def post_answer(access: SeesSelf, shop_id: UUID, body: AnswerRequest) -> dict[str, str]:
    """Answer the owner about an alert about oneself."""
    store_note(access, shop_id, body.key, "answer", body.note, access.signed_in.person.person_id)
    return {"key": body.key}


@router.put("/my-birthday")
def put_birthday(access: SeesSelf, body: BirthdayRequest) -> dict[str, int]:
    """Agree to share the own birthday with the owner. Asking again changes it."""
    try:
        with access.transaction() as connection:
            connection.execute(
                "INSERT INTO staff_birthdays (tenant_id, person_id, birth_month, birth_day) VALUES (%s, %s, %s, %s) "
                "ON CONFLICT (tenant_id, person_id) DO UPDATE SET birth_month = EXCLUDED.birth_month, birth_day = EXCLUDED.birth_day, agreed_at = now()",
                (access.tenant, access.signed_in.person.person_id, body.month, body.day),
            )
    except (psycopg.errors.DatetimeFieldOverflow, psycopg.errors.CheckViolation) as error:
        raise HTTPException(status_code=422, detail="there is no such day") from error
    return body.model_dump()


@router.delete("/my-birthday", status_code=204)
def delete_birthday(access: SeesSelf) -> None:
    """Take the consent back. Nothing stays."""
    with access.transaction() as connection:
        connection.execute(
            "DELETE FROM staff_birthdays WHERE person_id = %s", (access.signed_in.person.person_id,)
        )


# ---------- backup of a counter ----------


@router.post("/shops/{shop_id}/counters/{counter_id}/backup", status_code=201)
def post_backup(
    access: Annotated[Access, Depends(Allow("sync.use"))], shop_id: UUID, counter_id: UUID
) -> dict[str, str]:
    """A counter says that it has just written a complete backup. The time is the cloud's, because the clock of a counter can be wrong."""
    with access.transaction() as connection:
        changed = connection.execute(
            "UPDATE counters SET last_backup_at = now() WHERE shop_id = %s AND counter_id = %s",
            (shop_id, counter_id),
        ).rowcount
    if changed != 1:
        raise HTTPException(status_code=404, detail="no such counter")
    return {"counter_id": str(counter_id)}
