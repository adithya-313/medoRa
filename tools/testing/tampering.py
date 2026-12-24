"""Damage an audit log on purpose, the way someone with full access to the database would.

Only for tests and the showcase: they do this inside a transaction that is undone afterwards, and then check that
the verifier notices.
"""

from __future__ import annotations

import random
from uuid import UUID

from cloud.database.connection import Connection

TEXT_COLUMNS = ["actor", "action", "entity_type", "entity_id", "request_id"]
TAMPERING_KINDS = ["edit text", "edit details", "edit time", "delete", "delete the newest", "reorder"]
OWN_ENTRY = "WHERE tenant_id = %s AND sequence = %s"


def tamper(admin: Connection, tenant_id: UUID, kind: str, chain_length: int, chooser: random.Random) -> int:
    """Change one tenant's history in one way at a random place.

    The trigger that forbids changes is switched off first; an attacker with full access could do that as well.

    Args:
        admin: Administrator connection inside a transaction that the caller will undo.
        tenant_id: Whose audit log to damage.
        kind: One of TAMPERING_KINDS.
        chain_length: Number of entries in the log; at least 10.
        chooser: Source of the random choices.

    Returns:
        The first entry that no longer fits. The verifier must name exactly this one.
    """
    if chain_length < 10:
        raise ValueError(f"the chain is too short to be damaged at random: {chain_length} entries")
    admin.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
    position = chooser.randint(1, chain_length)
    if kind == "edit text":
        column = chooser.choice(TEXT_COLUMNS)
        admin.execute(f"UPDATE audit_log SET {column} = {column} || '.' {OWN_ENTRY}", (tenant_id, position))
        return position
    if kind == "edit details":
        # A single extra space: the details still mean the same, but they are not what was written.
        query = f"UPDATE audit_log SET details = regexp_replace(details, '^.', '{{ ') {OWN_ENTRY}"
        admin.execute(query, (tenant_id, position))
        return position
    if kind == "edit time":
        query = f"UPDATE audit_log SET occurred_at = occurred_at + interval '1 microsecond' {OWN_ENTRY}"
        admin.execute(query, (tenant_id, position))
        return position
    if kind == "delete":
        admin.execute(f"DELETE FROM audit_log {OWN_ENTRY}", (tenant_id, position))
        return position
    if kind == "delete the newest":
        # The remaining chain is perfect in itself. Only the separately recorded end shows that some are missing.
        position = chain_length - chooser.randint(0, 5)
        admin.execute("DELETE FROM audit_log WHERE tenant_id = %s AND sequence >= %s", (tenant_id, position))
        return position
    if kind == "reorder":
        return swap_two_entries(admin, tenant_id, position, chain_length, chooser)
    raise ValueError(f"unknown kind of tampering: {kind!r}")


def swap_two_entries(
    admin: Connection, tenant_id: UUID, first: int, chain_length: int, chooser: random.Random
) -> int:
    """Exchange the numbers of two entries and return the smaller one, where the chain breaks first."""
    second = chooser.choice([number for number in range(1, chain_length + 1) if number != first])
    # Two entries cannot have the same number even for a moment, so one of them is parked beyond the end.
    parking_place = chain_length + 1
    for old_number, new_number in ((first, parking_place), (second, first), (parking_place, second)):
        admin.execute(f"UPDATE audit_log SET sequence = %s {OWN_ENTRY}", (new_number, tenant_id, old_number))
    return min(first, second)
