"""bill_ingestion_core

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-13 15:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: Union[str, Sequence[str], None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SCOPE_TYPE_CHECK = "scope_type IN ('building', 'apartment')"


def upgrade() -> None:
    """Create utility_supply_accounts, ocr_monthly_quotas, bill_ingestion_jobs and extend expense_bills."""
    with op.batch_alter_table("expense_bills", schema=None) as batch_op:
        batch_op.add_column(sa.Column("contract_number", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("payment_reference_code", sa.String(length=64), nullable=True))
        batch_op.add_column(
            sa.Column("ingestion_source", sa.String(length=24), server_default="manual", nullable=False)
        )
        batch_op.add_column(
            sa.Column("verification_status", sa.String(length=24), server_default="verified", nullable=False)
        )
        batch_op.create_index(
            batch_op.f("ix_expense_bills_payment_reference_code"),
            ["payment_reference_code"],
            unique=False,
        )
        batch_op.create_check_constraint(
            op.f("ck_expense_bills_ingestion_source"),
            "ingestion_source IN ('manual', 'camera_ocr', 'email_inbox', 'provider_api', 'import')",
        )
        batch_op.create_check_constraint(
            op.f("ck_expense_bills_verification_status"),
            "verification_status IN ('verified', 'pending_review', 'rejected')",
        )

    op.create_table(
        "utility_supply_accounts",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("scope_type", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=False),
        sa.Column("provider_code", sa.String(length=64), nullable=False),
        sa.Column("supply_category", sa.String(length=40), nullable=False),
        sa.Column("identifier_config_enc", sa.Text(), nullable=True),
        sa.Column("polling_enabled", sa.Boolean(), nullable=False),
        sa.Column("polling_interval_hours", sa.Integer(), nullable=False),
        sa.Column("last_checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_external_bill_id", sa.String(length=120), nullable=True),
        sa.Column("last_status", sa.String(length=24), nullable=False),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False),
        sa.Column("notify_target_role", sa.String(length=32), nullable=True),
        sa.Column("notify_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_SCOPE_TYPE_CHECK, name=op.f("ck_utility_supply_accounts_scope_type")),
        sa.CheckConstraint(
            "last_status IN ('ok', 'no_new_bill', 'blocked_captcha', 'parse_error', 'disabled')",
            name=op.f("ck_utility_supply_accounts_last_status"),
        ),
        sa.CheckConstraint(
            "polling_interval_hours >= 24 AND polling_interval_hours <= 72",
            name=op.f("ck_utility_supply_accounts_polling_interval_range"),
        ),
        sa.CheckConstraint(
            "consecutive_failures >= 0",
            name=op.f("ck_utility_supply_accounts_non_negative_consecutive_failures"),
        ),
        sa.ForeignKeyConstraint(
            ["notify_user_id"],
            ["iam_users.id"],
            name=op.f("fk_utility_supply_accounts_notify_user_id_iam_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_utility_supply_accounts_organization_id_iam_organizations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_utility_supply_accounts")),
    )
    with op.batch_alter_table("utility_supply_accounts", schema=None) as batch_op:
        batch_op.create_index(
            "ix_utility_supply_accounts_scope",
            ["organization_id", "scope_type", "scope_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_utility_supply_accounts_notify_user_id"), ["notify_user_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_utility_supply_accounts_organization_id"), ["organization_id"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_utility_supply_accounts_provider_code"), ["provider_code"], unique=False
        )
        batch_op.create_index(
            batch_op.f("ix_utility_supply_accounts_public_uuid"), ["public_uuid"], unique=True
        )

    op.create_table(
        "ocr_monthly_quotas",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("scope_type", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=False),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("month", sa.Integer(), nullable=False),
        sa.Column("used_count", sa.Integer(), nullable=False),
        sa.Column("limit_count", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(_SCOPE_TYPE_CHECK, name=op.f("ck_ocr_monthly_quotas_scope_type")),
        sa.CheckConstraint("year >= 1900 AND year <= 2200", name=op.f("ck_ocr_monthly_quotas_valid_year")),
        sa.CheckConstraint("month >= 1 AND month <= 12", name=op.f("ck_ocr_monthly_quotas_valid_month")),
        sa.CheckConstraint("used_count >= 0", name=op.f("ck_ocr_monthly_quotas_non_negative_used_count")),
        sa.CheckConstraint("limit_count >= 0", name=op.f("ck_ocr_monthly_quotas_non_negative_limit_count")),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_ocr_monthly_quotas_organization_id_iam_organizations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ocr_monthly_quotas")),
        sa.UniqueConstraint(
            "organization_id",
            "scope_type",
            "scope_id",
            "year",
            "month",
            name="uq_ocr_monthly_quotas_scope_period",
        ),
    )
    with op.batch_alter_table("ocr_monthly_quotas", schema=None) as batch_op:
        batch_op.create_index(
            batch_op.f("ix_ocr_monthly_quotas_organization_id"), ["organization_id"], unique=False
        )

    op.create_table(
        "bill_ingestion_jobs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("scope_type", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=False),
        sa.Column("source_type", sa.String(length=24), nullable=False),
        sa.Column("file_sha256", sa.String(length=64), nullable=False),
        sa.Column("staging_file_path", sa.String(length=500), nullable=True),
        sa.Column("parser_tier", sa.String(length=24), nullable=False),
        sa.Column("extracted_payload_json", sa.JSON(), nullable=False),
        sa.Column("validation_warnings_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("linked_expense_bill_id", sa.Integer(), nullable=True),
        sa.Column("created_by_user_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(_SCOPE_TYPE_CHECK, name=op.f("ck_bill_ingestion_jobs_scope_type")),
        sa.CheckConstraint(
            "source_type IN ('camera_ocr', 'email_inbox', 'provider_api')",
            name=op.f("ck_bill_ingestion_jobs_source_type"),
        ),
        sa.CheckConstraint(
            "parser_tier IN ('deterministic', 'ai_ocr')",
            name=op.f("ck_bill_ingestion_jobs_parser_tier"),
        ),
        sa.CheckConstraint(
            "status IN ('pending_review', 'confirmed', 'discarded', 'failed')",
            name=op.f("ck_bill_ingestion_jobs_status"),
        ),
        sa.CheckConstraint("length(file_sha256) = 64", name=op.f("ck_bill_ingestion_jobs_file_sha256_length")),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["iam_users.id"],
            name=op.f("fk_bill_ingestion_jobs_created_by_user_id_iam_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["linked_expense_bill_id"],
            ["expense_bills.id"],
            name=op.f("fk_bill_ingestion_jobs_linked_expense_bill_id_expense_bills"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_bill_ingestion_jobs_organization_id_iam_organizations"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bill_ingestion_jobs")),
    )
    with op.batch_alter_table("bill_ingestion_jobs", schema=None) as batch_op:
        batch_op.create_index(
            "ix_bill_ingestion_jobs_scope_sha256",
            ["organization_id", "scope_type", "scope_id", "file_sha256"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_bill_ingestion_jobs_created_by_user_id"), ["created_by_user_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_bill_ingestion_jobs_expires_at"), ["expires_at"], unique=False)
        batch_op.create_index(
            batch_op.f("ix_bill_ingestion_jobs_linked_expense_bill_id"),
            ["linked_expense_bill_id"],
            unique=False,
        )
        batch_op.create_index(
            batch_op.f("ix_bill_ingestion_jobs_organization_id"), ["organization_id"], unique=False
        )
        batch_op.create_index(batch_op.f("ix_bill_ingestion_jobs_public_uuid"), ["public_uuid"], unique=True)
        batch_op.create_index(batch_op.f("ix_bill_ingestion_jobs_status"), ["status"], unique=False)


def downgrade() -> None:
    """Drop bill ingestion tables and remove the expense_bills ingestion columns."""
    with op.batch_alter_table("bill_ingestion_jobs", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_bill_ingestion_jobs_status"))
        batch_op.drop_index(batch_op.f("ix_bill_ingestion_jobs_public_uuid"))
        batch_op.drop_index(batch_op.f("ix_bill_ingestion_jobs_organization_id"))
        batch_op.drop_index(batch_op.f("ix_bill_ingestion_jobs_linked_expense_bill_id"))
        batch_op.drop_index(batch_op.f("ix_bill_ingestion_jobs_expires_at"))
        batch_op.drop_index(batch_op.f("ix_bill_ingestion_jobs_created_by_user_id"))
        batch_op.drop_index("ix_bill_ingestion_jobs_scope_sha256")
    op.drop_table("bill_ingestion_jobs")

    with op.batch_alter_table("ocr_monthly_quotas", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_ocr_monthly_quotas_organization_id"))
    op.drop_table("ocr_monthly_quotas")

    with op.batch_alter_table("utility_supply_accounts", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_utility_supply_accounts_public_uuid"))
        batch_op.drop_index(batch_op.f("ix_utility_supply_accounts_provider_code"))
        batch_op.drop_index(batch_op.f("ix_utility_supply_accounts_organization_id"))
        batch_op.drop_index(batch_op.f("ix_utility_supply_accounts_notify_user_id"))
        batch_op.drop_index("ix_utility_supply_accounts_scope")
    op.drop_table("utility_supply_accounts")

    with op.batch_alter_table("expense_bills", schema=None) as batch_op:
        batch_op.drop_constraint(op.f("ck_expense_bills_verification_status"), type_="check")
        batch_op.drop_constraint(op.f("ck_expense_bills_ingestion_source"), type_="check")
        batch_op.drop_index(batch_op.f("ix_expense_bills_payment_reference_code"))
        batch_op.drop_column("verification_status")
        batch_op.drop_column("ingestion_source")
        batch_op.drop_column("payment_reference_code")
        batch_op.drop_column("contract_number")
