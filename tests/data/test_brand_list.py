"""Reading the government's list of medicine brands. The generic names are written as in the real list."""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from data.master.__main__ import build
from data.master.brands import (
    ONE_PIECE,
    PER_UNITS,
    UNITS,
    Ingredient,
    UnreadableBrandsError,
    composition_text,
    dosage_form,
    read_generic_name,
    read_ingredient,
    salt_for,
)
from data.master.quality import QualityError, check_quality
from tests.support.brand_package import HEADINGS, write_package

pytestmark = pytest.mark.unit

SPELLINGS = {
    "paracetamol": "Paracetamol",
    "acetaminophen": "Paracetamol",
    "tramadol": "Tramadol",
    "diclofenac sodium": "Diclofenac sodium",
}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Acetaminophen 650 mg", ("Acetaminophen", "650", "mg", "")),
        ("clavulanic acid (as clavulanate potassium) 125 mg", ("clavulanic acid", "125", "mg", "")),
        ("Cefixime 100 mg/5 mL", ("Cefixime", "100", "mg", "5ml")),
        ("Insulin glargine 100 unit/mL", ("Insulin glargine", "100", "unit", "1ml")),
        ("Hydroquinone 20 mg/1 g", ("Hydroquinone", "20", "mg", "1g")),
        ("Budesonide 200 microgram/actuation", ("Budesonide", "200", "mcg", "")),
        ("Ceftriaxone (as ceftriaxone sodium) 1 g/1 each", ("Ceftriaxone", "1", "g", "")),
        ("Benzylpenicillin 5 million unit", ("Benzylpenicillin", "5000000", "unit", "")),
        ("Calcitriol 250 nanogram", ("Calcitriol", "0.25", "mcg", "")),
        ("Glucose 1,000 mg", ("Glucose", "1000", "mg", "")),
        (
            "Vitamin B12 500 mcg",
            ("Vitamin B12", "500", "mcg", ""),
        ),  # the number in the name is not the strength
    ],
)
def test_one_ingredient_is_read(text: str, expected: tuple[str, str, str, str]) -> None:
    """Name, amount, our unit, and what the amount refers to."""
    assert read_ingredient(text) == Ingredient(*expected)


@pytest.mark.parametrize(
    "text",
    ["Paracetamol", "Paracetamol 500", "Paracetamol 0 mg", "Paracetamol 5 spoon", "Paracetamol 5 mg/2 sachet", "Paracetamol 5 mg/3 week", "500 mg", ""],
)  # fmt: skip
def test_an_unclear_ingredient_is_not_guessed(text: str) -> None:
    """Missing numbers, unknown units and unclear references give None."""
    assert read_ingredient(text) is None


def test_the_word_and_inside_a_name_does_not_separate() -> None:
    """ "Senna leaf and pod" is one ingredient, because no number stands before the next "and"."""
    found = read_generic_name(
        "Senna leaf and pod 10 mg and paracetamol 500 mg oral tablet", "Oral tablet", wanted_number=2
    )
    assert found is not None
    assert [ingredient.name for ingredient in found] == ["Senna leaf and pod", "paracetamol"]


def test_a_wrong_number_of_ingredients_is_not_accepted() -> None:
    """The table says three ingredients, the name shows two. One is missing, so nobody may rely on the two."""
    name = "Amoxicillin 500 mg and clavulanic acid 125 mg oral tablet"
    assert read_generic_name(name, "Oral tablet", wanted_number=2) is not None
    assert read_generic_name(name, "Oral tablet", wanted_number=3) is None
    assert read_generic_name(name, "Oral capsule", wanted_number=2) is None
    # Two ingredients are clear and two are wanted, but there is a rest that nobody can read.
    assert (
        read_generic_name(f"{name[: -len(' oral tablet')]} and herbs oral tablet", "Oral tablet", 2) is None
    )


@given(
    parts=st.lists(
        st.tuples(
            st.from_regex(r"[A-Z][a-z]{3,10}( [a-z]{3,8})?", fullmatch=True).filter(lambda name: " and" not in name),
            st.integers(1, 99_999),
            st.sampled_from(sorted(UNITS)),
            st.sampled_from(["", *(f"/5 {unit}" for unit in PER_UNITS), *(f"/1 {piece}" for piece in ONE_PIECE)]),
        ),
        min_size=1,
        max_size=7,
    )
)  # fmt: skip
def test_no_ingredient_is_lost_whatever_the_combination(parts: list[tuple[str, int, str, str]]) -> None:
    """Always true: what was written into a name comes out again, in the same order and number."""
    name = " and ".join(f"{salt} {amount} {unit}{per}" for salt, amount, unit, per in parts) + " oral tablet"
    found = read_generic_name(name, "Oral tablet", wanted_number=len(parts))
    assert found is not None
    assert [ingredient.name for ingredient in found] == [salt for salt, *_ in parts]
    assert [ingredient.unit for ingredient in found] == [UNITS[unit][0] for _, _, unit, _ in parts]


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("Acetaminophen", "Paracetamol"),  # the American name
        ("tramadol hydrochloride", "Tramadol"),
        ("Diclofenac sodium", "Diclofenac sodium"),  # known with its bound form, so that name is kept
        ("zinc sulfate", "Zinc sulfate"),  # not "Zinc"
        ("Sodium citrate", "Sodium citrate"),
        ("montelukast sodium", "Montelukast"),
        ("cefuroxime axetil", "Cefuroxime axetil"),
        ("ciprofloxacin hydrochloride monohydrate", "Ciprofloxacin"),
        ("sodium", "Sodium"),
        ("levothyroxine sodium anhydrous", "Levothyroxine"),
        ("potassium sodium tartrate", "Potassium sodium tartrate"),
        ("dibasic sodium phosphate", "Dibasic sodium phosphate"),
        ("ceftazidime pentahydrate", "Ceftazidime"),
    ],
)
def test_an_ingredient_finds_its_salt(printed: str, expected: str) -> None:
    """A law names "Tramadol"; the list prints "tramadol hydrochloride". Both must meet."""
    assert salt_for(printed, SPELLINGS) == expected


