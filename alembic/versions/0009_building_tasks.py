"""Add building_tasks table for building-level maintenance and administrative tasks."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

revision = "0009_building_tasks"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "building_tasks",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", UUIDString(), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("building_id", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("category", sa.String(length=32), nullable=False, server_default="maintenance"),
        sa.Column("priority", sa.String(length=20), nullable=False, server_default="normal"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="open"),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("completed_at", UTCDateTime(), nullable=True),
        sa.Column("assignee_name", sa.String(length=150), nullable=True),
        sa.Column("estimated_cost", MoneyDecimal(14, 4), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("updated_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(["organization_id"], ["iam_organizations.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["building_id"], ["buildings.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_user_id"], ["iam_users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "category IN ('maintenance', 'repair', 'inspection', 'cleaning', 'legal', 'other')",
            name="ck_building_tasks_category",
        ),
        sa.CheckConstraint(
            "priority IN ('low', 'normal', 'high', 'urgent')",
            name="ck_building_tasks_priority",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'in_progress', 'completed', 'cancelled')",
            name="ck_building_tasks_status",
        ),
        sa.CheckConstraint(
            "estimated_cost IS NULL OR estimated_cost >= 0",
            name="ck_building_tasks_non_negative_estimated_cost",
        ),
    )
    op.create_index("ix_building_tasks_public_uuid", "building_tasks", ["public_uuid"], unique=True)
    op.create_index("ix_building_tasks_organization_id", "building_tasks", ["organization_id"], unique=False)
    op.create_index("ix_building_tasks_building_id", "building_tasks", ["building_id"], unique=False)
    op.create_index("ix_building_tasks_created_by_user_id", "building_tasks", ["created_by_user_id"], unique=False)
    op.create_index("ix_building_tasks_status", "building_tasks", ["status"], unique=False)
    op.create_index("ix_building_tasks_due_date", "building_tasks", ["due_date"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_building_tasks_due_date", table_name="building_tasks")
    op.drop_index("ix_building_tasks_status", table_name="building_tasks")
    op.drop_index("ix_building_tasks_created_by_user_id", table_name="building_tasks")
    op.drop_index("ix_building_tasks_building_id", table_name="building_tasks")
    op.drop_index("ix_building_tasks_organization_id", table_name="building_tasks")
    op.drop_index("ix_building_tasks_public_uuid", table_name="building_tasks")
    op.drop_table("building_tasks")

