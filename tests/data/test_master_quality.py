"""The hand-checked files, the quality rules, the snapshots and the comparison of two snapshots."""

from __future__ import annotations

import copy
import os
import random
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from hypothesis import given
from hypothesis import strategies as st

from data.master.curated import CURATED_FOLDER, read_curated, read_yaml, spelling_key
from data.master.difference import compare, is_unusual_price, report
from data.master.quality import QualityError, check_quality
from data.master.snapshot import read_snapshot, write_snapshot
from data.master.tables import SHAPES, Row, Tables

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def original() -> Tables:
    """The real files, read once."""
    return read_curated()


@pytest.fixture
def tables(original: Tables) -> Tables:
    """A copy that a test may damage."""
    return copy.deepcopy(original)


def ceiling(key: str, price_paise: str) -> Row:
    """One price ceiling."""
    return {
        "ceiling_key": key,
        "medicine": "Paracetamol",
        "strength_text": "Tablet 500 mg",
        "price_unit": "1 Tablet",
        "price_paise": price_paise,
        "dosage_form": "tablet",
        "strengths": "Paracetamol 500 mg",
        "document_key": "nlem-2022",
    }


@pytest.mark.parametrize(
    ("document", "last_number"),
    [
        ("prohibited-list-2021", 518),
        ("fdc-ban-2023", 14),
        ("fdc-ban-2024", 156),
        ("nimesulide-2025", 1),
        ("fdc-ban-2024-etodolac", 1),
        ("fdc-restricted-2024", 2),
        ("fdc-ban-2026", 16),
    ],
)
def test_no_line_of_a_ban_list_is_forgotten(document: str, last_number: int) -> None:
    """Every number of the official list is either entered or named with the reason why it is not, and never both."""
    text = (CURATED_FOLDER / "banned_combinations.yaml").read_text(encoding="utf-8")
    groups = [group for group in read_yaml(text)["groups"] if group["document"] == document]
    assert len(groups) == 1
    entered = {ban["list_number"] for ban in groups[0]["bans"]}
    left_out = [number for part in groups[0].get("not_entered", []) for number in part["list_numbers"]]
    assert entered.isdisjoint(left_out)
    assert sorted([*entered, *left_out]) == list(range(1, last_number + 1))
    assert all(part["reason"] for part in groups[0].get("not_entered", []))


def test_notifications_of_the_big_lists_have_no_gap(tables: Tables) -> None:
    """The gazette numbers of 2024 and 2023 follow each other. A misread digit would leave a hole."""
    for document, first, last in (
        ("fdc-ban-2024", 3285, 3440),
        ("fdc-ban-2023", 2394, 2407),
        ("fdc-ban-2026", 3068, 3083),
    ):
        rows = [row for row in tables["banned_combinations"] if row["document_key"] == document]
        numbers = {int(re.sub(r"S\.O\. (\d+)\(E\).*", r"\1", row["notification"])) for row in rows}
        assert numbers == set(range(first, last + 1))


def test_the_real_files_pass_every_rule(tables: Tables) -> None:
    """What is in the repository can be loaded."""
    check_quality(tables)
    h1 = [row for row in tables["schedule_rules"] if row["flag"] == "schedule_h1"]
    assert len(h1) == 52  # the 52 numbered entries of Schedule H1


