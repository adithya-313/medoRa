"""Set up what cannot be done through the API: the first owner of a new pharmacy, and medoRa's own staff.

    python -m cloud.identity.provision pharmacy <database address> "<pharmacy>" "<shop>"
    python -m cloud.identity.provision staff    <database address> <person ID> <role>
    python -m cloud.identity.provision end-staff <database address> <person ID>

Needs an administrator's database account. "pharmacy" prints a code; the first owner signs in and enters it. "staff" needs a
person who has signed in once; GET /me shows them their ID. Roles: government_viewer, sentinel_admin, sentinel_support.
"""

from __future__ import annotations

import sys
from uuid import UUID

import psycopg

from cloud.database.connection import Connection, tenant_transaction
from cloud.identity.members import invite

ACTOR = "medoRa (setup)"


def add_pharmacy(connection: Connection, name: str, shop_name: str) -> tuple[UUID, UUID, str]:
    """Create a pharmacy with its first shop. Returns tenant ID, shop ID and the first owner's invitation code."""
    with connection.transaction():
        tenant = connection.execute(
            "INSERT INTO tenants (name) VALUES (%s) RETURNING tenant_id", (name,)
        ).fetchone()
        assert tenant is not None  # A successful INSERT returns its row.
        shop = connection.execute(
            "INSERT INTO shops (tenant_id, name) VALUES (%s, %s) RETURNING shop_id", (tenant[0], shop_name)
        ).fetchone()
        assert shop is not None
        with tenant_transaction(connection, tenant[0]):
            code = invite(connection, tenant[0], "owner", None, None, ACTOR)
    return tenant[0], shop[0], code


def set_staff_role(connection: Connection, person_id: UUID, role: str) -> None:
    """Give a person a role at medoRa itself, or change it."""
    connection.execute(
        "INSERT INTO platform_staff (person_id, role) VALUES (%s, %s) "
        "ON CONFLICT (person_id) DO UPDATE SET role = excluded.role, started_at = now(), ended_at = NULL",
        (person_id, role),
    )


def end_staff_role(connection: Connection, person_id: UUID) -> bool:
    """Take a person's role at medoRa away. Returns False if there was none."""
    changed = connection.execute(
        "UPDATE platform_staff SET ended_at = now() WHERE person_id = %s AND ended_at IS NULL", (person_id,)
    )
    return changed.rowcount == 1


def main(arguments: list[str]) -> int:
    """Run one command. Returns 0, 1 if nothing was changed, or 2 for a wrong command line."""
    match arguments:
        case ["pharmacy", database_url, name, shop_name]:
            with psycopg.connect(database_url, autocommit=True) as connection:
                tenant_id, shop_id, code = add_pharmacy(connection, name, shop_name)
            print(f"pharmacy {tenant_id}\nshop {shop_id}\ncode for the first owner, valid 7 days: {code}")
        case ["staff", database_url, person_id, role]:
            with psycopg.connect(database_url, autocommit=True) as connection:
                set_staff_role(connection, UUID(person_id), role)
        case ["end-staff", database_url, person_id]:
            with psycopg.connect(database_url, autocommit=True) as connection:
                return 0 if end_staff_role(connection, UUID(person_id)) else 1
        case _:
            print(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
