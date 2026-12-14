"""Pure immutable domain records for common-charge statements, expense bills, payments, and allocations.

Zero framework dependencies (no SQLAlchemy, no FastAPI, no Pydantic).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

_ZERO = Decimal("0.0000")
_ONE = Decimal("1.0000")


def _new_uuid() -> str:
    return str(uuid.uuid4())


@dataclass(frozen=True, slots=True)
class CommonChargeStatementRecord:
    """Single monthly common-charge statement instance per (building_id, year, month)."""

    organization_id: int
    building_id: int
    year: int
    month: int
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    status: str = "draft"
    total_amount: Decimal = _ZERO
    currency: str = "EUR"
    issued_at: datetime | None = None
    due_date: date | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class CommonChargeAssessmentRecord:
    """Single consolidated common-charge assessment for a period per payer (tenant split or unit owner)."""

    organization_id: int
    statement_id: int
    apartment_id: int
    amount_due: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    lease_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None
    payer_responsibility: str = "tenant"
    currency: str = "EUR"
    amount_paid: Decimal = _ZERO
    status: str = "unpaid"
    due_date: date | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def balance_due(self) -> Decimal:
        """Remaining unpaid balance for this assessment."""
        return self.amount_due - self.amount_paid


@dataclass(frozen=True, slots=True)
class ExpenseBillRecord:
    """Building or unit expense bill (monthly common charge or tracked specific_bill)."""

    organization_id: int
    building_id: int
    title: str
    billing_year: int
    billing_month: int
    amount_base: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    apartment_id: int | None = None
    common_charge_statement_id: int | None = None
    allocation_profile_id: int | None = None
    category: str = "general"
    payer_responsibility: str = "tenant"
    include_in_monthly_sheet: bool = True
    track_settlement: bool = False
    bill_date: date | None = None
    due_date: date | None = None
    reminder_start_date: date | None = None
    provider_name: str | None = None
    provider_paid_date: date | None = None
    receipt_document_path: str | None = None
    currency_original: str = "EUR"
    amount_original: Decimal | None = None
    exchange_rate_to_base: Decimal = _ONE
    base_currency: str = "EUR"
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    contract_number: str | None = None
    payment_reference_code: str | None = None
    ingestion_source: str = "manual"
    verification_status: str = "verified"


@dataclass(frozen=True, slots=True)
class PaymentRecord:
    """Incoming payment from a tenant/co-tenant, third-party payer, or unit co-owner."""

    organization_id: int
    building_id: int
    apartment_id: int
    payment_date: date
    amount_base: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    lease_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None
    payer_type: str = "tenant"
    payment_method: str = "bank_transfer"
    currency_original: str = "EUR"
    amount_original: Decimal | None = None
    exchange_rate_to_base: Decimal = _ONE
    base_currency: str = "EUR"
    withholding_tax_amount: Decimal = _ZERO
    verification_status: str = "verified"
    receipt_document_path: str | None = None
    receipt_file_metadata_flag: str | None = None
    reference_code: str | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class PaymentAllocationRecord:
    """Allocation of a payment toward a period common-charge assessment, specific_bill, rent, or oil."""

    organization_id: int
    payment_id: int
    allocated_amount: Decimal
    target_type: str = "common_charge_assessment"
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    common_charge_assessment_id: int | None = None
    expense_bill_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    notes: str | None = None
    created_at: datetime | None = None
