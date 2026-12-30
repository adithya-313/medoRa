"""Routes for counters that work without internet: send events, fetch changes, clear up."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field

from cloud.api.billing_routes import StrictModel, Text
from cloud.identity.access import Access, Allow
from cloud.sync.changes import changes_since
from cloud.sync.events import Event, EventConflictError, MissingEventError, Receiver, register_counter
from cloud.sync.tasks import TaskError, open_tasks, solve_task

# One request holds at most this many events. A counter with more sends them one request after the other.
MAX_EVENTS = 100
# A bill with 500 lines, the most that a counter allows, has about 300 KB.
MAX_CONTENT = 600_000
router = APIRouter()
UseSync = Annotated[Access, Depends(Allow("sync.use"))]


class CounterRequest(StrictModel):
    """A new counter."""

    counter_id: UUID
    letter: Annotated[str, Field(pattern="^[ABD-Z]$")]


class EventRequest(StrictModel):
    """One event. See cloud/sync/events.py."""

    counter_id: UUID
    sequence: Annotated[int, Field(ge=1)]
    event_id: UUID
    kind: Annotated[str, Field(max_length=40)]
    hlc: Annotated[str, Field(max_length=40)]
    content: Annotated[str, Field(max_length=MAX_CONTENT)]


class EventsRequest(StrictModel):
    """Events of one or more counters, in the order of their numbers."""

    events: Annotated[list[EventRequest], Field(min_length=1, max_length=MAX_EVENTS)]


class SolutionRequest(StrictModel):
    """How a task was solved."""

    solution: Text
    counted_units: Annotated[int, Field(ge=0, le=1_000_000)] | None = None


@router.post("/shops/{shop_id}/counters", status_code=201)
def post_counter(access: UseSync, shop_id: UUID, body: CounterRequest) -> dict[str, Any]:
    """Register a counter. Safe to repeat."""
    try:
        with access.transaction() as connection:
            register_counter(connection, access.tenant, shop_id, body.counter_id, body.letter)
    except psycopg.errors.UniqueViolation as error:
        taken = {
            "code": "letter_taken",
            "message": f"another counter of this shop has the letter {body.letter}",
        }
        raise HTTPException(status_code=409, detail=taken) from error
    except psycopg.errors.ForeignKeyViolation as error:
        raise HTTPException(status_code=404, detail="no such shop") from error
    return {"counter_id": body.counter_id, "letter": body.letter}


@router.post("/shops/{shop_id}/sync/events")
def post_events(access: UseSync, request: Request, shop_id: UUID, body: EventsRequest) -> dict[str, Any]:
    """Take events. Every event is answered; `last` is the last number of every counter afterwards."""
    receiver = Receiver(
        connection=access.signed_in.connection,
        tenant_id=access.tenant,
        shop_id=shop_id,
        sender=access.acting_as,
        keys=request.app.state.offline_keys,
        issuer=request.app.state.identity.settings.public_url,
        now=datetime.now(UTC),
    )
    try:
        outcomes = receiver.receive([Event(**event.model_dump()) for event in body.events])
    except MissingEventError as error:
        missing = {
            "code": "missing_event",
            "message": str(error),
            "counter_id": str(error.counter_id),
            "expected": error.expected,
        }
        raise HTTPException(status_code=409, detail=missing) from error
    except EventConflictError as error:
        raise HTTPException(
            status_code=409, detail={"code": "event_conflict", "message": str(error)}
        ) from error
    except LookupError as error:
        raise HTTPException(
            status_code=404, detail={"code": "unknown_counter", "message": str(error)}
        ) from error
    except psycopg.OperationalError as error:
        # A deadlock or a lost connection. The counter keeps everything and tries again.
        later = {"code": "try_again", "message": "the database is busy"}
        raise HTTPException(status_code=503, detail=later, headers={"Retry-After": "2"}) from error
    last = {str(event.counter_id): event.sequence for event in body.events}
    return {"outcomes": outcomes, "last": last}


@router.get("/shops/{shop_id}/sync/changes")
def get_changes(
    access: UseSync,
    shop_id: UUID,
    counter_id: UUID,
    cursor: Annotated[int | None, Query(ge=0)] = None,
) -> dict[str, Any]:
    """Say what has changed since the last question. The question itself shows the owner that this counter is connected."""
    with access.transaction() as connection:
        # Asked every 15 seconds by every counter. One written row per minute is exact enough and spares the database the others.
        connection.execute(
            "UPDATE counters SET last_seen_at = now() WHERE counter_id = %s AND shop_id = %s AND last_seen_at < now() - interval '1 minute'",
            (counter_id, shop_id),
        )
    with access.transaction(frozen_view=True) as connection:
        try:
            return changes_since(connection, shop_id, counter_id, cursor, datetime.now(UTC))
        except LookupError as error:
            raise HTTPException(status_code=404, detail="no such shop") from error


@router.get("/shops/{shop_id}/tasks")
def get_tasks(access: Annotated[Access, Depends(Allow("task.read"))], shop_id: UUID) -> list[dict[str, Any]]:
    """What the pharmacist has to clear up."""
    with access.transaction() as connection:
        return open_tasks(connection, shop_id)


@router.post("/shops/{shop_id}/tasks/{task_id}/solution", status_code=201)
def post_solution(
    access: Annotated[Access, Depends(Allow("task.solve"))],
    shop_id: UUID,
    task_id: int,
    body: SolutionRequest,
) -> dict[str, Any]:
    """Say how a task was solved. A count corrects the stock."""
    try:
        with access.transaction() as connection:
            left = solve_task(
                connection,
                access.tenant,
                shop_id,
                task_id,
                body.solution,
                access.signed_in.actor,
                body.counted_units,
            )
    except TaskError as error:
        raise HTTPException(status_code=409, detail={"code": "task", "message": str(error)}) from error
    return {"task_id": task_id, "units_in_stock": left}
