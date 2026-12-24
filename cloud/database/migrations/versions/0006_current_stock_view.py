"""Current stock, calculated from the ledger every time it is asked for.

A view looks like a table but stores nothing: it is a saved question. This one adds up the movements of every
batch. Because no total is stored anywhere, no total can ever disagree with the ledger. Whether that is fast
enough with ten million movements was measured in docs/adr/ADR-004-stock-read-model.md.
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

# security_invoker: the view is read with the caller's permissions. Without it, a view uses its owner's
# permissions, and the tenant isolation of the ledger could be bypassed by reading the view.
CREATE_VIEW = """
CREATE VIEW current_stock WITH (security_invoker = true) AS
SELECT tenant_id, shop_id, product_id, batch_id, sum(quantity)::bigint AS quantity
FROM stock_movements
GROUP BY tenant_id, shop_id, product_id, batch_id
"""


def upgrade() -> None:
    """Create the view and let the app read it."""
    op.execute(CREATE_VIEW)
    op.execute("COMMENT ON VIEW current_stock IS 'Stock per shop and batch: the sum of all its movements'")
    op.execute("GRANT SELECT ON current_stock TO medora_app")


def downgrade() -> None:
    """Remove the view. The ledger is not touched."""
    op.execute("DROP VIEW current_stock")
