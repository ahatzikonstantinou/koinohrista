"""Pydantic v2 API schemas for Expenses, Common Charges, Payments & Reports.

Strict security contracts:
- Only ``public_uuid`` identifiers are exposed (never internal integer DB IDs).
- All models use ``ConfigDict(frozen=True, extra="forbid")``.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Expense Bills & 1-to-N Split
# ---------------------------------------------------------------------------


class ExpenseAllocationOut(BaseModel):
    """Per-payer or per-owner split of a tracked expense bill (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    payer_responsibility: str
    payer_name: str
    share_pct: Decimal
    currency: str
    amount_due: Decimal
    paid_amount: Decimal
    balance_due: Decimal
    status: str
    due_date: date | None = None


class ExpenseBillCreate(BaseModel):
    """Request payload for creating an expense bill (or future/tracked bill)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    apartment_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    allocation_profile_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    lease_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=200)
    category: str = Field(default="general", min_length=1, max_length=64)
    billing_year: int = Field(..., ge=2000, le=2100)
    billing_month: int = Field(..., ge=1, le=12)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    payer_responsibility: Literal["tenant", "owner", "shared"] = "tenant"
    collection_mode: Literal["common_charges", "standalone"] | None = None
    manual_amounts: dict[str, Decimal] | None = Field(default=None, min_length=2, max_length=50)
    silo: Literal["building", "ownership"] | None = None
    status: Literal["draft", "issued"] = "issued"
    bill_type: Literal["common_charge", "specific_bill"] = "common_charge"
    include_in_monthly_sheet: bool = True
    bill_date: date | None = None
    due_date: date | None = None
    reminder_start_date: date | None = None
    provider_paid_date: date | None = None
    notes: str | None = Field(default=None, max_length=2000)


class ExpenseBillUpdate(BaseModel):
    """Request payload for updating an expense bill."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    allocation_profile_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    lease_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    title: str | None = Field(default=None, min_length=1, max_length=200)
    category: str | None = Field(default=None, min_length=1, max_length=64)
    billing_year: int | None = Field(default=None, ge=2000, le=2100)
    billing_month: int | None = Field(default=None, ge=1, le=12)
    amount_base: Decimal | None = Field(default=None, gt=Decimal("0"))
    payer_responsibility: Literal["tenant", "owner", "shared"] | None = None
    collection_mode: Literal["common_charges", "standalone"] | None = None
    manual_amounts: dict[str, Decimal] | None = Field(default=None, min_length=2, max_length=50)
    bill_type: Literal["common_charge", "specific_bill"] | None = None
    include_in_monthly_sheet: bool | None = None
    bill_date: date | None = None
    due_date: date | None = None
    reminder_start_date: date | None = None
    provider_paid_date: date | None = None
    notes: str | None = Field(default=None, max_length=2000)
    manual_override: bool | None = None


class TenantExpenseOffsetRequest(BaseModel):
    """Create an owner expense and offset one issued rent payer share."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str = Field(min_length=1, max_length=64)
    charge_uuid: str = Field(min_length=1, max_length=64)
    lease_payer_uuid: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    amount: Decimal = Field(gt=0)
    payment_date: date


class ExpenseBillOut(BaseModel):
    """Public expense bill representation (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    apartment_uuid: str | None = None
    allocation_profile_uuid: str | None = None
    lease_uuid: str | None = None
    title: str
    category: str
    billing_year: int
    billing_month: int
    amount_base: Decimal
    currency: str
    payer_responsibility: str
    collection_mode: Literal["common_charges", "standalone"] = "common_charges"
    status: Literal["draft", "issued", "void"] = "issued"
    silo: Literal["building", "ownership"] = "building"
    bill_type: str
    include_in_monthly_sheet: bool
    entry_direction: Literal["charge", "refund"] = "charge"
    origin_type: str = "manual"
    manual_override: bool = False
    desync_warning: str | None = None
    bill_date: date | None = None
    due_date: date | None = None
    reminder_start_date: date | None = None
    provider_paid_date: date | None = None
    has_receipt: bool = False
    notes: str | None = None
    allocations: list[ExpenseAllocationOut] = Field(default_factory=list)
    created_at: datetime | None = None


class RecurringExpenseGenerateRequest(BaseModel):
    """Request payload for batch-generating future recurring expense bills."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_expense_uuid: str = Field(..., min_length=1, max_length=64)
    interval_months: int = Field(default=1, ge=1, le=12)
    end_year: int = Field(..., ge=2000, le=2100)
    end_month: int = Field(..., ge=1, le=12)


class ExpenseSplitLine(BaseModel):
    """Single target line in a manual 1-to-N expense bill split."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(..., min_length=1, max_length=200)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    apartment_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    allocation_profile_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    category: str | None = Field(default=None, min_length=1, max_length=64)
    payer_responsibility: Literal["tenant", "owner", "shared"] | None = None


class ExpenseSplitRequest(BaseModel):
    """Request payload for splitting one expense bill into N bills within the same silo."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lines: list[ExpenseSplitLine] = Field(..., min_length=2, max_length=50)


class ExpenseSplitResponse(BaseModel):
    """Result of a 1-to-N expense bill split."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_expense_uuid: str
    created_expenses: list[ExpenseBillOut]


# ---------------------------------------------------------------------------
# Common Charges & Recalculate Adjustment
# ---------------------------------------------------------------------------


class CommonChargeCalculateRequest(BaseModel):
    """Request payload for calculating/updating a draft common-charge statement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    year: int = Field(..., ge=2000, le=2100)
    month: int = Field(..., ge=1, le=12)
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=2000)


class CommonChargeAssessmentOut(BaseModel):
    """Public assessment representation inside a calculated/issued statement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    apartment_uuid: str
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    payer_responsibility: str
    amount_due: Decimal
    amount_paid: Decimal
    status: str


class CommonChargeStatementOut(BaseModel):
    """Public statement calculation/issuance result (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    year: int
    month: int
    status: str
    revision_number: int = 1
    post_issue_correction_mode: Literal["reissue", "carryover_adjustment"] = "reissue"
    currency: str
    total_amount: Decimal
    total_tenant_charge: Decimal
    total_owner_charge: Decimal
    bill_count: int
    due_date: date | None = None
    issued_at: datetime | None = None
    notes: str | None = None
    assessments: list[CommonChargeAssessmentOut] = Field(default_factory=list)


class CommonChargeIssueRequest(BaseModel):
    """Request payload for issuing a draft common-charge statement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    notes: str | None = Field(default=None, max_length=2000)


class CommonChargeReissueRequest(BaseModel):
    """Request payload for reissuing an issued common-charge statement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    notes: str | None = Field(default=None, max_length=2000)


class CommonChargeRecalculateAdjustmentRequest(BaseModel):
    """Request payload for transferring debit/credit deltas from an issued/paid period to an open month."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    source_year: int = Field(..., ge=2000, le=2100)
    source_month: int = Field(..., ge=1, le=12)
    target_year: int = Field(..., ge=2000, le=2100)
    target_month: int = Field(..., ge=1, le=12)


class RecalculateAdjustmentLine(BaseModel):
    """Single transferred debit or credit delta line."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    payer_responsibility: str
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    old_amount: Decimal
    new_amount: Decimal
    delta: Decimal
    transfer_kind: Literal["debit_expense", "credit_payment", "unchanged"]
    created_record_uuid: str | None = None


class RecalculateAdjustmentResponse(BaseModel):
    """Summary of adjustment deltas transferred to the target open month."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str
    source_year: int
    source_month: int
    target_year: int
    target_month: int
    transferred_count: int
    lines: list[RecalculateAdjustmentLine]


class CommonChargeManualAdjustmentRequest(BaseModel):
    """Request payload for applying a targeted +/- manual adjustment in an open month."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    year: int = Field(..., ge=2000, le=2100)
    month: int = Field(..., ge=1, le=12)
    payer_responsibility: Literal["tenant", "owner"]
    amount: Decimal
    reason: str = Field(..., min_length=1, max_length=500)


class CommonChargeManualAdjustmentResponse(BaseModel):
    """Result of applying a targeted +/- manual adjustment in an open month."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str
    apartment_uuid: str
    year: int
    month: int
    payer_responsibility: Literal["tenant", "owner"]
    amount: Decimal
    transfer_kind: Literal["debit_expense", "credit_payment"]
    created_record_uuid: str
    reason: str


# ---------------------------------------------------------------------------
# Payments, Allocations & Verification
# ---------------------------------------------------------------------------


class PaymentCreate(BaseModel):
    """Record a payment using one target, explicit allocations, or automatic allocation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    apartment_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    lease_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    lease_payer_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    unit_owner_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    payment_date: date
    payment_method: str = Field(default="bank_transfer", min_length=1, max_length=64)
    target_type: Literal["common_charge_assessment", "specific_bill", "rent", "mixed"] = "mixed"
    target_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    selected_amounts: dict[str, Annotated[Decimal, Field(gt=0)]] | None = Field(default=None, min_length=1)
    credit_amount: Decimal = Field(default=Decimal("0"), ge=0)
    year: int | None = Field(default=None, ge=2000, le=2100)
    month: int | None = Field(default=None, ge=1, le=12)
    reference_code: str | None = Field(default=None, max_length=128)
    actual_payer_name: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)


class PaymentUpdate(BaseModel):

    model_config = ConfigDict(frozen=True, extra="forbid")

    amount_base: Decimal | None = Field(default=None, gt=0)
    payment_date: date | None = None
    payment_method: str | None = Field(default=None, max_length=40)
    reference_code: str | None = Field(default=None, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)




class PaymentVerify(BaseModel):
    """Request payload for verifying a pending_review payment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    notes: str | None = Field(default=None, max_length=2000)


class PaymentReject(BaseModel):
    """Request payload for rejecting a pending_review payment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(..., min_length=1, max_length=500)


class PaymentAllocationOut(BaseModel):
    """Public payment allocation representation (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    payment_uuid: str
    payment_domain: Literal["common_charges", "private_bill", "rent"]
    target_uuid: str | None = None
    assessment_uuid: str | None = None
    expense_bill_uuid: str | None = None
    allocated_amount: Decimal
    target_kind: str
    billing_year: int | None = None
    billing_month: int | None = None


class PaymentOut(BaseModel):
    """Public payment representation (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    apartment_uuid: str | None = None
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    amount_base: Decimal
    currency: str
    payment_domain: Literal["common_charges", "private_bill", "rent", "combined"]
    payment_date: date
    payment_method: str
    verification_status: str
    reference_code: str | None = None
    actual_payer_name: str | None = None
    notes: str | None = None
    allocations: list[PaymentAllocationOut] = Field(default_factory=list)
    created_at: datetime | None = None


# ---------------------------------------------------------------------------
# Reports
# ---------------------------------------------------------------------------


class ReportSummaryQuery(BaseModel):
    """Validated query parameters for read-only period/year reports."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    year: int = Field(..., ge=2000, le=2100)
    month: int | None = Field(default=None, ge=1, le=12)
    scope: Literal["period", "year"] = "period"
