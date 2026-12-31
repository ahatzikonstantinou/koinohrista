"""Pure ORM <-> domain record mapping helpers for ``SQLAlchemyLedgerRepository``."""

from __future__ import annotations

from typing import Any

from app.db.models.ledger import (
    CommonChargeAssessment,
    CommonChargeStatement,
    ExpenseAllocation,
    ExpenseBill,
    Payment,
    PaymentAllocation,
    ProviderPayment,
)
from app.domain.ledger import (
    ActualPayerRef,
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
    ProviderPaymentRecord,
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
    "revision_number",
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
    "manual_amounts",
    "title",
    "payer_responsibility",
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
    "lease_id",
    "entry_direction",
    "origin_type",
    "manual_override",
    "collection_mode",
    "status",
    "issued_at",
    "silo",
    "beneficiary_type",
    "beneficiary_unit_owner_id",
)

EXPENSE_ALLOCATION_FIELDS = (
    "expense_bill_id",
    "building_id",
    "apartment_id",
    "lease_id",
    "lease_payer_id",
    "unit_owner_id",
    "payer_responsibility",
    "payer_name",
    "share_pct",
    "currency",
    "amount_due",
    "amount_paid",
    "status",
    "due_date",
    "notes",
    "collection_mode",
    "beneficiary_type",
    "beneficiary_unit_owner_id",
    "common_charge_assessment_id",
    "category_key",
    "statement_revision",
    "meter_reading_snapshot_id",
)

PROVIDER_PAYMENT_FIELDS = (
    "building_id",
    "expense_bill_id",
    "payment_date",
    "amount",
    "currency",
    "funding_source",
    "payment_method",
    "payer_name",
    "paid_by_user_id",
    "recorded_by_user_id",
    "reference_code",
    "idempotency_key",
    "reverses_id",
    "receipt_document_path",
    "notes",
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
    "payment_domain",
    "idempotency_operation",
    "idempotency_key",
    "recorded_by_user_id",
    "beneficiary_type",
    "beneficiary_unit_owner_id",
    "reverses_payment_id",
)

PAYMENT_ALLOCATION_FIELDS = (
    "payment_id",
    "payment_domain",
    "target_type",
    "common_charge_assessment_id",
    "expense_bill_id",
    "expense_allocation_id",
    "advance_commitment_id",
    "lease_payer_id",
    "rent_charge_payer_id",
    "unit_owner_id",
    "billing_year",
    "billing_month",
    "allocated_amount",
    "notes",
)


def payment_actual_payer_kwargs(record: PaymentRecord) -> dict[str, Any]:
    """Extract ORM column kwargs for ``Payment`` actual-payer metadata."""
    if record.actual_payer is None:
        return {
            "actual_payer_name": None,
            "actual_payer_kind": "obligor",
            "actual_payer_user_id": None,
        }
    return {
        "actual_payer_name": record.actual_payer.display_name,
        "actual_payer_kind": record.actual_payer.party_kind,
        "actual_payer_user_id": record.actual_payer.user_id,
    }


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


def to_expense_allocation_record(orm: ExpenseAllocation) -> ExpenseAllocationRecord:
    """Convert an ``ExpenseAllocation`` ORM entity to an immutable domain record."""
    return ExpenseAllocationRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, EXPENSE_ALLOCATION_FIELDS),
    )


def to_provider_payment_record(orm: ProviderPayment) -> ProviderPaymentRecord:
    """Convert a ``ProviderPayment`` ORM entity to an immutable domain record."""
    return ProviderPaymentRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        **extract_fields(orm, PROVIDER_PAYMENT_FIELDS),
    )


def to_payment_record(orm: Payment) -> PaymentRecord:
    """Convert a ``Payment`` ORM entity to an immutable domain record."""
    actual_payer: ActualPayerRef | None = None
    if orm.actual_payer_name and orm.actual_payer_name.strip():
        actual_payer = ActualPayerRef(
            display_name=orm.actual_payer_name,
            party_kind=orm.actual_payer_kind,
            user_id=orm.actual_payer_user_id,
            lease_payer_id=orm.lease_payer_id if orm.actual_payer_kind == "obligor" else None,
            unit_owner_id=orm.unit_owner_id if orm.actual_payer_kind == "obligor" else None,
            reference=orm.reference_code,
        )
    return PaymentRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        actual_payer=actual_payer,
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
