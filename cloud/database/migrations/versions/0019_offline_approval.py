"""The pharmacist's offline pass says that they may approve prescription medicines.

The counter reads from its pass who may do what, also while there is internet. "sale.approve" was missing in it. So the counter told the
pharmacist on duty that the pharmacist on duty had not approved, and no prescription medicine could be sold.

What stays: only a pharmacist has this action, only while on duty (desktop/src/identity/person.ts), and the cloud checks the shift again when
the sale arrives (cloud/sync/sales.py).
"""

from __future__ import annotations

from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None

CHANGE = "UPDATE role_permissions SET works_offline = {value} WHERE role = 'pharmacist' AND action = 'sale.approve'"


def upgrade() -> None:
    op.execute(CHANGE.format(value="true"))


def downgrade() -> None:
    op.execute(CHANGE.format(value="false"))
