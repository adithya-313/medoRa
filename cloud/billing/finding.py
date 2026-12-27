"""Find customers and bills by what people remember: a name, the end of a phone number, the number of a bill.

Only a few hits are returned. Whoever needs more types more, so nobody can page through all customers of a pharmacy.
"""

from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from psycopg.rows import dict_row

from cloud.database.connection import Connection

HITS = 10
SHORTEST_TEXT = 3
SHORTEST_NUMBER = 4


def like_pattern(typed: str) -> str:
    """Make a text safe for LIKE, where % and _ stand for "anything". Example: "50%" -> "50\\%"."""
    return re.sub(r"([\\%_])", r"\\\1", typed)


def is_enough(typed: str) -> bool:
    """At least 4 digits or 3 other characters. Less would list half of all customers."""
    return len(typed) >= (SHORTEST_NUMBER if typed.isdigit() else SHORTEST_TEXT)


def find_customers(connection: Connection, typed: str) -> list[dict[str, Any]]:
    """Customers whose name has a word that begins with the text, or whose phone number ends with it.

    Examples: "jos" finds "Joseph P" and "Mini Joseph"; "0003" finds the phone number 9000000003.
    """
    typed = typed.strip()
    if not is_enough(typed):
        return []
    pattern = like_pattern(typed)
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            "SELECT customer_id, name, phone, gstin, credit_limit_paise, "
            "(SELECT coalesce(sum(amount_paise), 0)::bigint FROM credit_entries entry "
            " WHERE entry.customer_id = customers.customer_id) AS owed_paise "
            "FROM customers WHERE name ILIKE %(begin)s OR name ILIKE %(word)s OR phone LIKE %(end)s "
            "ORDER BY name, customer_id LIMIT %(hits)s",
            {"begin": f"{pattern}%", "word": f"% {pattern}%", "end": f"%{pattern}", "hits": HITS},
        ).fetchall()


def find_bills(connection: Connection, shop_id: UUID, typed: str) -> list[dict[str, Any]]:
    """Sales of a shop, the newest first: by the end of the bill number, or by the customer.

    Examples: "123" and "K1/2627/000123" both find that bill; "joseph" finds his last bills.
    """
    typed = typed.strip()
    if not typed:
        return []
    customers = [customer["customer_id"] for customer in find_customers(connection, typed)]
    # People type "123" for K1/2627/000123. A number without its zeros is compared as a number.
    serial = int(typed) if typed.isdecimal() and typed.isascii() and len(typed) <= 6 else None
    with connection.cursor(row_factory=dict_row) as cursor:
        return cursor.execute(
            "SELECT bill_id, number, billed_at, payable_paise, customers.name AS customer_name "
            "FROM bills LEFT JOIN customers USING (tenant_id, customer_id) "
            "WHERE shop_id = %(shop)s AND kind = 'sale' "
            "AND (upper(number) = upper(%(typed)s) OR serial = %(serial)s OR customer_id = ANY(%(customers)s)) "
            "ORDER BY billed_at DESC, serial DESC LIMIT %(hits)s",
            {"shop": shop_id, "typed": typed, "serial": serial, "customers": customers, "hits": HITS},
        ).fetchall()
