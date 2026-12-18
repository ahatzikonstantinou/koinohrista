"""remove_utility_meters

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-17 13:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0007"
down_revision: Union[str, Sequence[str], None] = "0006"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("apartments", schema=None) as batch_op:
        batch_op.drop_column("utility_meters_json")


def downgrade() -> None:
    with op.batch_alter_table("apartments", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "utility_meters_json",
                sa.JSON(),
                nullable=False,
                server_default=sa.text("'{}'"),
            )
        )
