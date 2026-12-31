"""Store fixed apartment amounts for standalone expenses."""

import sqlalchemy as sa
from alembic import op

revision = "0027_manual_expense_amounts"
down_revision = "0026_lease_tenant_contacts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("expense_bills") as batch:
        batch.add_column(sa.Column("manual_amounts", sa.JSON(none_as_null=True), nullable=True))


def downgrade() -> None:
    bills = sa.table("expense_bills", sa.column("manual_amounts"))
    populated = sa.select(sa.literal(1)).select_from(bills).where(bills.c.manual_amounts.is_not(None)).limit(1)
    if op.get_bind().execute(populated).first():
        raise RuntimeError("Cannot drop saved manual expense amounts.")
    with op.batch_alter_table("expense_bills") as batch:
        batch.drop_column("manual_amounts")
