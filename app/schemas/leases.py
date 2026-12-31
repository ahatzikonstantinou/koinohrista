"""Pydantic v2 API schemas for Leases & Lease Payers (Roommates / Third-Party Payers).

Strict security contracts:
- Only ``public_uuid`` identifiers are exposed (never internal integer DB IDs).
- All models use ``ConfigDict(frozen=True, extra="forbid")``.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.domain.rent import LeaseChangePreview


class LeaseBillingCycle(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", strict=True)

    unit: Literal["month", "week"]
    interval: int = Field(ge=1)
    anchor_day: int = Field(ge=1, le=31)

    @model_validator(mode="after")
    def valid_anchor(self) -> "LeaseBillingCycle":
        if self.unit == "week" and self.anchor_day > 7:
            raise ValueError("A weekly anchor day must be between 1 and 7")
        return self


class LeaseTermFields(BaseModel):
    """Strict contractual rent-term fields shared by lifecycle requests."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    effective_from: date | None = None
    billing_cycle: Literal["monthly", "weekly"] | LeaseBillingCycle | None = None
    due_day: int | None = Field(default=None, ge=1, le=31)
    proration_strategy: Literal["actual_days", "full_period"] | None = None
    clause_code: str | None = Field(default=None, min_length=1, max_length=80)


def _validate_date_interval(model: BaseModel) -> BaseModel:
    start = getattr(model, "start_date", None)
    end = getattr(model, "end_date", None)
    if start is not None and end is not None and end < start:
        raise ValueError("end_date must be on or after start_date")
    return model


class LeasePayerCreateRequest(BaseModel):
    """Request payload for adding a payer to a lease."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    full_name: str = Field(..., min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=64)
    payer_role: Literal["primary_tenant", "roommate", "guarantor", "third_party"] = "primary_tenant"
    charge_category: Literal["all", "rent", "common_charges", "heating", "utilities"] = "all"
    split_type: Literal["percentage", "fixed_amount"] = "percentage"
    split_value: Decimal = Field(..., ge=Decimal("0"))
    grace_days: int = Field(default=0, ge=0, le=90)
    valid_from: date | None = None
    valid_to: date | None = None


class LeasePayerUpdateRequest(BaseModel):
    """Request payload for updating a lease payer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=64)
    payer_role: Literal["primary_tenant", "roommate", "guarantor", "third_party"] | None = None
    charge_category: Literal["all", "rent", "common_charges", "heating", "utilities"] | None = None
    split_type: Literal["percentage", "fixed_amount"] | None = None
    split_value: Decimal | None = Field(default=None, ge=Decimal("0"))
    grace_days: int | None = Field(default=None, ge=0, le=90)
    effective_from: date | None = None
    valid_to: date | None = None


class LeasePayerOut(BaseModel):
    """Public lease payer representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    lease_uuid: str
    full_name: str
    email: str | None = None
    phone: str | None = None
    payer_role: str
    charge_category: str
    split_type: str
    split_value: Decimal
    grace_days: int
    valid_from: date | None = None
    valid_to: date | None = None
    is_active: bool


class LeaseTenantInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: UUID | None = None
    full_name: str = Field(min_length=1, max_length=200)
    contact_email: str | None = Field(default=None, max_length=254)
    contact_phone: str | None = Field(default=None, max_length=64)
    percentage: Decimal = Field(gt=0, le=100, decimal_places=4)


class LeaseCreateRequest(LeaseTermFields):
    """Request payload for ``POST /api/v2/leases``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    start_date: date
    end_date: date | None = None
    monthly_rent: Decimal = Field(..., ge=Decimal("0"))
    deposit_amount: Decimal = Field(default=Decimal("0"), ge=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=8)
    notes: str | None = Field(default=None, max_length=500)
    payers: list[LeasePayerCreateRequest] = Field(default_factory=list)
    tenants: list[LeaseTenantInput] | None = Field(default=None, min_length=1)
    coverage_from: date | None = None
    filing_reminder: bool | None = None

    @model_validator(mode="after")
    def valid_dates(self) -> "LeaseCreateRequest":
        if self.effective_from is not None and self.effective_from != self.start_date:
            raise ValueError("The initial term must take effect on start_date")
        if not self.tenants and not self.payers:
            raise ValueError("A tenancy needs at least one tenant")
        return _validate_date_interval(self)  # type: ignore[return-value]


