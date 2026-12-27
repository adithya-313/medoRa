"""One short text for all stock and all money of a shop. Two copies with the same hash hold the same.

The same text is made in desktop/core/src/store.rs (ledger_hash). It is the SHA-256 of these lines, sorted:

    stock <batch_id> <units>                    for every batch whose stock is not zero
    bill <number> <payable_paise>               for every bill of a counter
"""

from __future__ import annotations

import hashlib
from uuid import UUID

from cloud.database.connection import Connection


def hash_lines(lines: list[str]) -> str:
    """Make the hash from lines in any order."""
    return hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest()


def stock_lines(connection: Connection, shop_id: UUID) -> list[str]:
    """All batches of a shop that have stock, also below zero."""
    rows = connection.execute(
        "SELECT batch_id, quantity FROM current_stock WHERE shop_id = %s AND quantity <> 0", (shop_id,)
    ).fetchall()
    return [f"stock {batch_id} {quantity}" for batch_id, quantity in rows]


def bill_lines(connection: Connection, shop_id: UUID, letter: str) -> list[str]:
    """All bills that one counter has made."""
    rows = connection.execute(
        "SELECT number, payable_paise FROM bills WHERE shop_id = %s AND counter_letter = %s",
        (shop_id, letter),
    ).fetchall()
    return [f"bill {number} {payable}" for number, payable in rows]
