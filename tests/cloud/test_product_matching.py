"""Taking product names apart and finding products."""

from __future__ import annotations

import dataclasses
import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cloud.catalogue.matching import (
    LetterGroupIndex,
    ProductMatcher,
    WordRules,
    agreement,
    differs_by_one_letter,
    letter_groups,
    split_glued_words,
)
from cloud.catalogue.names import clean, make_amount, parse_name

pytestmark = pytest.mark.unit

CATALOGUE = [
    "Pan 40 Tablet",
    "Pan 20 Tablet",
    "Pan D Capsule",
    "Augmentin 625 Duo Tablet",
    "Augmentin 375 Tablet",
    "Augmentin 1000 Duo Tablet",
    "Telma 40 Tablet",
    "Telma H 40 Tablet",
    "Dettol Soap 75 g",
    "Dettol Antiseptic Liquid 250 ml",
    "Volini Gel 30 g",
    "Volini Gel 75 g",
    "Thyronorm 50 Tablet",
    "Whisper Choice XL 6 Pads",
]


@pytest.fixture(scope="module")
def matcher() -> ProductMatcher:
    """The chosen method on a small catalogue; the name is also the identifier."""
    return ProductMatcher([(name, name) for name in CATALOGUE])


def best(matcher: ProductMatcher, text: str) -> tuple[object, bool]:
    """The first candidate, and whether it may be used without asking."""
    result = matcher.search(text)
    return result.candidates[0].product, result.is_sure


# --- Names


@pytest.mark.parametrize(
    "text", ["PAN-40", "pan40", "Pan 40 Tab 15's", "pan 40 (strip of 10)", "PAN 40 TAB 1x10"]
)
def test_all_ways_to_write_pan_40_mean_the_same(text: str) -> None:
    """The example from the plan: PN-40 and PN40."""
    parsed = parse_name(text)
    assert parsed.words == ("pan",)
    assert {amount.number for amount in parsed.strengths} == {40}


def test_a_name_in_parts() -> None:
    """Every part ends up in its own place."""
    parsed = parse_name("Augmentin-625 DUO Tabs 10's")
    assert parsed.words == ("augmentin",)
    assert parsed.modifiers == {"duo"}
    assert parsed.form == "tablet"
    syrup = parse_name("Calpol Syp 250mg/5ml")
    assert (syrup.form, {amount.value for amount in syrup.strengths}) == ("liquid", {250})
    assert parse_name("Telma H 40/12.5").strengths == {make_amount("40", ""), make_amount("12.5", "")}
    assert {amount.number for amount in parse_name("D-Rise 60K").strengths} == {60000}
    # Letters that are modifiers elsewhere stay a word at the beginning.
    assert parse_name("D Rise").words == ("d", "rise")
    assert parse_name("３0 ml").strengths == {make_amount("30", "ml")}


def test_empty_and_strange_texts_do_not_crash() -> None:
    """A distributor file contains everything."""
    for text in ("", "   ", "???", "10's", "...", "+", "മരുന്ന്"):
        assert parse_name(text).words == () or parse_name(text).words == ("+",)


@given(st.text(max_size=60))
def test_clean_text_has_only_plain_characters(text: str) -> None:
    """Whatever was typed: small letters, digits, points, plus signs and single spaces remain."""
    assert re.fullmatch(r"(?:[a-z0-9.+]+(?: [a-z0-9.+]+)*)?", clean(text))
    parse_name(text)


@pytest.mark.parametrize(
    ("first", "second", "same"),
    [
        (("1", "g"), ("1000", "mg"), True),
        (("0.05", "mg"), ("50", "mcg"), True),
        (("30", ""), ("30", "gm"), True),
        (("1000", ""), ("1", "g"), True),
        (("30", "g"), ("30", "ml"), False),
        (("650", ""), ("500", ""), False),
        (("50", "mcg"), ("50", "mg"), False),
    ],
)
def test_amounts(first: tuple[str, str], second: tuple[str, str], same: bool) -> None:
    """Units are converted, and a missing unit is no contradiction."""
    assert make_amount(*first).means_the_same(make_amount(*second)) is same
    assert make_amount(*second).means_the_same(make_amount(*first)) is same


# --- Similar words


def test_letter_groups() -> None:
    """The example of the docstring, with the spaces around the word."""
    assert dict(letter_groups("pan", (3,))) == {" pa": 1, "pan": 1, "an ": 1}


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("dolo", "dolo", True),
        ("dolo", "dollo", True),
        ("dollo", "dolo", True),
        ("dolo", "dola", True),
        ("olo", "dolo", True),
        ("dolo", "doll", True),
        ("dolo", "delu", False),
        ("dolo", "dolxxo", False),
        ("pan", "nap", False),
    ],
)
def test_one_different_letter(first: str, second: str, expected: bool) -> None:
    """One inserted, missing or wrong letter, and nothing more."""
    assert differs_by_one_letter(first, second) is expected


