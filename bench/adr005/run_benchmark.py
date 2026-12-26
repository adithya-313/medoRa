"""ADR-005 benchmark: one audit chain per tenant, or one global chain.

The rules are in docs/adr/ADR-005-criteria.md. Steps, each short enough for a three-minute limit:

    python -m bench.adr005.run_benchmark prepare <database address> "<machine>"
    python -m bench.adr005.run_benchmark writes  <database address> <candidate>
    python -m bench.adr005.run_benchmark tamper  <database address> <candidate>
    python -m bench.adr005.run_benchmark verify  <database address> <candidate>
    python -m bench.adr005.run_benchmark decide

Both candidates use the same table and the same function. The only difference is which chain an entry joins:
the tenant's own, or one shared chain.
"""

from __future__ import annotations

import dataclasses
import json
import random
import sys
import time
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg

from bench.postgres_tools import Connection, describe_environment, run_writers, update_json
from cloud.audit.chain import (
    GENESIS_HASH,
    AuditEntry,
    ChainHead,
    ChainReport,
    compute_hash,
    verify_chain,
)

RESULTS_PATH = Path("bench/adr005/results/results.json")
CANDIDATES = ["per_tenant", "global"]
GLOBAL_CHAIN = UUID(int=0)
WRITERS = 8
WRITE_SECONDS = 10.0
ENTRIES = 1_000_000
TENANTS = 100
TAMPERINGS_PER_KIND = 100
SEED = 20261225

COLUMNS = (
    "chain_id, sequence, occurred_at, actor, action, entity_type, entity_id, details, request_id, "
    "previous_hash, entry_hash"
)

# chain_id takes the place of the tenant in the fingerprint; for the global chain it is always the same value.
SCHEMA = """
DROP TABLE IF EXISTS entries, heads;
DROP FUNCTION IF EXISTS append_entry(uuid, uuid, text);
CREATE TABLE entries (
    chain_id uuid, sequence bigint, tenant_id uuid NOT NULL, occurred_at timestamptz NOT NULL,
    actor text NOT NULL, action text NOT NULL, entity_type text NOT NULL, entity_id text NOT NULL,
    details text NOT NULL, request_id text NOT NULL, previous_hash bytea NOT NULL, entry_hash bytea NOT NULL,
    PRIMARY KEY (chain_id, sequence)
);
CREATE TABLE heads (chain_id uuid PRIMARY KEY, sequence bigint NOT NULL, entry_hash bytea NOT NULL);
CREATE OR REPLACE FUNCTION field(value text) RETURNS bytea LANGUAGE sql IMMUTABLE
AS $$ SELECT convert_to(octet_length(value)::text || ':' || value, 'UTF8') $$;
CREATE FUNCTION append_entry(chain uuid, tenant uuid, info text) RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    head heads%ROWTYPE;
    moment timestamptz;
    new_hash bytea;
BEGIN
    INSERT INTO heads VALUES (chain, 0, decode(repeat('00', 32), 'hex')) ON CONFLICT DO NOTHING;
    SELECT * INTO head FROM heads WHERE chain_id = chain FOR UPDATE;
    moment := clock_timestamp();
    new_hash := sha256(head.entry_hash || field(chain::text) || field((head.sequence + 1)::text)
        || field(to_char(moment AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'))
        || field('bench') || field('stock.sold') || field('stock_movement') || field('1') || field(info) || field(''));
    INSERT INTO entries VALUES (chain, head.sequence + 1, tenant, moment, 'bench', 'stock.sold',
        'stock_movement', '1', info, '', head.entry_hash, new_hash);
    UPDATE heads SET sequence = head.sequence + 1, entry_hash = new_hash WHERE chain_id = chain;
END $$;
"""
# What a tenant is allowed to see: its own rows, in both candidates.
TENANT_VIEW = "SELECT {columns} FROM entries WHERE chain_id = %s AND tenant_id = %s ORDER BY sequence"


def tenant(number: int) -> UUID:
    """Made-up tenant ID number 1, 2, 3, ..."""
    return UUID(int=number)


def chain_of(candidate: str, tenant_id: UUID) -> UUID:
    """Which chain an entry of this tenant joins."""
    return tenant_id if candidate == "per_tenant" else GLOBAL_CHAIN


def read_entries(connection: Connection, query: str, values: tuple[object, ...]) -> Iterator[AuditEntry]:
    """Read entries in blocks of 10,000 through a server-side cursor, so a million rows never fill the memory."""
    with connection.cursor(name="entries") as cursor:
        cursor.itersize = 10_000
        for row in cursor.execute(query, values):
            yield AuditEntry(*row)


