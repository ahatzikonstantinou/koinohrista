"""Pydantic v2 API schemas for §9 finance workflows (UUID-only, strict).

Covers:
- Expense issuing, metered previews & corrections
- Separate provider payments & reversals
- Earmarked advance requests, collections, settlements & cancellations
- Free credit sources, applications, refunds & inter-silo settlements
- Append-only ledger reversals

All models use ``ConfigDict(frozen=True, extra="forbid")`` and expose only
``public_uuid`` identifiers (never internal integer database IDs).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


# ---------------------------------------------------------------------------
# Expense Issue, Metered Previews & Corrections
# ---------------------------------------------------------------------------


class MeterReadingInput(BaseModel):
    """Single submeter reading input for previewing or issuing metered bills."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    submeter_uuid: str = Field(..., min_length=1, max_length=64)
    current_reading: Decimal = Field(..., ge=Decimal("0"))
    reading_date: date
    reading_kind: Literal["initial", "replacement_initial", "estimate", "actual", "final"] = "actual"
    is_rollover: bool = False
    rollover_max: Decimal | None = Field(default=None, gt=Decimal("0"))

    @model_validator(mode="after")
    def _validate_rollover(self) -> MeterReadingInput:
        if self.is_rollover and self.rollover_max is None:
            raise ValueError("rollover_max is required when is_rollover is True")
        return self


class ExpenseIssueRequest(BaseModel):
    """Issue a draft expense bill and optionally override collection mode."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    collection_mode: Literal["common_charges", "standalone"] | None = None
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=2000)


class ExpenseMeteredPreviewRequest(BaseModel):
    """Preview a submeter-based expense allocation before issuing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    allocation_profile_uuid: str = Field(..., min_length=1, max_length=64)
    billing_year: int = Field(..., ge=2000, le=2100)
    billing_month: int = Field(..., ge=1, le=12)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    readings: list[MeterReadingInput] = Field(..., min_length=1, max_length=200)


class ExpenseCorrectionRequest(BaseModel):
    """Request payload for issuing an explicit correction to an issued expense."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(..., min_length=1, max_length=500)
    adjusted_amount_base: Decimal | None = Field(default=None, gt=Decimal("0"))
    replacement_readings: list[MeterReadingInput] | None = Field(default=None, min_length=1, max_length=200)
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _require_adjustment_or_readings(self) -> ExpenseCorrectionRequest:
        if self.adjusted_amount_base is None and self.replacement_readings is None:
            raise ValueError("Provide either adjusted_amount_base or replacement_readings")
        return self


# ---------------------------------------------------------------------------
# Provider Payments (Decoupled from Tenant/Owner Receivables)
# ---------------------------------------------------------------------------


class ProviderPaymentCreate(BaseModel):
    """Record a partial or full payment to an expense provider."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    amount_base: Decimal = Field(..., gt=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    payment_date: date
    payment_method: str = Field(default="bank_transfer", min_length=1, max_length=64)
    funding_source: Literal[
        "building_fund",
        "manager_personal",
        "third_party",
        "reserve_fund",
    ] = "building_fund"
    payer_name: str | None = Field(default=None, max_length=200)
    unit_owner_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    lease_payer_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    reference_code: str | None = Field(default=None, max_length=128)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _validate_exclusive_payer_ref(self) -> ProviderPaymentCreate:
        if self.unit_owner_uuid is not None and self.lease_payer_uuid is not None:
            raise ValueError("Specify at most one of unit_owner_uuid or lease_payer_uuid")
        return self


class ProviderPaymentOut(BaseModel):
    """Public provider payment record (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    expense_bill_uuid: str
    amount_base: Decimal
    currency: str
    payment_date: date
    payment_method: str
    funding_source: str
    status: str
    reverses_uuid: str | None = None
    credit_source_uuid: str | None = None
    reference_code: str | None = None
    notes: str | None = None
    created_at: datetime | None = None


class ProviderPaymentReverseRequest(BaseModel):
    """Append-only reversal of a provider payment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(..., min_length=1, max_length=500)
    reversal_date: date
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


# ---------------------------------------------------------------------------
# Earmarked Advance Requests & Settlement
# ---------------------------------------------------------------------------


class AdvanceRequestCreate(BaseModel):
    """Create a draft earmarked advance request for a profile or explicit units."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    allocation_profile_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    apartment_uuids: list[str] | None = Field(default=None, min_length=1, max_length=200)
    title: str = Field(..., min_length=1, max_length=200)
    billing_year: int = Field(..., ge=2000, le=2100)
    billing_month: int = Field(..., ge=1, le=12)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _validate_exclusive_target(self) -> AdvanceRequestCreate:
        has_profile = self.allocation_profile_uuid is not None
        has_apts = self.apartment_uuids is not None
        if has_profile == has_apts:
            raise ValueError("Provide exactly one of allocation_profile_uuid or apartment_uuids")
        return self


class AdvanceRequestIssue(BaseModel):
    """Issue a draft advance request into per-payer commitments."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=2000)


