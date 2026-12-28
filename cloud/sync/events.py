"""Take the events of a counter: every one exactly once, in order, and none is ever lost.

For one event, all in one transaction:

    1. lock the counter's row        the same event can arrive twice at the same moment, also from the shop's own server
    2. is it the next number?        smaller: known already. Larger: something is missing, and the sender is told what
    3. store it                      sales.py or contacts.py, in the name of the person who did it
    4. remember it                   sync_events, and the counter's last number

If step 3 is impossible, everything is undone, and a second transaction parks the event with its whole content and writes a task. The events
behind it go on: one strange bill must not keep a hundred others out of the cloud.

A problem of the cloud itself (no connection, a deadlock) is no reason to park. The error goes to the sender, who tries again later.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from uuid import UUID

import psycopg

from cloud.database.connection import ActingAs, Connection, tenant_transaction
from cloud.identity.offline_pass import OfflineKeys
from cloud.stock.ledger import IdempotencyConflictError
from cloud.sync.clock import is_clock, limited
from cloud.sync.contacts import store_contact
from cloud.sync.sales import Laws, UnusableSaleError, store_synced_sale
from cloud.sync.sellers import UnprovenSellerError, read_seller
from cloud.sync.tasks import add_task

SALE, CONTACT = "bill.sold", "contact.edited"
STORED, SUPERSEDED, PARKED, KNOWN = "stored", "superseded", "parked", "known"
# The content itself is the problem. KeyError and the others: a part is missing or has the wrong form.
CONTENT_ERRORS = (
    UnprovenSellerError,
    UnusableSaleError,
    IdempotencyConflictError,
    psycopg.IntegrityError,
    psycopg.DataError,
    psycopg.errors.InsufficientPrivilege,
    KeyError,
    TypeError,
    ValueError,
)


class MissingEventError(Exception):
    """An event was sent before the one in front of it. `expected` is the number that has to come next."""

    def __init__(self, counter_id: UUID, expected: int) -> None:
        super().__init__(f"send event {expected} first")
        self.counter_id = counter_id
        self.expected = expected


class EventConflictError(Exception):
    """Another event was stored under this number before. Two computers pretend to be the same counter."""


@dataclasses.dataclass(frozen=True)
class Event:
    """One event as a counter sends it. `content` is the exact text, because its fingerprint is compared."""

    counter_id: UUID
    sequence: int
    event_id: UUID
    kind: str
    hlc: str
    content: str

    @property
    def content_sha256(self) -> str:
        """The fingerprint of the content."""
        return hashlib.sha256(self.content.encode()).hexdigest()


@dataclasses.dataclass(frozen=True)
class Receiver:
    """Everything that is the same for all events of one request.

    Attributes:
        connection: Not inside a transaction.
        tenant_id: The pharmacy.
        shop_id: The shop.
        sender: Who sends. Used for parked events; the others are stored in the name of the seller.
        keys, issuer: To check offline passes.
        now: The cloud's time.
        laws: What the law said about a product on a day, kept for this one request (sales.py, law_on).
    """

    connection: Connection
    tenant_id: UUID
    shop_id: UUID
    sender: ActingAs
    keys: OfflineKeys
    issuer: str
    now: datetime
    laws: Laws = dataclasses.field(default_factory=dict)

    def receive(self, events: Sequence[Event]) -> list[str]:
        """Take several events of one or more counters, in the order in which they were sent.

        Returns:
            One word per event: stored, superseded, parked or known.

        Raises:
            MissingEventError: If a number is skipped. The events before it are stored.
            EventConflictError: If a number was used for something else.
        """
        with self.only_request_of({event.counter_id for event in events}):
            known = self.find_known(events)
            return [
                KNOWN
                if (event.counter_id, event.sequence, event.content_sha256) in known
                else self.receive_one(event)
                for event in events
            ]

    @contextmanager
    def only_request_of(self, counter_ids: set[UUID]) -> Iterator[None]:
        """Let other requests of the same counters wait until this one is finished.

        Needed when a line breaks: the counter sends its hundred events again while we are still storing them. Without this, both requests would take
        turns, event by event, and everybody would wait twice as long. The lock lasts longer than one transaction, so it is given back by hand.
        """
        # Always in the same order. Two requests that lock A, B and B, A would wait for each other forever.
        keys = sorted(str(counter_id) for counter_id in counter_ids)
        connection = self.connection
        try:
            for key in keys:
                connection.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", (key,))
            yield
        finally:
            # A lost connection has no locks any more, and asking it would hide the real error.
            if not connection.closed:
                for key in keys:
                    connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (key,))

    def find_known(self, events: Sequence[Event]) -> set[tuple[UUID, int, str]]:
        """Counter, number and fingerprint of the events that are stored already. One question instead of one per event."""
        with tenant_transaction(self.connection, self.tenant_id, acting_as=self.sender) as connection:
            rows = connection.execute(
                "SELECT counter_id, sequence, content_sha256 FROM sync_events JOIN counters USING (tenant_id, counter_id) "
                "WHERE shop_id = %s AND (counter_id, sequence) IN (SELECT * FROM unnest(%s::uuid[], %s::bigint[]))",
                (self.shop_id, [event.counter_id for event in events], [event.sequence for event in events]),
            ).fetchall()
        return {(counter_id, sequence, fingerprint) for counter_id, sequence, fingerprint in rows}

    def receive_one(self, event: Event) -> str:
        """Take one event."""
        try:
            content = json.loads(event.content)
            seller = read_seller(content["pass"], self.keys, self.issuer, self.tenant_id, self.shop_id)
            if not is_clock(event.hlc):
                raise ValueError("the clock is unreadable")
            # pipeline(): a statement whose answer we do not read is not sent alone, but together with the next one whose answer we do read. A
            # bill needs about 20 statements, and with this the network is crossed about 8 times instead of 20. An error of a statement
            # arrives a little later than usual, but always before the transaction is saved, because all answers are read at the end.
            with (
                tenant_transaction(self.connection, self.tenant_id, acting_as=seller.acting_as) as connection,
                connection.pipeline(),
            ):
                letter = self.next_in_line(connection, event)
                if letter is None:
                    return KNOWN
                outcome = STORED
                if event.kind == SALE:
                    # Noted first, because at the end of a sale the whole pharmacy waits for the audit log. If the sale fails, both are undone.
                    self.remember(connection, event, outcome)
                    store_synced_sale(
                        connection, self.tenant_id, self.shop_id, letter, content, seller, self.laws
                    )
                elif event.kind == CONTACT:
                    is_newest = store_contact(
                        connection, self.tenant_id, content, event.hlc, seller.actor, self.now
                    )
                    outcome = STORED if is_newest else SUPERSEDED
                    self.remember(connection, event, outcome)
                else:
                    raise ValueError(f"unknown kind of event: {event.kind}")
                return outcome
        except CONTENT_ERRORS as error:
            return self.park(event, error)

    def next_in_line(self, connection: Connection, event: Event) -> str | None:
        """Steps 1 and 2. Returns the counter's letter, or None if the event is known already."""
        row = connection.execute(
            "SELECT letter, last_sequence FROM counters WHERE counter_id = %s AND shop_id = %s FOR UPDATE",
            (event.counter_id, self.shop_id),
        ).fetchone()
        if row is None:
            raise LookupError("this counter is not registered in this shop")
        letter, last = row
        if event.sequence > last + 1:
            raise MissingEventError(event.counter_id, last + 1)
        if event.sequence == last + 1:
            return str(letter)
        stored = connection.execute(
            "SELECT content_sha256 FROM sync_events WHERE counter_id = %s AND sequence = %s",
            (event.counter_id, event.sequence),
        ).fetchone()
        if stored is None or stored[0] != event.content_sha256:
            raise EventConflictError(f"event {event.sequence} of this counter was something else")
        return None

    def remember(self, connection: Connection, event: Event, outcome: str) -> None:
        """Step 4."""
        clock = limited(event.hlc, self.now) if is_clock(event.hlc) else None
        connection.execute(
            "INSERT INTO sync_events (tenant_id, counter_id, sequence, event_id, kind, hlc, content_sha256, outcome) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                self.tenant_id,
                event.counter_id,
                event.sequence,
                event.event_id,
                event.kind,
                event.hlc,
                event.content_sha256,
                outcome,
            ),
        )
        connection.execute(
            "UPDATE counters SET last_sequence = %s, last_seen_at = now(), last_hlc = greatest(last_hlc, %s) WHERE counter_id = %s",
            (event.sequence, clock, event.counter_id),
        )

    def park(self, event: Event, error: Exception) -> str:
        """Keep an event that cannot be stored, and tell the pharmacist."""
        problem = f"{type(error).__name__}: {error}".splitlines()[0]
        with tenant_transaction(self.connection, self.tenant_id, acting_as=self.sender) as connection:
            if self.next_in_line(connection, event) is None:
                return KNOWN
            self.remember(connection, event, PARKED)
            connection.execute(
                "INSERT INTO parked_events (tenant_id, shop_id, counter_id, sequence, content, problem) VALUES (%s, %s, %s, %s, %s, %s)",
                (self.tenant_id, self.shop_id, event.counter_id, event.sequence, event.content, problem),
            )
            text = f"Entry {event.sequence} of a counter could not be stored. It is kept safe. Ask medoRa for help"
            add_task(connection, self.tenant_id, self.shop_id, "parked", text)
        return PARKED


def register_counter(
    connection: Connection, tenant_id: UUID, shop_id: UUID, counter_id: UUID, letter: str
) -> None:
    """Add a counter to a shop. Doing it again with the same letter changes nothing.

    Raises:
        psycopg.errors.UniqueViolation: If another counter of the shop has this letter, or this counter has another one.
        psycopg.errors.CheckViolation: If it is no letter for a counter.
    """
    row = connection.execute(
        "SELECT 1 FROM counters WHERE counter_id = %s AND shop_id = %s AND letter = %s",
        (counter_id, shop_id, letter),
    ).fetchone()
    if row is None:
        connection.execute(
            "INSERT INTO counters (tenant_id, counter_id, shop_id, letter) VALUES (%s, %s, %s, %s)",
            (tenant_id, counter_id, shop_id, letter),
        )
