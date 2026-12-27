"""A small brand package with the same files and columns as the real one, for tests.

The real package may not be stored in this public repository (see licences.yaml). The names below are made up; the way the generic
names are written is that of the real list.
"""

from __future__ import annotations

import zipfile
from pathlib import Path

HEADINGS = {
    "SubstanceMaster.txt": "Identifier\tSubstance Name",
    "GenericMaster.txt": "Identifier\tGeneric Name\tSubstance Identifier\tRoute of Administration\tDose Form\tIndication",
    "BrandMaster.txt": "Identifier\tBrand Name\tProduct Identifier\tSupplier Identifier\tGeneric Identifier\tLicense Number",
    "ProductMaster.txt": "Identifier\tProduct Name\t",
    "SupplierMaster.txt": "Identifier\tSupplier Name\tCountry",
    "DrugFormMaster.txt": "Identifier\tDose Form\t",
}
FORMS = {
    "Oral tablet": "91",
    "Oral capsule": "92",
    "Oral suspension": "93",
    "Cutaneous cream": "94",
    "Eye ointment": "95",
}
# name of the brand, generic name, number of ingredient codes, dosage form
Brand = tuple[str, str, int, str]
BRANDS: list[Brand] = [
    ("Testpar 650 mg oral tablet", "Acetaminophen 650 mg oral tablet", 1, "Oral tablet"),
    ("Testclav 500 mg + 125 mg oral tablet",
     "Amoxicillin 500 mg and clavulanic acid (as clavulanate potassium) 125 mg oral tablet", 2, "Oral tablet"),
    ("Testcef 100 mg/5 mL oral suspension", "Cefixime 100 mg/5 mL oral suspension", 1, "Oral suspension"),
    ("Testmox 5 mg/g cream", "Moxifloxacin (as moxifloxacin hydrochloride) 5 mg/1 g cutaneous cream", 1, "Cutaneous cream"),
    ("Testmox 5 mg/g eye ointment", "Moxifloxacin (as moxifloxacin hydrochloride) 5 mg/1 g eye ointment", 1, "Eye ointment"),
    ("Testaceclo Junior oral tablet", "Aceclofenac 50 mg and acetaminophen 125 mg oral tablet", 2, "Oral tablet"),
    ("Testaceclo oral tablet", "Aceclofenac 100 mg and acetaminophen 325 mg oral tablet", 2, "Oral tablet"),
    ("Testnew oral tablet", "Newmedicin hydrochloride 5 mg oral tablet", 1, "Oral tablet"),
    ("Testodd oral tablet", "Gliclazide 80 mg oral tablet", 2, "Oral tablet"),  # two codes, but only one name
]  # fmt: skip


def write_package(
    path: Path, brands: list[Brand] | None = None, headings: dict[str, str] | None = None
) -> Path:
    """Write a ZIP file like the one the owner downloads.

    Args:
        path: Where to write it.
        brands: The brands; without them, BRANDS above.
        headings: Other first lines, to test a changed package.
    """
    lines = {name: [heading] for name, heading in (HEADINGS | (headings or {})).items()}
    lines["SupplierMaster.txt"].append("7001\tExample Pharma\t")
    lines["DrugFormMaster.txt"] += [f"{code}\t{form}" for form, code in FORMS.items()]
    for number, (name, generic_name, ingredient_codes, form) in enumerate(
        BRANDS if brands is None else brands, start=1
    ):
        codes = "+".join(str(5000 + position) for position in range(ingredient_codes))
        lines["ProductMaster.txt"].append(f"{3000 + number}\t{name.split()[0]}\t")
        lines["GenericMaster.txt"].append(f"{2000 + number}\t{generic_name}\t{codes}\t1\t{FORMS[form]}\t")
        lines["BrandMaster.txt"].append(f"{1000 + number}\t{name}\t{3000 + number}\t7001\t{2000 + number}\t")
    with zipfile.ZipFile(path, "w") as package:
        for file_name, content in lines.items():
            package.writestr(f"Package/Package/{file_name}", "\r\n".join(content) + "\r\n")
    return path
