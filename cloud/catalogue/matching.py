"""Find the catalogue product that a messy text means, and say honestly when that is not clear.

It works in two steps:

1. SIMILAR WORDS. Every product gets a score from 0 to 1 for how much its brand words look like the text. ADR-007 compares four
   ways to do that; the chosen one is DEFAULT_SIMILARITY.
2. SAME PRODUCT? Strength, modifiers and dosage form are then compared exactly. "Dolo 500" for the text "dolo 650" loses many
   points, although the letters are nearly the same.

The answer is "sure" only if the best product is clearly good and clearly better than the second. Otherwise the program must
show the candidates and ask. Example: "Augmentin" fits 375, 625 and 1000, so the result is not sure.

Read next: names.py (how a text is taken apart); bench/adr007 (how good this is, measured).
"""

from __future__ import annotations

import dataclasses
import heapq
import math
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Iterable, Sequence

from cloud.catalogue.names import MODIFIER_OF, ParsedName, parse_name

# Points for step 2, found by trying values on the tuning half of the ADR-007 entries. The similarity itself is 0 to 1.
STRENGTH_AGREES = 0.20
STRENGTH_CONFLICT = -0.40
STRENGTH_NOT_SAID = -0.02
MODIFIER_EXTRA_IN_TEXT = -0.20
MODIFIER_MISSING_IN_TEXT = -0.08
FORM_AGREES = 0.04
FORM_CONFLICT = -0.25

# When the answer may be used without asking. Also found on the tuning half.
SURE_SCORE = 0.70
SURE_LEAD = 0.06
# Step 2 only looks at this many products with the most similar words. Brands with many sizes need room: a brand can easily
# have 20 variants, and all of them have the same words.
CANDIDATES = 80

# A way to compare words: takes the brand words of the text and returns (similarity, position in the catalogue).
Similarity = Callable[[ParsedName], Iterable[tuple[float, int]]]


@dataclasses.dataclass(frozen=True)
class Candidate:
    """One possible product.

    Attributes:
        product: Whatever the caller uses to identify products, such as an ID.
        name: Its name in the catalogue.
        score: Higher is better. Only useful for comparing candidates of the same search.
    """

    product: Hashable
    name: str
    score: float


@dataclasses.dataclass(frozen=True)
class MatchResult:
    """The answer to one search: the best candidates, and whether the first may be used without asking."""

    candidates: tuple[Candidate, ...]
    is_sure: bool


def letter_groups(text: str, sizes: Sequence[int]) -> Counter[str]:
    """Count the groups of neighbouring letters in a text.

    Each word gets a space in front and behind, so that its beginning and end count as well.
    Example with size 3: "pan" gives " pa", "pan" and "an ".
    """
    groups: Counter[str] = Counter()
    for word in text.split():
        padded = f" {word} "
        for size in sizes:
            for start in range(len(padded) - size + 1):
                groups[padded[start : start + size]] += 1
    return groups


