"""Read alert lists into the database.

    python -m cloud.recalls import nsq-2026-11-cdsco.csv nsq-2026-11-state.csv --database postgresql://...

The files are the monthly tables of the CDSCO, saved with the page's own column titles. Reading a file twice adds nothing. The database
compares every new alert with the shelves of all pharmacies at once.

Needs a database login that sees all pharmacies, like the migrations. The API never runs this.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

import psycopg

from cloud.recalls.inbox import import_alerts
from cloud.recalls.readers import read_cdsco_csv

CDSCO_PAGE = "https://cdsco.gov.in/opencms/opencms/en/Notifications/nsq-drugs/"


def main(arguments: Sequence[str]) -> int:
    """Run the command. Returns 0 if everything was read, 3 if some rows had to be left out."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    reading = commands.add_parser("import", help="read saved lists")
    reading.add_argument("files", nargs="+", type=Path)
    reading.add_argument("--database", required=True)
    reading.add_argument("--url", default=CDSCO_PAGE, help="address of the page the files come from")
    options = parser.parse_args(arguments)

    # All files are read before anything is stored. A broken file then changes nothing.
    contents = [
        (file, read_cdsco_csv(file.read_text(encoding="utf-8"), options.url)) for file in options.files
    ]
    skipped = 0
    with psycopg.connect(options.database) as connection:
        for file, (alerts, left_out) in contents:
            result = import_alerts(connection, alerts)
            print(
                f"{file.name}: {result.new_alerts} new, {result.known_alerts} known, "
                f"{result.frozen_batches} batches frozen, {result.possible_batches} to look at"
            )
            for sentence in left_out:
                print(f"  left out: {sentence}")
            skipped += len(left_out)
    return 3 if skipped else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
