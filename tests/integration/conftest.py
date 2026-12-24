"""Databases for the integration tests.

They are defined here and not in tests/conftest.py so that unit tests never load database code: mutmut runs the unit
tests in a reduced copy of the project that does not contain it.
"""

from collections.abc import Generator

import pytest

from cloud.database.migrate import upgrade
from tools.testing.postgres import create_app_login, empty_database, postgres_server


@pytest.fixture(scope="session")
def postgres_url() -> Generator[str, None, None]:
    """Provide a real PostgreSQL server for the whole test run. Fails, never skips, if there is none."""
    with postgres_server() as url:
        yield url


@pytest.fixture
def empty_database_url(postgres_url: str) -> Generator[str, None, None]:
    """Provide a new database without any tables, dropped after the test."""
    with empty_database(postgres_url) as url:
        yield url


@pytest.fixture(scope="module")
def migrated_url(postgres_url: str) -> Generator[str, None, None]:
    """Provide a database with all tables, shared by the tests of one file. The address is the administrator's."""
    with empty_database(postgres_url) as url:
        upgrade(url)
        yield url


@pytest.fixture(scope="module")
def app_url(migrated_url: str) -> str:
    """Provide the address of the same database with the API's low-privilege login."""
    return create_app_login(migrated_url)
