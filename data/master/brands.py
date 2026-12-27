"""Read the government's list of medicine brands: the Common Drug Codes for India (CDCI), flat files package.

The owner downloads the package from the site of the National Resource Centre for EHR Standards. It is a ZIP file with tables
as text, whose columns are separated by tabs. Three of them are needed here:

    BrandMaster    "Moxikind CV 500 mg + 125 mg oral tablet", its maker, and the number of its generic medicine
    GenericMaster  "Amoxicillin 500 mg and clavulanic acid (as clavulanate potassium) 125 mg oral tablet"
    SupplierMaster the makers

The generic name is written by fixed rules, so the ingredients and their strengths can be read from it. That is what this
file does. The result lets medoRa apply bans, Schedule H1 and price ceilings to a brand.

The rule for unclear names: never guess. The number of ingredients that were read must equal the number of ingredient codes
in the table. Otherwise the brand is kept without ingredients, and the database says "composition not known" about it.

Read next: loader.py (load_brands), and migration 0011 (brand_flags).
"""

from __future__ import annotations

import csv
import dataclasses
import io
import re
import zipfile
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path, PurePosixPath

from data.master.curated import spelling_key
from data.master.tables import LIST_SEPARATOR, Tables

# The columns this program relies on. If the publisher changes the files, reading stops instead of mixing up columns.
EXPECTED_COLUMNS = {
    "BrandMaster.txt": ("Identifier", "Brand Name", "Product Identifier", "Supplier Identifier", "Generic Identifier"),
    "GenericMaster.txt": ("Identifier", "Generic Name", "Substance Identifier", "Route of Administration", "Dose Form"),
    "ProductMaster.txt": ("Identifier", "Product Name"),
    "SupplierMaster.txt": ("Identifier", "Supplier Name"),
    "DrugFormMaster.txt": ("Identifier", "Dose Form"),
}  # fmt: skip

# One ingredient: "clavulanic acid (as clavulanate potassium) 125 mg" or "Cefixime 100 mg/5 mL".
# (?P<name>...) gives a part a name, so that the program can ask for "amount" instead of counting brackets.
INGREDIENT = re.compile(
    r"(?P<name>.+?)(?: \(as .+\))? (?P<amount>[\d.,]+) +(?P<unit>[A-Za-z ]+?)"
    r"(?:/(?P<per_amount>[\d.]+)? ?(?P<per_unit>[A-Za-z]+))?"
)
# Units of the list -> (our unit, factor). Example: 2 million unit = 2,000,000 unit.
# "unit" stays its own unit: the list does not say that it always means an international unit.
UNITS = {
    "g": ("g", Decimal(1)),
    "mg": ("mg", Decimal(1)),
    "microgram": ("mcg", Decimal(1)),
    "mcg": ("mcg", Decimal(1)),
    "nanogram": ("mcg", Decimal("0.001")),
    "ng": ("mcg", Decimal("0.001")),
    "cg": ("mg", Decimal(10)),
    "mL": ("ml", Decimal(1)),
    "microliter": ("ml", Decimal("0.001")),
    "uL": ("ml", Decimal("0.001")),
    "nL": ("ml", Decimal("0.000001")),
    "IU": ("IU", Decimal(1)),
    "mIU": ("IU", Decimal("0.001")),
    "unit": ("unit", Decimal(1)),
    "million unit": ("unit", Decimal(1_000_000)),
}
# "2 g/1 vial" and "100 microgram/actuation" say how much is in one piece. That is the normal case, like "per tablet".
ONE_PIECE = {"each", "vial", "sachet", "ampule", "syringe", "actuation"}
PER_UNITS = {"mL": "ml", "g": "g", "hour": "hour", "h": "hour"}

