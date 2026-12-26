"""The audit chain: how medoRa notices that somebody changed its history.

A hash is a fingerprint of some data: 32 bytes that are completely different if even one letter changes.
Every audit entry stores two of them:

    entry 1: content + (zeros)            -> fingerprint A
    entry 2: content + fingerprint A      -> fingerprint B
    entry 3: content + fingerprint B      -> fingerprint C

Each fingerprint includes the one before it, so the entries hang together like links of a chain. Whoever edits
entry 1 changes its fingerprint; then it no longer matches what entry 2 stored. Deleting or swapping entries
leaves a gap or a wrong link in the same way.

What the chain alone cannot see:
- Removing the newest entries. What is left is still a perfect, shorter chain. That is why the database also
  keeps the chain's end (the "head": last number and fingerprint), and the check compares the two.
- Somebody with full control of the database who recalculates every fingerprint AND the head. Only a copy of an
  old head kept somewhere else can reveal that. verify_chain accepts such copies as `checkpoints`.

New entries are added by the database function append_audit_entry (see the migrations). It calculates the same
fingerprint in SQL. This file recalculates it independently in Python, so an error in one would be noticed by
the other. It has no database code, which makes it easy to test.
"""

from __future__ import annotations

import dataclasses
import hashlib
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from uuid import UUID

# The "fingerprint before the first entry": 32 zero bytes.
GENESIS_HASH = bytes(32)


@dataclasses.dataclass(frozen=True)
class AuditEntry:
    """One line of history: who did what to which thing, and when.

    Attributes:
        tenant_id: The pharmacy business it belongs to.
        sequence: 1, 2, 3, ... without gaps, counted separately for every tenant.
        occurred_at: Time of the action, with time zone.
        actor: Who did it.
        action: What was done, such as "stock.sold".
        entity_type: Kind of thing it was done to, such as "stock_movement".
        entity_id: ID of that thing.
        details: More information as JSON text. Kept as text, not as JSON data: the fingerprint is over the exact
            characters, and JSON data may come back with spaces or keys in another order.
        request_id: The request that caused it, to find the matching log lines. Empty if there was none.
        previous_hash: Fingerprint of the entry before this one.
        entry_hash: Fingerprint of this entry.
    """

    tenant_id: UUID
    sequence: int
    occurred_at: datetime
    actor: str
    action: str
    entity_type: str
    entity_id: str
    details: str
    request_id: str
    previous_hash: bytes
    entry_hash: bytes


@dataclasses.dataclass(frozen=True)
class ChainHead:
    """The end of a chain: the number and the fingerprint of its newest entry (0 and zeros if it is empty)."""

    sequence: int
    entry_hash: bytes


@dataclasses.dataclass(frozen=True)
class ChainReport:
    """The verdict on one chain.

    Attributes:
        is_intact: True if nothing was changed, removed, added or reordered.
        entries_checked: How many entries were read before the check stopped.
        broken_at: Sequence number where the first problem shows; None if intact.
        problem: The first problem in plain words; empty if intact.
    """

    is_intact: bool
    entries_checked: int
    broken_at: int | None
    problem: str


def encode_field(text: str) -> bytes:
    """Turn one text into bytes with its length in front, for example "till-1" into b"6:till-1".

    Without the length, moving a letter from one field to the next would go unnoticed: "ab" + "c" and "a" + "bc"
    would give the same bytes and therefore the same fingerprint.
    """
    encoded = text.encode("utf-8")
    return str(len(encoded)).encode("ascii") + b":" + encoded


def format_time(moment: datetime) -> str:
    """Write a time in one fixed form, in UTC with microseconds: 2026-12-25T03:11:00.000000Z.

    Raises:
        ValueError: If the time has no time zone. Guessing one would change the fingerprint.
    """
    if moment.tzinfo is None:
        raise ValueError("an audit time needs a time zone")
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def compute_hash(entry: AuditEntry) -> bytes:
    """Calculate the fingerprint an entry should have: SHA-256 over the previous fingerprint and every field.

    The order of the fields must stay the same as in the SQL function append_audit_entry. The stored
    entry.entry_hash is not used, because it is the value being checked.
    """
    digest = hashlib.sha256(entry.previous_hash)
    for field in (
        str(entry.tenant_id),
        str(entry.sequence),
        format_time(entry.occurred_at),
        entry.actor,
        entry.action,
        entry.entity_type,
        entry.entity_id,
        entry.details,
        entry.request_id,
    ):
        digest.update(encode_field(field))
    return digest.digest()


def find_entry_problem(entry: AuditEntry, tenant_id: UUID, previous: ChainHead) -> str:
    """Compare one entry with the entry before it and return what is wrong, or an empty text.

    Args:
        entry: The entry to check.
        tenant_id: The tenant whose chain this is.
        previous: Number and fingerprint of the entry before it.
    """
    if entry.tenant_id != tenant_id:
        return "the entry belongs to another tenant"
    if entry.sequence != previous.sequence + 1:
        return f"expected entry {previous.sequence + 1} here, found {entry.sequence}: missing or reordered"
    if entry.previous_hash != previous.entry_hash:
        return "the link to the entry before it does not match"
    if entry.entry_hash != compute_hash(entry):
        return "the content does not match its fingerprint: it was edited"
    return ""


def verify_chain(
    tenant_id: UUID,
    entries: Iterable[AuditEntry],
    head: ChainHead,
    checkpoints: Mapping[int, bytes] | None = None,
) -> ChainReport:
    """Walk through one tenant's history and stop at the first thing that does not fit.

    Args:
        tenant_id: The tenant whose chain is checked.
        entries: Its entries, sorted by sequence. They are read one at a time, so a history of any length fits
            in memory.
        head: The end of the chain as recorded separately in the database.
        checkpoints: Optional fingerprints noted earlier outside the database, by sequence number.

    Returns:
        A report that names the first broken entry. The time needed grows in step with the number of entries.
    """
    outside_copies = dict(checkpoints or {})
    previous = ChainHead(0, GENESIS_HASH)
    checked = 0
    for entry in entries:
        checked += 1
        expected_sequence = previous.sequence + 1
        problem = find_entry_problem(entry, tenant_id, previous)
        if problem:
            return ChainReport(False, checked, expected_sequence, problem)
        if outside_copies.pop(entry.sequence, entry.entry_hash) != entry.entry_hash:
            problem = "the fingerprint differs from the copy kept outside: history was rewritten"
            return ChainReport(False, checked, entry.sequence, problem)
        previous = ChainHead(entry.sequence, entry.entry_hash)

    if previous != head:
        problem = f"the chain ends at entry {previous.sequence}, but {head.sequence} was recorded as the end"
        return ChainReport(False, checked, min(previous.sequence, head.sequence) + 1, problem)
    if outside_copies:
        missing = min(outside_copies)
        return ChainReport(False, checked, missing, "an entry with a copy kept outside no longer exists")
    return ChainReport(True, checked, None, "")
