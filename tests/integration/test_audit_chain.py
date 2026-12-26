"""The audit chain in the real database: 100% of tampering must be found."""

from __future__ import annotations

import random
import threading
from collections.abc import Generator
from uuid import UUID

import psycopg
import pytest

from cloud.audit.chain import ChainReport
from cloud.audit.log import (
    AuditFilter,
    append_entry,
    read_head,
    read_page,
    read_whole_chain,
    verify_tenant_chain,
)
from cloud.database.connection import Connection, connect_as_app, tenant_transaction
from cloud.request_logging import current_request_id
from tests.support.store_data import OWNER
from tools.testing.postgres import fetch_value
from tools.testing.tampering import TAMPERING_KINDS, tamper

pytestmark = pytest.mark.integration

CHAIN_LENGTH = 60


def new_tenant(admin_url: str) -> UUID:
    """Create a tenant without any history."""
    with psycopg.connect(admin_url) as admin:
        tenant_id: UUID = fetch_value(admin, "INSERT INTO tenants (name) VALUES ('T') RETURNING tenant_id")
        return tenant_id


@pytest.fixture
def app(app_url: str) -> Generator[Connection, None, None]:
    """A connection with the API's low-privilege login."""
    with connect_as_app(app_url) as connection:
        yield connection


@pytest.fixture(scope="module")
def tenant(migrated_url: str, app_url: str) -> UUID:
    """A tenant with 60 audit entries, some with Malayalam text, quotes and line breaks."""
    tenant_id = new_tenant(migrated_url)
    with connect_as_app(app_url) as connection, tenant_transaction(connection, tenant_id, acting_as=OWNER):
        for number in range(CHAIN_LENGTH):
            details = {"number": number, "note": 'പാരസെറ്റമോൾ "500"\nline 2'}
            append_entry(
                connection, f"user-{number % 3}", "stock.sold", "stock_movement", str(number), details
            )
    return tenant_id


def verify(connection: Connection, tenant_id: UUID) -> ChainReport:
    """Check the chain in a transaction of its own."""
    with tenant_transaction(connection, tenant_id, frozen_view=True, acting_as=OWNER):
        return verify_tenant_chain(connection, tenant_id)


def test_an_untouched_chain_is_intact(app: Connection, tenant: UUID, migrated_url: str) -> None:
    """SQL wrote the fingerprints, Python recalculates them, and all of them match. An empty chain is fine too."""
    assert verify(app, tenant) == ChainReport(True, CHAIN_LENGTH, None, "")
    assert verify(app, new_tenant(migrated_url)) == ChainReport(True, 0, None, "")


@pytest.mark.parametrize("kind", TAMPERING_KINDS)
def test_all_tampering_is_found_and_located(migrated_url: str, tenant: UUID, kind: str) -> None:
    """50 random attacks of each kind: every one is found, and the report names the right entry."""
    chooser = random.Random(f"tamper {kind}")
    with psycopg.connect(migrated_url, autocommit=True) as admin:
        for _ in range(50):
            with tenant_transaction(admin, tenant, frozen_view=True), admin.transaction(force_rollback=True):
                position = tamper(admin, tenant, kind, CHAIN_LENGTH, chooser)
                report = verify_tenant_chain(admin, tenant)
                assert not report.is_intact
                assert report.broken_at == position, (kind, report)


def test_an_entry_added_behind_the_functions_back_is_found(migrated_url: str, tenant: UUID) -> None:
    """Copying the newest entry as a new one does not work: neither its number nor its fingerprint fits."""
    with psycopg.connect(migrated_url, autocommit=True) as admin:
        with tenant_transaction(admin, tenant, frozen_view=True), admin.transaction(force_rollback=True):
            admin.execute(
                "INSERT INTO audit_log SELECT tenant_id, sequence + 1, occurred_at, actor, action, entity_type, "
                "entity_id, details, request_id, entry_hash, entry_hash FROM audit_log "
                "WHERE tenant_id = %s AND sequence = %s",
                (tenant, CHAIN_LENGTH),
            )
            assert verify_tenant_chain(admin, tenant).broken_at == CHAIN_LENGTH + 1


