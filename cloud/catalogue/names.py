"""Take a product name apart: brand words, strengths, modifiers, dosage form.

People write the same product in many ways: "PAN-40", "pan40 tab", "Pan 40 Tablet 15s". Comparing the raw text would treat
them as different. This module brings all of them to one form:

    "PAN-40 tab 15's"        words: pan        strengths: 40    form: tablet
    "Augmentin 625 Duo"      words: augmentin  strengths: 625   modifiers: duo
    "Calpol Syp 250mg/5ml"   words: calpol     strengths: 250   form: liquid

The strength is kept apart from the words on purpose. "Dolo 650" and "Dolo 500" differ in only two of eight characters, so
any method that only compares letters calls them nearly equal. For a patient they are not.

Read next: matching.py, which uses this to find a product.
"""

from __future__ import annotations

import dataclasses
import re
import unicodedata

# Different ways to write a dosage form. TO ADD ONE: add the spelling here; nothing else has to change.
FORMS = {
    "tablet": ("tablet", "tablets", "tab", "tabs", "tb", "tablt"),
    "capsule": ("capsule", "capsules", "cap", "caps", "capsul"),
    "liquid": ("syrup", "syp", "syr", "syrp", "suspension", "susp", "liquid", "solution", "soln", "linctus", "elixir"),
    "drops": ("drops", "drop", "drps", "dps"),
    "injection": ("injection", "inj", "vial", "ampoule", "amp", "penfill", "cartridge", "pen"),
    "cream": ("cream", "crm", "creme"),
    "ointment": ("ointment", "oint", "onit"),
    "gel": ("gel",),
    "lotion": ("lotion", "lot"),
    "powder": ("powder", "pwd", "pdr", "powdr"),
    "inhaler": ("inhaler", "inh", "transhaler"),
    # Inhaler, capsules for a device and liquid for a nebuliser are three different ways to breathe in a medicine.
    "rotacaps": ("rotacap", "rotacaps"),
    "respules": ("respules", "respule", "resp"),
    "spray": ("spray", "spr"),
    "sachet": ("sachet", "sachets"),
    "soap": ("soap", "bar"),
    "shampoo": ("shampoo", "shmpo", "shampu"),
}  # fmt: skip
# Words that change which product is meant although the brand is the same: Telma 40 and Telma H 40 are different medicines.
# The first word of each group is the standard spelling.
MODIFIERS = {
    "sr": ("sr",),
    "xr": ("xr", "xl", "er"),
    "cr": ("cr", "pr"),
    "od": ("od",),
    "md": ("md", "dt", "odt", "meltab"),
    "forte": ("forte", "ft", "fort"),
    "plus": ("plus", "+"),
    "ds": ("ds",),
    "duo": ("duo",),
    "max": ("max",),
    "lb": ("lb",),
    "cv": ("cv", "clav"),
    "am": ("am",),
    "h": ("h", "hct"),
    "d": ("d", "dsr"),
    "m": ("m", "mf"),
    "l": ("l", "lc"),
    "p": ("p",),
    "mr": ("mr",),
    "junior": ("junior", "jr", "kid", "kids", "baby"),
    "active": ("active",),
}  # fmt: skip
UNITS_IN_MG = {"mg": 1.0, "g": 1000.0, "gm": 1000.0, "gms": 1000.0, "mcg": 0.001, "ug": 0.001}
FORM_OF = {spelling: form for form, spellings in FORMS.items() for spelling in spellings}
MODIFIER_OF = {spelling: name for name, spellings in MODIFIERS.items() for spelling in spellings}

# "strip of 10", "10's", "15 tabs", "1x10", "10 x 10": how many are in the pack. That is not a strength.
PACK_PATTERNS = (
    r"\b\d+\s*x\s*\d+\b",
    r"\b(?:strip|pack|box|pkt)\s*(?:of\s*)?\d+\b",
    r"\b\d+\s*'?s\b",
    r"\b\d+\s*(?:pcs|pc|nos|no|strip|strips|pack)\b",
    r"\b(?:strip|strips|pack|pkt|btl|bottle|tube|pcs|nos|no)\b",
)
# "250mg/5ml": only the first amount is the strength; "/5ml" says how it is measured.
PER_AMOUNT = r"/\s*\d*\s*(?:ml|g|gm)\b"
# A number with an optional unit, or a word. Digits and letters are separated by this: "pan40" gives "pan" and "40".
# The question marks and brackets: (?:...) groups without remembering, (?![a-z]) means "no letter may follow".
NUMBER = r"\d+(?:\.\d+)?"
UNIT = r"mg|gms|gm|g|mcg|ug|ml|iu|percent"
PIECES = re.compile(rf"({NUMBER})\s*({UNIT})(?![a-z])|({NUMBER})|([a-z]+|\+)")