def test_equal_words_score_1_and_foreign_words_nothing() -> None:
    """The scale of all methods ends at 1."""
    texts = ["pan", "augmentin", "telma"]
    for similarity in (LetterGroupIndex(texts), LetterGroupIndex(texts, (3,), False), WordRules(texts)):
        scores = {position: score for score, position in similarity(parse_name("augmentin"))}
        assert scores[1] == pytest.approx(1)
        assert scores.get(0, 0) < 0.3
        assert similarity(parse_name("xyzq")) == []


def test_rare_letter_groups_count_more() -> None:
    """ "cin" is in many names, "zit" in one, so "zitcin" is closer to azithral than to the many others."""
    index = LetterGroupIndex(["amocin", "ofcin", "lincin", "norcin", "azithral"], (3,))
    scores = {position: score for score, position in index(parse_name("zitcin"))}
    assert scores[4] == max(scores.values())


def test_glued_words() -> None:
    """ "telmah" is Telma H, but a word of the catalogue is never split."""
    vocabulary = frozenset({"telma", "zerodol", "sp", "pan", "panda"})
    assert split_glued_words(parse_name("telmah 40"), vocabulary).modifiers == {"h"}
    assert split_glued_words(parse_name("zerodolsp"), vocabulary).words == ("zerodol", "sp")
    assert split_glued_words(parse_name("panda"), vocabulary).words == ("panda",)
    assert split_glued_words(parse_name("unknown"), vocabulary).words == ("unknown",)


# --- The same product?


def test_points_for_details() -> None:
    """The example of the docstring: an H too many costs as much as the right strength brings."""
    wanted = parse_name("telma h 40")
    assert agreement(wanted, parse_name("Telma 40 Tablet")) == pytest.approx(0.0)
    assert agreement(wanted, parse_name("Telma H 40/12.5 Tablet")) == pytest.approx(0.20)
    assert agreement(wanted, parse_name("Telma H 80 Tablet")) == pytest.approx(-0.40)
    # A second number that the product does not have neither helps nor hurts.
    assert agreement(parse_name("pan 40 15"), parse_name("Pan 40")) == 0


@pytest.mark.parametrize(
    ("text", "product"),
    [
        ("PAN-40", "Pan 40 Tablet"),
        ("pan 20mg", "Pan 20 Tablet"),
        ("pand cap", "Pan D Capsule"),
        ("augmentine 625", "Augmentin 625 Duo Tablet"),
        ("telmah 40", "Telma H 40 Tablet"),
        ("telma 40", "Telma 40 Tablet"),
        ("volini 75gm", "Volini Gel 75 g"),
        ("dettol 250ml", "Dettol Antiseptic Liquid 250 ml"),
        ("thyronorm 50 mcg", "Thyronorm 50 Tablet"),
        ("whisper choice", "Whisper Choice XL 6 Pads"),
    ],
)
def test_messy_texts_find_their_product(matcher: ProductMatcher, text: str, product: str) -> None:
    """Medicines and wellness items."""
    assert best(matcher, text)[0] == product


@pytest.mark.parametrize(
    "text", ["augmentin", "pan", "volini gel", "augmentin duo", "dettol liquid", "pan 80", "xyz"]
)
def test_an_unclear_text_is_a_question(matcher: ProductMatcher, text: str) -> None:
    """The example from the plan: Augmentin without 625. Also a strength that does not exist, and an unknown name."""
    assert not matcher.search(text).is_sure


def test_a_clear_text_is_not_a_question(matcher: ProductMatcher) -> None:
    """Always asking would be safe but useless."""
    for text in ("pan 40", "augmentin 625", "telma h 40", "volini gel 30g", "whisper choice xl"):
        assert matcher.search(text).is_sure, text


def test_an_unknown_name_has_no_candidates(matcher: ProductMatcher) -> None:
    """Nothing similar gives an empty answer and no error."""
    assert matcher.search("qqq").candidates == ()
    assert matcher.search("").candidates == ()


def test_the_limit_and_the_order(matcher: ProductMatcher) -> None:
    """Best first, never more than asked for, and the same answer every time."""
    result = matcher.search("augmentin 625", limit=2)
    assert len(result.candidates) == 2
    assert result.candidates[0].score > result.candidates[1].score
    assert matcher.search("augmentin 625", limit=2) == result
    assert dataclasses.replace(result, is_sure=False) != result


@given(st.sampled_from(CATALOGUE), st.sampled_from([str.upper, str.lower, str.title]))
def test_every_product_finds_itself(name: str, change: object) -> None:
    """The exact name in any case always gives this product."""
    matcher = ProductMatcher([(product, product) for product in CATALOGUE])
    assert matcher.search(change(name)).candidates[0].product == name  # type: ignore[operator]