@pytest.mark.parametrize(
    ("table", "column", "wrong"),
    [
        ("sources", "terms", ""),
        ("documents", "source_url", "somewhere"),
        ("documents", "effective_date", "9 January 2027"),
        ("documents", "notification_or_edition", " "),
        ("documents", "content_sha256", "abc"),
        ("documents", "source_key", "abdm"),  # may not be loaded yet
        ("salts", "document_key", "unknown"),
        ("salts", "document_key", ""),
        ("salt_spellings", "spelling", "Capital Letters"),
        ("schedule_rules", "salt", "Unknownium"),
        ("schedule_rules", "drug_class", "vaccine"),  # then the rule has two subjects
        ("schedule_rules", "flag", "schedule_h9"),
        ("schedule_rules", "ends_on", "2000-01-01"),
        ("banned_combinations", "salts", "Amoxicillin"),
        ("banned_combinations", "salts", "Amoxicillin|Unknownium"),
        ("banned_combinations", "strengths", "50 mg"),  # one strength for two salts
        ("banned_combinations", "strengths", "50|125"),
        ("banned_combinations", "only_form", "dispersible"),
        ("banned_combinations", "covers", ""),
        ("banned_combinations", "above_strength", "true"),  # a limit without a strength
        ("jan_aushadhi_products", "mrp_paise", "0"),  # an unknown price is empty
        ("gst_rates", "rate_basis_points", "1200"),  # the 12% rate ended in September 2025
        ("gst_rates", "hsn_code", "30"),
        ("category_templates", "rate_key", "unknown"),
        ("category_templates", "device_class", "E"),
        ("price_ceilings", "price_paise", "0"),
        ("price_ceilings", "price_paise", "7.54"),
        ("price_ceilings", "strengths", ""),
        ("price_ceilings", "strengths", "Unknownium 500 mg"),
    ],
)
def test_one_wrong_cell_is_found(tables: Tables, table: str, column: str, wrong: str) -> None:
    """Each rule notices its own kind of mistake."""
    tables["price_ceilings"] = [ceiling("0001", "93")]
    tables["jan_aushadhi_products"] = [
        {
            "drug_code": "1",
            "generic_name": "Test",
            "unit_size": "10's",
            "mrp_paise": "",
            "group_name": "",
            "document_key": "nlem-2022",
        }
    ]
    check_quality(tables)
    tables[table][0][column] = wrong
    with pytest.raises(QualityError):
        check_quality(tables)


def test_double_rows_and_unknown_columns_are_found(tables: Tables) -> None:
    """Two rows with one key would make the result depend on their order."""
    tables["gst_rates"].append(dict(tables["gst_rates"][0]))
    with pytest.raises(QualityError, match="gst_rates"):
        check_quality(tables)


def test_all_problems_are_listed_at_once(tables: Tables) -> None:
    """Somebody who corrects a file wants the whole list, not one mistake per attempt."""
    tables["salts"][0]["document_key"] = "wrong-1"
    tables["gst_rates"][0]["rate_basis_points"] = "1200"
    with pytest.raises(QualityError) as caught:
        check_quality(tables)
    assert "wrong-1" in str(caught.value) and "1200" in str(caught.value)


def test_a_misspelt_word_or_a_shared_spelling_in_a_file_stops_the_build(tmp_path: Path) -> None:
    """Mistakes in the YAML files that would otherwise be lost silently."""
    folder = tmp_path / "curated"
    shutil.copytree(CURATED_FOLDER, folder)
    rates = folder / "gst_rates.yaml"
    text = rates.read_text(encoding="utf-8")
    rates.write_text(text.replace("covers:", "cover:", 1), encoding="utf-8")
    with pytest.raises(ValueError, match="cover"):
        read_curated(folder)
    rates.write_text(text, encoding="utf-8")
    bans = folder / "banned_combinations.yaml"
    text = bans.read_text(encoding="utf-8")
    bans.write_text(text.replace("only_form:", "only_from:", 1), encoding="utf-8")
    with pytest.raises(ValueError, match="only_from"):
        read_curated(folder)
    bans.write_text(text, encoding="utf-8")
    controlled = folder / "controlled_medicines.yaml"
    text = controlled.read_text(encoding="utf-8")
    controlled.write_text(text + "  - {number: x, name: Tramadol}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Tramadol is listed twice"):
        read_curated(folder)
    controlled.write_text(text, encoding="utf-8")
    salts = yaml.safe_load((folder / "salts.yaml").read_text(encoding="utf-8"))
    salts["salts"][0]["aliases"] = ["PARACETAMOL"]
    (folder / "salts.yaml").write_text(yaml.safe_dump(salts), encoding="utf-8")
    with pytest.raises(ValueError, match="belongs to both"):
        read_curated(folder)


def test_a_controlled_medicine_names_the_list_it_stands_in() -> None:
    """Etizolam is in the schedule of the act, Fentanyl only in the separate list of narcotic medicines."""
    classes = read_curated()["salt_classes"]
    lists = {
        row["salt"]: row["document_key"] for row in classes if row["drug_class"] == "narcotic_psychotropic"
    }
    assert lists["Etizolam"] == "ndps-act"
    assert lists["Fentanyl"] == "narcotic-list-1993"


def test_spellings_are_compared_without_case_and_punctuation() -> None:
    """The gazette writes "D-Penthenol", somebody else "d penthenol"."""
    assert spelling_key("  D-Penthenol ") == spelling_key("d penthenol") == "d penthenol"


# --- Snapshots


