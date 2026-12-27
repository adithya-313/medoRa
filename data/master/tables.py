"""The tables of a master data snapshot: their columns, and which columns identify a row.

A snapshot is a folder with one CSV file per table below. It holds text only, so that anybody can open it, and names
instead of database IDs, so that it means the same in every database. loader.py turns names into IDs.

Read next: curated.py (where the hand-checked rows come from), official.py (rows read from official PDFs), snapshot.py.
"""

from __future__ import annotations

import dataclasses

# One row: column name -> text. An empty text means "not known" or "does not apply".
Row = dict[str, str]
# All rows of a snapshot: table name -> rows.
Tables = dict[str, list[Row]]


@dataclasses.dataclass(frozen=True)
class TableShape:
    """What a snapshot table looks like.

    Attributes:
        columns: All columns in the order of the CSV file.
        key: The columns that identify a row. Two rows with the same key are an error, and the comparison of two snapshots
            uses the key to tell "changed" from "removed and added".
        has_document: True if every row must name the document it comes from.
    """

    columns: tuple[str, ...]
    key: tuple[str, ...]
    has_document: bool = True


SHAPES: dict[str, TableShape] = {
    "sources": TableShape(
        (
            "source_key",
            "title",
            "publisher",
            "terms",
            "terms_url",
            "may_load",
            "may_redistribute",
            "legal_review",
        ),
        ("source_key",),
        has_document=False,
    ),
    "documents": TableShape(
        (
            "document_key",
            "source_key",
            "source_url",
            "notification_or_edition",
            "published_on",
            "effective_date",
            "retrieved_at",
            "is_official_copy",
            "content_sha256",
        ),
        ("document_key",),
        has_document=False,
    ),
    "salts": TableShape(("name", "document_key"), ("name",)),
    "salt_spellings": TableShape(("spelling", "salt"), ("spelling",), has_document=False),
    "salt_classes": TableShape(("salt", "drug_class", "document_key"), ("salt", "drug_class")),
    "schedule_rules": TableShape(
        (
            "rule_key",
            "flag",
            "salt",
            "drug_class",
            "more_than_alcohol_percent",
            "more_than_pack_ml",
            "not_for_topical",
            "starts_on",
            "ends_on",
            "document_key",
        ),
        ("rule_key",),
    ),
    "banned_combinations": TableShape(
        # strengths is empty, or names the strength of every salt in the same order, such as "50 mg|125 mg".
        (
            "notification",
            "printed_name",
            "salts",
            "strengths",
            "above_strength",
            "covers",
            "only_form",
            "condition",
            "starts_on",
            "ends_on",
            "document_key",
        ),
        ("notification",),
    ),
    # What is checked at every sale. applies_to and broken_if hold conditions, such as "ban is not none|ban is banned".
    "compliance_rules": TableShape(
        (
            "rule_key",
            "outcome",
            "applies_to",
            "broken_if",
            "reason",
            "remedy",
            "citation",
            "starts_on",
            "ends_on",
            "document_key",
        ),
        ("rule_key", "starts_on"),
    ),
    "pack_code_fields": TableShape(("position", "field_name", "document_key"), ("position",)),
    "gst_rates": TableShape(
        ("rate_key", "hsn_code", "rate_basis_points", "entry", "covers", "document_key"), ("rate_key",)
    ),
    "category_templates": TableShape(
        (
            "parent",
            "name",
            "product_type",
            "rate_key",
            "licence_kind",
            "device_class",
            "is_discreet",
            "document_key",
        ),
        ("parent", "name"),
    ),
    "essential_medicines": TableShape(
        ("nlem_code", "name", "care_levels", "dosage_forms", "salts", "document_key"), ("nlem_code",)
    ),
    "price_ceilings": TableShape(
        (
            "ceiling_key",
            "medicine",
            "strength_text",
            "price_unit",
            "price_paise",
            "dosage_form",
            "strengths",
            "document_key",
        ),
        ("ceiling_key",),
    ),
    # composition looks like "Amoxicillin 500 mg|Clavulanic acid 125 mg"; it is empty if it could not be read safely.
    "brand_medicines": TableShape(
        (
            "brand_code",
            "name",
            "trade_name",
            "supplier",
            "generic_name",
            "printed_form",
            "dosage_form",
            "composition",
            "document_key",
        ),
        ("brand_code",),
    ),
    "jan_aushadhi_products": TableShape(
        ("drug_code", "generic_name", "unit_size", "mrp_paise", "group_name", "document_key"), ("drug_code",)
    ),
}

# Separates several salts in one cell, as in "Amoxicillin|Serratiopeptidase". No salt name contains it.
LIST_SEPARATOR = "|"


def key_of(table: str, row: Row) -> tuple[str, ...]:
    """The values that identify one row of a table."""
    return tuple(row[column] for column in SHAPES[table].key)


def split_list(cell: str) -> list[str]:
    """Take a cell with several names apart. An empty cell gives an empty list, not a list with an empty name."""
    if cell == "":
        return []
    return cell.split(LIST_SEPARATOR)
