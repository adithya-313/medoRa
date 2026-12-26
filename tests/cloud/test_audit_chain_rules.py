"""Unit tests for the fingerprint maths of the audit chain, without a database."""

from __future__ import annotations

import dataclasses
import hashlib
import time
from collections.abc import Callable, Generator
from datetime import UTC, datetime, timedelta, timezone
from uuid import UUID

import pytest

from cloud.audit.chain import (
    GENESIS_HASH,
    AuditEntry,
    ChainHead,
    ChainReport,
    compute_hash,
    encode_field,
    format_time,
    verify_chain,
)

pytestmark = pytest.mark.unit

TENANT = UUID(int=1)
START = datetime(2026, 1, 1, tzinfo=UTC)


def make_chain(length: int, tenant_id: UUID = TENANT) -> list[AuditEntry]:
    """Build a correct chain."""
    entries: list[AuditEntry] = []
    previous_hash = GENESIS_HASH
    for number in range(1, length + 1):
        moment = START + timedelta(minutes=number)
        entry = AuditEntry(tenant_id, number, moment, "a", "b", "c", "d", "{}", "", previous_hash, b"")
        entry = dataclasses.replace(entry, entry_hash=compute_hash(entry))
        entries.append(entry)
        previous_hash = entry.entry_hash
    return entries


def head_of(entries: list[AuditEntry]) -> ChainHead:
    """The end that belongs to a chain."""
    return ChainHead(entries[-1].sequence, entries[-1].entry_hash)


def test_the_fingerprint_covers_exactly_these_bytes() -> None:
    """Written out by hand once. If this changes, all stored fingerprints would become invalid."""
    entry = make_chain(1)[0]
    content = (
        bytes(32)
        + b"36:00000000-0000-0000-0000-000000000001"
        + b"1:1"
        + b"27:2026-01-01T00:01:00.000000Z"
        + b"1:a1:b1:c1:d2:{}0:"
    )
    assert compute_hash(entry) == hashlib.sha256(content).digest()


def test_moving_a_letter_between_fields_changes_the_fingerprint() -> None:
    """The length in front of each field makes "ab"+"c" different from "a"+"bc". Length counts bytes."""
    entry = make_chain(1)[0]
    first = dataclasses.replace(entry, actor="ab", action="c")
    second = dataclasses.replace(entry, actor="a", action="bc")
    assert compute_hash(first) != compute_hash(second)
    assert encode_field("മ") == b"3:\xe0\xb4\xae"


@pytest.fixture
def computer_in_india(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Let the computer's own clock run on Indian time, as in the shops.

    GitHub's computers run on UTC. There, a program that wrongly used the local time would look correct.
    Windows has no tzset; tests on the owner's laptop use the laptop's real time zone, which is India.
    """
    if hasattr(time, "tzset"):
        monkeypatch.setenv("TZ", "Asia/Kolkata")
        time.tzset()
    yield
    if hasattr(time, "tzset"):
        monkeypatch.undo()
        time.tzset()


@pytest.mark.usefixtures("computer_in_india")
def test_times_are_written_in_utc() -> None:
    """The same moment written in Indian time gives the same text; a time without a zone is refused."""
    india = timezone(timedelta(hours=5, minutes=30))
    assert format_time(datetime(2026, 1, 1, 5, 30, tzinfo=india)) == "2026-01-01T00:00:00.000000Z"
    with pytest.raises(ValueError, match="^an audit time needs a time zone$"):
        format_time(datetime(2026, 1, 1))


def test_a_correct_chain_is_intact_and_can_be_empty() -> None:
    """No false alarms."""
    entries = make_chain(3)
    report = verify_chain(TENANT, entries, head_of(entries))
    assert (report.is_intact, report.entries_checked, report.broken_at, report.problem) == (True, 3, None, "")
    assert verify_chain(TENANT, [], ChainHead(0, GENESIS_HASH)).is_intact


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (
            lambda e: [e[0], dataclasses.replace(e[1], actor="x"), e[2]],
            ChainReport(False, 2, 2, "the content does not match its fingerprint: it was edited"),
        ),
        (
            lambda e: [e[0], e[2]],
            ChainReport(False, 2, 2, "expected entry 2 here, found 3: missing or reordered"),
        ),
        (
            lambda e: [e[1], e[0], e[2]],
            ChainReport(False, 1, 1, "expected entry 1 here, found 2: missing or reordered"),
        ),
        (
            lambda e: [e[0], dataclasses.replace(e[1], previous_hash=bytes(32)), e[2]],
            ChainReport(False, 2, 2, "the link to the entry before it does not match"),
        ),
        (
            lambda e: e[:2],
            ChainReport(False, 2, 3, "the chain ends at entry 2, but 3 was recorded as the end"),
        ),
        (lambda e: [], ChainReport(False, 0, 1, "the chain ends at entry 0, but 3 was recorded as the end")),
        (
            lambda e: [make_chain(1, UUID(int=2))[0], *e[1:]],
            ChainReport(False, 1, 1, "the entry belongs to another tenant"),
        ),
        (
            lambda e: [*e, make_chain(4)[3]],
            ChainReport(False, 4, 4, "the chain ends at entry 4, but 3 was recorded as the end"),
        ),
    ],
)
def test_the_first_broken_entry_is_named(
    change: Callable[[list[AuditEntry]], list[AuditEntry]], expected: ChainReport
) -> None:
    """Every way of breaking a chain gets its own explanation and the right position."""
    entries = make_chain(3)
    assert verify_chain(TENANT, change(entries), head_of(entries)) == expected


def test_outside_copies_are_compared() -> None:
    """A right copy passes, a wrong one is reported at its entry, and one beyond the end means deleted entries."""
    entries = make_chain(3)
    head = head_of(entries)
    assert verify_chain(TENANT, entries, head, {2: entries[1].entry_hash}).is_intact
    problem = "the fingerprint differs from the copy kept outside: history was rewritten"
    assert verify_chain(TENANT, entries, head, {2: bytes(32)}) == ChainReport(False, 2, 2, problem)
    problem = "an entry with a copy kept outside no longer exists"
    report = verify_chain(TENANT, entries, head, {9: bytes(32), 7: bytes(32)})
    assert report == ChainReport(False, 3, 7, problem)
