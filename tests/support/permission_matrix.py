"""The permission matrix as agreed, written by hand and independent of the database.

yes = allowed, consent = only while the owner has opened the shop, no = refused. The columns are the apps.
If this page and the table role_permissions differ, a test fails. Change both together, on purpose.
"""

from __future__ import annotations

ROLES = [
    "owner", "pharmacist", "cashier", "auditor", "government_viewer", "sentinel_admin", "sentinel_support",
]  # fmt: skip
APPS = ["desktop", "owner", "admin"]
STAFF_ROLES = {"government_viewer", "sentinel_admin", "sentinel_support"}

# D = desktop app, O = owner app, A = admin app, A! = admin app with the owner's consent, - = not allowed
#                     owner  pharm. cashier auditor gov.  s_admin s_support
MATRIX_TEXT = """
shop.read             DO     D      D       O       -     A!      A!
product.read          DO     D      D       O       -     A!      A!
stock.read            DO     D      D       O       -     A!      A!
sale.record           D      D      D       -       -     -       -
stock.receive         D      D      -       -       -     -       -
stock.adjust          D      D      -       -       -     -       -
audit.read            DO     -      -       O       -     -       -
member.read           O      -      -       -       -     -       -
member.manage         O      -      -       -       -     -       -
duty.read             DO     D      D       O       -     A!      -
duty.take             -      D      -       -       -     -       -
offline_pass.issue    D      D      D       -       -     -       -
consent.decide        O      -      -       -       -     -       -
access.request        -      -      -       -       -     A       A
aggregate.read        -      -      -       -       A     A       A
bill.read             DO     D      D       O       -     -       -
sale.return           D      D      -       -       -     -       -
batch.override        -      D      -       -       -     -       -
customer.read         DO     D      D       -       -     -       -
customer.write        DO     D      D       -       -     -       -
credit.collect        DO     D      D       -       -     -       -
credit.set_limit      DO     -      -       -       -     -       -
shop.manage           O      -      -       -       -     -       -
sale.approve          -      D      -       -       -     -       -
register.read         DO     D      -       O       -     -       -
recall.read           DO     D      D       O       -     -       -
recall.handle         DO     D      -       -       -     -       -
sync.use              D      D      D       -       -     -       -
task.read             DO     D      D       O       -     -       -
task.solve            DO     D      -       -       -     -       -
purchase.read         DO     D      -       O       -     -       -
purchase.manage       DO     D      -       -       -     -       -
count.record          D      D      D       -       -     -       -
count.approve         DO     D      -       -       -     -       -
report.read           DO     -      -       O       -     -       -
team.read             DO     -      -       -       -     -       -
self.read             DO     D      D       -       -     -       -
goal.manage           DO     -      -       -       -     -       -
counter.ask           DO     -      -       -       -     -       -
"""
LETTERS = {"desktop": "D", "owner": "O", "admin": "A"}


def read_matrix() -> dict[tuple[str, str], str]:
    """Turn the text above into {(role, action): cell}."""
    cells: dict[tuple[str, str], str] = {}
    for line in MATRIX_TEXT.strip().splitlines():
        action, *values = line.split()
        for role, value in zip(ROLES, values, strict=True):
            cells[(role, action)] = value
    return cells


CELLS = read_matrix()
ACTIONS = sorted({action for _, action in CELLS})


def is_allowed(role: str, action: str, app: str, has_consent: bool = False) -> bool:
    """Say whether the agreed matrix allows this."""
    cell = CELLS[(role, action)]
    if cell == "-" or LETTERS[app] not in cell:
        return False
    return has_consent or "!" not in cell


def works_in_database(role: str, action: str, has_consent: bool = False) -> bool:
    """The database knows role and consent, but not the app (see migration 0009)."""
    return any(is_allowed(role, action, app, has_consent) for app in APPS)