class LetterGroupIndex:
    """Similarity by common letter groups, where rare groups count more (called TF-IDF with cosine similarity).

    The group "ol " is part of hundreds of brand names and says little; "ugm" occurs in Augmentin and hardly anywhere else.
    The weight of a group is 1 + ln((1 + products) / (1 + products with this group)).

    Example with 1,000 products: a group found in 500 of them weighs 1.7, one found in a single product weighs 7.2.

    Args:
        texts: Brand words of every product, in catalogue order.
        sizes: Lengths of the letter groups.
        use_weights: False: all groups count the same, and the score is the share of common groups. This is the "trigram"
            candidate of ADR-007.
    """

    def __init__(
        self, texts: Sequence[str], sizes: Sequence[int] = (2, 3, 4), use_weights: bool = True
    ) -> None:
        self.sizes = sizes
        self.use_weights = use_weights
        group_counts = [letter_groups(text, sizes) for text in texts]
        products_with_group = Counter(group for groups in group_counts for group in groups)
        self.weights = {
            group: 1 + math.log((1 + len(texts)) / (1 + number))
            for group, number in products_with_group.items()
        }
        # For every letter group: in which products it occurs, and how much it counts there. A search then only touches
        # products that share at least one group with the text, instead of the whole catalogue.
        self.places: dict[str, list[tuple[int, float]]] = defaultdict(list)
        self.group_numbers = [len(groups) for groups in group_counts]
        for position, groups in enumerate(group_counts):
            for group, value in self.vector(groups).items():
                self.places[group].append((position, value))

    def vector(self, groups: Counter[str]) -> dict[str, float]:
        """Turn counts into weights whose squares add up to 1, so that long names have no advantage."""
        if not self.use_weights:
            return dict.fromkeys(groups, 1.0)
        # A group that is in no product gets the highest weight: it is evidence that the text means something else.
        unknown = 1 + math.log(1 + len(self.group_numbers))
        raw = {
            group: (1 + math.log(count)) * self.weights.get(group, unknown) for group, count in groups.items()
        }
        length = math.sqrt(sum(value * value for value in raw.values()))
        return {group: value / length for group, value in raw.items()}

    def __call__(self, wanted: ParsedName) -> list[tuple[float, int]]:
        """Score every product that shares a letter group with the text."""
        groups = letter_groups(wanted.text, self.sizes)
        totals: dict[int, float] = defaultdict(float)
        for group, value in self.vector(groups).items():
            for position, stored in self.places.get(group, ()):
                totals[position] += value * stored
        if self.use_weights:
            return [(total, position) for position, total in totals.items()]
        # Common groups divided by all groups of both names together (Jaccard similarity, as in pg_trgm).
        return [
            (common / (len(groups) + self.group_numbers[position] - common), position)
            for position, common in totals.items()
        ]


def differs_by_one_letter(first: str, second: str) -> bool:
    """True if one inserted, missing or wrong letter turns one word into the other: "dolo" and "dollo"."""
    if abs(len(first) - len(second)) > 1:
        return False
    start = 0
    while start < min(len(first), len(second)) and first[start] == second[start]:
        start += 1
    # After the first difference, the rest must be equal in one of the three cases.
    return (
        first[start + 1 :] == second[start + 1 :]
        or first[start:] == second[start + 1 :]
        or first[start + 1 :] == second[start:]
    )


class WordRules:
    """Similarity by whole words: equal words count fully, words with one different letter count 0.8.

    Args:
        texts: Brand words of every product, in catalogue order.
    """

    def __init__(self, texts: Sequence[str]) -> None:
        self.names = [text.split() for text in texts]
        self.vocabulary = sorted({word for words in self.names for word in words})

    def __call__(self, wanted: ParsedName) -> list[tuple[float, int]]:
        """Score every product with at least one similar word."""
        similar: dict[str, dict[str, float]] = {}
        for word in wanted.words:
            similar[word] = {
                known: 1.0 if known == word else 0.8
                for known in self.vocabulary
                if known == word or (len(word) >= 4 and differs_by_one_letter(word, known))
            }
        scores: list[tuple[float, int]] = []
        for position, words in enumerate(self.names):
            total = sum(
                max((similar[word].get(known, 0.0) for known in words), default=0.0) for word in similar
            )
            if total > 0:
                # Twice the common words divided by all words of both names.
                scores.append((2 * total / (len(similar) + len(words)), position))
        return scores


def split_glued_words(wanted: ParsedName, vocabulary: frozenset[str]) -> ParsedName:
    """Separate words that were written together, if both parts are known: "telmah" gives "telma" and the modifier "h".

    A word that is itself in the catalogue is never split, and the first part must be a word of the catalogue.
    """
    words: list[str] = []
    modifiers = set(wanted.modifiers)
    for word in wanted.words:
        words.append(word)
        if word in vocabulary:
            continue
        # The longest known beginning first; at least three letters, because short ones fit by chance.
        for end in range(len(word) - 1, 2, -1):
            beginning, rest = word[:end], word[end:]
            if beginning in vocabulary and (rest in vocabulary or rest in MODIFIER_OF):
                words[-1] = beginning
                if rest in MODIFIER_OF:
                    modifiers.add(MODIFIER_OF[rest])
                else:
                    words.append(rest)
                break
    return dataclasses.replace(wanted, words=tuple(words), modifiers=frozenset(modifiers))


