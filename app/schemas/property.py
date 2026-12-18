"""Pydantic v2 API schemas for Buildings, Allocation Profiles, Apartments, Unit Owners & Oil.

Strict security contracts:
- Only ``public_uuid`` identifiers are exposed (never internal integer DB IDs).
- Only masked IBANs (``iban_masked``, ``payout_iban_masked``) and boolean flags
  (``has_iban``, ``has_payout_iban``) are returned in responses.
- All models use ``ConfigDict(frozen=True, extra="forbid")``.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


# ---------------------------------------------------------------------------
# Building
# ---------------------------------------------------------------------------


class BuildingCreateRequest(BaseModel):
    """Request payload for ``POST /api/v2/buildings``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., min_length=1, max_length=200)
    address: str | None = Field(default=None, max_length=300)
    city: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=32)
    country_code: str = Field(default="GR", min_length=2, max_length=8)
    has_oil_tank: bool = False
    reserve_fund_target: Decimal | None = Field(default=None, ge=Decimal("0"))
    oil_tank_length_cm: Decimal | None = Field(default=None, gt=Decimal("0"))
    oil_tank_width_cm: Decimal | None = Field(default=None, gt=Decimal("0"))
    oil_tank_capacity_liters: Decimal | None = Field(default=None, gt=Decimal("0"))
    oil_tank_height_cm: Decimal | None = Field(default=None, gt=Decimal("0"))
    iban: str | None = Field(default=None, max_length=64)
    totp_code: str | None = Field(default=None, max_length=16)
    current_password: str | None = Field(default=None, max_length=256)


class BuildingUpdateRequest(BaseModel):
    """Request payload for ``PATCH /api/v2/buildings/{building_uuid}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    address: str | None = Field(default=None, max_length=300)
    city: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=32)
    country_code: str | None = Field(default=None, min_length=2, max_length=8)
    has_oil_tank: bool | None = None
    reserve_fund_target: Decimal | None = Field(default=None, ge=Decimal("0"))
    oil_tank_length_cm: Decimal | None = Field(default=None, gt=Decimal("0"))
    oil_tank_width_cm: Decimal | None = Field(default=None, gt=Decimal("0"))
    oil_tank_capacity_liters: Decimal | None = Field(default=None, gt=Decimal("0"))
    oil_tank_height_cm: Decimal | None = Field(default=None, gt=Decimal("0"))
    iban: str | None = Field(default=None, max_length=64)
    clear_iban: bool = False
    totp_code: str | None = Field(default=None, max_length=16)
    current_password: str | None = Field(default=None, max_length=256)


class BuildingOut(BaseModel):
    """Public Building representation (UUID-only, masked IBAN)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    address: str | None = None
    city: str | None = None
    postal_code: str | None = None
    country_code: str
    has_oil_tank: bool
    reserve_fund_target: Decimal | None = None
    oil_tank_length_cm: Decimal | None = None
    oil_tank_width_cm: Decimal | None = None
    oil_tank_capacity_liters: Decimal | None = None
    oil_tank_height_cm: Decimal | None = None
    iban_masked: str | None = None
    has_iban: bool = False


# ---------------------------------------------------------------------------
# Allocation Profiles & Shares (1000‰)
# ---------------------------------------------------------------------------


class AllocationProfileShareInput(BaseModel):
    """Single apartment share (or metered reading) within an allocation profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    share_value: Decimal | None = Field(default=None, ge=Decimal("0"))
    previous_reading: Decimal | None = Field(default=None, ge=Decimal("0"))
    current_reading: Decimal | None = Field(default=None, ge=Decimal("0"))
    rollover_max: Decimal | None = Field(default=None, gt=Decimal("0"))


class AllocationProfileCreateRequest(BaseModel):
    """Request payload for creating an allocation profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., min_length=1, max_length=150)
    allocation_method: Literal["per_mill", "per_occupant", "per_sqm", "per_sqft", "equal", "metered"] = "per_mill"
    closed_unit_owner_pct: Decimal = Field(default=Decimal("100.00"), ge=Decimal("0"), le=Decimal("100"))
    is_default: bool = False
    shares: list[AllocationProfileShareInput] = Field(default_factory=list)