class AdvanceCollectionCreate(BaseModel):
    """Record an earmarked collection against an issued advance commitment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    lease_payer_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    unit_owner_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    payment_date: date
    payment_method: str = Field(default="bank_transfer", min_length=1, max_length=64)
    reference_code: str | None = Field(default=None, max_length=128)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _validate_exclusive_payer(self) -> AdvanceCollectionCreate:
        has_tenant = self.lease_payer_uuid is not None
        has_owner = self.unit_owner_uuid is not None
        if has_tenant == has_owner:
            raise ValueError("Provide exactly one of lease_payer_uuid or unit_owner_uuid")
        return self


class AdvanceSettlementPreviewRequest(BaseModel):
    """Preview settling an advance against one expense bill or oil purchase."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    expense_bill_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    oil_purchase_uuid: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _validate_exclusive_source(self) -> AdvanceSettlementPreviewRequest:
        has_bill = self.expense_bill_uuid is not None
        has_oil = self.oil_purchase_uuid is not None
        if has_bill == has_oil:
            raise ValueError("Provide exactly one of expense_bill_uuid or oil_purchase_uuid")
        return self


class AdvanceSettlementRequest(BaseModel):
    """Settle an issued advance request against one expense bill or oil purchase."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    expense_bill_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    oil_purchase_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    settlement_date: date
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _validate_exclusive_source(self) -> AdvanceSettlementRequest:
        has_bill = self.expense_bill_uuid is not None
        has_oil = self.oil_purchase_uuid is not None
        if has_bill == has_oil:
            raise ValueError("Provide exactly one of expense_bill_uuid or oil_purchase_uuid")
        return self


class AdvanceCancelRequest(BaseModel):
    """Cancel an advance request and release collected funds to free credit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(..., min_length=1, max_length=500)
    cancellation_date: date
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class AdvanceCommitmentOut(BaseModel):
    """Public per-payer commitment row inside an advance request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    advance_request_uuid: str
    apartment_uuid: str
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    amount_due: Decimal
    amount_collected: Decimal
    balance_due: Decimal
    status: str


class AdvanceRequestOut(BaseModel):
    """Public advance request representation (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    allocation_profile_uuid: str | None = None
    title: str
    billing_year: int
    billing_month: int
    target_amount: Decimal
    collected_amount: Decimal
    currency: str
    status: Literal["draft", "issued", "settled", "cancelled"]
    settled_expense_bill_uuid: str | None = None
    settled_oil_purchase_uuid: str | None = None
    due_date: date | None = None
    commitments: list[AdvanceCommitmentOut] = Field(default_factory=list)
    created_at: datetime | None = None


class AdvanceSettlementOut(BaseModel):
    """Public summary of an executed advance settlement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    advance_request_uuid: str
    expense_bill_uuid: str | None = None
    oil_purchase_uuid: str | None = None
    total_collected: Decimal
    actual_total: Decimal
    total_credits: Decimal
    total_receivables: Decimal
    settlement_date: date
    created_at: datetime | None = None


# ---------------------------------------------------------------------------
# Credits, Inter-Silo Settlements, Refunds & Ledger Reversals
# ---------------------------------------------------------------------------


class CreditSourceOut(BaseModel):
    """Public free or restricted credit source (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    source_type: Literal[
        "overpayment",
        "prepayment",
        "advance_settlement",
        "third_party_expense",
        "correction",
        "opening_balance",
    ]
    silo: Literal["building", "ownership"]
    currency: str
    original_amount: Decimal
    remaining_amount: Decimal
    is_restricted: bool = False
    apartment_uuid: str | None = None
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    created_at: datetime | None = None


class CreditApplyRequest(BaseModel):
    """Apply an eligible free credit source to one open receivable target."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    credit_source_uuid: str = Field(..., min_length=1, max_length=64)
    target_type: Literal[
        "common_charge_assessment",
        "expense_allocation",
        "rent_charge_payer",
    ]
    target_uuid: str = Field(..., min_length=1, max_length=64)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    entry_date: date
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)


class CreditRefundRequest(BaseModel):
    """Refund available free credit back to the payer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    credit_source_uuid: str = Field(..., min_length=1, max_length=64)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    refund_date: date
    payment_method: str = Field(default="bank_transfer", min_length=1, max_length=64)
    reference_code: str | None = Field(default=None, max_length=128)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)


class InterSiloSettlementCreate(BaseModel):
    """Manual cross-silo offset (building <-> ownership) for the same payer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    credit_source_uuid: str = Field(..., min_length=1, max_length=64)
    target_type: Literal[
        "common_charge_assessment",
        "expense_allocation",
        "rent_charge_payer",
    ]
    target_uuid: str = Field(..., min_length=1, max_length=64)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    settlement_date: date
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)


class InterSiloSettlementCashRequest(BaseModel):
    """Record the actual cash disbursement/transfer for an inter-silo settlement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    settlement_date: date
    payment_method: str = Field(default="bank_transfer", min_length=1, max_length=64)
    reference_code: str | None = Field(default=None, max_length=128)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)


class InterSiloSettlementOut(BaseModel):
    """Public inter-silo settlement record (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    counterpart_group_uuid: str
    credit_source_uuid: str
    target_type: str
    target_uuid: str
    from_silo: Literal["building", "ownership"]
    to_silo: Literal["building", "ownership"]
    amount_base: Decimal
    currency: str
    cash_status: str
    settlement_date: date
    cash_settled_at: datetime | None = None
    created_at: datetime | None = None


class LedgerReversalCreate(BaseModel):
    """Append-only reversal request for a posted ledger entity."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entity_type: Literal[
        "payment",
        "provider_payment",
        "credit_entry",
        "inter_silo_settlement",
    ]
    entity_uuid: str = Field(..., min_length=1, max_length=64)
    reason: str = Field(..., min_length=1, max_length=500)
    reversal_date: date
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class LedgerReversalOut(BaseModel):
    """Public ledger reversal record (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    entity_type: str
    entity_uuid: str
    reason: str
    reversal_date: date
    created_at: datetime | None = None
