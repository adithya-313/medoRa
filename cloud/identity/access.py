"""The one place where the API decides who may do what.

Every route except /health names the action it needs:

    @router.get("/shops/{shop_id}/stock")
    def get_stock(access: Annotated[Access, Depends(Allow("stock.read"))], ...): ...

Before the route's own code runs, a request passes these steps. The first failure ends it.

    1. signed_in     token valid? device proof valid? proof never used before?        otherwise 401
    2. choose_job    which job is the person using? medoRa staff only in the admin app otherwise 403
    3. second factor owners and medoRa staff need one                                  otherwise 401
    4. Access.require does the permission matrix allow the action?                     otherwise 403

The route then works inside access.transaction(), which tells the database the same facts, so the database checks the
matrix a second time (migration 0009).

TO ADD A ROUTE: use Allow("...") with an action from the matrix. tests/integration/test_permission_grid.py fails for a
route that names none. TO CHANGE WHAT A ROLE MAY DO: write a migration for the table role_permissions, not code here.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Generator, Mapping
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException, Request

from cloud.database.connection import (
    ActingAs,
    Connection,
    connect_as_app,
    person_transaction,
    tenant_transaction,
)
from cloud.identity.people import (
    Job,
    Person,
    find_or_add_person,
    pharmacy_jobs,
    remember_proof,
    staff_job,
)
from cloud.identity.proofs import ProofError, check_proof
from cloud.identity.rules import Permission, refusal_reason
from cloud.identity.settings import IdentitySettings, RequestLimits
from cloud.identity.support_access import find_open_access, log_expired, log_use
from cloud.identity.tokens import KeySource, TokenError, VerifiedToken, verify_token
from cloud.limits import RateLimiter

MEMBERSHIP_HEADER = "X-Medora-Membership"
CONSENT_HEADER = "X-Medora-Consent"
ADMIN_APP = "admin"


@dataclasses.dataclass(frozen=True)
class IdentityService:
    """What the sign-in check needs while the program runs.

    Attributes:
        database_url: Address with a low-privilege login (see cloud/database/connection.py).
        settings: Expected issuer, audience, lifetimes.
        keys: The identity provider's public keys.
        limits: Sizes and speeds.
        people_limiter: Counts the requests of each person.
    """

    database_url: str
    settings: IdentitySettings
    keys: KeySource
    limits: RequestLimits
    people_limiter: RateLimiter


def sign_in_required(reason: str, error: str = "invalid_token") -> HTTPException:
    """Build the 401 answer. The header tells the app what to do, in the form RFC 9449 and RFC 9470 describe."""
    challenge = f'DPoP error="{error}", algs="ES256"'
    return HTTPException(status_code=401, detail=reason, headers={"WWW-Authenticate": challenge})


@dataclasses.dataclass(frozen=True)
class SignedIn:
    """A person whose token and device proof are valid. Says nothing yet about what the person may do."""

    person: Person
    token: VerifiedToken
    connection: Connection
    service: IdentityService

    @property
    def actor(self) -> str:
        """How this person appears in the audit log: readable, and still unique if two people share a name."""
        return f"{self.person.name} ({self.person.person_id})"


@dataclasses.dataclass(frozen=True)
class Access:
    """A signed-in person using one job. Routes get their database transaction from here.

    Attributes:
        signed_in: The person.
        job: The job in use.
        permissions: The job's role in the permission matrix, by action.
        tenant_id: The pharmacy; for medoRa staff only while a consent is open, otherwise None.
        shop_id: The only visible shop, or None for all shops of the pharmacy.
        consent_id: The approved access request in use, or None.
    """

    signed_in: SignedIn
    job: Job
    permissions: Mapping[str, Permission]
    tenant_id: UUID | None
    shop_id: UUID | None
    consent_id: UUID | None = None

    @property
    def acting_as(self) -> ActingAs:
        """The same facts in the form the database needs."""
        return ActingAs(self.job.role, self.signed_in.person.person_id, self.shop_id, self.consent_id)

    @property
    def tenant(self) -> UUID:
        """The pharmacy of this request.

        Raises:
            HTTPException: 403 if there is none. Only medoRa staff without consent can get here.
        """
        if self.tenant_id is None:
            raise HTTPException(status_code=403, detail="no pharmacy is open for you")
        return self.tenant_id

    def refusal(self, action: str) -> str | None:
        """Return why an action is refused, or None if it is allowed."""
        has_consent = self.consent_id is not None
        return refusal_reason(self.permissions, action, self.signed_in.token.app, has_consent)

    def require(self, action: str) -> None:
        """Stop the request with 403 unless the action is allowed. All permission checks of the API end up here."""
        reason = self.refusal(action)
        if reason is not None:
            raise HTTPException(status_code=403, detail=reason)

    def transaction(self, frozen_view: bool = False) -> AbstractContextManager[Connection]:
        """Open a transaction for this pharmacy, in the name of this person and role."""
        return tenant_transaction(self.signed_in.connection, self.tenant, frozen_view, self.acting_as)

    def transaction_without_tenant(self) -> AbstractContextManager[Connection]:
        """Open a transaction that sees no pharmacy, for totals over all of them."""
        return person_transaction(self.signed_in.connection, self.acting_as)

    def transaction_for_request_to(self, tenant_id: UUID) -> AbstractContextManager[Connection]:
        """Open a transaction in which medoRa staff can leave an access request at a pharmacy.

        The role's own permissions still apply: without consent, staff can write the request but read nothing.
        """
        return tenant_transaction(self.signed_in.connection, tenant_id, acting_as=self.acting_as)


def read_credentials(request: Request) -> tuple[str, str]:
    """Return the access token and the proof from the request's headers.

    Raises:
        HTTPException: 401 if one is missing, sent twice, or the token comes as "Bearer". A bearer token works for
            whoever holds it, which is exactly what medoRa does not accept.
    """
    authorizations = request.headers.getlist("Authorization")
    proofs = request.headers.getlist("DPoP")
    if len(authorizations) != 1 or len(proofs) != 1:
        raise sign_in_required("sign in first: one Authorization and one DPoP header are needed")
    scheme, _, token = authorizations[0].partition(" ")
    if scheme.lower() != "dpop" or not token.isascii() or not token:
        raise sign_in_required("sign in first: the Authorization header must start with DPoP")
    return token, proofs[0]


def check_credentials(request: Request, service: IdentityService) -> tuple[VerifiedToken, bytes]:
    """Check token and proof without the database. Returns the token's content and the proof's hash."""
    access_token, proof = read_credentials(request)
    settings = service.settings
    try:
        token = verify_token(access_token, service.keys, settings)
        proof_hash = check_proof(
            proof,
            request.method,
            settings.public_url + request.url.path,
            access_token,
            token.device_thumbprint,
            datetime.now(UTC),
            settings.proof_max_age,
            settings.proof_max_ahead,
        )
    except TokenError as error:
        raise sign_in_required(str(error)) from error
    except ProofError as error:
        raise sign_in_required(str(error), "invalid_dpop_proof") from error
    return token, proof_hash


@contextmanager
def signed_in_person(request: Request) -> Generator[SignedIn, None, None]:
    """Step 1: find out who is asking. Opens the request's database connection and closes it at the end.

    Token and proof are checked first, so a stranger cannot make the API open database connections.
    """
    service: IdentityService = request.app.state.identity
    token, proof_hash = check_credentials(request, service)
    settings = service.settings
    with connect_as_app(service.database_url) as connection:
        # Twice the accepted period: an entry must never be forgotten while its proof could still be accepted.
        keep_for = 2 * (settings.proof_max_age + settings.proof_max_ahead)
        if not remember_proof(connection, proof_hash, keep_for):
            raise sign_in_required("this request was already sent once", "invalid_dpop_proof")
        person = find_or_add_person(connection, token)
        wait_seconds = service.people_limiter.seconds_to_wait(str(person.person_id))
        if wait_seconds > 0:
            raise HTTPException(429, "too many requests", headers={"Retry-After": str(wait_seconds)})
        yield SignedIn(person, token, connection, service)


def read_id_header(request: Request, name: str) -> UUID | None:
    """Read an ID from a header; None if the header is missing."""
    text = request.headers.get(name)
    if text is None:
        return None
    try:
        return UUID(text)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=f"{name} is not a valid ID") from error


def choose_job(signed_in: SignedIn, wanted: UUID | None) -> Job:
    """Step 2: find the job this request uses.

    The app may say which one, but it can only choose among the person's own active jobs. In v1 a header could name any
    pharmacy at all, and the program believed it.

    Args:
        signed_in: The person.
        wanted: The membership ID the app sent, or None.
    """
    if signed_in.token.app == ADMIN_APP:
        job = staff_job(signed_in.connection, signed_in.person.person_id)
        if job is None:
            raise HTTPException(status_code=403, detail="the admin app is only for medoRa staff")
        return job
    jobs = pharmacy_jobs(signed_in.connection, signed_in.person.person_id)
    if wanted is not None:
        jobs = [job for job in jobs if job.membership_id == wanted]
    if not jobs:
        raise HTTPException(status_code=403, detail="you have no such active job in a pharmacy")
    if len(jobs) > 1:
        raise HTTPException(status_code=400, detail=f"choose one of your jobs with {MEMBERSHIP_HEADER}")
    return jobs[0]


def load_permissions(connection: Connection, role: str) -> dict[str, Permission]:
    """Read one role's row of the permission matrix. Read for every request, so a change works at once."""
    rows = connection.execute(
        "SELECT action, apps, works_offline, needs_consent FROM role_permissions WHERE role = %s", (role,)
    ).fetchall()
    return {action: Permission(frozenset(apps), offline, consent) for action, apps, offline, consent in rows}


