"""Read alert lists into the database.

    python -m cloud.recalls pull --database postgresql://...                             fetch the last three months from the CDSCO
    python -m cloud.recalls import nsq-2026-11-cdsco.csv ... --database postgresql://... read saved files

"pull" is meant to run every hour. Reading a list twice adds nothing. The database compares every new alert with the shelves of all
pharmacies at once. Saved files must have the page's own column titles; they are the way out when the page cannot be reached.

Needs a database login that sees all pharmacies, like the migrations. The API never runs this.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg

from cloud.recalls.download import download
from cloud.recalls.inbox import import_alerts
from cloud.recalls.readers import Alert, read_cdsco_csv

INDIA = timezone(timedelta(hours=5, minutes=30))
CDSCO_PAGE = "https://cdsco.gov.in/opencms/opencms/en/Notifications/nsq-drugs/"


# What was read: name of the list, its alerts, and one sentence for every row that was left out.
ReadList = tuple[str, list[Alert], list[str]]


def store(database: str, lists: Sequence[ReadList]) -> int:
    """Store the alerts and print what happened. Returns 0 if everything was read, 3 if some rows had to be left out."""
    skipped = 0
    with psycopg.connect(database) as connection:
        for name, alerts, left_out in lists:
            result = import_alerts(connection, alerts)
            print(
                f"{name}: {result.new_alerts} new, {result.known_alerts} known, "
                f"{result.frozen_batches} batches frozen, {result.possible_batches} to look at"
            )
            for sentence in left_out:
                print(f"  left out: {sentence}")
            skipped += len(left_out)
    return 3 if skipped else 0


def main(arguments: Sequence[str]) -> int:
    """Run the command. Returns 0 if everything was read, 3 if some rows had to be left out."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    pulling = commands.add_parser("pull", help="fetch the lists from the CDSCO")
    pulling.add_argument("--months", type=int, choices=range(1, 13), default=3)
    reading = commands.add_parser("import", help="read saved lists")
    reading.add_argument("files", nargs="+", type=Path)
    reading.add_argument("--url", default=CDSCO_PAGE, help="address of the page the files come from")
    for command in (pulling, reading):
        command.add_argument("--database", required=True)
    options = parser.parse_args(arguments)

    # Everything is read before anything is stored. A broken list then changes nothing.
    if options.command == "pull":
        return store(options.database, download(datetime.now(INDIA).date(), options.months))
    lists = [
        (file.name, *read_cdsco_csv(file.read_text(encoding="utf-8"), options.url)) for file in options.files
    ]
    return store(options.database, lists)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