class AllocationProfileUpdateRequest(BaseModel):
    """Request payload for updating an allocation profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=150)
    allocation_method: Literal["per_mill", "per_occupant", "per_sqm", "per_sqft", "equal", "metered"] | None = None
    closed_unit_owner_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    is_default: bool | None = None
    shares: list[AllocationProfileShareInput] | None = None


class AllocationProfileShareOut(BaseModel):
    """Public share representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    apartment_name: str | None = None
    share_value: Decimal
    previous_reading: Decimal | None = None
    current_reading: Decimal | None = None
    rollover_max: Decimal | None = None


class AllocationProfileOut(BaseModel):
    """Public allocation profile representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    allocation_method: str
    closed_unit_owner_pct: Decimal
    is_default: bool
    shares: list[AllocationProfileShareOut] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Apartments
# ---------------------------------------------------------------------------


class ApartmentCreateRequest(BaseModel):
    """Request payload for creating an apartment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., min_length=1, max_length=120)
    floor: str | None = Field(default=None, max_length=32)
    sqm: Decimal | None = Field(default=None, ge=Decimal("0"))
    occupant_count: int = Field(default=1, ge=0)
    is_closed: bool = False
    property_identifiers: dict[str, Any] = Field(default_factory=dict)


class ApartmentUpdateRequest(BaseModel):
    """Request payload for updating an apartment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=120)
    floor: str | None = Field(default=None, max_length=32)
    sqm: Decimal | None = Field(default=None, ge=Decimal("0"))
    occupant_count: int | None = Field(default=None, ge=0)
    is_closed: bool | None = None
    property_identifiers: dict[str, Any] | None = None


class ApartmentOut(BaseModel):
    """Public apartment representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    name: str
    floor: str | None = None
    sqm: Decimal | None = None
    occupant_count: int
    is_closed: bool
    property_identifiers: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Unit Owners (Co-owners / Usufruct / Bare Ownership)
# ---------------------------------------------------------------------------


class UnitOwnerCreateRequest(BaseModel):
    """Request payload for adding an owner to an apartment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    full_name: str = Field(..., min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=64)
    ownership_type: Literal["full_ownership", "usufruct", "bare_ownership"] = "full_ownership"
    ownership_pct: Decimal = Field(..., gt=Decimal("0"), le=Decimal("100"))
    valid_from: date | None = None
    valid_to: date | None = None
    payout_iban: str | None = Field(default=None, max_length=64)
    totp_code: str | None = Field(default=None, max_length=16)
    current_password: str | None = Field(default=None, max_length=256)


class UnitOwnerUpdateRequest(BaseModel):
    """Request payload for updating an apartment owner."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    email: str | None = Field(default=None, max_length=254)
    phone: str | None = Field(default=None, max_length=64)
    ownership_type: Literal["full_ownership", "usufruct", "bare_ownership"] | None = None
    ownership_pct: Decimal | None = Field(default=None, gt=Decimal("0"), le=Decimal("100"))
    valid_from: date | None = None
    valid_to: date | None = None
    payout_iban: str | None = Field(default=None, max_length=64)
    clear_payout_iban: bool = False
    totp_code: str | None = Field(default=None, max_length=16)
    current_password: str | None = Field(default=None, max_length=256)


class UnitOwnerOut(BaseModel):
    """Public unit owner representation (masked payout IBAN)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    apartment_uuid: str
    full_name: str
    email: str | None = None
    phone: str | None = None
    ownership_type: str
    ownership_pct: Decimal
    valid_from: date | None = None
    valid_to: date | None = None
    is_current: bool = True
    payout_iban_masked: str | None = None
    has_payout_iban: bool = False


# ---------------------------------------------------------------------------
# Heating Oil Purchases & Tank Balances
# ---------------------------------------------------------------------------


class OilPurchaseCreateRequest(BaseModel):
    """Request payload for recording an oil purchase."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    purchase_date: date
    liters: Decimal | None = Field(default=None, gt=Decimal("0"))
    price_per_liter: Decimal | None = Field(default=None, gt=Decimal("0"))
    total_cost: Decimal | None = Field(default=None, gt=Decimal("0"))
    supplier_name: str | None = Field(default=None, max_length=200)
    invoice_number: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=500)