def use_consent(request: Request, access: Access, consent_id: UUID) -> Access:
    """Open a shop for medoRa staff if its owner approved it and the time is not over.

    Every use is written into the pharmacy's own audit log, where the owner sees it.
    """
    connection = access.signed_in.connection
    opened = find_open_access(connection, access.acting_as, consent_id)
    if opened is None:
        # Perhaps it has just ended. This is a good moment to note that in the pharmacy's audit log.
        log_expired(connection, access.acting_as, consent_id)
        return access
    with_consent = dataclasses.replace(
        access, tenant_id=opened.tenant_id, shop_id=opened.shop_id, consent_id=consent_id
    )
    with with_consent.transaction():
        log_use(connection, access.signed_in.actor, consent_id, request.method, request.url.path)
    return with_consent


def open_access(request: Request, signed_in: SignedIn) -> Access:
    """Steps 2 and 3: choose the job, check the second factor and load the role's permissions."""
    job = choose_job(signed_in, read_id_header(request, MEMBERSHIP_HEADER))
    if job.needs_second_factor and not signed_in.token.has_second_factor:
        raise sign_in_required(
            "this role needs a second factor; sign in again with a one-time code",
            "insufficient_user_authentication",
        )
    permissions = load_permissions(signed_in.connection, job.role)
    return Access(signed_in, job, permissions, job.tenant_id, job.shop_id)


class Allow:
    """The dependency every protected route uses. Step 4 happens here.

    With several actions, one allowed action is enough to enter; the route must then call access.require with the exact
    one. That is needed where the action depends on the request's content, as in POST /stock-movements.
    """

    def __init__(self, *actions: str) -> None:
        """Remember the actions. A test reads them to compare every route with the matrix."""
        self.actions = actions

    def __call__(self, request: Request) -> Generator[Access, None, None]:
        """Run all steps for one request and hand the result to the route."""
        with signed_in_person(request) as signed_in:
            access = open_access(request, signed_in)
            consent_id = read_id_header(request, CONSENT_HEADER)
            if consent_id is not None and access.tenant_id is None:
                access = use_consent(request, access, consent_id)
            reasons = [access.refusal(action) for action in self.actions]
            if None not in reasons:
                raise HTTPException(status_code=403, detail=reasons[0])
            yield access


def only_signed_in(request: Request) -> Generator[SignedIn, None, None]:
    """The dependency for routes about the person alone, such as GET /me. They need no job and show no pharmacy's data."""
    with signed_in_person(request) as signed_in:
        yield signed_in
