"""Who works in a pharmacy: invitations, joining, leaving, and the pharmacist's personal profile.

Joining always takes two people. The owner makes an invitation and gets a secret code; the new colleague signs in with
their own login and enters it. So an owner can never add somebody without their knowledge, and never learns anything about
a person who has not accepted.

A pharmacist's registration belongs to the person (table pharmacist_profiles). A new shop sees it as soon as the pharmacist
has joined, and the old shop stops seeing it when the job ends. What the old shop keeps is its own register: name and
number are copied into every shift on duty.
"""

from __future__ import annotations

import base64
import binascii
import dataclasses
import hashlib
import secrets
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from cloud.audit.log import append_entry
from cloud.database.connection import Connection
from cloud.identity.proofs import base64url

INVITATION_LIFETIME = timedelta(days=7)
SECRET_BYTES = 24
ID_BYTES = 16


class LastOwnerError(Exception):
    """The pharmacy would be left without an owner, and then nobody could invite a new one."""


@dataclasses.dataclass(frozen=True)
class Member:
    """An active job as the owner sees it. council_number is only filled in for pharmacists."""

    membership_id: UUID
    person_id: UUID
    name: str
    role: str
    shop_id: UUID | None
    started_at: datetime
    council_number: str | None


def new_code(tenant_id: UUID) -> str:
    """Make a secret invitation code.

    It starts with the pharmacy's ID, because the person who enters it has no job yet and the program must know where to
    look. The other 24 bytes are random; guessing them is not possible.
    """
    return base64url(tenant_id.bytes + secrets.token_bytes(SECRET_BYTES))


def tenant_of_code(code: str) -> UUID | None:
    """Read the pharmacy's ID from an invitation code, or None if the text cannot be a code."""
    try:
        data = base64.b64decode(code + "=" * (-len(code) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        return None
    if len(data) != ID_BYTES + SECRET_BYTES:
        return None
    return UUID(bytes=data[:ID_BYTES])


def hash_code(code: str) -> bytes:
    """Only this hash is stored. Somebody who reads the database cannot use the invitations in it."""
    return hashlib.sha256(code.encode("utf-8")).digest()


def invite(
    connection: Connection, tenant_id: UUID, role: str, shop_id: UUID | None, owner: UUID | None, actor: str
) -> str:
    """Create an invitation and return its code. The code cannot be shown again later.

    Args:
        connection: Connection inside the pharmacy's transaction.
        tenant_id: The pharmacy.
        role: owner, pharmacist, cashier or auditor.
        shop_id: The shop for pharmacists and cashiers; None for owners and auditors.
        owner: Who invites; None when medoRa sets up a new pharmacy.
        actor: How that person appears in the audit log.

    Raises:
        psycopg.errors.IntegrityError: If the role is unknown, or shop and role do not fit together.
    """
    code = new_code(tenant_id)
    connection.execute(
        "INSERT INTO invitations (tenant_id, role, shop_id, code_hash, invited_by, expires_at) "
        "VALUES (%s, %s, %s, %s, %s, now() + %s)",
        (tenant_id, role, shop_id, hash_code(code), owner, INVITATION_LIFETIME),
    )
    shop = None if shop_id is None else str(shop_id)
    append_entry(
        connection, actor, "member.invited", "tenant", str(tenant_id), {"role": role, "shop_id": shop}
    )
    return code


def join(connection: Connection, code: str, actor: str) -> UUID | None:
    """Turn an invitation into a job for the signed-in person.

    Args:
        connection: Connection inside a transaction for the pharmacy named in the code and for this person.
        code: The secret code.
        actor: How the person appears in the audit log.

    Returns:
        The ID of the new job, or None if the code is wrong, used or too old. The three cases look the same on purpose.

    Raises:
        psycopg.errors.UniqueViolation: If the person already has an active job in this shop.
    """
    row = connection.execute("SELECT accept_invitation(%s)", (hash_code(code),)).fetchone()
    if row is None or row[0] is None:
        return None
    append_entry(connection, actor, "member.joined", "membership", str(row[0]), {})
    return UUID(str(row[0]))


def list_members(connection: Connection) -> list[Member]:
    """List everybody who works in the pharmacy now."""
    rows = connection.execute(
        """
        SELECT membership_id, person_id, display_name, role, shop_id, started_at,
               CASE WHEN role = 'pharmacist' THEN council_number END
        FROM memberships
        JOIN people USING (person_id)
        LEFT JOIN pharmacist_profiles USING (person_id)
        WHERE ended_at IS NULL
        ORDER BY started_at, membership_id
        """
    ).fetchall()
    return [Member(*row) for row in rows]


def end_membership(connection: Connection, membership_id: UUID, actor: str) -> bool:
    """End somebody's job. It works from the next request on, because jobs are read again for every request.

    Returns:
        False if there is no such active job in this pharmacy.

    Raises:
        LastOwnerError: If it is the job of the only owner.
    """
    # Locking all owners makes two owners who remove each other at the same moment take turns.
    owners = connection.execute(
        "SELECT membership_id FROM memberships WHERE role = 'owner' AND ended_at IS NULL "
        "ORDER BY membership_id FOR UPDATE"
    ).fetchall()
    if [row[0] for row in owners] == [membership_id]:
        raise LastOwnerError("the last owner cannot be removed")
    row = connection.execute(
        "UPDATE memberships SET ended_at = now() WHERE membership_id = %s AND ended_at IS NULL "
        "RETURNING person_id, shop_id",
        (membership_id,),
    ).fetchone()
    if row is None:
        return False
    person_id, shop_id = row
    # Somebody who no longer works here cannot stay responsible for this shop's controlled drugs.
    connection.execute(
        "UPDATE duty_shifts SET ended_at = now() WHERE person_id = %s AND shop_id = %s AND ended_at IS NULL",
        (person_id, shop_id),
    )
    append_entry(connection, actor, "member.ended", "membership", str(membership_id), {})
    return True


def read_profile(connection: Connection, person_id: UUID) -> dict[str, Any] | None:
    """Return a person's own pharmacist profile, or None. Call it inside person_transaction."""
    row = connection.execute(
        "SELECT council_number, hpr_id FROM pharmacist_profiles WHERE person_id = %s", (person_id,)
    ).fetchone()
    return None if row is None else {"council_number": row[0], "hpr_id": row[1]}


def save_profile(connection: Connection, person_id: UUID, council_number: str, hpr_id: str | None) -> None:
    """Store a person's own pharmacist profile. Call it inside person_transaction.

    Raises:
        psycopg.errors.UniqueViolation: If the number already belongs to another person.
    """
    connection.execute(
        """
        INSERT INTO pharmacist_profiles (person_id, council_number, hpr_id) VALUES (%(person)s, %(council)s, %(hpr)s)
        ON CONFLICT (person_id)
        DO UPDATE SET council_number = excluded.council_number, hpr_id = excluded.hpr_id, updated_at = now()
        """,
        {"person": person_id, "council": council_number, "hpr": hpr_id},
    )