# The dosage forms medoRa's rules know, and the words that give them away. The first line that fits wins, so the order
# matters: "Powder for solution for injection" is an injection, and "Eye drops" are drops.
FORM_WORDS = (
    ("injection", ("injection", "infusion")),
    ("inhaler", ("inhalation", "nebulizer")),
    ("drops", ("drops", "eye solution", "eye suspension", "ear solution", "ear suspension", "nasal solution")),
    # Only the skin. Schedule H1 exempts what is applied to the skin, but not eye, ear and nose medicines, and a patch works
    # in the whole body. Those become "other", which the rules treat as covered.
    ("topical", ("cutaneous", "shampoo")),
    ("oral_liquid", ("oral syrup", "oral suspension", "oral solution", "oral emulsion", "oral elixir")),
    ("tablet", ("tablet",)),
    ("capsule", ("capsule",)),
)  # fmt: skip

# Words at the end of a name that say in which chemical form the ingredient is bound. "Tramadol hydrochloride" is Tramadol to
# the law, so the word is removed until the name is known. Esters such as "axetil" stay, except where the list itself names
# the plain ingredient.
BINDING_WORDS = frozenset(
    "hydrochloride dihydrochloride hydrobromide sodium disodium potassium maleate sulfate sulphate phosphate tartrate "
    "bitartrate citrate fumarate succinate mesylate mesilate besylate acetate nitrate magnesium calcium "
    "monohydrate dihydrate trihydrate pentahydrate hydrate anhydrous".split()
)
# Without the word behind them, these would be something else: "Zinc sulfate" is not "Zinc", "Sodium citrate" is not "Sodium".
NEVER_ALONE = frozenset(
    "sodium potassium calcium magnesium zinc iron ferrous ferric aluminium aluminum copper silver lithium barium bismuth "
    "ammonium manganese selenium hydrogen disodium monobasic dibasic tribasic".split()
)


class UnreadableBrandsError(Exception):
    """The package does not look as expected."""


@dataclasses.dataclass(frozen=True)
class Ingredient:
    """One ingredient of a medicine, as read from the generic name.

    Attributes:
        name: As printed, without the bound form in brackets.
        amount: How much, such as "100". Text, so that no digit changes.
        unit: One of our units, such as mg.
        per: Empty for "per tablet", or what the amount refers to, such as "5ml".
    """

    name: str
    amount: str
    unit: str
    per: str


def plain_number(number: Decimal) -> str:
    """Write a number without zeros at the end and without an exponent: 0.500 gives "0.5", 1E+6 gives "1000000"."""
    text = f"{number:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def read_ingredient(text: str) -> Ingredient | None:
    """Read one ingredient, or return None if any part is not completely clear.

    Examples:
        "clavulanic acid (as clavulanate potassium) 125 mg"  gives clavulanic acid, 125, mg, ""
        "Cefixime 100 mg/5 mL"                               gives Cefixime, 100, mg, "5ml"
        "Benzylpenicillin 5 million unit"                    gives Benzylpenicillin, 5000000, unit, ""
    """
    found = INGREDIENT.fullmatch(text)
    if found is None or found["unit"] not in UNITS:
        return None
    unit, factor = UNITS[found["unit"]]
    amount = Decimal(found["amount"].replace(",", "")) * factor
    if amount <= 0:
        return None
    per = ""
    per_unit = found["per_unit"]
    if per_unit in ONE_PIECE:
        if found["per_amount"] not in (None, "1"):
            return None  # "10 mg/2 sachet" leaves open what one piece contains
    elif per_unit is not None:
        if per_unit not in PER_UNITS:
            return None
        per = plain_number(Decimal(found["per_amount"] or "1")) + PER_UNITS[per_unit]
    return Ingredient(found["name"], plain_number(amount), unit, per)


