"""Connects Alembic to the database. Alembic runs this file every time migrations are applied.

A migration is one numbered step that changes the database's structure, for example "add the suppliers table".
The steps live in the versions/ folder. The database remembers which step it is at, so running the
migrations again only applies the new ones.

There is no automatic comparison with Python model classes here (target_metadata is None): the migrations are
the only description of the tables, so there is nothing that could disagree with them.
"""

from alembic import context
from sqlalchemy import create_engine, pool

from cloud.database.urls import DATABASE_URL_OPTION, to_sqlalchemy_url


def run_migrations() -> None:
    """Open one connection and run the requested migrations inside one transaction.

    PostgreSQL can undo structure changes. If any step fails, the whole run is rolled back, and the database is
    never left halfway between two versions.

    Raises:
        RuntimeError: If no database address was given.
    """
    database_url = context.config.get_main_option(DATABASE_URL_OPTION)
    if not database_url:
        # `alembic upgrade head` in a terminal: the address is passed as `-x url=postgresql://...`.
        database_url = context.get_x_argument(as_dictionary=True).get("url")
    if not database_url:
        raise RuntimeError(
            "no database address: use `python -m cloud.database.migrate`, or alembic -x url=..."
        )

    engine = create_engine(to_sqlalchemy_url(database_url), poolclass=pool.NullPool)
    with engine.connect() as connection:
        context.configure(connection=connection, target_metadata=None)
        with context.begin_transaction():
            context.run_migrations()


run_migrations()
