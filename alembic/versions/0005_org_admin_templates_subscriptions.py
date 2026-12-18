"""org_admin_templates_subscriptions

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-14 19:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: Union[str, Sequence[str], None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ROLE_CHECK_V2 = (
    "role IN ('building_admin', 'unit_owner', 'co_owner', 'property_manager', "
    "'tenant', 'field_staff', 'accountant', 'agent')"
)
_ROLE_CHECK_V5 = (
    "role IN ('org_admin', 'building_admin', 'unit_owner', 'co_owner', 'property_manager', "
    "'tenant', 'field_staff', 'accountant', 'agent')"
)


def upgrade() -> None:
    """Add org_admin role, platform admin flag, org subscription fields, and document_templates table."""
    with op.batch_alter_table("iam_organizations", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "subscription_status",
                sa.String(length=24),
                server_default="active",
                nullable=False,
            )
        )
        batch_op.add_column(sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("grace_ends_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("current_period_ends_at", sa.DateTime(timezone=True), nullable=True))
        batch_op.add_column(sa.Column("max_buildings", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("max_units", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("billing_customer_id", sa.String(length=128), nullable=True))
        batch_op.create_check_constraint(
            op.f("ck_iam_organizations_subscription_status"),
            "subscription_status IN ('active', 'trialing', 'grace', 'expired', 'suspended')",
        )
        batch_op.create_check_constraint(
            op.f("ck_iam_organizations_positive_max_buildings"),
            "max_buildings IS NULL OR max_buildings > 0",
        )
        batch_op.create_check_constraint(
            op.f("ck_iam_organizations_positive_max_units"),
            "max_units IS NULL OR max_units > 0",
        )

    with op.batch_alter_table("iam_users", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column(
                "is_platform_admin",
                sa.Boolean(),
                server_default=sa.false(),
                nullable=False,
            )
        )

    with op.batch_alter_table("iam_user_roles", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_iam_user_roles_role"), type_="check")
        batch_op.create_check_constraint(op.f("ck_iam_user_roles_role"), _ROLE_CHECK_V5)

    op.create_table(
        "document_templates",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("scope_type", sa.String(length=24), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("template_key", sa.String(length=32), nullable=False),
        sa.Column("lang", sa.String(length=10), nullable=False),
        sa.Column("custom_title", sa.String(length=300), nullable=True),
        sa.Column("custom_body", sa.Text(), nullable=True),
        sa.Column("custom_css", sa.Text(), nullable=True),
        sa.Column("updated_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "scope_type IN ('organization', 'building', 'owner')",
            name=op.f("ck_document_templates_scope_type"),
        ),
        sa.CheckConstraint(
            "template_key IN ('receipt', 'notice')",
            name=op.f("ck_document_templates_template_key"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_document_templates_organization_id_iam_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by_user_id"],
            ["iam_users.id"],
            name=op.f("fk_document_templates_updated_by_user_id_iam_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_templates")),
    )
    with op.batch_alter_table("document_templates", schema=None) as batch_op:
        batch_op.create_index(
            "ix_document_templates_lookup",
            ["organization_id", "scope_type", "scope_id", "template_key", "lang"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_document_templates_organization_id"),
            ["organization_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_document_templates_public_uuid"),
            ["public_uuid"],
            unique=True,
        )
        batch_op.create_index(
            batch_op.f("ix_document_templates_updated_by_user_id"),
            ["updated_by_user_id"],
            unique=False,
        )


def downgrade() -> None:
    """Drop document_templates and revert org_admin, platform admin, and subscription columns."""
    with op.batch_alter_table("document_templates", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_document_templates_updated_by_user_id"))
        batch_op.drop_index(batch_op.f("ix_document_templates_public_uuid"))
        batch_op.drop_index(batch_op.f("ix_document_templates_organization_id"))
        batch_op.drop_index("ix_document_templates_lookup")
    op.drop_table("document_templates")

    with op.batch_alter_table("iam_user_roles", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_iam_user_roles_role"), type_="check")
        batch_op.create_check_constraint(op.f("ck_iam_user_roles_role"), _ROLE_CHECK_V2)

    with op.batch_alter_table("iam_users", schema=None) as batch_op:
        batch_op.drop_column("is_platform_admin")

    with op.batch_alter_table("iam_organizations", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_iam_organizations_positive_max_units"), type_="check")
        batch_op.drop_constraint(op.f("ck_iam_organizations_positive_max_buildings"), type_="check")
        batch_op.drop_constraint(op.f("ck_iam_organizations_subscription_status"), type_="check")
        batch_op.drop_column("billing_customer_id")
        batch_op.drop_column("max_units")
        batch_op.drop_column("max_buildings")
        batch_op.drop_column("current_period_ends_at")
        batch_op.drop_column("grace_ends_at")
        batch_op.drop_column("trial_ends_at")
        batch_op.drop_column("subscription_status")
