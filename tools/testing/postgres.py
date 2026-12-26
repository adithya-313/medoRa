"""A real PostgreSQL server for tests, showcases and simulations.

Normally a new server is started in Docker and thrown away afterwards. If the environment variable
MEDORA_TEST_POSTGRES_URL is set, that running server is used instead; useful where Docker is not available. Its
account must be a superuser, and it must not be a server with real data: databases are created and dropped.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import psycopg
from psycopg import sql
from testcontainers.community.postgres import PostgresContainer

# The version production will run.
POSTGRES_IMAGE = "postgres:17-alpine"
SERVER_VARIABLE = "MEDORA_TEST_POSTGRES_URL"

# A login like the one the API will have: it can do only what the role medora_app is allowed to do.
APP_LOGIN = "medora_test_api"
APP_PASSWORD = "only-for-tests"


@contextmanager
def postgres_server() -> Generator[str, None, None]:
    """Provide the address of a running server, with a superuser account.

    Raises:
        RuntimeError: If Docker cannot be reached. The tests must fail then; skipping them would look like success.
    """
    existing = os.environ.get(SERVER_VARIABLE)
    if existing:
        yield existing
        return
    container = PostgresContainer(POSTGRES_IMAGE, driver=None)
    try:
        try:
            container.start()
        except Exception as error:
            raise RuntimeError("integration tests need Docker running") from error
        yield container.get_connection_url()
    finally:
        container.stop()


def replace_in_url(url: str, database: str, login: str | None = None) -> str:
    """Return the same server address with another database name and, if given, the test login."""
    parts = urlsplit(url)
    location = parts.netloc
    if login is not None:
        location = f"{login}@{location.rpartition('@')[2]}"
    return urlunsplit((parts.scheme, location, f"/{database}", parts.query, ""))


@contextmanager
def empty_database(server_url: str) -> Generator[str, None, None]:
    """Create a new, empty database and drop it afterwards. Tests with their own database cannot disturb others."""
    name = f"test_{uuid.uuid4().hex}"
    with psycopg.connect(server_url, autocommit=True) as connection:
        connection.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield replace_in_url(server_url, name)
    finally:
        with psycopg.connect(server_url, autocommit=True) as connection:
            # FORCE disconnects anybody a failed test left behind.
            connection.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def create_app_login(admin_url: str) -> str:
    """Create the low-privilege test login if needed and return the address the API should use.

    Args:
        admin_url: Address of a database that already has all migrations (they create the role medora_app).
    """
    with psycopg.connect(admin_url) as connection:
        exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (APP_LOGIN,)).fetchone()
        if exists is None:
            connection.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} IN ROLE medora_app").format(
                    sql.Identifier(APP_LOGIN), sql.Literal(APP_PASSWORD)
                )
            )
    return replace_in_url(admin_url, urlsplit(admin_url).path.lstrip("/"), f"{APP_LOGIN}:{APP_PASSWORD}")


def fetch_value(connection: psycopg.Connection[Any], query: str, values: tuple[object, ...] = ()) -> Any:
    """Run a query that returns exactly one value and return that value."""
    row = connection.execute(query, values).fetchone()
    if row is None:
        raise LookupError("the query returned no row")
    return row[0]
