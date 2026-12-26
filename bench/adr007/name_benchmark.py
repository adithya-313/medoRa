"""ADR-007, part 1: how well four methods find the right product for 1,000 messy entries.

    uv run python -m bench.adr007.name_benchmark --set tuning --mistakes     # while improving the rules
    uv run python -m bench.adr007.name_benchmark --write                     # the real run: all sets, results file
    uv run python -m bench.adr007.name_benchmark --write --machine laptop    # adds the search times

The accuracy is the same on every computer. Search times are only written with --machine laptop.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import time
from collections.abc import Callable, Sequence
from pathlib import Path

import yaml

from bench.postgres_tools import percentile, update_json
from cloud.catalogue.matching import LetterGroupIndex, ProductMatcher, Similarity, WordRules

FOLDER = Path(__file__).parent
RESULTS_PATH = FOLDER / "results" / "names.json"
ENTRIES_WANTED = 1000
WELLNESS_WORDS = (
    "whisper stayfree pampers mamypoko friends durex manforce prega cerelac lactogen ensure horlicks protinex colgate "
    "sensodyne johnsons parachute clinic himalaya odomos omron accu onetouch dettol savlon"
).split()

METHODS: dict[str, Callable[[Sequence[str]], Similarity]] = {
    "rules": WordRules,
    "trigram": lambda texts: LetterGroupIndex(texts, sizes=(3,), use_weights=False),
    "tfidf": LetterGroupIndex,
}


@dataclasses.dataclass(frozen=True)
class Entry:
    """One messy text, its right product and the group of entries it belongs to."""

    text: str
    product: str
    group: str  # tuning, held-out or spare


def fingerprint(name: str) -> int:
    """A number that depends only on the name. It splits the products by chance, but the same way every time."""
    return int.from_bytes(hashlib.sha256(name.encode()).digest()[:8], "big")


def read_entries() -> tuple[list[Entry], list[str]]:
    """Read the labelled file.

    More entries were written than needed. The 200 products with the smallest fingerprints give the 1,000 entries; half of
    them, by the last bit of the fingerprint, are for tuning. The others are spare and may also be used for tuning.

    Returns:
        All entries, and the names of all products of the file.
    """
    entries_of: dict[str, list[str]] = {}
    for line in (FOLDER / "labelled_entries.txt").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            product, _, texts = line.partition(" = ")
            entries_of[product] = [text.strip() for text in texts.split("|")]
    in_order = sorted(entries_of, key=fingerprint)
    entries: list[Entry] = []
    for position, product in enumerate(in_order):
        group = "held-out" if position % 2 else "tuning"
        if position * 5 >= ENTRIES_WANTED:
            group = "spare"
        entries += [Entry(text, product, group) for text in entries_of[product]]
    return entries, sorted(entries_of)


def made_up_products() -> list[str]:
    """About 2,000 generic products that are never the right answer, so that the search has something to confuse."""
    salts_file = FOLDER.parent.parent / "data" / "master" / "curated" / "salts.yaml"
    salts = [entry["name"] for entry in yaml.safe_load(salts_file.read_text(encoding="utf-8"))["salts"]]
    return [
        f"{salt} {strength} {form}"
        for salt in salts
        for strength in (10, 100, 250, 500, 625)
        for form in ("Tablet", "Capsule", "Injection", "Syrup", "Cream", "Drops")
    ]


def share(hits: Sequence[bool]) -> float:
    """Percentage of true values, with one decimal."""
    return round(100 * sum(hits) / len(hits), 1)


def score(matcher: ProductMatcher, entries: Sequence[Entry], show_mistakes: bool = False) -> dict[str, float]:
    """Search every entry and count.

    Returns:
        top1 and top5 in percent; sure_and_wrong: percent of all entries that were wrong without a question.
    """
    first: list[bool] = []
    among_five: list[bool] = []
    sure_and_wrong: list[bool] = []
    for entry in entries:
        result = matcher.search(entry.text)
        found = [candidate.product for candidate in result.candidates]
        is_right = found[:1] == [entry.product]
        first.append(is_right)
        among_five.append(entry.product in found)
        sure_and_wrong.append(result.is_sure and not is_right)
        if show_mistakes and not is_right:
            print(f"{'SURE ' if result.is_sure else ''}{entry.text!r}: {entry.product} -> {found[:3]}")
    return {"top1": share(first), "top5": share(among_five), "sure_and_wrong": share(sure_and_wrong)}


def share_of_questions(matcher: ProductMatcher) -> float:
    """For how many ambiguous entries the matcher asks instead of choosing."""
    lines = (FOLDER / "ambiguous_entries.txt").read_text(encoding="utf-8").splitlines()
    texts = [line for line in lines if line and not line.startswith("#")]
    for text in texts:
        if matcher.search(text).is_sure:
            print("chose without asking:", text, "->", matcher.search(text).candidates[0].name)
    return share([not matcher.search(text).is_sure for text in texts])


def search_time_p95(matcher: ProductMatcher, entries: Sequence[Entry]) -> float:
    """95% of the searches are at least this fast, in milliseconds."""
    times: list[float] = []
    for entry in entries:
        start = time.perf_counter()
        matcher.search(entry.text)
        times.append((time.perf_counter() - start) * 1000)
    return round(percentile(times, 95), 2)


def measure(make_similarity: Callable[[Sequence[str]], Similarity], machine: str | None) -> dict[str, object]:
    """Run one method on every set."""
    entries, products = read_entries()
    catalogue = [(name, name) for name in products + made_up_products()]
    matcher = ProductMatcher(catalogue, make_similarity)
    measured = [entry for entry in entries if entry.group != "spare"]
    assert len(measured) == ENTRIES_WANTED
    wellness = [
        entry for entry in measured if entry.product.lower().replace("-", " ").split()[0] in WELLNESS_WORDS
    ]
    result: dict[str, object] = {
        "catalogue_size": len(catalogue),
        "all": score(matcher, measured),
        "tuning": score(matcher, [entry for entry in measured if entry.group == "tuning"]),
        "held-out": score(matcher, [entry for entry in measured if entry.group == "held-out"]),
        "wellness": score(matcher, wellness) | {"entries": len(wellness)},
        "asks_when_ambiguous": share_of_questions(matcher),
        "without_strength_check": score(
            ProductMatcher(catalogue, make_similarity, checks_details=False), measured
        ),
    }
    if machine == "laptop":
        result["p95_ms"] = search_time_p95(matcher, measured)
    return result


def main() -> None:
    """Read the command line and run."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--set", choices=["tuning", "spare"])
    parser.add_argument("--mistakes", action="store_true")
    parser.add_argument("--method", choices=[*METHODS, "embeddings"], action="append")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--machine", choices=["laptop"])
    options = parser.parse_args()
    methods = dict(METHODS)
    if options.method and "embeddings" in options.method:
        # Imported only here: the library is large and only the benchmark workflow installs it.
        from bench.adr007.embeddings import EmbeddingSimilarity

        methods["embeddings"] = EmbeddingSimilarity
    for name, make_similarity in methods.items():
        if options.method and name not in options.method:
            continue
        if options.set:
            entries, products = read_entries()
            matcher = ProductMatcher([(p, p) for p in products + made_up_products()], make_similarity)
            chosen = [entry for entry in entries if entry.group == options.set]
            print(name, options.set, score(matcher, chosen, options.mistakes))
            continue
        result = measure(make_similarity, options.machine)
        print(name, result)
        if options.write:
            # The decision was made on the results already in the file. A new run with today's matcher, which has one more
            # safety rule, gets its own name; from the laptop only the search time is added to the old ones.
            if options.machine is None:
                update_json(RESULTS_PATH, [f"{name}_final"], result)
            else:
                update_json(RESULTS_PATH, [name, "p95_ms"], result["p95_ms"])


if __name__ == "__main__":
    main()