def agreement(wanted: ParsedName, product: ParsedName) -> float:
    """Step 2: points for strength, modifiers and form.

    Example: "telma h 40" against "Telma 40 Tablet": the strength agrees (+0.20), but the text has an H that the product does
    not have (-0.20). Against "Telma H 40/12.5 Tablet": the strength agrees (+0.20), nothing else differs.
    """
    points = 0.0
    if wanted.strengths and product.strengths:
        # "telma h 40" may leave out the 12.5 of the product.
        found = [
            any(amount.means_the_same(known) for known in product.strengths) for amount in wanted.strengths
        ]
        if all(found):
            points += STRENGTH_AGREES
        elif not any(found):
            points += STRENGTH_CONFLICT
        # Some fit and some do not: often a second strength or a bottle size the catalogue does not mention. No points.
    elif wanted.strengths or product.strengths:
        points += STRENGTH_NOT_SAID
    points += MODIFIER_EXTRA_IN_TEXT * len(wanted.modifiers - product.modifiers)
    points += MODIFIER_MISSING_IN_TEXT * len(product.modifiers - wanted.modifiers)
    if wanted.form and product.form:
        points += FORM_AGREES if wanted.form == product.form else FORM_CONFLICT
    return points


class ProductMatcher:
    """Finds products of one catalogue. Build it once, then search as often as needed.

    Args:
        products: (identifier, name) of every product.
        make_similarity: Builds step 1 from the brand words of all products.
        checks_details: False switches step 2 off. Only used by the ADR-007 benchmark.
    """

    def __init__(
        self,
        products: Sequence[tuple[Hashable, str]],
        make_similarity: Callable[[Sequence[str]], Similarity] = LetterGroupIndex,
        checks_details: bool = True,
    ) -> None:
        self.products = list(products)
        self.parsed = [parse_name(name) for _, name in self.products]
        self.vocabulary = frozenset(word for parsed in self.parsed for word in parsed.words)
        self.similarity = make_similarity([parsed.text for parsed in self.parsed])
        self.checks_details = checks_details

    def search(self, text: str, limit: int = 5) -> MatchResult:
        """Find the products a text probably means.

        Args:
            text: What a person typed or a distributor sent.
            limit: How many candidates to return at most.

        Returns:
            The best candidates, best first. Without any similar product the list is empty and the result not sure.
        """
        wanted = split_glued_words(parse_name(text), self.vocabulary)
        # Equal scores are ordered by the position in the catalogue, so the same search always gives the same answer.
        nearest = heapq.nsmallest(
            CANDIDATES, self.similarity(wanted), key=lambda scored: (-scored[0], scored[1])
        )
        ranked: list[tuple[float, int]] = []
        for similarity, position in nearest:
            points = agreement(wanted, self.parsed[position]) if self.checks_details else 0.0
            ranked.append((similarity + points, position))
        ranked.sort(key=lambda scored: -scored[0])
        candidates = tuple(
            Candidate(self.products[position][0], self.products[position][1], score)
            for score, position in ranked[:limit]
        )
        return MatchResult(candidates, self.is_sure(wanted, ranked))

    def is_sure(self, wanted: ParsedName, ranked: Sequence[tuple[float, int]]) -> bool:
        """Decide whether the first candidate may be used without asking a person.

        Five reasons to ask: nothing is similar enough; the second is nearly as good; the dosage form contradicts ("dettol
        liquid" and a soap); the text names a strength that the best product does not have ("pan 80"); or it names none
        although this brand exists in several ("glycomet").

        Args:
            wanted: The text, taken apart.
            ranked: (score, position in the catalogue), best first.
        """
        if not ranked or ranked[0][0] < SURE_SCORE:
            return False
        if len(ranked) > 1 and ranked[0][0] - ranked[1][0] < SURE_LEAD:
            return False
        best = self.parsed[ranked[0][1]]
        if wanted.form and best.form and wanted.form != best.form:
            return False
        if wanted.strengths:
            return all(
                any(amount.means_the_same(known) for known in best.strengths) for amount in wanted.strengths
            )
        same_brand = [
            self.parsed[position] for _, position in ranked if self.parsed[position].words == best.words
        ]
        return all(other.strengths == best.strengths for other in same_brand)