def read_generic_name(name: str, printed_form: str, wanted_number: int) -> list[Ingredient] | None:
    """Take a generic name apart.

    Args:
        name: "Amoxicillin 500 mg and clavulanic acid (as clavulanate potassium) 125 mg oral tablet"
        printed_form: The dosage form with which the name ends: "Oral tablet".
        wanted_number: How many ingredients the table names for it. This is the safety check.

    Returns:
        All ingredients, or None if the form is not found, an ingredient is unclear or the number differs.
    """
    end = name.lower().rfind(printed_form.lower())
    if end < 0:
        return None
    ingredients: list[Ingredient] = []
    unfinished = ""
    # " and " separates ingredients, but it can also be part of a name. So pieces are put together until they end with an
    # amount: "Senna leaf" has none, "Senna leaf and pod 10 mg" is complete.
    for piece in name[:end].strip().split(" and "):
        unfinished = f"{unfinished} and {piece}" if unfinished else piece
        ingredient = read_ingredient(unfinished)
        if ingredient is not None:
            ingredients.append(ingredient)
            unfinished = ""
    if unfinished or len(ingredients) != wanted_number:
        return None
    return ingredients


def dosage_form(printed_form: str) -> str:
    """Our word for a printed dosage form. "Film-coated oral tablet" gives "tablet"; an unusual form gives "other"."""
    text = printed_form.lower()
    for form, words in FORM_WORDS:
        if any(word in text for word in words):
            return form
    return "other"


def salt_for(name: str, spellings: dict[str, str]) -> str:
    """Find the salt an ingredient name means, or give the name a new salt should have.

    Steps: look the name up; if it is unknown, remove one binding word from the end and look again; if nothing is known,
    return the shortest name.

    Examples: "Tramadol hydrochloride" gives "Tramadol". "Zinc sulfate" stays "Zinc sulfate", because "zinc" alone would be
    something else.

    Args:
        name: As printed in the list.
        spellings: Known spelling -> salt.
    """
    words = name.split()
    while True:
        known = spellings.get(spelling_key(" ".join(words)))
        if known is not None:
            return known
        # "Zinc sulfate" would leave only a metal. "Levothyroxine sodium anhydrous" would not: a real name is still there.
        rest_is_a_name = any(word.lower() not in NEVER_ALONE | BINDING_WORDS for word in words[:-1])
        if not rest_is_a_name or words[-1].lower() not in BINDING_WORDS:
            shortest = " ".join(words)
            return shortest[0].upper() + shortest[1:]
        words.pop()


def composition_text(ingredients: list[Ingredient], spellings: dict[str, str]) -> str:
    """Write the ingredients as one cell: "Amoxicillin 500 mg|Clavulanic acid 125 mg" or "Cefixime 100 mg/5ml".

    Two ingredients can be the same salt, for example the two layers of a tablet. Their amounts are then added: 325 mg and
    325 mg of paracetamol are 650 mg. If the units differ, nothing can be added, and the answer is empty: "not known".
    """
    total: dict[str, Ingredient] = {}
    for ingredient in ingredients:
        salt = salt_for(ingredient.name, spellings)
        before = total.get(salt)
        if before is None:
            total[salt] = ingredient
        elif (before.unit, before.per) != (ingredient.unit, ingredient.per):
            return ""
        else:
            amount = plain_number(Decimal(before.amount) + Decimal(ingredient.amount))
            total[salt] = dataclasses.replace(before, amount=amount)
    cells = [
        f"{salt} {ingredient.amount} {ingredient.unit}{'/' + ingredient.per if ingredient.per else ''}"
        for salt, ingredient in total.items()
    ]
    return LIST_SEPARATOR.join(sorted(cells))


def read_table(package: zipfile.ZipFile, file_name: str) -> Iterator[dict[str, str]]:
    """Read one table of the package, line by line, as column name -> text.

    Raises:
        UnreadableBrandsError: If the file is missing, exists twice, or its columns are not the expected ones.
    """
    # The package holds a folder in a folder, so only the last part of each path is compared.
    paths = [path for path in package.namelist() if PurePosixPath(path).name == file_name]
    if len(paths) != 1:
        raise UnreadableBrandsError(f"the package has {len(paths)} files named {file_name}")
    with package.open(paths[0]) as raw:
        # QUOTE_NONE: a quotation mark in a name is part of the name and does not begin a quoted cell.
        lines = csv.reader(io.TextIOWrapper(raw, "utf-8", newline=""), delimiter="\t", quoting=csv.QUOTE_NONE)
        columns = EXPECTED_COLUMNS[file_name]
        heading = tuple(cell.strip() for cell in next(lines, []))
        if heading[: len(columns)] != columns:
            raise UnreadableBrandsError(f"{file_name} has the columns {heading}")
        for number, cells in enumerate(lines, start=2):
            if len(cells) < len(columns):
                raise UnreadableBrandsError(f"{file_name}, line {number}: only {len(cells)} cells")
            # The later columns are not needed; strict=False ignores them.
            yield {column: " ".join(cell.split()) for column, cell in zip(columns, cells, strict=False)}


