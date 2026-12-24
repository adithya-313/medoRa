"""Create, upgrade or undo medoRa's database tables. This is the only supported way to do it.

    python -m cloud.database.migrate upgrade postgresql://user:password@host/medora
    python -m cloud.database.migrate downgrade postgresql://user:password@host/medora

"upgrade" applies every migration the database does not have yet; running it twice changes nothing.
"downgrade" undoes all of them and DELETES ALL DATA in the tables, so it is meant for tests.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config

from cloud.database.urls import DATABASE_URL_OPTION

MIGRATIONS_FOLDER = Path(__file__).parent / "migrations"


def alembic_config(database_url: str) -> Config:
    """Build Alembic's settings for one database.

    Args:
        database_url: Address of the database to change.
    """
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_FOLDER))
    # Alembic treats % in a setting as a special character; a password may contain one, so it is doubled.
    config.set_main_option(DATABASE_URL_OPTION, database_url.replace("%", "%%"))
    return config


def upgrade(database_url: str, revision: str = "head") -> None:
    """Apply all migrations up to the given one ("head" means the newest)."""
    command.upgrade(alembic_config(database_url), revision)


def downgrade(database_url: str, revision: str = "base") -> None:
    """Undo migrations down to the given one ("base" means before the first). Deletes the tables' data."""
    command.downgrade(alembic_config(database_url), revision)


def main(arguments: list[str]) -> int:
    """Read the command line and run the chosen action. Returns 0; errors stop the program with a traceback."""
    parser = argparse.ArgumentParser(description="Create, upgrade or undo medoRa's database tables.")
    parser.add_argument("action", choices=["upgrade", "downgrade"])
    parser.add_argument("database_url", help="postgresql://user:password@host/name")
    options = parser.parse_args(arguments)
    if options.action == "upgrade":
        upgrade(options.database_url)
    else:
        downgrade(options.database_url)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
