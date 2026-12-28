"""How many lines of a supplier's file find their medicine without a person, and how many find a wrong one?

    python -m tools.importing.match_rate

It uses the 1,000 hand-written names of ADR-007 ("dolo650 tab") as if they stood in a file, and searches among more than 2,000 medicines. The targets
were written down before the first measurement (docs/purchasing/README.md). A real Marg export has to be measured as soon as there is one.
"""

from __future__ import annotations

import dataclasses
from uuid import UUID

from bench.adr007.name_benchmark import made_up_products, read_entries
from cloud.importing.finding import ProductFinder, supplier_text

MOST_WRONG_PERCENT, LEAST_ALONE_PERCENT = 0.5, 50.0


@dataclasses.dataclass(frozen=True)
class MatchRate:
    """The result.

    Attributes:
        lines: Lines in the pretended file.
        alone: Lines that found the right medicine without a question.
        wrong: (text, chosen medicine) of lines that found a wrong one without a question.
        alone_next_time: Right without a question in the next file, after a person has answered all questions of the first.
        examples: A few lines as (text, medicine or None).
    """

    lines: int
    alone: int
    wrong: tuple[tuple[str, str], ...]
    alone_next_time: int
    examples: tuple[tuple[str, str | None], ...]

    @property
    def is_good(self) -> bool:
        """True if all three targets are kept."""
        return (
            100 * len(self.wrong) <= MOST_WRONG_PERCENT * self.lines
            and 100 * self.alone >= LEAST_ALONE_PERCENT * self.lines
            and self.alone_next_time == self.lines
        )


def measure() -> MatchRate:
    """Read the pretended file twice: once new, and once after a person has answered."""
    entries, names = read_entries()
    entries = [entry for entry in entries if entry.group != "spare"]
    catalogue = [
        (UUID(int=place), name, None) for place, name in enumerate(dict.fromkeys(names + made_up_products()))
    ]
    name_of = {product_id: name for product_id, name, _ in catalogue}
    id_of = {name: product_id for product_id, name in name_of.items()}
    finder = ProductFinder(catalogue, {})
    found = [(entry, finder.find(entry.text).product_id) for entry in entries]
    wrong = tuple(
        (entry.text, name_of[chosen])
        for entry, chosen in found
        if chosen is not None and name_of[chosen] != entry.product
    )
    answers = {supplier_text(entry.text): id_of[entry.product] for entry in entries}
    second = ProductFinder(catalogue, answers)
    return MatchRate(
        lines=len(entries),
        alone=sum(chosen is not None and name_of[chosen] == entry.product for entry, chosen in found),
        wrong=wrong,
        alone_next_time=sum(second.find(entry.text).product_id == id_of[entry.product] for entry in entries),
        examples=tuple(
            (entry.text, None if chosen is None else name_of[chosen]) for entry, chosen in found[:8]
        ),
    )


if __name__ == "__main__":
    rate = measure()
    print(
        f"{rate.alone} of {rate.lines} without a question, {len(rate.wrong)} wrong, next time {rate.alone_next_time}"
    )
    for text, chosen in rate.wrong:
        print(f"  {text} -> {chosen}")
