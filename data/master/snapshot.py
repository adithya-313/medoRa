"""Write and read snapshots: a folder of CSV files whose fingerprint depends on nothing but the content.

"Same input, same fingerprint" needs care, because three things change without meaning anything: the order of the rows, the
line endings of the computer, and the time of the run. Therefore rows are sorted, lines always end with a single newline,
and no file contains the time of the run. (retrieved_at is data: it says when a person or job read the source.)

manifest.json lists the fingerprint of every file. The fingerprint of the snapshot is calculated from that list, so one
changed cell anywhere changes it.

DVC (Data Version Control) keeps old snapshots: git stores only a small text file with the fingerprint, DVC stores the data.
"""

from __future__ import annotations

import csv
import dataclasses
import hashlib
import io
import json
from pathlib import Path

from data.master.tables import SHAPES, Row, Tables, key_of

MANIFEST = "manifest.json"


@dataclasses.dataclass(frozen=True)
class Manifest:
    """The table of contents of a snapshot.

    Attributes:
        sha256: Fingerprint of the whole snapshot.
        files: Fingerprint of each CSV file.
        rows: Number of rows of each table.
    """

    sha256: str
    files: dict[str, str]
    rows: dict[str, int]


def table_as_csv(table: str, rows: list[Row]) -> str:
    """Write rows as CSV text, sorted by their key."""
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=SHAPES[table].columns, lineterminator="\n")
    writer.writeheader()
    for row in sorted(rows, key=lambda row: key_of(table, row)):
        writer.writerow(row)
    return text.getvalue()


def make_manifest(contents: dict[str, str], tables: Tables) -> Manifest:
    """Calculate the fingerprints of all files and of the whole.

    Args:
        contents: CSV text of each table.
        tables: The same tables as rows, for counting.
    """
    files = {table: hashlib.sha256(text.encode()).hexdigest() for table, text in sorted(contents.items())}
    together = "\n".join(f"{table} {fingerprint}" for table, fingerprint in files.items())
    rows = {table: len(tables[table]) for table in files}
    return Manifest(hashlib.sha256(together.encode()).hexdigest(), files, rows)


def write_snapshot(tables: Tables, folder: Path) -> Manifest:
    """Write all tables and the manifest into a folder.

    Args:
        tables: Every table from tables.py; quality.py should have accepted them.
        folder: Is created if needed. Files of the same name are replaced.

    Returns:
        The manifest, with the fingerprint of the snapshot.
    """
    folder.mkdir(parents=True, exist_ok=True)
    contents = {table: table_as_csv(table, tables[table]) for table in SHAPES}
    for table, text in contents.items():
        # newline="" stops Windows from turning every line ending into two characters.
        (folder / f"{table}.csv").write_text(text, encoding="utf-8", newline="")
    manifest = make_manifest(contents, tables)
    manifest_text = json.dumps(dataclasses.asdict(manifest), indent=2, sort_keys=True) + "\n"
    (folder / MANIFEST).write_text(manifest_text, encoding="utf-8", newline="")
    return manifest


def read_snapshot(folder: Path) -> tuple[Tables, Manifest]:
    """Read a snapshot and check that no file was changed since it was written.

    Raises:
        ValueError: If a file does not fit the manifest any more.
    """
    tables: Tables = {}
    contents: dict[str, str] = {}
    for table in SHAPES:
        with (folder / f"{table}.csv").open(encoding="utf-8", newline="") as file:
            contents[table] = file.read()
        tables[table] = list(csv.DictReader(io.StringIO(contents[table])))
    stored = Manifest(**json.loads((folder / MANIFEST).read_text(encoding="utf-8")))
    actual = make_manifest(contents, tables)
    if actual != stored:
        changed = [table for table in SHAPES if actual.files[table] != stored.files.get(table)]
        raise ValueError(f"the snapshot in {folder} was changed after it was written: {changed or MANIFEST}")
    return tables, stored
