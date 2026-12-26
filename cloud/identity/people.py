"""Find the person behind a login, and where that person works."""

from __future__ import annotations

import dataclasses
import uuid
from datetime import timedelta
from uuid import UUID

import psycopg

from cloud.database.connection import ActingAs, Connection, apply_settings, person_transaction
from cloud.identity.tokens import VerifiedToken


@dataclasses.dataclass(frozen=True)
class Person:
    """Somebody who signed in."""

    person_id: UUID
    name: str


@dataclasses.dataclass(frozen=True)
class Job:
    """One active job.

    Attributes:
        role: A role from the permission matrix.
        needs_second_factor: True if this role may not be used after a login with only a password.
        tenant_id: The pharmacy business; None for medoRa's own staff.
        membership_id: ID of the job; None for medoRa's own staff.
        shop_id: The only shop this job covers; None for all shops.
    """

    role: str
    needs_second_factor: bool
    tenant_id: UUID | None = None
    membership_id: UUID | None = None
    shop_id: UUID | None = None


def remember_proof(connection: Connection, proof_hash: bytes, keep_for: timedelta) -> bool:
    """Store that a request proof was used.

    Two copies of the same request can arrive at two servers in the same moment. The primary key of the table decides:
    exactly one of the two inserts succeeds.

    Args:
        connection: Connection outside a transaction, so that the row is saved at once.
        proof_hash: Result of check_proof.
        keep_for: Older entries are deleted. Must be longer than a proof is accepted.

    Returns:
        True for the first use, False if the proof was used before.
    """
    connection.execute("DELETE FROM used_proofs WHERE used_at < now() - %s", (keep_for,))
    inserted = connection.execute(
        "INSERT INTO used_proofs (proof_hash) VALUES (%s) ON CONFLICT DO NOTHING", (proof_hash,)
    )
    return inserted.rowcount == 1


def find_person(connection: Connection, token: VerifiedToken) -> Person | None:
    """Look up a login. Call it inside a transaction in which app.login_issuer and app.login_subject are set."""
    row = connection.execute(
        "SELECT person_id FROM person_logins WHERE issuer = %s AND subject = %s",
        (token.issuer, token.subject),
    ).fetchone()
    if row is None:
        return None
    apply_settings(connection, {"app.person_id": str(row[0])})
    name = connection.execute("SELECT display_name FROM people WHERE person_id = %s", (row[0],)).fetchone()
    assert name is not None  # The foreign key guarantees that the person exists.
    return Person(row[0], name[0])


def find_or_add_person(connection: Connection, token: VerifiedToken) -> Person:
    """Return the person behind a login. At the very first login the person is added.

    A new person has no rights at all: they come from a job (membership), and that needs an invitation.
    """
    login = {"app.login_issuer": token.issuer, "app.login_subject": token.subject}
    with person_transaction(connection):
        apply_settings(connection, login)
        person = find_person(connection, token)
    if person is not None:
        return person

    new_person = Person(uuid.uuid4(), token.name)
    try:
        with person_transaction(connection, ActingAs("", new_person.person_id)):
            apply_settings(connection, login)
            connection.execute(
                "INSERT INTO people (person_id, display_name) VALUES (%s, %s)",
                (new_person.person_id, new_person.name),
            )
            connection.execute(
                "INSERT INTO person_logins (issuer, subject, person_id) VALUES (%s, %s, %s)",
                (token.issuer, token.subject, new_person.person_id),
            )
        return new_person
    except psycopg.errors.UniqueViolation:
        # An app sends several requests at once after the first login. Another one was faster; nothing of ours was saved.
        with person_transaction(connection):
            apply_settings(connection, login)
            person = find_person(connection, token)
        if person is None:
            raise
        return person


def pharmacy_jobs(connection: Connection, person_id: UUID) -> list[Job]:
    """List a person's active jobs in pharmacies, oldest first."""
    with person_transaction(connection, ActingAs("", person_id)):
        rows = connection.execute(
            "SELECT role, needs_second_factor, tenant_id, membership_id, shop_id "
            "FROM memberships JOIN roles USING (role) "
            "WHERE person_id = %s AND ended_at IS NULL ORDER BY started_at, membership_id",
            (person_id,),
        ).fetchall()
    return [Job(*row) for row in rows]


def staff_job(connection: Connection, person_id: UUID) -> Job | None:
    """Return a person's active job at medoRa itself, or None."""
    with person_transaction(connection, ActingAs("", person_id)):
        row = connection.execute(
            "SELECT role, needs_second_factor FROM platform_staff JOIN roles USING (role) "
            "WHERE person_id = %s AND ended_at IS NULL",
            (person_id,),
        ).fetchone()
    return None if row is None else Job(*row)
