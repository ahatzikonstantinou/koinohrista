"""Record approved collection destinations and confirmed deposit movements."""

import sqlalchemy as sa
from alembic import context, op

from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

revision = "0014_rent_settlement"
down_revision = "0013_rent_reviews"
branch_labels = None
depends_on = None

# These keys include the primary key. Existing rows need no rewrite or backfill.
_KEYS = (
    ("leases", "deposit", ["currency"]),
    ("rent_charges", "offset", ["lease_id", "currency"]),
    ("rent_charge_payers", "offset", ["rent_charge_id"]),
    ("rent_settlements", "offset", ["rent_charge_payer_id", "settlement_type", "amount"]),
    ("buildings", "destination", ["iban_hmac"]),
    ("unit_owners", "destination", ["payout_iban_hmac"]),
)


def _identity():
    return (
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("public_uuid", UUIDString(), nullable=False, unique=True, index=True),
        sa.Column("organization_id", sa.Integer, sa.ForeignKey("iam_organizations.id", ondelete="RESTRICT"),
                  nullable=False, index=True),
    )


def upgrade() -> None:
    for table, suffix, fields in _KEYS:
        op.create_index(f"ux_{table}_{suffix}", table, ["id", "organization_id", *fields], unique=True)

    op.create_table(
        "deposit_movements",
        *_identity(),
        sa.Column("lease_id", sa.Integer, nullable=False),
        sa.Column("movement_type", sa.String(32), nullable=False),
        sa.Column("amount", MoneyDecimal(14, 4), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("reason", sa.Text, nullable=False),
        sa.Column("effective_at", UTCDateTime(), nullable=False),
        sa.Column("actor_user_id", sa.Integer, sa.ForeignKey("iam_users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("created_at", UTCDateTime(), nullable=False),
        sa.Column("rent_charge_id", sa.Integer),
        sa.Column("rent_charge_payer_id", sa.Integer, unique=True),
        sa.Column("rent_settlement_id", sa.Integer, unique=True),
        sa.ForeignKeyConstraint(
            ["lease_id", "organization_id", "currency"],
            ["leases.id", "leases.organization_id", "leases.currency"], ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rent_charge_id", "organization_id", "lease_id", "currency"],
            ["rent_charges.id", "rent_charges.organization_id", "rent_charges.lease_id", "rent_charges.currency"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rent_charge_payer_id", "organization_id", "rent_charge_id"],
            ["rent_charge_payers.id", "rent_charge_payers.organization_id", "rent_charge_payers.rent_charge_id"],
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["rent_settlement_id", "organization_id", "rent_charge_payer_id", "movement_type", "amount"],
            ["rent_settlements.id", "rent_settlements.organization_id", "rent_settlements.rent_charge_payer_id",
             "rent_settlements.settlement_type", "rent_settlements.amount"], ondelete="RESTRICT",
        ),
        sa.CheckConstraint("amount > 0", name="positive_amount"),
        sa.CheckConstraint("length(trim(reason)) > 0", name="required_reason"),
        sa.CheckConstraint(
            "(movement_type = 'deposit_offset' AND rent_settlement_id IS NOT NULL "
            "AND rent_charge_payer_id IS NOT NULL AND rent_charge_id IS NOT NULL) "
            "OR (movement_type IN ('receipt', 'interest', 'deduction', 'refund') AND rent_settlement_id IS NULL "
            "AND rent_charge_payer_id IS NULL AND rent_charge_id IS NULL)", name="offset_target",
        ),
    )
    op.create_index("ix_deposit_movements_history", "deposit_movements", ["organization_id", "lease_id", "effective_at"])
    op.create_table(
        "payment_profiles",
        *_identity(),
        sa.Column("building_id", sa.Integer),
        sa.Column("unit_owner_id", sa.Integer),
        sa.Column("payment_domain", sa.String(32), nullable=False),
        sa.Column("beneficiary_name", sa.String(200), nullable=False),
        sa.Column("destination_hmac", sa.String(64), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("method", sa.String(32), nullable=False),
        sa.Column("static_qr_encrypted", sa.Text),
        sa.Column("approved_by_user_id", sa.Integer, sa.ForeignKey("iam_users.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("approved_at", UTCDateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["building_id", "organization_id", "destination_hmac"],
            ["buildings.id", "buildings.organization_id", "buildings.iban_hmac"], ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["unit_owner_id", "organization_id", "destination_hmac"],
            ["unit_owners.id", "unit_owners.organization_id", "unit_owners.payout_iban_hmac"], ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("organization_id", "building_id", "payment_domain", "currency", "method",
                            name="uq_payment_profiles_building_method"),
        sa.UniqueConstraint("organization_id", "unit_owner_id", "payment_domain", "currency", "method",
                            name="uq_payment_profiles_owner_method"),
        sa.CheckConstraint(
            "(building_id IS NOT NULL AND unit_owner_id IS NULL "
            "AND payment_domain IN ('common_charges', 'oil', 'reserve_fund', 'private_bill')) "
            "OR (building_id IS NULL AND unit_owner_id IS NOT NULL "
            "AND payment_domain IN ('rent', 'deposit', 'private_bill'))", name="destination",
        ),
        sa.CheckConstraint(
            "length(trim(beneficiary_name)) > 0 AND length(destination_hmac) = 64 "
            "AND length(trim(currency)) = 3 AND currency = upper(currency)", name="required_details",
        ),
        sa.CheckConstraint(
            "(method = 'iris_static' AND currency = 'EUR' AND static_qr_encrypted IS NOT NULL "
            "AND length(trim(static_qr_encrypted)) > 0) OR (static_qr_encrypted IS NULL "
            "AND (method = 'bank_transfer' OR (method = 'epc_sct' AND currency = 'EUR')))", name="method",
        ),
    )


def downgrade() -> None:
    tables = ("deposit_movements", "payment_profiles")
    if not context.is_offline_mode():
        for name in tables:
            if op.get_bind().scalar(sa.select(1).select_from(sa.table(name)).limit(1)):
                raise RuntimeError(f"Downgrade requires an empty {name} table")
    for name in tables:
        op.drop_table(name)
    for table, suffix, _ in reversed(_KEYS):
        op.drop_index(f"ux_{table}_{suffix}", table_name=table)