def read_brands(path: Path, tables: Tables, document_key: str) -> list[str]:
    """Read the whole package and add its brands, and the salts that were not known yet, to the snapshot.

    Args:
        path: The ZIP file, exactly as downloaded.
        tables: The snapshot so far; brand_medicines, salts and salt_spellings are extended.
        document_key: The document the brands come from.

    Returns:
        One line for every generic medicine whose name could not be read, with the number of brands that depend on it.
    """
    with zipfile.ZipFile(path) as package:
        suppliers = {
            row["Identifier"]: row["Supplier Name"] for row in read_table(package, "SupplierMaster.txt")
        }
        trade_names = {
            row["Identifier"]: row["Product Name"] for row in read_table(package, "ProductMaster.txt")
        }
        forms = {row["Identifier"]: row["Dose Form"] for row in read_table(package, "DrugFormMaster.txt")}
        generics = {row["Identifier"]: row for row in read_table(package, "GenericMaster.txt")}
        brands = list(read_table(package, "BrandMaster.txt"))

    spellings = {row["spelling"]: row["salt"] for row in tables["salt_spellings"]}
    compositions: dict[str, str] = {}
    unreadable: dict[str, int] = {}
    for brand in brands:
        generic_code = brand["Generic Identifier"]
        generic = generics.get(generic_code)
        generic_name = generic["Generic Name"] if generic else ""
        printed_form = forms.get(generic["Dose Form"], "") if generic else ""
        if generic_code not in compositions:
            ingredients = None
            if generic and printed_form:
                number = len(generic["Substance Identifier"].split("+"))
                ingredients = read_generic_name(generic_name, printed_form, number)
            compositions[generic_code] = composition_text(ingredients, spellings) if ingredients else ""
        if not compositions[generic_code]:
            unreadable[generic_code] = unreadable.get(generic_code, 0) + 1
        tables["brand_medicines"].append(
            {
                "brand_code": brand["Identifier"],
                "name": brand["Brand Name"],
                "trade_name": trade_names[brand["Product Identifier"]],
                "supplier": suppliers[brand["Supplier Identifier"]],
                "generic_name": generic_name,
                "printed_form": printed_form,
                "dosage_form": dosage_form(printed_form) if printed_form else "",
                "composition": compositions[generic_code],
                "document_key": document_key,
            }
        )
    add_new_salts(tables, spellings, document_key)
    return [
        f"{number} brand(s): {generics[code]['Generic Name'] if code in generics else f'no generic medicine {code!r}'}"
        for code, number in sorted(unreadable.items(), key=lambda item: (-item[1], item[0]))
    ]


def salts_in_composition(composition: str) -> list[str]:
    """The salt names of a composition cell. The last two words of each part are amount and unit."""
    if composition == "":
        return []
    return [part.rsplit(" ", 2)[0] for part in composition.split(LIST_SEPARATOR)]


def add_new_salts(tables: Tables, spellings: dict[str, str], document_key: str) -> None:
    """Add every salt that only occurs in the brand list, with the list as its document."""
    known = {row["name"] for row in tables["salts"]}
    named = {
        salt for brand in tables["brand_medicines"] for salt in salts_in_composition(brand["composition"])
    }
    for salt in sorted(named - known):
        tables["salts"].append({"name": salt, "document_key": document_key})
        if spelling_key(salt) not in spellings:
            spellings[spelling_key(salt)] = salt
            tables["salt_spellings"].append({"spelling": spelling_key(salt), "salt": salt})
