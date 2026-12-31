"""Store contact details for contractual tenants."""

import sqlalchemy as sa
from alembic import op

revision = "0026_lease_tenant_contacts"
down_revision = "0025_lease_charge_rules"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("lease_payers") as batch:
        batch.add_column(sa.Column("contact_email", sa.String(254), nullable=True))
        batch.add_column(sa.Column("contact_phone", sa.String(64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("lease_payers") as batch:
        batch.drop_column("contact_phone")
        batch.drop_column("contact_email")
