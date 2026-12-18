"""metered_allocation_profiles

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-17 20:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0008"
down_revision: Union[str, Sequence[str], None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("allocation_profile_shares", schema=None) as batch_op:
        batch_op.add_column(sa.Column("previous_reading", sa.Numeric(14, 4), nullable=True))
        batch_op.add_column(sa.Column("current_reading", sa.Numeric(14, 4), nullable=True))
        batch_op.add_column(sa.Column("rollover_max", sa.Numeric(14, 4), nullable=True))

    with op.batch_alter_table("allocation_profiles", schema=None) as batch_op:
        batch_op.drop_constraint("allocation_method", type_="check")
        batch_op.create_check_constraint(
            "allocation_method",
            "allocation_method IN ('per_mill', 'per_occupant', 'per_sqm', 'per_sqft', 'equal', 'metered', 'submeter', 'custom')",
        )


def downgrade() -> None:
    with op.batch_alter_table("allocation_profiles", schema=None) as batch_op:
        batch_op.drop_constraint("allocation_method", type_="check")
        batch_op.create_check_constraint(
            "allocation_method",
            "allocation_method IN ('per_mill', 'per_occupant', 'per_sqm', 'per_sqft', 'equal', 'submeter', 'custom')",
        )

    with op.batch_alter_table("allocation_profile_shares", schema=None) as batch_op:
        batch_op.drop_column("rollover_max")
        batch_op.drop_column("current_reading")
        batch_op.drop_column("previous_reading")
