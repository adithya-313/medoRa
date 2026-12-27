"""The commands of the master data pipeline.

    python -m data.master build --out FOLDER                         only the hand-checked files
    python -m data.master build --out FOLDER --download              also downloads the price list and the national list
    python -m data.master build --out FOLDER --prices FILE.pdf --nlem FILE.pdf --jan-aushadhi FILE.csv --brands FILE.zip
    python -m data.master compare OLD_FOLDER NEW_FOLDER              what changed (read this before loading)
    python -m data.master load FOLDER DATABASE_ADDRESS

Getting a file and reading it are separate steps. If an official site is down or refuses programs, a person can download the
file in a browser and pass it with --prices and so on; the result is the same.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import tempfile
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

import httpx

from data.master.brands import read_brands
from data.master.curated import read_curated
from data.master.difference import report
from data.master.loader import load_snapshot
from data.master.official import (
    add_salts_from_nlem,
    read_essential_medicines,
    read_jan_aushadhi,
    read_pdf_tables,
    read_price_ceilings,
)
from data.master.quality import check_quality
from data.master.snapshot import read_snapshot, write_snapshot
from data.master.tables import Row, Tables

DOWNLOAD_SECONDS = 180


@dataclasses.dataclass(frozen=True)
class OfficialFile:
    """One official list that is published as a file.

    Attributes:
        document_key: Name of its document in the snapshot.
        source_key: Its entry in the licence register.
        url: Where it is published. TO USE A NEWER EDITION: change url, edition and the two dates together.
        edition: Notification or edition.
        published_on: Day of publication.
        effective_date: First day on which it applies.
    """

    document_key: str
    source_key: str
    url: str
    edition: str
    published_on: str
    effective_date: str


PRICE_LIST = OfficialFile(
    "nppa-2026",
    "nppa",
    "https://dc.kerala.gov.in/wp-content/uploads/2026/06/NPPA-UPDATED-PRICE-LIST-AS-ON-27-05-2026.pdf",
    "Updated price list as on 27 May 2026 (S.O. 1575(E) and S.O. 1581(E), 25 March 2026)",
    "2026-05-27",
    "2026-04-01",
)
NATIONAL_LIST = OfficialFile(
    "nlem-2022",
    "nlem",
    "https://qps.nhsrcindia.org/sites/default/files/2022-09/nlem2022.pdf",
    "NLEM 2022",
    "2022-09-13",
    "2022-09-13",
)
JAN_AUSHADHI = OfficialFile(
    "jan-aushadhi", "janaushadhi", "https://janaushadhi.gov.in/", "Product list, day of download", "", ""
)

# Only from a file: the site asks for the letters in a picture before it hands the package out.
BRAND_LIST = OfficialFile(
    "cdci-2026-12",
    "cdci",
    "https://www.nrces.in/services/national-releases",
    "Common Drug Codes for India (Flat Files Package), release of 15 December 2026",
    "2026-12-15",
    "2026-12-15",
)


def download(official: OfficialFile, folder: Path) -> Path:
    """Get an official file from its site.

    Raises:
        httpx.HTTPError: If the site does not answer or refuses. Certificates are always checked.
    """
    response = httpx.get(official.url, timeout=DOWNLOAD_SECONDS, follow_redirects=True)
    response.raise_for_status()
    path = folder / f"{official.document_key}.pdf"
    path.write_bytes(response.content)
    return path


def document_row(official: OfficialFile, file: Path) -> Row:
    """Describe a file for the table of documents.

    retrieved_at is the time stamp of the file itself, not of this run. So building twice from the same files gives the same
    snapshot.
    """
    changed = datetime.fromtimestamp(int(file.stat().st_mtime), tz=UTC)
    return {
        "document_key": official.document_key,
        "source_key": official.source_key,
        "source_url": official.url,
        "notification_or_edition": official.edition,
        "published_on": official.published_on or changed.date().isoformat(),
        "effective_date": official.effective_date or changed.date().isoformat(),
        "retrieved_at": changed.isoformat(),
        "is_official_copy": "true",
        "content_sha256": hashlib.sha256(file.read_bytes()).hexdigest(),
    }


def set_document(tables: Tables, row: Row) -> None:
    """Add a document, or replace the hand-written entry of the same name."""
    others = [known for known in tables["documents"] if known["document_key"] != row["document_key"]]
    tables["documents"] = [*others, row]


def build(
    prices: Path | None, nlem: Path | None, jan_aushadhi: Path | None, brands: Path | None = None
) -> Tables:
    """Put a snapshot together from the hand-checked files and the official ones that are at hand.

    Returns:
        Checked tables, ready for write_snapshot. What was left out or needs a look is printed.
    """
    tables = read_curated()
    if nlem is not None:
        set_document(tables, document_row(NATIONAL_LIST, nlem))
        medicines = read_essential_medicines(read_pdf_tables(nlem), NATIONAL_LIST.document_key)
        for salt in add_salts_from_nlem(tables, medicines, NATIONAL_LIST.document_key):
            print(
                f"LOOK AT: {salt} is called an antimicrobial in salts.yaml, but not in section 6 of the list"
            )
        tables["essential_medicines"] = medicines
    if prices is not None:
        set_document(tables, document_row(PRICE_LIST, prices))
        spellings = {row["spelling"]: row["salt"] for row in tables["salt_spellings"]}
        rows, problems = read_price_ceilings(read_pdf_tables(prices), spellings, PRICE_LIST.document_key)
        tables["price_ceilings"] = rows
        with_strength = sum(1 for row in rows if row["strengths"])
        print(f"price ceilings: {len(rows)} read, {with_strength} tied to exact salts and strengths")
        for problem in problems:
            print(f"LEFT OUT: {problem}")
    if jan_aushadhi is not None:
        set_document(tables, document_row(JAN_AUSHADHI, jan_aushadhi))
        tables["jan_aushadhi_products"] = read_jan_aushadhi(jan_aushadhi, JAN_AUSHADHI.document_key)
    if brands is not None:
        # Last, so that the ingredients can be matched with all salts of the other lists.
        set_document(tables, document_row(BRAND_LIST, brands))
        problems = read_brands(brands, tables, BRAND_LIST.document_key)
        readable = sum(1 for row in tables["brand_medicines"] if row["composition"])
        print(f"brands: {len(tables['brand_medicines'])} read, {readable} with all ingredients")
        for problem in problems:
            print(f"COMPOSITION NOT KNOWN: {problem}")
    check_quality(tables)
    return tables


def print_source_counts(tables: Tables) -> None:
    """Show how many facts come from each source."""
    source_of = {row["document_key"]: row["source_key"] for row in tables["documents"]}
    counts = Counter(
        source_of[row["document_key"]]
        for table, rows in tables.items()
        if table != "documents"
        for row in rows
        if "document_key" in row
    )
    for source, number in sorted(counts.items()):
        print(f"{source:12} {number:6} facts")


def main() -> None:
    """Read the command line and run one step."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    steps = parser.add_subparsers(dest="step", required=True)
    build_step = steps.add_parser("build")
    build_step.add_argument("--out", type=Path, required=True)
    build_step.add_argument("--download", action="store_true")
    build_step.add_argument("--prices", type=Path)
    build_step.add_argument("--nlem", type=Path)
    build_step.add_argument("--jan-aushadhi", type=Path)
    build_step.add_argument("--brands", type=Path)
    compare_step = steps.add_parser("compare")
    compare_step.add_argument("before", type=Path)
    compare_step.add_argument("after", type=Path)
    load_step = steps.add_parser("load")
    load_step.add_argument("folder", type=Path)
    load_step.add_argument("database_url")
    options = parser.parse_args()

    if options.step == "compare":
        print(report(read_snapshot(options.before)[0], read_snapshot(options.after)[0]), end="")
    elif options.step == "load":
        print(f"loaded snapshot {load_snapshot(options.database_url, options.folder)}")
    else:
        with tempfile.TemporaryDirectory() as folder:
            prices, nlem = options.prices, options.nlem
            if options.download:
                prices = prices or download(PRICE_LIST, Path(folder))
                nlem = nlem or download(NATIONAL_LIST, Path(folder))
            tables = build(prices, nlem, options.jan_aushadhi, options.brands)
        manifest = write_snapshot(tables, options.out)
        print_source_counts(tables)
        print(f"snapshot {manifest.sha256}")


if __name__ == "__main__":
    main()
