"""Read the hand-checked files in data/master/curated/ and turn them into snapshot tables.

These files hold what a person read in official texts: bans, schedules, tax rates, licence terms. They are YAML so that a
change can be reviewed line by line in a pull request.

Read next: snapshot.py, which writes the result; quality.py, which decides whether it is good enough.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

from data.master.tables import LIST_SEPARATOR, SHAPES, Row, Tables

CURATED_FOLDER = Path(__file__).parent / "curated"
# Which YAML file fills which table, and under which word the rows stand in that file.
FILES = {
    "sources": ("licences.yaml", "licences"),
    "documents": ("documents.yaml", "documents"),
    "schedule_rules": ("schedule_rules.yaml", "rules"),
    "compliance_rules": ("compliance_rules.yaml", "rules"),
    "pack_code_fields": ("pack_code_fields.yaml", "fields"),
    "gst_rates": ("gst_rates.yaml", "rates"),
    "category_templates": ("category_templates.yaml", "templates"),
}
# Columns that have a shorter name in the YAML files.
SHORT_NAMES = {
    "documents": {"document_key": "name"},
    "compliance_rules": {"rule_key": "rule"},
    "gst_rates": {"rate_key": "name", "hsn_code": "hsn"},
    "category_templates": {"rate_key": "gst", "is_discreet": "discreet"},
}
TEMPLATE_DOCUMENT = "medora-templates"


def read_yaml(text: str) -> Any:
    """Read YAML text. The C version of the reader does the same as yaml.safe_load, about ten times as fast, if it exists."""
    return yaml.load(text, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))  # noqa: S506 - both are safe loaders


def cell(value: Any) -> str:
    """Write one YAML value as text, always in the same way.

    Example: true becomes "true", a date becomes "2027-01-09", a list becomes "Amoxicillin|Serratiopeptidase".
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return LIST_SEPARATOR.join(cell(part) for part in value)
    if hasattr(value, "isoformat"):  # dates and times
        return str(value.isoformat())
    return " ".join(str(value).split())


def spelling_key(name: str) -> str:
    """Bring a salt name to the form in which spellings are compared: small letters and digits, single spaces.

    Example: "Alpha-Tocopherol  Acetate" becomes "alpha tocopherol acetate".
    """
    return " ".join(re.findall(r"[a-z0-9]+", name.lower()))


def read_rows(folder: Path, table: str) -> list[Row]:
    """Read one YAML file as rows with exactly the columns of its table.

    Raises:
        ValueError: If the file has a word that is not a column. A misspelt column would otherwise be lost silently.
    """
    file_name, top_word = FILES[table]
    entries = read_yaml((folder / file_name).read_text(encoding="utf-8"))[top_word]
    columns = SHAPES[table].columns
    short_names = {"document_key": "document"} | SHORT_NAMES.get(table, {})
    names_in_file = {column: short_names.get(column, column) for column in columns}
    rows: list[Row] = []
    for entry in entries:
        unknown = set(entry) - set(names_in_file.values())
        if unknown:
            raise ValueError(f"{file_name}: unknown word {sorted(unknown)} in {entry}")
        rows.append({column: cell(entry.get(name)) for column, name in names_in_file.items()})
    return rows


def rule_key(row: Row) -> str:
    """Name a schedule rule after what it says, for example "schedule_h1/pregabalin/2026-11-16"."""
    if row["more_than_alcohol_percent"]:
        subject = f"alcohol over {row['more_than_alcohol_percent']} percent"
    else:
        subject = row["salt"] or row["drug_class"]
    return f"{row['flag']}/{spelling_key(subject)}/{row['starts_on']}"


def read_salts(folder: Path) -> Tables:
    """Read salts.yaml into three tables: the salts, their spellings and their classes.

    Raises:
        ValueError: If two salts claim the same spelling. The program could then not tell which one is meant.
    """
    entries = read_yaml((folder / "salts.yaml").read_text(encoding="utf-8"))["salts"]
    tables: Tables = {"salts": [], "salt_spellings": [], "salt_classes": []}
    owner_of: dict[str, str] = {}
    for entry in entries:
        name = entry["name"]
        tables["salts"].append({"name": name, "document_key": entry["document"]})
        for spelling in [name, *entry.get("aliases", [])]:
            key = spelling_key(spelling)
            if owner_of.setdefault(key, name) != name:
                raise ValueError(f"the spelling {spelling!r} belongs to both {owner_of[key]} and {name}")
        if entry.get("antimicrobial"):
            tables["salt_classes"].append(
                {"salt": name, "drug_class": "antimicrobial", "document_key": TEMPLATE_DOCUMENT}
            )
    tables["salt_spellings"] = [{"spelling": key, "salt": name} for key, name in owner_of.items()]
    return tables


def read_bans(folder: Path) -> list[Row]:
    """Read banned_combinations.yaml, where the bans of one official list stand in one group.

    The document and the starting date stand at the group. A ban names its own date only if it differs.

    Raises:
        ValueError: If an entry has a word that is not known.
    """
    groups = read_yaml((folder / "banned_combinations.yaml").read_text(encoding="utf-8"))["groups"]
    columns = SHAPES["banned_combinations"].columns
    rows: list[Row] = []
    for group in groups:
        for entry in group["bans"]:
            unknown = (
                set(entry) - set(columns) - {"list_number"}
            )  # the number is only for people and one test
            if unknown:
                raise ValueError(f"banned_combinations.yaml: unknown word {sorted(unknown)} in {entry}")
            complete = {
                "document_key": group["document"],
                "starts_on": group["starts_on"],
                "covers": "exact",
                "above_strength": False,
            } | entry
            rows.append({column: cell(complete.get(column)) for column in columns})
    return rows


