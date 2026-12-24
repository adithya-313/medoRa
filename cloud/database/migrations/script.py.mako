"""${message}

Explain here, in plain English, what this step changes and why.
"""

import sqlalchemy as sa
from alembic import op

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply this step."""
    ${upgrades if upgrades else "raise NotImplementedError"}


def downgrade() -> None:
    """Undo this step completely, so that up, down, up gives the same schema again."""
    ${downgrades if downgrades else "raise NotImplementedError"}
