"""security_audit_and_crypto

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12 02:35:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: Union[str, Sequence[str], None] = "0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create append-only iam_audit_logs table and add IBAN crypto columns to buildings and unit_owners."""
    op.create_table(
        "iam_audit_logs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("actor_magic_link_id", sa.Integer(), nullable=True),
        sa.Column("ip_address", sa.String(length=45), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_uuid", sa.String(length=64), nullable=True),
        sa.Column("old_value_json", sa.JSON(), nullable=True),
        sa.Column("new_value_json", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["actor_magic_link_id"],
            ["iam_magic_links.id"],
            name=op.f("fk_iam_audit_logs_actor_magic_link_id_iam_magic_links"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"],
            ["iam_users.id"],
            name=op.f("fk_iam_audit_logs_actor_user_id_iam_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_iam_audit_logs_organization_id_iam_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_audit_logs")),
    )
    with op.batch_alter_table("iam_audit_logs", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_iam_audit_logs_action"), ["action"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_iam_audit_logs_actor_magic_link_id"),
            ["actor_magic_link_id"],
            unique=False,
        )
        batch_op.create_index(batch_op.f("ix_iam_audit_logs_actor_user_id"), ["actor_user_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_audit_logs_created_at"), ["created_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_audit_logs_entity_type"), ["entity_type"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_audit_logs_entity_uuid"), ["entity_uuid"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_iam_audit_logs_organization_id"),
            ["organization_id"],
            unique=False,
        )

    with op.batch_alter_table("buildings", schema=None) as batch_op:
        batch_op.add_column(sa.Column("iban_encrypted", sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column("iban_hmac", sa.String(length=64), nullable=True))
        batch_op.create_index(batch_op.f("ix_buildings_iban_hmac"), ["iban_hmac"], unique=False)

    with op.batch_alter_table("unit_owners", schema=None) as batch_op:
        batch_op.add_column(sa.Column("payout_iban_encrypted", sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column("payout_iban_hmac", sa.String(length=64), nullable=True))
        batch_op.create_index(batch_op.f("ix_unit_owners_payout_iban_hmac"), ["payout_iban_hmac"], unique=False)


def downgrade() -> None:
    """Drop IBAN crypto columns from unit_owners/buildings and drop iam_audit_logs."""
    with op.batch_alter_table("unit_owners", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_unit_owners_payout_iban_hmac"))
        batch_op.drop_column("payout_iban_hmac")
        batch_op.drop_column("payout_iban_encrypted")

    with op.batch_alter_table("buildings", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_buildings_iban_hmac"))
        batch_op.drop_column("iban_hmac")
        batch_op.drop_column("iban_encrypted")

    with op.batch_alter_table("iam_audit_logs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_iam_audit_logs_organization_id"))
        batch_op.drop_index(batch_op.f("ix_iam_audit_logs_entity_uuid"))
        batch_op.drop_index(batch_op.f("ix_iam_audit_logs_entity_type"))
        batch_op.drop_index(batch_op.f("ix_iam_audit_logs_created_at"))
        batch_op.drop_index(batch_op.f("ix_iam_audit_logs_actor_user_id"))
        batch_op.drop_index(batch_op.f("ix_iam_audit_logs_actor_magic_link_id"))
        batch_op.drop_index(batch_op.f("ix_iam_audit_logs_action"))
    op.drop_table("iam_audit_logs")
