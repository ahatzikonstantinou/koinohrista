"""Pure immutable domain records for buildings, apartments, ownership, leases, and fuel inventory.

Zero framework dependencies (no SQLAlchemy, no FastAPI, no Pydantic).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

_ZERO = Decimal("0.0000")
_HUNDRED = Decimal("100.0000")


def _new_uuid() -> str:
    return str(uuid.uuid4())


@dataclass(frozen=True, slots=True)
class BuildingRecord:
    """Domain representation of a managed building/property."""

    organization_id: int
    name: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    city: str = ""
    address: str = ""
    country_code: str = "GR"
    base_currency: str = "EUR"
    billing_model: str = "monthly_actual"
    rent_period_type: str = "calendar_month"
    includes_utilities: bool = True
    module_overrides: dict[str, Any] = field(default_factory=dict)
    initial_reserve_fund: Decimal = _ZERO
    oil_tank_length_cm: Decimal | None = None
    oil_tank_width_cm: Decimal | None = None
    oil_tank_height_cm: Decimal | None = None
    oil_cm_to_liters: Decimal | None = None
    beneficiary_name: str | None = None
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None
    iban_encrypted: str | None = None
    iban_hmac: str | None = None

    @property
    def has_oil_tank(self) -> bool:
        """Whether the heating-oil tank feature is active for this building."""
        if "has_oil_tank" in self.module_overrides:
            return bool(self.module_overrides["has_oil_tank"])
        return self.includes_utilities


@dataclass(frozen=True, slots=True)
class ApartmentRecord:
    """Domain representation of a unit/apartment within a building."""

    organization_id: int
    building_id: int
    name: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    floor: str | None = None
    sqm: Decimal | None = None
    unit_mode: str = "long_term"
    occupant_count: int = 1
    str_night_cap: int | None = None
    str_license_number: str | None = None
    ical_import_url: str | None = None
    property_identifiers: dict[str, Any] = field(default_factory=dict)
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class UnitOwnerRecord:
    """Domain representation of an apartment owner / co-owner share."""

    organization_id: int
    apartment_id: int
    owner_name: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    user_id: int | None = None
    ownership_share_pct: Decimal = _HUNDRED
    ownership_type: str = "full_ownership"
    valid_from: date | None = None
    valid_to: date | None = None
    acquisition_reason: str = "initial"
    deed_reference: str | None = None
    preferred_currency: str | None = None
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None
    payout_iban_encrypted: str | None = None
    payout_iban_hmac: str | None = None

    @property
    def is_current(self) -> bool:
        """Whether this ownership record is active and has not ended."""
        return self.is_active and self.valid_to is None


@dataclass(frozen=True, slots=True)
class AllocationProfileShareRecord:
    """Per-apartment weight (or metered reading delta) within a building allocation profile."""

    apartment_id: int
    share_value: Decimal
    id: int | None = None
    profile_id: int | None = None
    previous_reading: Decimal | None = None
    current_reading: Decimal | None = None
    rollover_max: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AllocationProfileRecord:
    """Named expense allocation profile (e.g. general, heating, elevator, custom)."""

    organization_id: int
    building_id: int
    name: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    code: str = "custom"
    allocation_method: str = "per_mill"
    closed_unit_owner_pct: Decimal = Decimal("30.0000")
    is_default: bool = False
    shares: tuple[AllocationProfileShareRecord, ...] = ()
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class LeaseRecord:
    """Domain representation of a tenancy or owner-occupancy period for an apartment."""

    organization_id: int
    apartment_id: int
    tenant_name: str
    start_date: date
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    end_date: date | None = None
    monthly_rent: Decimal = _ZERO
    currency: str = "EUR"
    opening_balance: Decimal = _ZERO
    deposit_amount: Decimal = _ZERO
    salutation_gender: str | None = None
    extra_doorbell_name: str | None = None
    is_owner_occupied: bool = False
    is_active: bool = True
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class LeasePayerRecord:
    """Responsible payer split (primary tenant, co-tenant, or third-party benefit payer)."""

    organization_id: int
    lease_id: int
    payer_name: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    user_id: int | None = None
    payer_role: str = "primary_tenant"
    charge_category: str = "all"
    split_type: str = "percentage"
    split_value: Decimal = _HUNDRED
    grace_days: int = 0
    preferred_currency: str = "EUR"
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OilTankBalanceRecord:
    """Timestamped oil tank level / valuation snapshot (periodic, move-out, move-in, handover)."""

    organization_id: int
    building_id: int
    measured_at: datetime
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    level_cm: Decimal | None = None
    liters: Decimal = _ZERO
    unit_price: Decimal | None = None
    estimated_value: Decimal = _ZERO
    measurement_type: str = "periodic"
    apartment_id: int | None = None
    lease_id: int | None = None
    reference_purchase_id: int | None = None
    notes: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OilPurchaseRecord:
    """Heating-oil fuel delivery record."""

    organization_id: int
    building_id: int
    purchase_date: date
    liters: Decimal
    price_per_liter: Decimal
    total_cost: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    supplier_name: str | None = None
    invoice_number: str | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    remaining_liters: Decimal | None = None
    provider_paid_date: date | None = None
    receipt_document_path: str | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class BuildingTaskRecord:
    """Domain representation of a building-level maintenance or administrative task."""

    organization_id: int
    building_id: int
    title: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    created_by_user_id: int | None = None
    description: str | None = None
    category: str = "maintenance"
    priority: str = "normal"
    status: str = "open"
    due_date: date | None = None
    completed_at: datetime | None = None
    assignee_name: str | None = None
    estimated_cost: Decimal | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