def verify(connection: Connection, chain: UUID, only_tenant: UUID | None = None) -> ChainReport:
    """Check one chain, either completely or with only the rows that one tenant may see."""
    head_row = connection.execute(
        "SELECT sequence, entry_hash FROM heads WHERE chain_id = %s", (chain,)
    ).fetchone()
    head = ChainHead(*head_row) if head_row else ChainHead(0, GENESIS_HASH)
    if only_tenant is None:
        query = f"SELECT {COLUMNS} FROM entries WHERE chain_id = %s ORDER BY sequence"
        return verify_chain(chain, read_entries(connection, query, (chain,)), head)
    query = TENANT_VIEW.format(columns=COLUMNS)
    return verify_chain(chain, read_entries(connection, query, (chain, only_tenant)), head)


def reset(connection: Connection) -> None:
    """Start with empty tables."""
    connection.execute(SCHEMA)


def measure_writes(database_url: str, candidate: str) -> None:
    """M1, M2 and H1: write from 8 connections, then check that every chain is unbroken."""
    speeds: dict[str, float] = {}
    no_forks = True
    for name, tenant_count in (("different_tenants", WRITERS), ("one_tenant", 1)):
        with psycopg.connect(database_url) as connection:
            reset(connection)

        def append(connection: Connection, writer: int, count: int, tenant_count: int = tenant_count) -> None:
            """Add one entry in its own transaction."""
            tenant_id = tenant(1 + writer % tenant_count)
            connection.execute(
                "SELECT append_entry(%s, %s, %s)",
                (chain_of(candidate, tenant_id), tenant_id, f'{{"quantity": {count}}}'),
            )

        speeds[name] = run_writers(database_url, WRITERS, WRITE_SECONDS, append)
        with psycopg.connect(database_url) as connection:
            chains = [row[0] for row in connection.execute("SELECT chain_id FROM heads").fetchall()]
            no_forks = no_forks and all(verify(connection, chain).is_intact for chain in chains)
    update_json(RESULTS_PATH, [candidate, "entries_per_second"], speeds)
    update_json(RESULTS_PATH, [candidate, "no_forks"], no_forks)
    print(candidate, speeds, "no_forks", no_forks)


def tamper_once(connection: Connection, chain: UUID, length: int, kind: str, chooser: random.Random) -> None:
    """Change history behind the program's back, the way someone with database access would.

    edit: another value in one randomly chosen column. delete: one entry disappears. reorder: two entries swap
    their places.
    """
    position = chooser.randint(1, length)
    if kind == "edit":
        column = chooser.choice(["actor", "action", "entity_type", "entity_id", "details", "request_id"])
        connection.execute(
            f"UPDATE entries SET {column} = {column} || 'x' WHERE chain_id = %s AND sequence = %s",
            (chain, position),
        )
    elif kind == "delete":
        connection.execute("DELETE FROM entries WHERE chain_id = %s AND sequence = %s", (chain, position))
    else:
        other = chooser.choice([number for number in range(1, length + 1) if number != position])
        # Moved out of the way first, because two entries can never have the same number.
        for old, new in ((position, -1), (other, position), (-1, other)):
            connection.execute(
                "UPDATE entries SET sequence = %s WHERE chain_id = %s AND sequence = %s", (new, chain, old)
            )


def measure_tampering(database_url: str, candidate: str) -> None:
    """H2: tamper 300 times with a chain of 200 entries and count how often the verifier notices."""
    chooser = random.Random(SEED)
    chain, length = chain_of(candidate, tenant(1)), 200
    detected = {"edit": 0, "delete": 0, "reorder": 0}
    with psycopg.connect(database_url) as connection:
        reset(connection)
        for number in range(length):
            connection.execute(
                "SELECT append_entry(%s, %s, %s)", (chain, tenant(1), f'{{"quantity": {number}}}')
            )
        connection.commit()
        assert verify(connection, chain).is_intact
        for kind in detected:
            for attempt in range(TAMPERINGS_PER_KIND):
                if kind == "delete" and attempt == 0:
                    connection.execute("DELETE FROM entries WHERE sequence = %s", (length,))
                else:
                    tamper_once(connection, chain, length, kind, chooser)
                if not verify(connection, chain).is_intact:
                    detected[kind] += 1
                connection.rollback()
        assert verify(connection, chain).is_intact
    update_json(RESULTS_PATH, [candidate, "tampering_detected"], detected)
    print(candidate, detected, "of", TAMPERINGS_PER_KIND, "each")


