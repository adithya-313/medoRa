"""Decide whether master data is good enough to become a snapshot.

Two kinds of rules:
- Rules about single cells and columns are written with pandera, a library that checks tables: allowed values, formats,
  no empty cells, no double keys.
- Rules between tables are plain Python below: does the named document exist, is the salt known, does a price ceiling have a
  salt for every strength.

Nothing is repaired here. A problem stops the build with a list of everything that is wrong, because a silently corrected
law or price would be worse than an old one.
"""

from __future__ import annotations

import pandas
import pandera.pandas as pandera

from cloud.compliance.rules import RuleError, rule_from_texts
from data.master.brands import salts_in_composition
from data.master.tables import SHAPES, Row, Tables, key_of, split_list

DATE = r"^\d{4}-\d{2}-\d{2}$"
OPTIONAL_DATE = r"^(\d{4}-\d{2}-\d{2})?$"
YES_NO = r"^(true|false)$"
WHOLE_NUMBER = r"^[1-9]\d*$"
DOSAGE_FORM = r"^(tablet|capsule|oral_liquid|injection|topical|drops|inhaler|other)?$"
# "Amoxicillin 500 mg|Clavulanic acid 125 mg" or "Cefixime 100 mg/5ml"
ONE_SALT = r"[^|]*\S \d+(\.\d+)? (mg|mcg|g|ml|IU|unit)(/\d+(\.\d+)?(ml|g|hour))?"
COMPOSITION = rf"^({ONE_SALT}(\|{ONE_SALT})*)?$"
DRUG_CLASS = r"(antimicrobial|vaccine|narcotic_psychotropic|anticancer)"

# Column rules as patterns, because every cell of a snapshot is text. Columns that are not listed here must only be filled.
PATTERNS: dict[str, dict[str, str]] = {
    "sources": {
        "terms_url": r"^https?://\S+$",
        "may_load": YES_NO,
        "may_redistribute": YES_NO,
        "legal_review": r"^(not_needed|pending|done)$",
    },
    "documents": {
        "source_url": r"^https?://\S+$",
        "published_on": DATE,
        "effective_date": DATE,
        "retrieved_at": r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{2}:\d{2}$",
        "is_official_copy": YES_NO,
        "content_sha256": r"^([0-9a-f]{64})?$",
    },
    "salt_spellings": {"spelling": r"^[a-z0-9]+( [a-z0-9]+)*$"},
    "salt_classes": {"drug_class": f"^{DRUG_CLASS}$"},
    "schedule_rules": {
        "flag": r"^(schedule_h|schedule_h1|schedule_x|qr_code)$",
        "salt": r"^.*$",
        "drug_class": f"^{DRUG_CLASS}?$",
        "more_than_alcohol_percent": r"^(\d{1,2}(\.\d)?)?$",
        "more_than_pack_ml": r"^(\d+)?$",
        "not_for_topical": YES_NO,
        "starts_on": DATE,
        "ends_on": OPTIONAL_DATE,
    },
    "banned_combinations": {
        "covers": r"^(exact|any_medicine|any_combination|at_least)$",
        "strengths": r"^(\d+(\.\d+)? (mg|mcg|g|ml|IU)(\|\d+(\.\d+)? (mg|mcg|g|ml|IU))*)?$",
        "above_strength": YES_NO,
        "only_form": r"^(tablet|capsule|oral_liquid|injection|topical|drops|inhaler|other)?$",
        "condition": r"^.*$",
        "starts_on": DATE,
        "ends_on": OPTIONAL_DATE,
    },
    "compliance_rules": {
        "outcome": r"^(block|warn)$",
        "applies_to": r"^.*$",
        "starts_on": DATE,
        "ends_on": OPTIONAL_DATE,
    },
    "pack_code_fields": {"position": WHOLE_NUMBER},
    "gst_rates": {"hsn_code": r"^(\d{4}|\d{6}|\d{8})$", "rate_basis_points": r"^(0|500|1800|4000)$"},
    "category_templates": {
        "product_type": r"^(rx|otc|wellness|personal_care|sexual_wellness|device|ayush|cold_chain)$",
        "licence_kind": r"^(drug|ayush|food|cosmetic|medical_device|none)$",
        "device_class": r"^[A-D]?$",
        "is_discreet": YES_NO,
    },
    # Salts of an official row may stay empty: then the name could not be read safely, and the build report counts it.
    "essential_medicines": {
        "nlem_code": r"^\d+(\.\d+)+$",
        "care_levels": r"^[PST](,[PST])*$",
        "salts": r"^.*$",
    },
    "price_ceilings": {"price_paise": WHOLE_NUMBER, "dosage_form": DOSAGE_FORM, "strengths": r"^.*$"},
    # Without a generic medicine, the last four cells are empty. The database then says "composition not known".
    "brand_medicines": {
        "brand_code": r"^\d+$",
        "generic_name": r"^.*$",
        "printed_form": r"^.*$",
        "dosage_form": DOSAGE_FORM,
        "composition": COMPOSITION,
    },
    "jan_aushadhi_products": {"mrp_paise": r"^([1-9]\d*)?$", "group_name": r"^.*$"},
}
FILLED = r"\S"


class QualityError(Exception):
    """The data breaks at least one rule. The message lists all of them."""


def schema_for(table: str) -> pandera.DataFrameSchema:
    """Build pandera's description of one table from the patterns above."""
    shape = SHAPES[table]
    patterns = PATTERNS.get(table, {})
    columns = {
        name: pandera.Column(str, pandera.Check.str_matches(patterns[name]) if name in patterns
                             else pandera.Check.str_contains(FILLED))
        for name in shape.columns
    }  # fmt: skip
    return pandera.DataFrameSchema(columns, strict=True, unique=list(shape.key))


