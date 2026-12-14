"""Pure ORM <-> domain record mapping helpers for ``SQLAlchemyLedgerRepository``."""

from __future__ import annotations

from app.db.models.ledger import (
    CommonChargeAssessment,
    CommonChargeStatement,
    ExpenseBill,
    Payment,
    PaymentAllocation,
)
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.repositories.base import extract_fields

COMMON_CHARGE_STATEMENT_FIELDS = (
    "building_id",
    "year",
    "month",
    "status",
    "total_amount",
    "currency",
    "issued_at",
    "due_date",
    "notes",
)

COMMON_CHARGE_ASSESSMENT_FIELDS = (
    "statement_id",
    "apartment_id",
    "lease_id",
    "lease_payer_id",
    "unit_owner_id",
    "payer_responsibility",
    "currency",
    "amount_due",
    "amount_paid",
    "status",
    "due_date",
)

EXPENSE_BILL_FIELDS = (
    "building_id",
    "apartment_id",
    "common_charge_statement_id",
    "allocation_profile_id",
    "title",
    "category",
    "payer_responsibility",
    "include_in_monthly_sheet",
    "track_settlement",
    "billing_year",
    "billing_month",
    "bill_date",
    "due_date",
    "reminder_start_date",
    "provider_name",
    "provider_paid_date",
    "receipt_document_path",
    "currency_original",
    "amount_original",
    "exchange_rate_to_base",
    "base_currency",
    "amount_base",
    "notes",
    "contract_number",
    "payment_reference_code",
    "ingestion_source",
    "verification_status",
)

PAYMENT_FIELDS = (
    "building_id",
    "apartment_id",
    "lease_id",
    "lease_payer_id",
    "unit_owner_id",
    "payer_type",
    "payment_date",
    "payment_method",
    "currency_original",
    "amount_original",
    "exchange_rate_to_base",
    "base_currency",
    "amount_base",
    "withholding_tax_amount",
    "verification_status",
    "receipt_document_path",
    "receipt_file_metadata_flag",
    "reference_code",
    "notes",
)

PAYMENT_ALLOCATION_FIELDS = (
    "payment_id",
    "target_type",
    "common_charge_assessment_id",
    "expense_bill_id",
    "lease_payer_id",
    "unit_owner_id",
    "billing_year",
    "billing_month",
    "allocated_amount",
    "notes",
)


def to_statement_record(orm: CommonChargeStatement) -> CommonChargeStatementRecord:
    """Convert a ``CommonChargeStatement`` ORM entity to an immutable domain record."""
    return CommonChargeStatementRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, COMMON_CHARGE_STATEMENT_FIELDS),
    )


def to_assessment_record(orm: CommonChargeAssessment) -> CommonChargeAssessmentRecord:
    """Convert a ``CommonChargeAssessment`` ORM entity to an immutable domain record."""
    return CommonChargeAssessmentRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, COMMON_CHARGE_ASSESSMENT_FIELDS),
    )


def to_expense_bill_record(orm: ExpenseBill) -> ExpenseBillRecord:
    """Convert an ``ExpenseBill`` ORM entity to an immutable domain record."""
    return ExpenseBillRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, EXPENSE_BILL_FIELDS),
    )


def to_payment_record(orm: Payment) -> PaymentRecord:
    """Convert a ``Payment`` ORM entity to an immutable domain record."""
    return PaymentRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, PAYMENT_FIELDS),
    )


def to_payment_allocation_record(orm: PaymentAllocation) -> PaymentAllocationRecord:
    """Convert a ``PaymentAllocation`` ORM entity to an immutable domain record."""
    return PaymentAllocationRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        **extract_fields(orm, PAYMENT_ALLOCATION_FIELDS),
    )