def make_entries(candidate: str) -> Iterator[tuple[object, ...]]:
    """Make 1,000,000 correct entries spread evenly over 100 tenants, ready to be copied into the table."""
    heads: dict[UUID, ChainHead] = {}
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for number in range(ENTRIES):
        tenant_id = tenant(1 + number % TENANTS)
        chain = chain_of(candidate, tenant_id)
        head = heads.get(chain, ChainHead(0, GENESIS_HASH))
        unfinished = AuditEntry(
            chain,
            head.sequence + 1,
            start + timedelta(seconds=number),
            "bench",
            "stock.sold",
            "stock_movement",
            str(number),
            f'{{"quantity": {number % 10}}}',
            "",
            head.entry_hash,
            b"",
        )
        entry = dataclasses.replace(unfinished, entry_hash=compute_hash(unfinished))
        heads[chain] = ChainHead(entry.sequence, entry.entry_hash)
        yield (*(getattr(entry, field.name) for field in dataclasses.fields(entry)), tenant_id)


def measure_verification(database_url: str, candidate: str) -> None:
    """M3, M4 and H3: time the check of one tenant and of everything, with a million entries."""
    with psycopg.connect(database_url) as connection:
        reset(connection)
        with connection.cursor().copy(f"COPY entries ({COLUMNS}, tenant_id) FROM STDIN") as copy:
            for row in make_entries(candidate):
                copy.write_row(row)
        connection.execute(
            "INSERT INTO heads SELECT DISTINCT ON (chain_id) chain_id, sequence, entry_hash "
            "FROM entries ORDER BY chain_id, sequence DESC"
        )
    with psycopg.connect(database_url, autocommit=True) as connection:
        connection.execute("VACUUM (ANALYZE) entries")
    with psycopg.connect(database_url) as connection:
        started = time.perf_counter()
        own_view = verify(connection, chain_of(candidate, tenant(1)), only_tenant=tenant(1))
        own_seconds = time.perf_counter() - started
        if not own_view.is_intact:
            # The tenant's own rows are not enough: the whole shared chain has to be read to check one tenant.
            started = time.perf_counter()
            assert verify(connection, chain_of(candidate, tenant(1))).is_intact
            own_seconds = time.perf_counter() - started
        started = time.perf_counter()
        chains = [row[0] for row in connection.execute("SELECT chain_id FROM heads").fetchall()]
        checked = sum(verify(connection, chain).entries_checked for chain in chains)
        all_seconds = time.perf_counter() - started
        assert checked == ENTRIES
    result = {
        "tenant_can_verify_alone": own_view.is_intact,
        "one_tenant_seconds": round(own_seconds, 3),
        "everything_seconds": round(all_seconds, 2),
    }
    update_json(RESULTS_PATH, [candidate, "verification"], result)
    print(candidate, result)


def failed_rules(result: dict[str, Any]) -> list[str]:
    """Return the names of the hard rules (H1 to H3) that one candidate breaks."""
    failed: list[str] = []
    if not result["no_forks"]:
        failed.append("H1")
    if any(count != TAMPERINGS_PER_KIND for count in result["tampering_detected"].values()):
        failed.append("H2")
    if not result["verification"]["tenant_can_verify_alone"]:
        failed.append("H3")
    return failed


def decide(results: dict[str, Any]) -> dict[str, Any]:
    """Apply the decision rule: among candidates without a broken rule, the higher M1 wins (None if none)."""
    failures = {candidate: failed_rules(results[candidate]) for candidate in CANDIDATES}
    passed = [candidate for candidate in CANDIDATES if not failures[candidate]]

    def speed(candidate: str) -> float:
        """M1: entries per second with every connection working for another tenant."""
        return float(results[candidate]["entries_per_second"]["different_tenants"])

    return {"winner": max(passed, key=speed) if passed else None, "failed_rules": failures}


def main(arguments: list[str]) -> int:
    """Run one step. Returns 0, or 2 for a wrong command line."""
    steps = {"writes": measure_writes, "tamper": measure_tampering, "verify": measure_verification}
    match arguments:
        case ["prepare", database_url, machine]:
            with psycopg.connect(database_url) as connection:
                update_json(RESULTS_PATH, ["environment"], describe_environment(connection, machine))
        case [step, database_url, candidate] if step in steps and candidate in CANDIDATES:
            steps[step](database_url, candidate)
        case ["decide"]:
            decision = decide(json.loads(RESULTS_PATH.read_text(encoding="utf-8")))
            update_json(RESULTS_PATH, ["decision"], decision)
            print(json.dumps(decision))
        case _:
            print(__doc__)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
