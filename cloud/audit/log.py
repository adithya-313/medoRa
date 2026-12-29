"""Write, read and check the audit log in the database. The fingerprint maths is in chain.py.

Every function expects to be called inside tenant_transaction, which decides whose history is used.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Generator, Mapping, Sequence
from typing import Any
from uuid import UUID

from cloud.audit.chain import GENESIS_HASH, AuditEntry, ChainHead, ChainReport, verify_chain
from cloud.database.connection import Connection
from cloud.request_logging import current_request_id

# In the same order as the attributes of AuditEntry.
ENTRY_COLUMNS = (
    "tenant_id, sequence, occurred_at, actor, action, entity_type, entity_id, details, request_id, "
    "previous_hash, entry_hash"
)
# Isolation adds this condition for the API by itself. It is written out as well because administrators are not
# isolated, and a chain check that mixed the entries of several tenants would report tampering that never happened.
OWN_ROWS = "WHERE tenant_id = (SELECT current_tenant_id())"
MAX_PAGE_SIZE = 200
ROWS_PER_FETCH = 5_000


@dataclasses.dataclass(frozen=True)
class AuditFilter:
    """Which entries to show. An empty (None) attribute does not filter."""

    actor: str | None = None
    action: str | None = None
    entity_type: str | None = None
    entity_id: str | None = None


@dataclasses.dataclass(frozen=True)
class NewEntry:
    """One entry to be added.

    Attributes:
        actor: Who did it.
        action: What was done, such as "stock.sold".
        entity_type: Kind of thing it was done to.
        entity_id: ID of that thing.
        details: Anything else worth keeping; must be possible to write as JSON.
    """

    actor: str
    action: str
    entity_type: str
    entity_id: str
    details: Mapping[str, Any]


def append_entry(
    connection: Connection,
    actor: str,
    action: str,
    entity_type: str,
    entity_id: str,
    details: Mapping[str, Any],
) -> None:
    """Add one entry to the tenant's audit log. The arguments are explained at NewEntry.

    Call it in the same transaction as the change it describes. Then either both are saved or neither, and there
    can be no change without a trace.
    """
    append_entries(connection, [NewEntry(actor, action, entity_type, entity_id, details)])


def append_entries(connection: Connection, entries: Sequence[NewEntry]) -> None:
    """Add several entries with one statement, in the given order.

    From the first entry until the end of the transaction, everybody else in this pharmacy who wants to write an entry waits. With one
    statement for all of them, this time does not grow with every trip to the database.
    """
    connection.execute(
        # unnest() turns six lists into rows: the first of every list, then the second, and so on. For every row, the function adds one entry.
        "SELECT append_audit_entry(actor, action, entity_type, entity_id, details, %s) "
        "FROM unnest(%s::text[], %s::text[], %s::text[], %s::text[], %s::text[]) "
        "AS entry (actor, action, entity_type, entity_id, details)",
        (
            current_request_id.get() or "",
            [entry.actor for entry in entries],
            [entry.action for entry in entries],
            [entry.entity_type for entry in entries],
            [entry.entity_id for entry in entries],
            # sort_keys gives the same text for the same content, whatever order the caller used.
            [json.dumps(entry.details, sort_keys=True, ensure_ascii=False) for entry in entries],
        ),
    )


def read_page(
    connection: Connection, wanted: AuditFilter, before_sequence: int | None = None, limit: int = 50
) -> list[AuditEntry]:
    """Read one page of the audit log, newest entries first.

    Pages continue from the last entry already shown ("before entry 951"), not from a page number. With page
    numbers, entries added in the meantime would push old ones to the next page and show them twice.

    Args:
        connection: Connection inside tenant_transaction.
        wanted: Which entries to show.
        before_sequence: Only entries older than this one. None starts at the newest.
        limit: Entries per page, 1 to 200.

    Raises:
        ValueError: If the limit is out of range.
    """
    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise ValueError(f"limit must be between 1 and {MAX_PAGE_SIZE}")
    rows = connection.execute(
        f"""
        SELECT {ENTRY_COLUMNS} FROM audit_log {OWN_ROWS}
          AND (%(before)s::bigint IS NULL OR sequence < %(before)s)
          AND (%(actor)s::text IS NULL OR actor = %(actor)s)
          AND (%(action)s::text IS NULL OR action = %(action)s)
          AND (%(entity_type)s::text IS NULL OR entity_type = %(entity_type)s)
          AND (%(entity_id)s::text IS NULL OR entity_id = %(entity_id)s)
        ORDER BY sequence DESC
        LIMIT %(limit)s
        """,
        {**dataclasses.asdict(wanted), "before": before_sequence, "limit": limit},
    ).fetchall()
    return [AuditEntry(*row) for row in rows]


def read_whole_chain(connection: Connection) -> Generator[AuditEntry, None, None]:
    """Read the tenant's complete history from the first entry on, a few thousand rows at a time."""
    with connection.cursor(name="audit_chain") as cursor:
        cursor.itersize = ROWS_PER_FETCH
        for row in cursor.execute(f"SELECT {ENTRY_COLUMNS} FROM audit_log {OWN_ROWS} ORDER BY sequence"):
            yield AuditEntry(*row)


def read_head(connection: Connection) -> ChainHead:
    """Read the recorded end of the tenant's chain. A tenant without entries has number 0 and zeros."""
    row = connection.execute(f"SELECT sequence, entry_hash FROM audit_chain_heads {OWN_ROWS}").fetchone()
    if row is None:
        return ChainHead(0, GENESIS_HASH)
    return ChainHead(*row)


def verify_tenant_chain(
    connection: Connection, tenant_id: UUID, checkpoints: Mapping[int, bytes] | None = None
) -> ChainReport:
    """Check a tenant's complete audit log and report the first entry that was tampered with.

    The entries and the recorded end are two separate queries. If a till added an entry between them, the end
    would not match and honest work would look like tampering. Therefore the transaction must be opened with
    frozen_view=True, which shows both queries the database as it was at one single moment.

    Args:
        connection: Connection inside tenant_transaction(..., frozen_view=True) for the same tenant.
        tenant_id: The tenant whose chain is checked.
        checkpoints: Optional fingerprints kept outside the database, by entry number.

    Raises:
        RuntimeError: If the transaction was not opened with frozen_view=True.
    """
    row = connection.execute("SELECT current_setting('transaction_isolation')").fetchone()
    if row is None or row[0] != "repeatable read":
        raise RuntimeError("open the transaction with frozen_view=True to verify a chain")
    return verify_chain(tenant_id, read_whole_chain(connection), read_head(connection), checkpoints)
