"""Compare two snapshots and say in plain words what changed: new bans, new rules, changed prices.

A person reads this report before a new snapshot is loaded. Official lists are typed by people; a price that suddenly is a
hundred times higher is more likely a typing error than a decision, so big jumps are marked.
"""

from __future__ import annotations

import dataclasses

from data.master.tables import SHAPES, Row, Tables, key_of

# A price change of more than this share is marked for a second look. The yearly adjustment by the wholesale price index was
# 0.65% in April 2026, so 20% is far outside the normal range. ESTIMATE, not a rule from any authority.
UNUSUAL_PRICE_CHANGE = 0.20


@dataclasses.dataclass(frozen=True)
class Change:
    """One row that was added, removed or changed. The missing side is None."""

    table: str
    key: tuple[str, ...]
    before: Row | None
    after: Row | None

    @property
    def kind(self) -> str:
        """added, removed or changed."""
        if self.before is None:
            return "added"
        if self.after is None:
            return "removed"
        return "changed"

    def changed_columns(self) -> list[str]:
        """Names of the columns with different values; empty for added and removed rows."""
        if self.before is None or self.after is None:
            return []
        return [column for column in SHAPES[self.table].columns if self.before[column] != self.after[column]]


def compare(before: Tables, after: Tables) -> list[Change]:
    """Find every difference between two snapshots, table by table, sorted by key."""
    changes: list[Change] = []
    for table in SHAPES:
        old = {key_of(table, row): row for row in before[table]}
        new = {key_of(table, row): row for row in after[table]}
        for key in sorted(old.keys() | new.keys()):
            if old.get(key) != new.get(key):
                changes.append(Change(table, key, old.get(key), new.get(key)))
    return changes


def is_unusual_price(change: Change) -> bool:
    """True if a price moved by more than UNUSUAL_PRICE_CHANGE."""
    if change.table != "price_ceilings" or change.before is None or change.after is None:
        return False
    old, new = int(change.before["price_paise"]), int(change.after["price_paise"])
    return abs(new - old) > UNUSUAL_PRICE_CHANGE * old


def rupees(paise: str) -> str:
    """Show paise as rupees: "754" becomes "₹7.54"."""
    return f"₹{int(paise) / 100:.2f}"


def describe(change: Change) -> str:
    """Say one change in one line."""
    row = change.after or change.before
    assert row is not None  # one side always exists
    if change.table == "banned_combinations" and change.kind == "added":
        return f"NEW BAN from {row['starts_on']}: {row['printed_name']} ({row['notification']})"
    if change.table == "schedule_rules" and change.kind == "added":
        return f"NEW RULE from {row['starts_on']}: {change.key[0]}"
    if change.table == "price_ceilings" and "price_paise" in change.changed_columns():
        assert change.before is not None and change.after is not None
        warning = "  <-- unusual, check the source" if is_unusual_price(change) else ""
        prices = f"{rupees(change.before['price_paise'])} -> {rupees(change.after['price_paise'])}"
        return f"PRICE {row['medicine']}, {row['strength_text']}: {prices}{warning}"
    name = ", ".join(change.key)
    if change.kind == "changed":
        return f"changed {change.table} {name}: {', '.join(change.changed_columns())}"
    return f"{change.kind} {change.table} {name}"


def report(before: Tables, after: Tables) -> str:
    """Write the whole report as text. Bans, rules and prices come first, because a shop has to act on them."""
    changes = compare(before, after)
    if not changes:
        return "No differences.\n"
    important = ("banned_combinations", "schedule_rules", "price_ceilings")
    # False sorts before True, so the important tables come first; otherwise the order stays as it is.
    ordered = sorted(changes, key=lambda change: change.table not in important)
    return f"{len(changes)} difference(s)\n" + "\n".join(describe(change) for change in ordered) + "\n"
