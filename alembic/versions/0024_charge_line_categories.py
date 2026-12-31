"""Snapshot the billing category and statement revision on issued cost lines."""

from alembic import context, op
import sqlalchemy as sa


revision = "0024_charge_line_categories"
down_revision = "0023_apartment_credits"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("expense_allocations") as batch:
        batch.add_column(sa.Column("category_key", sa.String(32), nullable=True))
        batch.add_column(sa.Column("statement_revision", sa.Integer(), nullable=True))


def downgrade() -> None:
    if not context.is_offline_mode():
        lines = sa.table("expense_allocations", sa.column("category_key"), sa.column("statement_revision"))
        populated = sa.select(sa.literal(1)).where(
            sa.or_(lines.c.category_key.is_not(None), lines.c.statement_revision.is_not(None))
        ).limit(1)
        if op.get_bind().scalar(populated):
            raise RuntimeError("Cannot downgrade while issued charge category snapshots exist.")
    with op.batch_alter_table("expense_allocations", recreate="never") as batch:
        batch.drop_column("statement_revision")
        batch.drop_column("category_key")
