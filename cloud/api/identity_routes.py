"""Routes about people: who am I, who works here, who is on duty, and the offline pass."""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from cloud.audit.log import append_entry
from cloud.database.connection import ActingAs, person_transaction, tenant_transaction
from cloud.identity import duty, members
from cloud.identity.access import Access, Allow, SignedIn, only_signed_in
from cloud.identity.offline_pass import OfflineKeys, sign_pass
from cloud.identity.people import pharmacy_jobs

router = APIRouter()

# Ordinary text. Control characters (codes 0 to 31) are refused: PostgreSQL cannot store the first one, and the others
# could hide something in a list the owner reads.
Text = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$"),
]
Me = Annotated[SignedIn, Depends(only_signed_in)]


class StrictBody(BaseModel):
    """A request body in which an unknown (for example misspelt) field is an error."""

    model_config = ConfigDict(extra="forbid")


class ProfileBody(StrictBody):
    """A pharmacist's registration. hpr_id is the Healthcare Professionals Registry ID, if there is one."""

    council_number: Text
    hpr_id: Text | None = None


class InvitationBody(StrictBody):
    """The job that is offered. shop_id is needed for pharmacists and cashiers and must be empty for the others."""

    role: Text
    shop_id: UUID | None = None


class CodeBody(StrictBody):
    """The secret code from an invitation."""

    code: Text


def refused_by_database(error: psycopg.Error) -> HTTPException:
    """Turn a broken database rule into a 422 that names the rule but no values."""
    return HTTPException(422, f"refused by the database: {error.diag.constraint_name or 'invalid value'}")


@router.get("/me")
def get_me(me: Me) -> dict[str, Any]:
    """Show the signed-in person, their pharmacist profile and their jobs. Works without any job."""
    person_id = me.person.person_id
    jobs = pharmacy_jobs(me.connection, person_id)
    with person_transaction(me.connection, ActingAs("", person_id)):
        profile = members.read_profile(me.connection, person_id)
    return {
        "person_id": person_id,
        "name": me.person.name,
        "pharmacist_profile": profile,
        "jobs": [
            {"membership_id": job.membership_id, "role": job.role, "shop_id": job.shop_id} for job in jobs
        ],
    }


@router.put("/me/pharmacist-profile")
def put_profile(me: Me, body: ProfileBody) -> dict[str, Any]:
    """Save one's own registration. It stays with the person when the job changes."""
    person_id = me.person.person_id
    try:
        with person_transaction(me.connection, ActingAs("", person_id)):
            members.save_profile(me.connection, person_id, body.council_number, body.hpr_id)
    except psycopg.errors.UniqueViolation as error:
        raise HTTPException(409, "this number is already registered to somebody else") from error
    return body.model_dump()


@router.post("/invitations/acceptance", status_code=201)
def accept(me: Me, body: CodeBody) -> dict[str, Any]:
    """Join a pharmacy with an invitation code."""
    tenant_id = members.tenant_of_code(body.code)
    wrong_code = HTTPException(404, "this code is wrong, used or too old")
    if tenant_id is None:
        raise wrong_code
    try:
        with tenant_transaction(me.connection, tenant_id, acting_as=ActingAs("", me.person.person_id)):
            membership_id = members.join(me.connection, body.code, me.actor)
    except psycopg.errors.UniqueViolation as error:
        raise HTTPException(409, "you already have a job in this shop") from error
    if membership_id is None:
        raise wrong_code
    return {"membership_id": membership_id}


@router.post("/invitations", status_code=201)
def post_invitation(
    access: Annotated[Access, Depends(Allow("member.manage"))], body: InvitationBody
) -> dict[str, str]:
    """Invite somebody. The code in the answer is shown only this once."""
    person, actor = access.signed_in.person, access.signed_in.actor
    try:
        with access.transaction() as connection:
            code = members.invite(connection, access.tenant, body.role, body.shop_id, person.person_id, actor)
    except psycopg.IntegrityError as error:
        raise refused_by_database(error) from error
    return {"code": code}


