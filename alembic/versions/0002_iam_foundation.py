"""iam_foundation

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-11 03:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: Union[str, Sequence[str], None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 13 v2 domain tables that carry organization_id (all except allocation_profile_shares)
_ORG_SCOPED_TABLES: tuple[str, ...] = (
    "buildings",
    "apartments",
    "unit_owners",
    "allocation_profiles",
    "leases",
    "lease_payers",
    "oil_purchases",
    "oil_tank_balances",
    "common_charge_statements",
    "common_charge_assessments",
    "expense_bills",
    "payments",
    "payment_allocations",
)

# Domain tables that optionally link to iam_users.id
_USER_LINKED_TABLES: frozenset[str] = frozenset({"unit_owners", "lease_payers"})


def upgrade() -> None:
    """Create the 6 IAM tables and wire organization_id / user_id FKs onto domain tables."""
    op.create_table(
        "iam_organizations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("subscription_tier", sa.String(length=32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_organizations")),
    )
    with op.batch_alter_table("iam_organizations", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_iam_organizations_public_uuid"), ["public_uuid"], unique=True)

    op.create_table(
        "iam_users",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("phone_e164", sa.String(length=32), nullable=True),
        sa.Column("password_hash", sa.String(length=255), nullable=True),
        sa.Column("totp_secret_enc", sa.String(length=512), nullable=True),
        sa.Column("webauthn_json", sa.JSON(), nullable=False),
        sa.Column("locale_country_code", sa.String(length=4), nullable=False),
        sa.Column("ui_language", sa.String(length=10), nullable=False),
        sa.Column("reporting_currency", sa.String(length=3), nullable=False),
        sa.Column("tax_residence_country", sa.String(length=4), nullable=False),
        sa.Column("preferred_messaging", sa.String(length=32), nullable=False),
        sa.Column("font_scale_pct", sa.Integer(), nullable=False),
        sa.Column("theme_mode", sa.String(length=24), nullable=False),
        sa.Column("ui_preferences_json", sa.JSON(), nullable=False),
        sa.Column("emergency_delegate_email", sa.String(length=320), nullable=True),
        sa.Column("emergency_inactivity_days", sa.Integer(), nullable=False),
        sa.Column("last_active_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("font_scale_pct IN (100, 120, 140)", name=op.f("ck_iam_users_font_scale_pct")),
        sa.CheckConstraint(
            "theme_mode IN ('light', 'dark', 'high_contrast')",
            name=op.f("ck_iam_users_theme_mode"),
        ),
        sa.CheckConstraint(
            "emergency_inactivity_days > 0",
            name=op.f("ck_iam_users_positive_emergency_inactivity_days"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_users")),
    )
    with op.batch_alter_table("iam_users", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_iam_users_email"), ["email"], unique=True)
        batch_op.create_index(batch_op.f("ix_iam_users_public_uuid"), ["public_uuid"], unique=True)

    op.create_table(
        "iam_user_roles",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("scope_type", sa.String(length=24), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("is_read_only", sa.Boolean(), nullable=False),
        sa.Column("granted_by_user_id", sa.Integer(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revocation_reason", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "scope_type IN ('organization', 'building', 'unit', 'lease')",
            name=op.f("ck_iam_user_roles_scope_type"),
        ),
        sa.CheckConstraint(
            "role IN ('building_admin', 'unit_owner', 'co_owner', 'property_manager', 'tenant', 'field_staff', 'accountant', 'agent')",
            name=op.f("ck_iam_user_roles_role"),
        ),
        sa.ForeignKeyConstraint(
            ["granted_by_user_id"],
            ["iam_users.id"],
            name=op.f("fk_iam_user_roles_granted_by_user_id_iam_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_iam_user_roles_organization_id_iam_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["iam_users.id"],
            name=op.f("fk_iam_user_roles_user_id_iam_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_user_roles")),
    )
    with op.batch_alter_table("iam_user_roles", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_iam_user_roles_granted_by_user_id"), ["granted_by_user_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_user_roles_organization_id"), ["organization_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_user_roles_role"), ["role"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_user_roles_scope_id"), ["scope_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_user_roles_scope_type"), ["scope_type"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_user_roles_user_id"), ["user_id"], unique=False)

    op.create_table(
        "iam_emergency_delegations",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("grantor_user_id", sa.Integer(), nullable=False),
        sa.Column("delegate_email", sa.String(length=320), nullable=False),
        sa.Column("delegate_user_id", sa.Integer(), nullable=True),
        sa.Column("scope_type", sa.String(length=24), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("inactivity_threshold_days", sa.Integer(), nullable=False),
        sa.Column("triggered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("grace_ends_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revocation_reason", sa.String(length=255), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "scope_type IN ('organization', 'building', 'unit', 'lease')",
            name=op.f("ck_iam_emergency_delegations_scope_type"),
        ),
        sa.CheckConstraint(
            "status IN ('inactive', 'pending_grace', 'active', 'revoked', 'expired')",
            name=op.f("ck_iam_emergency_delegations_status"),
        ),
        sa.CheckConstraint(
            "inactivity_threshold_days > 0",
            name=op.f("ck_iam_emergency_delegations_positive_inactivity_threshold_days"),
        ),
        sa.ForeignKeyConstraint(
            ["delegate_user_id"],
            ["iam_users.id"],
            name=op.f("fk_iam_emergency_delegations_delegate_user_id_iam_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["grantor_user_id"],
            ["iam_users.id"],
            name=op.f("fk_iam_emergency_delegations_grantor_user_id_iam_users"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_iam_emergency_delegations_organization_id_iam_organizations"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_emergency_delegations")),
    )
    with op.batch_alter_table("iam_emergency_delegations", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_iam_emergency_delegations_delegate_email"), ["delegate_email"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_emergency_delegations_delegate_user_id"), ["delegate_user_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_emergency_delegations_grantor_user_id"), ["grantor_user_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_emergency_delegations_organization_id"), ["organization_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_emergency_delegations_public_uuid"), ["public_uuid"], unique=True)
        batch_op.create_index(batch_op.f("ix_iam_emergency_delegations_status"), ["status"], unique=False)

    op.create_table(
        "iam_magic_links",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=True),
        sa.Column("scope_type", sa.String(length=24), nullable=False),
        sa.Column("scope_id", sa.Integer(), nullable=True),
        sa.Column("permissions_json", sa.JSON(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "scope_type IN ('organization', 'building', 'unit', 'lease')",
            name=op.f("ck_iam_magic_links_scope_type"),
        ),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_iam_magic_links_organization_id_iam_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["iam_users.id"],
            name=op.f("fk_iam_magic_links_user_id_iam_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_magic_links")),
    )
    with op.batch_alter_table("iam_magic_links", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_iam_magic_links_expires_at"), ["expires_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_magic_links_organization_id"), ["organization_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_magic_links_public_uuid"), ["public_uuid"], unique=True)
        batch_op.create_index(batch_op.f("ix_iam_magic_links_scope_id"), ["scope_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_magic_links_token_hash"), ["token_hash"], unique=True)
        batch_op.create_index(batch_op.f("ix_iam_magic_links_user_id"), ["user_id"], unique=False)

    op.create_table(
        "iam_sessions",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("public_uuid", sa.String(length=36), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("organization_id", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("active_role", sa.String(length=32), nullable=False),
        sa.Column("ip_address", sa.String(length=45), nullable=True),
        sa.Column("user_agent", sa.String(length=500), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["organization_id"],
            ["iam_organizations.id"],
            name=op.f("fk_iam_sessions_organization_id_iam_organizations"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["iam_users.id"],
            name=op.f("fk_iam_sessions_user_id_iam_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_iam_sessions")),
    )
    with op.batch_alter_table("iam_sessions", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_iam_sessions_expires_at"), ["expires_at"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_sessions_organization_id"), ["organization_id"], unique=False)
        batch_op.create_index(batch_op.f("ix_iam_sessions_public_uuid"), ["public_uuid"], unique=True)
        batch_op.create_index(batch_op.f("ix_iam_sessions_token_hash"), ["token_hash"], unique=True)
        batch_op.create_index(batch_op.f("ix_iam_sessions_user_id"), ["user_id"], unique=False)

    # Wire NOT NULL + RESTRICT organization_id FKs (13 tables) & SET NULL user_id FKs (2 tables)
    for table_name in _ORG_SCOPED_TABLES:
        with op.batch_alter_table(table_name, schema=None) as batch_op:
            batch_op.alter_column(
                "organization_id",
                existing_type=sa.Integer(),
                nullable=False,
            )
            batch_op.create_foreign_key(
                batch_op.f(f"fk_{table_name}_organization_id_iam_organizations"),
                "iam_organizations",
                ["organization_id"],
                ["id"],
                ondelete="RESTRICT",
            )
            if table_name in _USER_LINKED_TABLES:
                batch_op.create_foreign_key(
                    batch_op.f(f"fk_{table_name}_user_id_iam_users"),
                    "iam_users",
                    ["user_id"],
                    ["id"],
                    ondelete="SET NULL",
                )


def downgrade() -> None:
    """Revert domain table IAM FKs/NOT NULL constraints and drop the 6 IAM tables."""
    for table_name in reversed(_ORG_SCOPED_TABLES):
        with op.batch_alter_table(table_name, schema=None) as batch_op:
            if table_name in _USER_LINKED_TABLES:
                batch_op.drop_constraint(
                    batch_op.f(f"fk_{table_name}_user_id_iam_users"),
                    type_="foreignkey",
                )
            batch_op.drop_constraint(
                batch_op.f(f"fk_{table_name}_organization_id_iam_organizations"),
                type_="foreignkey",
            )
            batch_op.alter_column(
                "organization_id",
                existing_type=sa.Integer(),
                nullable=True,
            )

    with op.batch_alter_table("iam_sessions", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_iam_sessions_user_id"))
        batch_op.drop_index(batch_op.f("ix_iam_sessions_token_hash"))
        batch_op.drop_index(batch_op.f("ix_iam_sessions_public_uuid"))
        batch_op.drop_index(batch_op.f("ix_iam_sessions_organization_id"))
        batch_op.drop_index(batch_op.f("ix_iam_sessions_expires_at"))
    op.drop_table("iam_sessions")

    with op.batch_alter_table("iam_magic_links", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_iam_magic_links_user_id"))
        batch_op.drop_index(batch_op.f("ix_iam_magic_links_token_hash"))
        batch_op.drop_index(batch_op.f("ix_iam_magic_links_scope_id"))
        batch_op.drop_index(batch_op.f("ix_iam_magic_links_public_uuid"))
        batch_op.drop_index(batch_op.f("ix_iam_magic_links_organization_id"))
        batch_op.drop_index(batch_op.f("ix_iam_magic_links_expires_at"))
    op.drop_table("iam_magic_links")

    with op.batch_alter_table("iam_emergency_delegations", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_iam_emergency_delegations_status"))
        batch_op.drop_index(batch_op.f("ix_iam_emergency_delegations_public_uuid"))
        batch_op.drop_index(batch_op.f("ix_iam_emergency_delegations_organization_id"))
        batch_op.drop_index(batch_op.f("ix_iam_emergency_delegations_grantor_user_id"))
        batch_op.drop_index(batch_op.f("ix_iam_emergency_delegations_delegate_user_id"))
        batch_op.drop_index(batch_op.f("ix_iam_emergency_delegations_delegate_email"))
    op.drop_table("iam_emergency_delegations")

    with op.batch_alter_table("iam_user_roles", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_iam_user_roles_user_id"))
        batch_op.drop_index(batch_op.f("ix_iam_user_roles_scope_type"))
        batch_op.drop_index(batch_op.f("ix_iam_user_roles_scope_id"))
        batch_op.drop_index(batch_op.f("ix_iam_user_roles_role"))
        batch_op.drop_index(batch_op.f("ix_iam_user_roles_organization_id"))
        batch_op.drop_index(batch_op.f("ix_iam_user_roles_granted_by_user_id"))
    op.drop_table("iam_user_roles")

    with op.batch_alter_table("iam_users", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_iam_users_public_uuid"))
        batch_op.drop_index(batch_op.f("ix_iam_users_email"))
    op.drop_table("iam_users")

    with op.batch_alter_table("iam_organizations", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_iam_organizations_public_uuid"))
    op.drop_table("iam_organizations")
