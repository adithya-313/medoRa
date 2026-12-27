"""Choose the batches for a sale: first expired, first out (FEFO).

Medicines are not sold in the order in which they arrived, but in the order in which they expire, so that as little as possible
has to be thrown away. An expired batch is never chosen, and nobody can override that. A pharmacist may choose another batch
that is still good, for example because only that one lies in the drawer, and has to give a reason.

Only a decision about lists, no database. The desktop has the same rules in desktop/src/billing/fefo.ts.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import date

# From this many days before the expiry the counter shows a warning. A course of medicine rarely lasts longer than three
# months. DECISION of the engineer, not a legal rule; every call can pass another number.
NEAR_EXPIRY_DAYS = 90


@dataclasses.dataclass(frozen=True)
class BatchStock:
    """One batch in one shop.

    Attributes:
        batch_id: Identifies the batch; also decides between two batches with the same date, so that the choice is always the same.
        units: Base units in stock. Zero or less: nothing to sell.
        expires_on: Last day on which it may be sold; None if it cannot expire.
    """

    batch_id: str
    units: int
    expires_on: date | None


@dataclasses.dataclass(frozen=True)
class Pick:
    """Take this many units from this batch. warns_near_expiry: show the date to the customer."""

    batch_id: str
    units: int
    warns_near_expiry: bool


class BatchChoiceError(Exception):
    """The wanted units cannot be sold.

    Attributes:
        code: not_enough, expired, unknown_batch or reason_missing.
        available: Units that could be sold.
    """

    def __init__(self, code: str, message: str, available: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.available = available


def is_expired(batch: BatchStock, today: date) -> bool:
    """expires_on is the last good day, so a batch is still good on that day."""
    return batch.expires_on is not None and batch.expires_on < today


def choose_batches(
    batches: Sequence[BatchStock],
    units: int,
    today: date,
    chosen_batch: str | None = None,
    reason: str | None = None,
    near_expiry_days: int = NEAR_EXPIRY_DAYS,
) -> list[Pick]:
    """Decide from which batches the units are taken.

    Example: 15 tablets wanted. Batch A has 10 (until 31 January), batch B 50 (until 30 June), batch C 20 (expired). The answer is
    10 from A and 5 from B.

    Args:
        batches: All batches of the product in this shop.
        units: Wanted base units.
        today: The day of the sale in the shop's time zone.
        chosen_batch: A pharmacist wants exactly this batch instead of the first to expire.
        reason: Why; required together with chosen_batch, unless FEFO would choose the same one anyway.
        near_expiry_days: See NEAR_EXPIRY_DAYS.

    Raises:
        BatchChoiceError: If there is not enough, or the chosen batch is expired, unknown or without a reason.
    """
    if units < 1:
        raise BatchChoiceError("not_enough", "at least one unit must be sold")
    # Batches without an expiry come last: they can wait.
    sellable = sorted(
        (batch for batch in batches if batch.units > 0 and not is_expired(batch, today)),
        key=lambda batch: (batch.expires_on or date.max, batch.batch_id),
    )
    if chosen_batch is not None:
        sellable = [chosen(batches, sellable, chosen_batch, reason, today)]
    available = sum(batch.units for batch in sellable)
    if available < units:
        raise BatchChoiceError("not_enough", f"only {available} can be sold", available)

    picks: list[Pick] = []
    missing = units
    for batch in sellable:
        if missing == 0:
            break
        taken = min(missing, batch.units)
        is_near = batch.expires_on is not None and (batch.expires_on - today).days <= near_expiry_days
        picks.append(Pick(batch.batch_id, taken, is_near))
        missing -= taken
    return picks


def chosen(
    batches: Sequence[BatchStock],
    sellable: Sequence[BatchStock],
    batch_id: str,
    reason: str | None,
    today: date,
) -> BatchStock:
    """Check a batch that a person has chosen.

    Raises:
        BatchChoiceError: If it is unknown, expired, empty, or not the first to expire and without a reason.
    """
    wanted = next((batch for batch in batches if batch.batch_id == batch_id), None)
    if wanted is None:
        raise BatchChoiceError("unknown_batch", "this shop has no such batch of the product")
    if is_expired(wanted, today):
        raise BatchChoiceError("expired", "an expired batch is never sold")
    if wanted not in sellable:
        raise BatchChoiceError("not_enough", "this batch is empty")
    if wanted != sellable[0] and not (reason and reason.strip()):
        raise BatchChoiceError("reason_missing", "say why not the batch that expires first")
    return wanted