class LeaseUpdateRequest(LeaseTermFields):
    """Request payload for ``PATCH /api/v2/leases/{lease_uuid}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start_date: date | None = None
    end_date: date | None = None
    monthly_rent: Decimal | None = Field(default=None, ge=Decimal("0"))
    deposit_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    currency: str | None = Field(default=None, min_length=3, max_length=8)
    notes: str | None = Field(default=None, max_length=500)
    confirmed_preview: LeaseChangePreview | None = None
    dry_run: bool = False
    tenants: list[LeaseTenantInput] | None = Field(default=None, min_length=1)
    tenant_change_from: date | None = None
    tenant_declaration_number: str | None = Field(default=None, max_length=100)
    change_intent: Literal["correction", "amendment", "extension"] | None = None
    filing_reminder: bool = False

    @model_validator(mode="after")
    def valid_dates(self) -> "LeaseUpdateRequest":
        return _validate_date_interval(self)  # type: ignore[return-value]


class LeaseFilingHistoryUpdate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    operation: Literal["complete", "reclassify"]
    completed_on: date | None = Field(default=None, gt=date.min)


class LeaseFilingHistoryOut(BaseModel):
    uuid: UUID
    lease_uuid: UUID
    intent: str
    before: dict[str, str | None]
    after: dict[str, str | None]
    action: str
    authority: str | None
    policy_version: str | None
    source: str | None
    effective_from: date
    status: Literal["none", "pending", "completed", "cancelled", "needs_review", "reviewed"]
    completed_on: date | None
    reviewed_on: date | None = None


class LeaseSettlementDeductionRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    category: Literal["unpaid_rent", "unpaid_utilities", "damages", "cleaning", "other"]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    amount: Decimal = Field(gt=0, lt=10**10, decimal_places=4)
    charge_payer_uuid: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def valid_target(self) -> "LeaseSettlementDeductionRequest":
        if (self.category == "unpaid_rent") != (self.charge_payer_uuid is not None):
            raise ValueError("Only rent deductions require a payer share")
        return self


class LeaseSettlementRequest(BaseModel):
    """The same financial inputs are submitted for preview and confirmation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    termination_date: date
    notes: str | None = Field(default=None, max_length=500)
    deductions: tuple[LeaseSettlementDeductionRequest, ...] = Field(default=(), max_length=500)
    allow_rent_offset: bool = False

    @model_validator(mode="after")
    def explicit_rent_offset(self) -> "LeaseSettlementRequest":
        if not self.allow_rent_offset and any(item.charge_payer_uuid for item in self.deductions):
            raise ValueError("Rent deductions require explicit offset approval")
        return self


class LeaseTerminateRequest(LeaseSettlementRequest):
    preview_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    filing_reminder: bool | None = None


class LeaseDepositReceiptRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    amount: Decimal = Field(gt=0, lt=10**10, decimal_places=4)
    received_on: date = Field(gt=date.min)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class LeaseDepositReceiptOut(LeaseDepositReceiptRequest):
    public_uuid: str
    currency: str


class LeaseOut(BaseModel):
    """Public lease representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    apartment_uuid: str
    apartment_name: str | None = None
    building_uuid: str | None = None
    start_date: date
    end_date: date | None = None
    monthly_rent: Decimal
    deposit_amount: Decimal
    currency: str
    status: str
    notes: str | None = None
    payers: list[LeasePayerOut] = Field(default_factory=list)
