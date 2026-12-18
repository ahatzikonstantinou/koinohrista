"""Pydantic v2 API schemas for Leases & Lease Payers (Roommates / Third-Party Payers).

Strict security contracts:
- Only ``public_uuid`` identifiers are exposed (never internal integer DB IDs).
- All models use ``ConfigDict(frozen=True, extra="forbid")``.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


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


class LeaseCreateRequest(BaseModel):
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


class LeaseUpdateRequest(BaseModel):
    """Request payload for ``PATCH /api/v2/leases/{lease_uuid}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start_date: date | None = None
    end_date: date | None = None
    monthly_rent: Decimal | None = Field(default=None, ge=Decimal("0"))
    deposit_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    currency: str | None = Field(default=None, min_length=3, max_length=8)
    notes: str | None = Field(default=None, max_length=500)


class LeaseRenewRequest(BaseModel):
    """Request payload for ``POST /api/v2/leases/{lease_uuid}/renew``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    new_end_date: date
    new_monthly_rent: Decimal | None = Field(default=None, ge=Decimal("0"))
    notes: str | None = Field(default=None, max_length=500)


class LeaseTerminateRequest(BaseModel):
    """Request payload for ``POST /api/v2/leases/{lease_uuid}/terminate``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    termination_date: date
    notes: str | None = Field(default=None, max_length=500)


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