class OilPurchaseUpdateRequest(BaseModel):
    """Request payload for updating an oil purchase."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    purchase_date: date | None = None
    liters: Decimal | None = Field(default=None, gt=Decimal("0"))
    price_per_liter: Decimal | None = Field(default=None, gt=Decimal("0"))
    total_cost: Decimal | None = Field(default=None, gt=Decimal("0"))
    supplier_name: str | None = Field(default=None, max_length=200)
    invoice_number: str | None = Field(default=None, max_length=100)
    notes: str | None = Field(default=None, max_length=500)


class OilPurchaseOut(BaseModel):
    """Public oil purchase representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    purchase_date: date
    liters: Decimal
    price_per_liter: Decimal
    total_cost: Decimal
    supplier_name: str | None = None
    invoice_number: str | None = None
    notes: str | None = None
    created_at: datetime | None = None


class OilTankBalanceCreateRequest(BaseModel):
    """Request payload for recording a physical oil tank measurement (cm -> liters)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    measurement_date: date
    height_cm: Decimal | None = Field(default=None, ge=Decimal("0"))
    liters: Decimal | None = Field(default=None, ge=Decimal("0"))
    notes: str | None = Field(default=None, max_length=500)


class OilTankBalanceUpdateRequest(BaseModel):
    """Request payload for updating a physical oil tank measurement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    measurement_date: date | None = None
    height_cm: Decimal | None = Field(default=None, ge=Decimal("0"))
    liters: Decimal | None = Field(default=None, ge=Decimal("0"))
    notes: str | None = Field(default=None, max_length=500)


class OilTankBalanceOut(BaseModel):
    """Public oil tank balance representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    measurement_date: date
    height_cm: Decimal | None = None
    liters: Decimal
    estimated_value: Decimal | None = None
    notes: str | None = None
    created_at: datetime | None = None


# ---------------------------------------------------------------------------
# Building Tasks
# ---------------------------------------------------------------------------

TaskCategoryLiteral = Literal["maintenance", "repair", "inspection", "cleaning", "legal", "other"]
TaskPriorityLiteral = Literal["low", "normal", "high", "urgent"]
TaskStatusLiteral = Literal["open", "in_progress", "completed", "cancelled"]


class BuildingTaskCreateRequest(BaseModel):
    """Request payload for ``POST /api/v2/buildings/{building_uuid}/tasks``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(..., min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    category: TaskCategoryLiteral = "maintenance"
    priority: TaskPriorityLiteral = "normal"
    status: TaskStatusLiteral = "open"
    due_date: date | None = None
    assignee_name: str | None = Field(default=None, max_length=150)
    estimated_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    notes: str | None = Field(default=None, max_length=1000)


class BuildingTaskUpdateRequest(BaseModel):
    """Request payload for ``PATCH /api/v2/buildings/{building_uuid}/tasks/{task_uuid}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    category: TaskCategoryLiteral | None = None
    priority: TaskPriorityLiteral | None = None
    status: TaskStatusLiteral | None = None
    due_date: date | None = None
    assignee_name: str | None = Field(default=None, max_length=150)
    estimated_cost: Decimal | None = Field(default=None, ge=Decimal("0"))
    notes: str | None = Field(default=None, max_length=1000)


class BuildingTaskOut(BaseModel):
    """Public Building Task representation (UUID-only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    title: str
    description: str | None = None
    category: str
    priority: str
    status: str
    due_date: date | None = None
    completed_at: datetime | None = None
    assignee_name: str | None = None
    estimated_cost: Decimal | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