@dataclasses.dataclass(frozen=True)
class Amount:
    """A number in a name: a strength or a pack size.

    Attributes:
        number: As written, such as 1 in "1 g".
        unit: mg for every weight, otherwise as written; empty if the name has none.
        value: The number in that unit, such as 1000 for "1 g".
    """

    number: float
    unit: str
    value: float

    def means_the_same(self, other: Amount) -> bool:
        """Compare two amounts, although people often leave the unit out.

        "1 g" and "1000 mg" are the same. "30" is the same as "30 g" (written the same way) and "1000" the same as "1 g".
        "30 g" and "30 ml" are not the same, because both name a unit.
        """
        if self.unit and other.unit:
            return self.unit == other.unit and self.value == other.value
        return self.number == other.number or self.value == other.value


@dataclasses.dataclass(frozen=True)
class ParsedName:
    """A product name in parts.

    Attributes:
        words: What is left after everything else was taken out: brand or product words, in order.
        strengths: Numbers that say how strong or how large it is.
        modifiers: Standard spellings from MODIFIERS.
        form: Standard dosage form, or None if the name does not say.
    """

    words: tuple[str, ...]
    strengths: frozenset[Amount]
    modifiers: frozenset[str]
    form: str | None

    @property
    def text(self) -> str:
        """The brand words as one text, for the methods that compare letters."""
        return " ".join(self.words)


def clean(name: str) -> str:
    """Small letters, plain characters, pack sizes removed.

    Example: "PAN-40 Tab (15's)" becomes "pan 40 tab".
    """
    # NFKC turns special characters into plain ones, for example a full-width "４" into "4".
    text = unicodedata.normalize("NFKC", name).lower().replace("’", "'").replace("%", " percent ")
    for pattern in PACK_PATTERNS:
        text = re.sub(pattern, " ", text)
    text = re.sub(r"\be/d\b", " eye drops ", text)
    text = re.sub(PER_AMOUNT, " ", text)
    text = re.sub(r"\bvit\b\.?", "vitamin", text)
    text = re.sub(r"(\d)\s*k\b", r"\g<1>000", text)  # 60K means 60000
    # Everything except letters, digits, decimal points and plus signs separates words.
    text = re.sub(r"[^a-z0-9.+]+", " ", text)
    text = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", text)
    return " ".join(text.split())


def make_amount(number: str, unit: str) -> Amount:
    """Build an amount from text. ("1", "g") gives 1000 mg, ("625", "") gives 625 without a unit."""
    if unit in UNITS_IN_MG:
        # round() removes tiny errors of decimal numbers: 25 mcg is 0.025 mg and not 0.025000000000000001.
        return Amount(float(number), "mg", round(float(number) * UNITS_IN_MG[unit], 6))
    return Amount(float(number), unit, float(number))


def parse_name(name: str) -> ParsedName:
    """Take a product name apart.

    Steps: clean the text; read it piece by piece; numbers become strengths, known short words become modifiers or the
    form, and the rest are brand words. A name without any other word keeps its modifiers as words, so that nothing
    important disappears.

    Args:
        name: Any text a person or a distributor wrote.
    """
    words: list[str] = []
    strengths: set[Amount] = set()
    modifiers: set[str] = set()
    form: str | None = None
    for number, unit, plain_number, word in PIECES.findall(clean(name)):
        if number or plain_number:
            strengths.add(make_amount(number or plain_number, unit))
        elif word in FORM_OF:
            form = form or FORM_OF[word]
        elif word in MODIFIER_OF and words:
            # Only after the first word: a brand may start with such letters ("D Rise", "Max Protein").
            modifiers.add(MODIFIER_OF[word])
        else:
            words.append(word)
    return ParsedName(tuple(words), frozenset(strengths), frozenset(modifiers), form)