def column_problems(table: str, rows: list[Row]) -> list[str]:
    """Check one table with pandera and describe every wrong cell in one line."""
    frame = pandas.DataFrame(rows, columns=list(SHAPES[table].columns), dtype=str)
    try:
        # lazy=True collects all problems instead of stopping at the first one.
        schema_for(table).validate(frame, lazy=True)
    except pandera.errors.SchemaErrors as error:
        cases = error.failure_cases.astype(str)
        return [f"{table}: {case.column}: {case.check}: {case.failure_case!r}" for case in cases.itertuples()]
    return []


def document_problems(tables: Tables) -> list[str]:
    """Every fact must name an existing document, and every document a source that may be loaded."""
    problems: list[str] = []
    loadable = {row["source_key"] for row in tables["sources"] if row["may_load"] == "true"}
    documents = {row["document_key"] for row in tables["documents"]}
    for row in tables["documents"]:
        if row["source_key"] not in loadable:
            problems.append(
                f"documents: {row['document_key']}: the licence register does not allow {row['source_key']}"
            )
    for table, shape in SHAPES.items():
        if not shape.has_document:
            continue
        for row in tables[table]:
            if row["document_key"] not in documents:
                problems.append(f"{table}: {key_of(table, row)}: no document {row['document_key']!r}")
    return problems


def salts_named_in(table: str, row: Row) -> list[str]:
    """Which salts a row mentions. Strengths look like "Amoxicillin 500 mg|Clavulanic acid 125 mg"."""
    if table == "price_ceilings":
        # rsplit from the right: the name itself may contain spaces, the strength is always the last two words.
        return [part.rsplit(" ", 2)[0] for part in split_list(row["strengths"])]
    if table == "brand_medicines":
        return salts_in_composition(row["composition"])
    if table in ("banned_combinations", "essential_medicines"):
        return split_list(row["salts"])
    return [row["salt"]] if row["salt"] else []


def salt_problems(tables: Tables) -> list[str]:
    """Every salt that a rule, ban or price names must be in the list of salts."""
    known = {row["name"] for row in tables["salts"]}
    problems: list[str] = []
    for table in (
        "salt_spellings",
        "salt_classes",
        "schedule_rules",
        "banned_combinations",
        "essential_medicines",
        "price_ceilings",
        "brand_medicines",
    ):
        for row in tables[table]:
            unknown = [salt for salt in salts_named_in(table, row) if salt not in known]
            if unknown:
                problems.append(f"{table}: {key_of(table, row)}: unknown salt {unknown}")
    return problems


def period_problems(tables: Tables) -> list[str]:
    """A rule or ban must not end before it starts. Dates written as 2027-01-09 sort correctly as text."""
    return [
        f"{table}: {key_of(table, row)}: ends before it starts"
        for table in ("schedule_rules", "banned_combinations", "compliance_rules")
        for row in tables[table]
        if row["ends_on"] and row["ends_on"] <= row["starts_on"]
    ]


def subject_problems(tables: Tables) -> list[str]:
    """A schedule rule talks about exactly one thing, and a combination has at least two salts."""
    problems: list[str] = []
    for row in tables["schedule_rules"]:
        subjects = [row["salt"], row["drug_class"], row["more_than_alcohol_percent"]]
        if len([subject for subject in subjects if subject]) != 1:
            problems.append(f"schedule_rules: {row['rule_key']}: needs exactly one subject")
    for row in tables["banned_combinations"]:
        if row["covers"] == "exact" and len(split_list(row["salts"])) < 2:
            problems.append(f"banned_combinations: {row['notification']}: a combination needs two salts")
        if row["strengths"] and len(split_list(row["strengths"])) != len(split_list(row["salts"])):
            problems.append(f"banned_combinations: {row['notification']}: needs a strength for every salt")
        if row["above_strength"] == "true" and not row["strengths"]:
            problems.append(f"banned_combinations: {row['notification']}: a limit needs a strength")
    return problems


def price_and_tax_problems(tables: Tables) -> list[str]:
    """Every category has a known tax rate, and a price ceiling has both form and strengths or neither."""
    problems: list[str] = []
    rates = {row["rate_key"] for row in tables["gst_rates"]}
    for row in tables["category_templates"]:
        if row["rate_key"] not in rates:
            problems.append(f"category_templates: {row['name']}: no GST rate {row['rate_key']!r}")
    for row in tables["price_ceilings"]:
        if bool(row["dosage_form"]) != bool(row["strengths"]):
            problems.append(f"price_ceilings: {row['ceiling_key']}: form and strengths belong together")
    return problems


def compliance_problems(tables: Tables) -> list[str]:
    """Read every compliance rule with the program that uses it at the counter, so that it cannot refuse a rule later."""
    problems: list[str] = []
    for row in tables["compliance_rules"]:
        try:
            rule_from_texts(row | {name: split_list(row[name]) for name in ("applies_to", "broken_if")})
        except (RuleError, ValueError) as error:
            problems.append(f"compliance_rules: {row['rule_key']}: {error}")
    return problems


def check_quality(tables: Tables) -> None:
    """Check all tables.

    Raises:
        QualityError: Listing every problem, not only the first.
    """
    problems: list[str] = []
    for table in SHAPES:
        problems += column_problems(table, tables[table])
    problems += document_problems(tables) + salt_problems(tables)
    problems += period_problems(tables) + subject_problems(tables) + price_and_tax_problems(tables)
    problems += compliance_problems(tables)
    if problems:
        raise QualityError(f"{len(problems)} problem(s):\n" + "\n".join(problems))
