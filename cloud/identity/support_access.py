"""Support access: medoRa staff see one shop's details only while its owner allows it.

The life of a request:

    staff asks (reason, minutes) -> owner approves in the owner app -> staff works -> it ends by itself
                                 -> owner refuses                               -> or the owner ends it earlier

Nothing has to run for the access to end. Every request compares expires_at with the database's clock, so the access is
gone at that second, even if every other part of medoRa stands still. Only the note about it in the audit log is written
later: at the next attempt to use it, or when the owner opens the list.

Every step is an entry in the pharmacy's audit log, in the same transaction as the step itself.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime
from typing import Any
from uuid import UUID

from cloud.audit.log import append_entry
from cloud.database.connection import ActingAs, Connection, person_transaction, tenant_transaction
from cloud.request_logging import current_request_id

ENTITY = "access_request"
REQUEST_COLUMNS = "request_id, shop_id, requester_name, reason, minutes, requested_at, decision, decided_at, expires_at, revoked_at"


@dataclasses.dataclass(frozen=True)
class OpenAccess:
    """A shop that is open for a member of staff right now."""

    tenant_id: UUID
    shop_id: UUID


@dataclasses.dataclass(frozen=True)
class AccessRequest:
    """A request as the owner sees it."""

    request_id: UUID
    shop_id: UUID
    requester_name: str
    reason: str
    minutes: int
    requested_at: datetime
    decision: str | None
    decided_at: datetime | None
    expires_at: datetime | None
    revoked_at: datetime | None


def tenant_of_own_request(connection: Connection, acting_as: ActingAs, request_id: UUID) -> OpenAccess | None:
    """Find which shop one of the person's own requests is about. Other people's requests are invisible."""
    with person_transaction(connection, acting_as):
        row = connection.execute(
            "SELECT tenant_id, shop_id FROM access_requests WHERE request_id = %s", (request_id,)
        ).fetchone()
    return None if row is None else OpenAccess(*row)


def find_open_access(connection: Connection, acting_as: ActingAs, request_id: UUID) -> OpenAccess | None:
    """Return the shop that this request opens at this moment, or None.

    The question "is it still open?" is answered by has_active_consent() in the database, the same function the
    isolation rules use. There is no second version of this rule in Python.
    """
    target = tenant_of_own_request(connection, acting_as, request_id)
    if target is None:
        return None
    with_consent = dataclasses.replace(acting_as, shop_id=target.shop_id, consent_id=request_id)
    with tenant_transaction(connection, target.tenant_id, acting_as=with_consent):
        row = connection.execute("SELECT has_active_consent()").fetchone()
    return target if row is not None and row[0] else None


def log_use(connection: Connection, actor: str, request_id: UUID, method: str, path: str) -> None:
    """Write into the pharmacy's audit log that staff opened something. Call it inside the pharmacy's transaction."""
    append_entry(
        connection, actor, "support.opened", ENTITY, str(request_id), {"method": method, "path": path}
    )


def log_expired_here(connection: Connection) -> int:
    """Note all accesses of this pharmacy that ended by themselves. Call it inside the pharmacy's transaction."""
    row = connection.execute("SELECT log_expired_access(%s)", (current_request_id.get() or "",)).fetchone()
    assert row is not None  # Calling a function always returns one row.
    return int(row[0])


def log_expired(connection: Connection, acting_as: ActingAs, request_id: UUID) -> None:
    """After a refused attempt: if the request ended by itself, note that in the pharmacy's audit log."""
    target = tenant_of_own_request(connection, acting_as, request_id)
    if target is not None:
        with tenant_transaction(connection, target.tenant_id, acting_as=acting_as):
            log_expired_here(connection)


def request_access(
    connection: Connection,
    tenant_id: UUID,
    shop_id: UUID,
    staff: tuple[UUID, str],
    actor: str,
    reason: str,
    minutes: int,
) -> UUID:
    """Ask an owner for access to one shop. Call it inside a transaction for that pharmacy.

    Args:
        connection: Connection inside the transaction.
        tenant_id: The pharmacy.
        shop_id: The shop.
        staff: ID and name of the person who asks.
        actor: How that person appears in the audit log.
        reason: Shown to the owner.
        minutes: How long the access shall last after approval, 1 to 240.

    Returns:
        The ID of the request.

    Raises:
        psycopg.errors.ForeignKeyViolation: If there is no such shop in this pharmacy.
    """
    row = connection.execute(
        "INSERT INTO access_requests (tenant_id, shop_id, requested_by, requester_name, reason, minutes) "
        "VALUES (%s, %s, %s, %s, %s, %s) RETURNING request_id",
        (tenant_id, shop_id, *staff, reason, minutes),
    ).fetchone()
    assert row is not None  # A successful INSERT returns its row.
    details = {"shop_id": str(shop_id), "reason": reason, "minutes": minutes}
    append_entry(connection, actor, "support.requested", ENTITY, str(row[0]), details)
    return UUID(str(row[0]))


def list_requests(connection: Connection) -> list[AccessRequest]:
    """List the pharmacy's requests for its owner, newest first, and note accesses that ended meanwhile."""
    log_expired_here(connection)
    rows = connection.execute(
        f"SELECT {REQUEST_COLUMNS} FROM access_requests ORDER BY requested_at DESC LIMIT 100"
    ).fetchall()
    return [AccessRequest(*row) for row in rows]


def decide(
    connection: Connection, request_id: UUID, owner: UUID, actor: str, is_approved: bool
) -> dict[str, Any] | None:
    """Approve or refuse an open request.

    "decision IS NULL" in the UPDATE makes two owners who press the button at the same moment safe: the second one changes
    nothing and gets None.

    Returns:
        The decision with its end, or None if there is no such open request.
    """
    decision = "approved" if is_approved else "refused"
    row = connection.execute(
        """
        UPDATE access_requests
        SET decision = %(decision)s, decided_by = %(owner)s, decided_at = now(),
            expires_at = CASE WHEN %(approved)s THEN now() + minutes * interval '1 minute' END
        WHERE request_id = %(request)s AND decision IS NULL
        RETURNING expires_at
        """,
        {"decision": decision, "owner": owner, "approved": is_approved, "request": request_id},
    ).fetchone()
    if row is None:
        return None
    expires_at = None if row[0] is None else row[0].isoformat()
    append_entry(
        connection, actor, f"support.{decision}", ENTITY, str(request_id), {"expires_at": expires_at}
    )
    return {"request_id": request_id, "decision": decision, "expires_at": expires_at}


def revoke(connection: Connection, request_id: UUID, actor: str) -> bool:
    """End an access before its time. Returns False if it is not open (any more)."""
    changed = connection.execute(
        "UPDATE access_requests SET revoked_at = now() "
        "WHERE request_id = %s AND decision = 'approved' AND revoked_at IS NULL AND now() < expires_at",
        (request_id,),
    )
    if changed.rowcount == 0:
        return False
    append_entry(connection, actor, "support.revoked", ENTITY, str(request_id), {})
    return True