def test_two_layers_of_the_same_salt_are_added() -> None:
    """A tablet with a fast and a slow layer of paracetamol contains both. Different units cannot be added."""
    layer = Ingredient("Acetaminophen", "325", "mg", "")
    assert composition_text([layer, layer], SPELLINGS) == "Paracetamol 650 mg"
    assert composition_text([layer, Ingredient("Paracetamol", "1", "g", "")], SPELLINGS) == ""
    assert composition_text([layer, Ingredient("Paracetamol", "325", "mg", "5ml")], SPELLINGS) == ""


@pytest.mark.parametrize(
    ("printed", "expected"),
    [
        ("Film-coated oral tablet", "tablet"),
        ("Gastro-resistant and prolonged-release oral capsule", "capsule"),
        ("Powder for solution for injection", "injection"),
        ("Solution for infusion", "injection"),
        ("Powder for oral suspension", "oral_liquid"),
        ("Oral drops", "drops"),
        ("Cutaneous cream", "topical"),
        ("Eye ointment", "other"),  # Schedule H1 does not exempt eye, ear and nose medicines
        ("Prolonged-release transdermal patch", "other"),
        ("Vaginal gel", "other"),
        ("Rectal suppository", "other"),
    ],
)
def test_dosage_forms(printed: str, expected: str) -> None:
    """Only skin medicines may be called topical, because that word takes Schedule H1 away."""
    assert dosage_form(printed) == expected


def test_a_whole_package_becomes_a_snapshot(tmp_path: Path) -> None:
    """From the ZIP file to checked tables, with the document and the fingerprint of the file."""
    tables = build(None, None, None, write_package(tmp_path / "brands.zip"))
    compositions = {
        row["trade_name"] + row["dosage_form"]: row["composition"] for row in tables["brand_medicines"]
    }
    assert compositions["Testpartablet"] == "Paracetamol 650 mg"
    assert compositions["Testclavtablet"] == "Amoxicillin 500 mg|Clavulanic acid 125 mg"
    assert compositions["Testceforal_liquid"] == "Cefixime 100 mg/5ml"
    assert compositions["Testoddtablet"] == ""
    assert {row["supplier"] for row in tables["brand_medicines"]} == {"Example Pharma"}
    new_salts = {row["name"] for row in tables["salts"] if row["document_key"] == "cdci-2026-12"}
    assert "Moxifloxacin" not in new_salts
    assert new_salts == {"Newmedicin"}
    assert "Paracetamol" not in new_salts
    document = next(row for row in tables["documents"] if row["document_key"] == "cdci-2026-12")
    assert (len(document["content_sha256"]), document["is_official_copy"]) == (64, "true")


@pytest.mark.parametrize(
    "headings",
    [
        {"BrandMaster.txt": HEADINGS["BrandMaster.txt"].replace("Brand Name\tProduct Identifier", "Product Identifier\tBrand Name")},
        {"GenericMaster.txt": "Identifier"},
    ],
)  # fmt: skip
def test_a_changed_package_is_refused(tmp_path: Path, headings: dict[str, str]) -> None:
    """Moved columns would turn makers into medicines without anybody noticing."""
    with pytest.raises(UnreadableBrandsError, match="has the columns"):
        build(None, None, None, write_package(tmp_path / "brands.zip", headings=headings))


def test_a_brand_with_an_unknown_salt_or_unit_does_not_pass(tmp_path: Path) -> None:
    """The quality rules look at brands as strictly as at laws."""
    tables = build(None, None, None, write_package(tmp_path / "brands.zip"))
    good = tables["brand_medicines"][0]["composition"]
    for wrong in ("Unknownium 5 mg", "Paracetamol 650 spoons", "Paracetamol", "Paracetamol 650 mg|"):
        tables["brand_medicines"][0]["composition"] = wrong
        with pytest.raises(QualityError, match="brand_medicines"):
            check_quality(tables)
    tables["brand_medicines"][0]["composition"] = good
    check_quality(tables)
