"""How the program talks to the database without ever seeing another tenant's data.

Two rules are enforced here:
1. The API must connect with a low-privilege account. PostgreSQL superusers ignore tenant isolation completely,
   so a wrong setting would silently switch it off. connect_as_app refuses such accounts.
2. All work happens inside tenant_transaction, which tells the database whose data may be seen.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

import psycopg

Connection = psycopg.Connection[Any]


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


@contextmanager
def tenant_transaction(
    connection: Connection, tenant_id: UUID, frozen_view: bool = False
) -> Generator[Connection, None, None]:
    """Do some work for one tenant: all of it is saved, or none of it.

    Example:
        with tenant_transaction(connection, tenant_id):
            connection.execute("SELECT name FROM shops")   # only this tenant's shops

    The tenant is set with `true` as the third argument, which means "only until this transaction ends". A
    connection that is used again for another customer can therefore never carry over the previous tenant.

    Args:
        connection: Connection that is not inside another transaction.
        tenant_id: Whose data may be read and written.
        frozen_view: True makes every query see the database as it was at the first one, even if others save
            changes in the meantime. Needed when several queries must agree with each other.
    """
    with connection.transaction():
        if frozen_view:
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        connection.execute("SELECT set_config('app.tenant_id', %s, true)", (str(tenant_id),))
        yield connection