def add_controlled_medicines(folder: Path, tables: Tables) -> None:
    """Put the medicines of controlled_medicines.yaml into the class "narcotic_psychotropic".

    A medicine that is not in salts.yaml becomes a new salt, with the law as its document. Example: Tramadol is known already
    and only gets the class; Etizolam is new. A row may name its own document, because the medicines come from two lists: Fentanyl
    stands in the second one. The others use the document at the top of the file.

    Raises:
        ValueError: If a medicine is listed twice.
    """
    content = read_yaml((folder / "controlled_medicines.yaml").read_text(encoding="utf-8"))
    salt_of = {row["spelling"]: row["salt"] for row in tables["salt_spellings"]}
    done: set[str] = set()
    for entry in content["medicines"]:
        name = entry["name"]
        document = entry.get("document", content["document"])
        salt = salt_of.get(spelling_key(name))
        if salt is None:
            salt = name
            tables["salts"].append({"name": name, "document_key": document})
            for spelling in [name, *entry.get("aliases", [])]:
                salt_of[spelling_key(spelling)] = name
                tables["salt_spellings"].append({"spelling": spelling_key(spelling), "salt": name})
        if salt in done:
            raise ValueError(f"controlled_medicines.yaml: {name} is listed twice")
        done.add(salt)
        tables["salt_classes"].append(
            {"salt": salt, "drug_class": "narcotic_psychotropic", "document_key": document}
        )


def new_salt(tables: Tables, salt_of: dict[str, str], entry: dict[str, Any], document: str) -> str:
    """Find the salt of an entry, or add it with its spellings.

    Example: "Amikacin" with the alias "Amikacin Sulphate" is known from another list already, so only the missing alias is added.

    Returns:
        The name under which medoRa knows the salt.

    Raises:
        ValueError: If a spelling already belongs to another salt.
    """
    spellings = [entry["name"], *entry.get("aliases", [])]
    known = {salt_of[spelling_key(text)] for text in spellings if spelling_key(text) in salt_of}
    if len(known) > 1:
        raise ValueError(f"{entry['name']}: its spellings belong to several salts: {sorted(known)}")
    if known:
        salt = known.pop()
    else:
        salt = entry["name"]
        tables["salts"].append({"name": salt, "document_key": document})
    for text in spellings:
        if spelling_key(text) not in salt_of:
            salt_of[spelling_key(text)] = salt
            tables["salt_spellings"].append({"spelling": spelling_key(text), "salt": salt})
    return salt


def add_schedules(folder: Path, tables: Tables) -> None:
    """Add Schedule H and Schedule X from schedule_h.yaml: one dated rule for every ingredient and for every named group.

    Creams and gels are exempt from Schedule H, except those with a steroid. Schedule X knows no exemption.
    """
    content = read_yaml((folder / "schedule_h.yaml").read_text(encoding="utf-8"))
    document = content["document"]
    salt_of = {row["spelling"]: row["salt"] for row in tables["salt_spellings"]}
    has_class = {(row["salt"], row["drug_class"]) for row in tables["salt_classes"]}
    subjects: list[tuple[str, dict[str, str], bool]] = [
        ("schedule_h", {"drug_class": name}, True) for name in content["classes"]
    ]
    for entry in content["schedule_h"]:
        salt = new_salt(tables, salt_of, entry, document)
        subjects.append(("schedule_h", {"salt": salt}, not entry.get("steroid", False)))
        if entry.get("antimicrobial") and (salt, "antimicrobial") not in has_class:
            tables["salt_classes"].append(
                {"salt": salt, "drug_class": "antimicrobial", "document_key": TEMPLATE_DOCUMENT}
            )
    for entry in content["schedule_x"]:
        subjects.append(("schedule_x", {"salt": new_salt(tables, salt_of, entry, document)}, False))
    empty = dict.fromkeys(SHAPES["schedule_rules"].columns, "")
    for flag, subject, is_exempt_as_cream in subjects:
        tables["schedule_rules"].append(
            empty
            | subject
            | {
                "flag": flag,
                "not_for_topical": cell(is_exempt_as_cream),
                "starts_on": cell(content["starts_on"]),
                "document_key": document,
            }
        )


def read_curated(folder: Path = CURATED_FOLDER) -> Tables:
    """Read all hand-checked files.

    Returns:
        Every table of a snapshot. The tables that only come from official lists are empty.
    """
    tables: Tables = {table: [] for table in SHAPES}
    tables |= read_salts(folder)
    for table in FILES:
        tables[table] = read_rows(folder, table)
    tables["banned_combinations"] = read_bans(folder)
    add_controlled_medicines(folder, tables)
    add_schedules(folder, tables)
    for row in tables["schedule_rules"]:
        row["rule_key"] = rule_key(row)
    for row in tables["category_templates"]:
        # The template itself is our own decision. Only the class of a device is taken from an official list.
        row["document_key"] = row["document_key"] or TEMPLATE_DOCUMENT
    return tables