@given(st.integers(min_value=0))
def test_the_order_of_rows_never_changes_the_fingerprint(
    tmp_path_factory: pytest.TempPathFactory, seed: int
) -> None:
    """Same facts, same fingerprint, however they were collected."""
    tables = read_curated()
    chance = random.Random(seed)  # noqa: S311 - the order needs no secrecy
    first = write_snapshot(tables, tmp_path_factory.mktemp("first"))
    for rows in tables.values():
        chance.shuffle(rows)
    assert write_snapshot(tables, tmp_path_factory.mktemp("second")) == first


def test_one_changed_cell_changes_the_fingerprint(tables: Tables, tmp_path: Path) -> None:
    """Otherwise the fingerprint would prove nothing."""
    before = write_snapshot(tables, tmp_path / "a")
    tables["pack_code_fields"][0]["field_name"] += "."
    after = write_snapshot(tables, tmp_path / "b")
    assert before.sha256 != after.sha256
    assert [table for table in SHAPES if before.files[table] != after.files[table]] == ["pack_code_fields"]


def test_a_snapshot_comes_back_as_written_and_notices_changes(tables: Tables, tmp_path: Path) -> None:
    """Reading gives the same rows; a file edited by hand is refused."""
    manifest = write_snapshot(tables, tmp_path)
    loaded, stored = read_snapshot(tmp_path)
    assert stored == manifest
    assert compare(tables, loaded) == []
    file = tmp_path / "gst_rates.csv"
    file.write_text(file.read_text(encoding="utf-8").replace(",500,", ",0,", 1), encoding="utf-8", newline="")
    with pytest.raises(ValueError, match="gst_rates"):
        read_snapshot(tmp_path)


def test_dvc_gives_equal_snapshots_the_same_hash(tables: Tables, tmp_path: Path) -> None:
    """Exit gate: the version control for data sees two builds of the same input as the same data."""

    def dvc(*arguments: str) -> None:
        environment = os.environ | {"DVC_NO_ANALYTICS": "1"}
        subprocess.run(["dvc", *arguments], cwd=tmp_path, check=True, capture_output=True, env=environment)

    dvc("init", "--no-scm", "--quiet")
    for name in ("one", "two"):
        write_snapshot(tables, tmp_path / name)
        dvc("add", "--quiet", name)
    hashes = [
        yaml.safe_load((tmp_path / f"{name}.dvc").read_text(encoding="utf-8"))["outs"][0]["md5"]
        for name in ("one", "two")
    ]
    assert hashes[0] == hashes[1]
    # The hash in the repository belongs to today's files. If this fails after a change of the YAML files, run the build
    # and dvc commands from data/README.md; the new hash then shows up in the pull request.
    committed = yaml.safe_load(Path("data/master/snapshots/curated.dvc").read_text(encoding="utf-8"))
    assert committed["outs"][0]["md5"] == hashes[0]


# --- Comparison


def test_the_report_names_new_bans_rules_and_prices(tables: Tables) -> None:
    """The three things a shop has to act on come first and in plain words."""
    before, after = copy.deepcopy(tables), tables
    before["banned_combinations"].pop(0)
    before["price_ceilings"] = [ceiling("0001", "93"), ceiling("0002", "205")]
    after["price_ceilings"] = [ceiling("0001", "94"), ceiling("0002", "20500")]
    after["pack_code_fields"].pop()
    lines = report(before, after).splitlines()
    assert lines[0] == "4 difference(s)"
    assert lines[1].startswith("NEW BAN from 2026-06-15: Acetyl Salicylic Acid + Ethoheptazine")
    assert lines[2] == "PRICE Paracetamol, Tablet 500 mg: ₹0.93 -> ₹0.94"
    assert lines[3].startswith("PRICE Paracetamol, Tablet 500 mg: ₹2.05 -> ₹205.00") and "unusual" in lines[3]
    assert lines[4] == "removed pack_code_fields 9"


@pytest.mark.parametrize(
    ("new_price", "unusual"), [("1200", False), ("1201", True), ("800", False), ("799", True)]
)
def test_a_price_change_over_20_percent_is_unusual(tables: Tables, new_price: str, unusual: bool) -> None:
    """The limit works in both directions."""
    before, after = copy.deepcopy(tables), tables
    before["price_ceilings"], after["price_ceilings"] = [ceiling("1", "1000")], [ceiling("1", new_price)]
    assert is_unusual_price(compare(before, after)[0]) is unusual


def test_equal_snapshots_have_no_differences(tables: Tables) -> None:
    """No change, no noise."""
    assert report(tables, copy.deepcopy(tables)) == "No differences.\n"
