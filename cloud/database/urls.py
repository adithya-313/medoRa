"""Small helpers for database addresses such as postgresql://user:password@host:5432/medora."""

from __future__ import annotations

# Name under which migrate.py hands the address to Alembic's env.py.
DATABASE_URL_OPTION = "medora_database_url"

PLAIN_PREFIX = "postgresql://"
SQLALCHEMY_PREFIX = "postgresql+psycopg://"


def to_sqlalchemy_url(database_url: str) -> str:
    """Rewrite a normal PostgreSQL address into the form SQLAlchemy (used by Alembic) needs.

    SQLAlchemy wants the name of the Python driver in the address. Without it, SQLAlchemy looks for the old
    psycopg2 driver, which medoRa does not install.

    Args:
        database_url: Address starting with postgresql:// or postgresql+psycopg://.

    Returns:
        The same address starting with postgresql+psycopg://.

    Raises:
        ValueError: If the address is not a PostgreSQL address. The address itself is not repeated in the
            message, because it can contain a password.
    """
    if database_url.startswith(SQLALCHEMY_PREFIX):
        return database_url
    if database_url.startswith(PLAIN_PREFIX):
        return SQLALCHEMY_PREFIX + database_url.removeprefix(PLAIN_PREFIX)
    raise ValueError("the database address must start with postgresql://")