@router.get("/members")
def get_members(access: Annotated[Access, Depends(Allow("member.read"))]) -> list[dict[str, Any]]:
    """List everybody who works in the pharmacy."""
    with access.transaction() as connection:
        found = members.list_members(connection)
    return [dataclasses.asdict(member) for member in found]


@router.delete("/members/{membership_id}")
def delete_member(
    access: Annotated[Access, Depends(Allow("member.manage"))], membership_id: UUID
) -> dict[str, str]:
    """End somebody's job in this pharmacy."""
    try:
        with access.transaction() as connection:
            was_ended = members.end_membership(connection, membership_id, access.signed_in.actor)
    except members.LastOwnerError as error:
        raise HTTPException(409, str(error)) from error
    if not was_ended:
        raise HTTPException(404, "no such active job")
    return {"status": "ended"}


@router.get("/shops/{shop_id}/duty")
def get_duty(access: Annotated[Access, Depends(Allow("duty.read"))], shop_id: UUID) -> dict[str, Any]:
    """Show who is on duty. A foreign or unknown shop looks like one without a pharmacist."""
    with access.transaction() as connection:
        shift = duty.current_shift(connection, shop_id)
    return {"on_duty": None if shift is None else dataclasses.asdict(shift)}


@router.post("/shops/{shop_id}/duty", status_code=201)
def post_duty(access: Annotated[Access, Depends(Allow("duty.take"))], shop_id: UUID) -> dict[str, Any]:
    """Go on duty in one's own shop."""
    if access.shop_id != shop_id:
        raise HTTPException(404, "you do not work in this shop")
    try:
        with access.transaction() as connection:
            shift = duty.go_on_duty(
                connection, access.tenant, shop_id, access.signed_in.person.person_id, access.signed_in.actor
            )
    except duty.NoProfileError as error:
        raise HTTPException(409, str(error)) from error
    except psycopg.errors.UniqueViolation as error:
        raise HTTPException(409, "a colleague went on duty at the same moment") from error
    return dataclasses.asdict(shift)


@router.delete("/shops/{shop_id}/duty")
def delete_duty(access: Annotated[Access, Depends(Allow("duty.take"))], shop_id: UUID) -> dict[str, str]:
    """Go off duty. Only one's own shift can be ended this way."""
    signed_in = access.signed_in
    with access.transaction() as connection:
        was_ended = duty.end_open_shift(connection, shop_id, signed_in.actor, signed_in.person.person_id)
    if not was_ended:
        raise HTTPException(404, "you are not on duty in this shop")
    return {"status": "ended"}


@router.post("/offline-passes", status_code=201)
def post_offline_pass(
    access: Annotated[Access, Depends(Allow("offline_pass.issue"))], request: Request
) -> dict[str, Any]:
    """Issue an offline pass for this device, together with the public keys to check it."""
    keys: OfflineKeys = request.app.state.offline_keys
    signed_in = access.signed_in
    with access.transaction() as connection:
        # An owner works in all shops, so there is no single pharmacist to name.
        shift = None if access.shop_id is None else duty.current_shift(connection, access.shop_id)
        append_entry(
            connection,
            signed_in.actor,
            "offline_pass.issued",
            "membership",
            str(access.job.membership_id),
            {},
        )
    on_duty = None
    if shift is not None:
        on_duty = {
            "person_id": str(shift.person_id),
            "name": shift.pharmacist_name,
            "council_number": shift.council_number,
            "until": int(shift.ends_at.timestamp()),
        }
    claims = {
        "sub": str(signed_in.person.person_id),
        "name": signed_in.person.name,
        "tenant_id": str(access.tenant),
        "shop_id": None if access.shop_id is None else str(access.shop_id),
        "membership_id": str(access.job.membership_id),
        "role": access.job.role,
        "actions": sorted(action for action, cell in access.permissions.items() if cell.works_offline),
        "on_duty": on_duty,
        "cnf": {"jkt": signed_in.token.device_thumbprint},
    }
    settings = signed_in.service.settings
    signed = sign_pass(keys, settings.public_url, claims, datetime.now(UTC), settings.offline_pass_lifetime)
    return {"offline_pass": signed, "keys": keys.published()}
