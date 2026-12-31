"""Versioned lease charge rules and issued payer shares."""

from alembic import context, op
import sqlalchemy as sa


revision = "0025_lease_charge_rules"
down_revision = "0024_charge_line_categories"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("leases") as batch:
        batch.create_index("ux_leases_apartment_scope", ["id", "apartment_id", "organization_id"], unique=True)
    with op.batch_alter_table("lease_payers") as batch:
        batch.create_index("ux_lease_payers_lease_scope", ["id", "lease_id", "organization_id"], unique=True)
    with op.batch_alter_table("expense_allocations") as batch:
        batch.create_index("ux_expense_allocations_revision_scope", ["id", "statement_revision", "apartment_id", "organization_id"], unique=True)

    op.create_table(
        "lease_charge_rules",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, nullable=False),
        sa.Column("lease_id", sa.Integer, nullable=False),
        sa.Column("category_key", sa.String(32), nullable=False),
        sa.Column("split_type", sa.String(20), nullable=False),
        sa.Column("valid_from", sa.Date, nullable=False),
        sa.Column("valid_to", sa.Date, nullable=True),
        sa.Column("remainder_payer_id", sa.Integer, nullable=True),
        sa.ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_lease_charge_rules_lease_scope", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["remainder_payer_id", "lease_id", "organization_id"],
            ["lease_payers.id", "lease_payers.lease_id", "lease_payers.organization_id"],
            name="fk_lease_charge_rules_remainder_scope", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("id", "lease_id", "organization_id", name="uq_lease_charge_rules_scope"),
        sa.UniqueConstraint("organization_id", "lease_id", "category_key", "valid_from", name="uq_lease_charge_rules_start"),
        sa.CheckConstraint("category_key IN ('rent', 'common_charges', 'general', 'elevator', 'heating')", name="category"),
        sa.CheckConstraint("split_type IN ('percentage', 'fixed_amount')", name="split_type"),
        sa.CheckConstraint("remainder_payer_id IS NULL OR split_type = 'fixed_amount'", name="remainder"),
        sa.CheckConstraint("valid_to IS NULL OR valid_from < valid_to", name="interval"),
    )

    op.create_table(
        "lease_charge_rule_members",
        sa.Column("rule_id", sa.Integer, primary_key=True),
        sa.Column("lease_payer_id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, nullable=False),
        sa.Column("lease_id", sa.Integer, nullable=False),
        sa.Column("split_value", sa.Numeric(14, 4), nullable=False),
        sa.ForeignKeyConstraint(
            ["rule_id", "lease_id", "organization_id"],
            ["lease_charge_rules.id", "lease_charge_rules.lease_id", "lease_charge_rules.organization_id"],
            name="fk_lease_charge_rule_members_rule_scope", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["lease_payer_id", "lease_id", "organization_id"],
            ["lease_payers.id", "lease_payers.lease_id", "lease_payers.organization_id"],
            name="fk_lease_charge_rule_members_payer_scope", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("rule_id", "lease_payer_id", "lease_id", "organization_id", name="uq_lease_charge_rule_members_scope"),
        sa.CheckConstraint("split_value >= 0", name="value"),
    )

    op.create_table(
        "common_charge_line_shares",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("organization_id", sa.Integer, nullable=False),
        sa.Column("apartment_id", sa.Integer, nullable=False),
        sa.Column("lease_id", sa.Integer, nullable=False),
        sa.Column("expense_allocation_id", sa.Integer, nullable=False),
        sa.Column("statement_revision", sa.Integer, nullable=False),
        sa.Column("rule_id", sa.Integer, nullable=False),
        sa.Column("lease_payer_id", sa.Integer, nullable=False),
        sa.Column("amount", sa.Numeric(14, 4), nullable=False),
        sa.ForeignKeyConstraint(
            ["expense_allocation_id", "statement_revision", "apartment_id", "organization_id"],
            ["expense_allocations.id", "expense_allocations.statement_revision", "expense_allocations.apartment_id", "expense_allocations.organization_id"],
            name="fk_common_charge_line_shares_source", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["lease_id", "apartment_id", "organization_id"],
            ["leases.id", "leases.apartment_id", "leases.organization_id"],
            name="fk_common_charge_line_shares_lease_scope", ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rule_id", "lease_payer_id", "lease_id", "organization_id"],
            ["lease_charge_rule_members.rule_id", "lease_charge_rule_members.lease_payer_id", "lease_charge_rule_members.lease_id", "lease_charge_rule_members.organization_id"],
            name="fk_common_charge_line_shares_member_scope", ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("expense_allocation_id", "statement_revision", "lease_payer_id", name="uq_common_charge_line_shares_issued_share"),
        sa.CheckConstraint("statement_revision >= 1", name="revision"),
        sa.CheckConstraint("amount >= 0", name="amount"),
    )


def downgrade() -> None:
    if not context.is_offline_mode():
        rules = sa.table("lease_charge_rules")
        if op.get_bind().scalar(sa.select(sa.literal(1)).select_from(rules).limit(1)):
            raise RuntimeError("Cannot downgrade while lease charge rules exist.")
    op.drop_table("common_charge_line_shares")
    op.drop_table("lease_charge_rule_members")
    op.drop_table("lease_charge_rules")
    with op.batch_alter_table("expense_allocations") as batch:
        batch.drop_index("ux_expense_allocations_revision_scope")
    with op.batch_alter_table("lease_payers") as batch:
        batch.drop_index("ux_lease_payers_lease_scope")
    with op.batch_alter_table("leases") as batch:
        batch.drop_index("ux_leases_apartment_scope")
