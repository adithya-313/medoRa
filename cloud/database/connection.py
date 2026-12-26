"""How the program talks to the database without ever seeing another tenant's data.

Three rules are enforced here:
1. The API must connect with a low-privilege account. PostgreSQL superusers ignore tenant isolation completely,
   so a wrong setting would silently switch it off. connect_as_app refuses such accounts.
2. All work happens inside tenant_transaction, which tells the database whose data may be seen.
3. It also tells the database who is acting, in which role and for which shop (ActingAs). The database compares that with
   the permission matrix (migration 0009). Without it, the API's account sees and changes nothing.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]


# The word that opens all shops of a tenant. See sees_all_shops() in migration 0009.
ALL_SHOPS = "all"


@dataclasses.dataclass(frozen=True)
class ActingAs:
    """In whose name the database works during one transaction.

    Attributes:
        role: A role from the permission matrix, such as "cashier".
        person_id: The signed-in person; None only in tests and programs without a person.
        shop_id: The only shop that may be seen, or None for all shops of the tenant.
        consent_id: For medoRa staff: the approved access request they are using.
    """

    role: str
    person_id: UUID | None = None
    shop_id: UUID | None = None
    consent_id: UUID | None = None


class UnsafeDatabaseRoleError(Exception):
    """The database account could bypass tenant isolation, so the program must not use it."""


def require_isolated_role(connection: Connection) -> None:
    """Check that tenant isolation applies to this connection's account.

    Raises:
        UnsafeDatabaseRoleError: If the account is a superuser or has the right to bypass Row-Level Security.
    """
    row = connection.execute(
        "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
    ).fetchone()
    if row is None or row[0]:
        raise UnsafeDatabaseRoleError(
            "this database account ignores tenant isolation; connect with a login that only has the role medora_app"
        )


def connect_as_app(database_url: str) -> Connection:
    """Open a connection for the API and make sure tenant isolation applies to it.

    Args:
        database_url: Address with a login that is a member of the role medora_app.

    Returns:
        An open connection. The caller closes it, normally with a `with` block.

    Raises:
        UnsafeDatabaseRoleError: If the account could bypass isolation. The connection is closed first.
        psycopg.OperationalError: If the database cannot be reached.
    """
    # autocommit=True: transactions begin and end only where tenant_transaction says so, never by accident.
    connection = psycopg.connect(database_url, autocommit=True)
    try:
        require_isolated_role(connection)
    except BaseException:
        connection.close()
        raise
    return connection


def setting(value: object | None) -> str:
    """Turn a value into the text of a setting. An empty text means "not set", which allows nothing."""
    return "" if value is None else str(value)


def acting_settings(acting_as: ActingAs | None) -> dict[str, str]:
    """Return the database settings that describe who is acting. The names are explained in migration 0009."""
    if acting_as is None:
        return {"app.role": "", "app.person_id": "", "app.shop_scope": "", "app.consent_id": ""}
    return {
        "app.role": acting_as.role,
        "app.person_id": setting(acting_as.person_id),
        "app.shop_scope": ALL_SHOPS if acting_as.shop_id is None else str(acting_as.shop_id),
        "app.consent_id": setting(acting_as.consent_id),
    }


def apply_settings(connection: Connection, settings: dict[str, str]) -> None:
    """Store settings until the running transaction ends."""
    # The third argument, true, means "only until this transaction ends". All settings travel in one query, because
    # every query costs a trip to the database and back.
    calls = ", ".join(["set_config(%s, %s, true)"] * len(settings))
    values = [text for pair in settings.items() for text in pair]
    connection.execute(f"SELECT {calls}", values)


@contextmanager
def tenant_transaction(
    connection: Connection,
    tenant_id: UUID,
    frozen_view: bool = False,
    acting_as: ActingAs | None = None,
) -> Generator[Connection, None, None]:
    """Do some work for one tenant: all of it is saved, or none of it.

    Example:
        with tenant_transaction(connection, tenant_id, acting_as=ActingAs("owner")):
            connection.execute("SELECT name FROM shops")   # only this tenant's shops

    The tenant is set with `true` as the third argument, which means "only until this transaction ends". A
    connection that is used again for another customer can therefore never carry over the previous tenant.

    Args:
        connection: Connection that is not inside another transaction.
        tenant_id: Whose data may be read and written.
        frozen_view: True makes every query see the database as it was at the first one, even if others save
            changes in the meantime. Needed when several queries must agree with each other.
        acting_as: Who is acting. None is for administrators only: the API's account may then do nothing.
    """
    with connection.transaction():
        if frozen_view:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        apply_settings(connection, {"app.tenant_id": str(tenant_id), **acting_settings(acting_as)})
        yield connection


@contextmanager
def person_transaction(
    connection: Connection, acting_as: ActingAs | None = None
) -> Generator[Connection, None, None]:
    """Do some work that belongs to no pharmacy: reading one's own profile and jobs, or totals over all pharmacies.

    No tenant is set, so no pharmacy's rows are visible, except a person's own jobs and requests.

    Args:
        connection: Connection that is not inside another transaction.
        acting_as: Who is acting; None while the person is still being looked up.
    """
    with connection.transaction():
        apply_settings(connection, {"app.tenant_id": "", **acting_settings(acting_as)})
        yield connection
