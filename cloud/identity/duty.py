"""Which pharmacist is responsible in a shop right now.

The law makes one registered pharmacist responsible for the sale of controlled drugs. In every shop, at most one is on duty
at a time. The link between a sale and that pharmacist is made by the database itself (migration 0008), by the time of the
sale, so no program can name the wrong person.
"""

from __future__ import annotations

import dataclasses
from datetime import datetime
from uuid import UUID

from cloud.audit.log import append_entry
from cloud.database.connection import Connection


class NoProfileError(Exception):
    """The person has not entered a council number, so the shop's register would be incomplete."""


@dataclasses.dataclass(frozen=True)
class Shift:
    """One time on duty. ends_at is the latest possible end; an open shift can end earlier."""

    shift_id: UUID
    person_id: UUID
    pharmacist_name: str
    council_number: str
    started_at: datetime
    ends_at: datetime


def current_shift(connection: Connection, shop_id: UUID) -> Shift | None:
    """Return who is on duty in a shop now, or None."""
    row = connection.execute(
        "SELECT shift_id, person_id, pharmacist_name, council_number, started_at, "
        "duty_shift_end(started_at, ended_at) FROM duty_shifts "
        "WHERE shop_id = %s AND started_at <= now() AND now() < duty_shift_end(started_at, ended_at) "
        "ORDER BY started_at DESC LIMIT 1",
        (shop_id,),
    ).fetchone()
    return None if row is None else Shift(*row)


def end_open_shift(connection: Connection, shop_id: UUID, actor: str, only_of: UUID | None = None) -> bool:
    """End the open shift of a shop, if there is one. With only_of, only if it is this person's shift."""
    row = connection.execute(
        "UPDATE duty_shifts SET ended_at = now() WHERE shop_id = %s AND ended_at IS NULL "
        "AND (%s::uuid IS NULL OR person_id = %s) RETURNING shift_id",
        (shop_id, only_of, only_of),
    ).fetchone()
    if row is None:
        return False
    append_entry(connection, actor, "duty.ended", "duty_shift", str(row[0]), {"shop_id": str(shop_id)})
    return True


def go_on_duty(connection: Connection, tenant_id: UUID, shop_id: UUID, person_id: UUID, actor: str) -> Shift:
    """Put a pharmacist on duty. A colleague who is still on duty is relieved in the same step.

    Raises:
        NoProfileError: If the person has no pharmacist profile.
        psycopg.errors.UniqueViolation: If a colleague goes on duty at the very same moment.
    """
    profile = connection.execute(
        "SELECT display_name, council_number FROM pharmacist_profiles JOIN people USING (person_id) "
        "WHERE person_id = %s",
        (person_id,),
    ).fetchone()
    if profile is None:
        raise NoProfileError("enter your council number in your profile first")
    end_open_shift(connection, shop_id, actor)
    connection.execute(
        "INSERT INTO duty_shifts (tenant_id, shop_id, person_id, pharmacist_name, council_number) "
        "VALUES (%s, %s, %s, %s, %s)",
        (tenant_id, shop_id, person_id, *profile),
    )
    shift = current_shift(connection, shop_id)
    assert shift is not None  # It was started one line above, in this transaction.
    details = {"shop_id": str(shop_id), "council_number": shift.council_number}
    append_entry(connection, actor, "duty.started", "duty_shift", str(shift.shift_id), details)
    return shift