def test_a_completely_rewritten_chain_is_found_with_an_outside_copy(migrated_url: str, app_url: str) -> None:
    """The one attack a chain alone cannot see: everything is recalculated, including the recorded end.

    A fingerprint noted earlier outside the database reveals it. This also documents the limit honestly.
    """
    tenant_id = new_tenant(migrated_url)
    with connect_as_app(app_url) as connection:
        with tenant_transaction(connection, tenant_id, acting_as=OWNER):
            for number in range(5):
                append_entry(connection, "real", "a", "b", str(number), {})
            outside_copy = {5: read_head(connection).entry_hash}
    with psycopg.connect(migrated_url, autocommit=True) as admin:
        admin.execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
        with tenant_transaction(admin, tenant_id):
            admin.execute("DELETE FROM audit_log WHERE tenant_id = %s", (tenant_id,))
            admin.execute("DELETE FROM audit_chain_heads WHERE tenant_id = %s", (tenant_id,))
            for number in range(5):
                append_entry(admin, "forged", "a", "b", str(number), {})
        admin.execute("ALTER TABLE audit_log ENABLE TRIGGER USER")
        with tenant_transaction(admin, tenant_id, frozen_view=True):
            assert verify_tenant_chain(admin, tenant_id).is_intact
            report = verify_tenant_chain(admin, tenant_id, outside_copy)
    assert (report.is_intact, report.broken_at) == (False, 5)
    assert "history was rewritten" in report.problem


def test_entries_added_at_the_same_time_never_fork_the_chain(app_url: str, migrated_url: str) -> None:
    """Eight tills add 25 entries each at once. The chain stays one unbroken line of 200."""
    tenant_id = new_tenant(migrated_url)
    errors: list[BaseException] = []

    def add_entries() -> None:
        """Add 25 entries, each in its own transaction."""
        try:
            with connect_as_app(app_url) as connection:
                for _ in range(25):
                    with tenant_transaction(connection, tenant_id, acting_as=OWNER):
                        append_entry(connection, "till", "a", "b", "c", {})
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=add_entries) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    with connect_as_app(app_url) as connection:
        assert verify(connection, tenant_id) == ChainReport(True, 200, None, "")


def test_checking_while_others_write_gives_no_false_alarm(app_url: str, migrated_url: str) -> None:
    """The check must not mistake an entry added in the meantime for tampering."""
    tenant_id = new_tenant(migrated_url)
    stop = threading.Event()

    def keep_adding() -> None:
        """Add entries until told to stop."""
        with connect_as_app(app_url) as connection:
            while not stop.is_set():
                with tenant_transaction(connection, tenant_id, acting_as=OWNER):
                    append_entry(connection, "till", "a", "b", "c", {})

    writer = threading.Thread(target=keep_adding)
    writer.start()
    try:
        with connect_as_app(app_url) as connection:
            reports = [verify(connection, tenant_id) for _ in range(40)]
    finally:
        stop.set()
        writer.join()
    assert [report.problem for report in reports if not report.is_intact] == []
    assert reports[-1].entries_checked > reports[0].entries_checked


def test_verifying_needs_a_frozen_view(app: Connection, tenant: UUID) -> None:
    """The caller is told about the missing option instead of getting false alarms now and then."""
    with (
        tenant_transaction(app, tenant, acting_as=OWNER),
        pytest.raises(RuntimeError, match="frozen_view=True"),
    ):
        verify_tenant_chain(app, tenant)


def test_pages_and_filters(app: Connection, tenant: UUID) -> None:
    """Walking through all pages shows every entry once, newest first; filters combine."""
    with tenant_transaction(app, tenant, acting_as=OWNER):
        seen: list[int] = []
        before = None
        while page := read_page(app, AuditFilter(), before, limit=25):
            seen.extend(entry.sequence for entry in page)
            before = page[-1].sequence
        assert seen == list(range(CHAIN_LENGTH, 0, -1))
        assert len(read_page(app, AuditFilter(actor="user-1"), limit=200)) == 20
        only = read_page(app, AuditFilter("user-1", "stock.sold", "stock_movement", "4"))
        assert [entry.sequence for entry in only] == [5]
        assert read_page(app, AuditFilter(action="stock.received")) == []
        for limit in (0, 201):
            with pytest.raises(ValueError, match="limit must be between"):
                read_page(app, AuditFilter(), limit=limit)


def test_entries_remember_the_request_that_caused_them(app: Connection, migrated_url: str) -> None:
    """The request ID links an audit entry to the log lines of the same request."""
    tenant_id = new_tenant(migrated_url)
    token = current_request_id.set("req-42")
    try:
        with tenant_transaction(app, tenant_id, acting_as=OWNER):
            append_entry(app, "a", "b", "c", "d", {})
    finally:
        current_request_id.reset(token)
    with tenant_transaction(app, tenant_id, acting_as=OWNER):
        assert [entry.request_id for entry in read_whole_chain(app)] == ["req-42"]
