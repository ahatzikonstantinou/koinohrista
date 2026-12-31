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

COLLECTION_MODES: frozenset[str] = frozenset({"common_charges", "standalone"})
METER_READING_TYPES: frozenset[str] = frozenset(
    {"initial", "estimate", "settlement", "replacement_final", "replacement_initial"}
)
POST_ISSUE_CORRECTION_MODES: frozenset[str] = frozenset({"reissue", "carryover_adjustment"})
PREFERRED_DELIVERY_METHODS: frozenset[str] = frozenset({"email", "print", "messaging"})
OCCUPANCY_PERIOD_STATUSES: frozenset[str] = frozenset({"occupied", "vacant", "owner_occupied"})
UNIT_JOIN_CODE_TARGET_ROLES: frozenset[str] = frozenset({"unit_owner"})
BUILDING_LINK_REQUEST_STATUSES: frozenset[str] = frozenset(
    {"pending", "approved", "rejected", "cancelled"}
)


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _require_positive_int(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field_name} must be a positive integer")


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
    subdivision: str | None = None
    locality: str | None = None
    time_zone: str = "Europe/Athens"
    jurisdiction_source: str = "organization"
    jurisdiction_effective_from: date = field(default_factory=date.today)
    policy_version: str = "gr-residential-v1"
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
    post_issue_correction_mode: str = "reissue"
    normalized_address_key: str | None = None

    def __post_init__(self) -> None:
        if self.post_issue_correction_mode not in POST_ISSUE_CORRECTION_MODES:
            raise ValueError(
                f"unsupported post_issue_correction_mode {self.post_issue_correction_mode!r}; "
                f"expected one of {sorted(POST_ISSUE_CORRECTION_MODES)}"
            )
        if self.normalized_address_key is not None:
            cleaned = self.normalized_address_key.strip()
            object.__setattr__(self, "normalized_address_key", cleaned or None)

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
    contact_email: str | None = None
    contact_phone: str | None = None
    postal_address: str | None = None
    preferred_delivery: str = "print"

    def __post_init__(self) -> None:
        if self.preferred_delivery not in PREFERRED_DELIVERY_METHODS:
            raise ValueError(
                f"unsupported preferred_delivery {self.preferred_delivery!r}; "
                f"expected one of {sorted(PREFERRED_DELIVERY_METHODS)}"
            )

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
class SubmeterParticipantRecord:
    """Apartment participation in a submeter allocation profile (no mills, closed pct, or readings)."""

    apartment_id: int
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    profile_id: int | None = None
    meter_id: int | None = None
    is_active: bool = True

    def __post_init__(self) -> None:
        _require_positive_int(self.apartment_id, "apartment_id")
        if self.profile_id is not None:
            _require_positive_int(self.profile_id, "profile_id")
        if self.meter_id is not None:
            _require_positive_int(self.meter_id, "meter_id")


@dataclass(frozen=True, slots=True)
class SubmeterRecord:
    """Physical submeter identity, unit, initial reading baseline, and optional rollover/replacement link."""

    organization_id: int
    building_id: int
    apartment_id: int
    meter_code: str
    unit: str
    initial_reading: Decimal
    initial_reading_date: date
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    profile_id: int | None = None
    rollover_max: Decimal | None = None
    replaces_meter_id: int | None = None
    final_reading: Decimal | None = None
    final_reading_date: date | None = None
    is_active: bool = True
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.building_id, "building_id")
        _require_positive_int(self.apartment_id, "apartment_id")
        if self.profile_id is not None:
            _require_positive_int(self.profile_id, "profile_id")
        if self.replaces_meter_id is not None:
            _require_positive_int(self.replaces_meter_id, "replaces_meter_id")
        meter_code = self.meter_code.strip()
        if not meter_code:
            raise ValueError("meter_code must be non-empty")
        unit = self.unit.strip()
        if not unit:
            raise ValueError("unit must be non-empty")
        object.__setattr__(self, "meter_code", meter_code)
        object.__setattr__(self, "unit", unit)
        if self.initial_reading < _ZERO:
            raise ValueError("initial_reading must be non-negative")
        if self.rollover_max is not None:
            if self.rollover_max <= _ZERO:
                raise ValueError("rollover_max must be positive")
            if self.initial_reading > self.rollover_max:
                raise ValueError("initial_reading must not exceed rollover_max")
        if self.final_reading is not None:
            if self.final_reading < _ZERO:
                raise ValueError("final_reading must be non-negative")
            if self.rollover_max is not None and self.final_reading > self.rollover_max:
                raise ValueError("final_reading must not exceed rollover_max")


@dataclass(frozen=True, slots=True)
class MeterReadingSnapshotRecord:
    """Immutable snapshot of a physical submeter reading and optional frozen allocation outcome."""

    organization_id: int
    building_id: int
    apartment_id: int
    meter_id: int
    reading_date: date
    current_reading: Decimal
    reading_type: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    expense_bill_id: int | None = None
    base_reading_id: int | None = None
    previous_reading: Decimal | None = None
    previous_reading_date: date | None = None
    rollover_max: Decimal | None = None
    consumption_delta: Decimal | None = None
    allocated_share_pct: Decimal | None = None
    allocated_amount: Decimal | None = None
    unit: str = ""
    period_start: date | None = None
    period_end: date | None = None
    is_frozen: bool = False
    notes: str | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.building_id, "building_id")
        _require_positive_int(self.apartment_id, "apartment_id")
        _require_positive_int(self.meter_id, "meter_id")
        if self.expense_bill_id is not None:
            _require_positive_int(self.expense_bill_id, "expense_bill_id")
        if self.base_reading_id is not None:
            _require_positive_int(self.base_reading_id, "base_reading_id")
        if self.reading_type not in METER_READING_TYPES:
            raise ValueError(
                f"unsupported reading_type {self.reading_type!r}; "
                f"expected one of {sorted(METER_READING_TYPES)}"
            )
        if self.current_reading < _ZERO:
            raise ValueError("current_reading must be non-negative")
        if self.previous_reading is not None and self.previous_reading < _ZERO:
            raise ValueError("previous_reading must be non-negative")
        if self.rollover_max is not None and self.rollover_max <= _ZERO:
            raise ValueError("rollover_max must be positive")
        if self.consumption_delta is not None and self.consumption_delta < _ZERO:
            raise ValueError("consumption_delta must be non-negative")
        if (
            self.period_start is not None
            and self.period_end is not None
            and self.period_start > self.period_end
        ):
            raise ValueError("period_start must be on or before period_end")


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
    default_collection_mode: str = "common_charges"
    closed_unit_owner_pct: Decimal = Decimal("30.0000")
    is_default: bool = False
    shares: tuple[AllocationProfileShareRecord, ...] = ()
    participants: tuple[SubmeterParticipantRecord, ...] = ()
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.default_collection_mode not in COLLECTION_MODES:
            raise ValueError(
                f"unsupported default_collection_mode {self.default_collection_mode!r}; "
                f"expected one of {sorted(COLLECTION_MODES)}"
            )
        if self.allocation_method == "submeter" and self.participants:
            seen_apartments: set[int] = set()
            for participant in self.participants:
                if participant.apartment_id in seen_apartments:
                    raise ValueError(
                        f"duplicate submeter participant for apartment_id={participant.apartment_id}"
                    )
                seen_apartments.add(participant.apartment_id)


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
    valid_from: date | None = None
    valid_to: date | None = None
    is_active: bool = True
    created_at: datetime | None = None
    updated_at: datetime | None = None
    contact_email: str | None = None
    contact_phone: str | None = None

    def is_valid_on(self, on_date: date) -> bool:
        """Return whether this payer covers ``on_date`` in ``[from, to)``."""
        return (
            (self.valid_from is None or self.valid_from <= on_date)
            and (self.valid_to is None or on_date < self.valid_to)
        )


@dataclass(frozen=True, slots=True)
class IssuedRentSplitMember:
    lease_payer_id: int
    split_value: Decimal


@dataclass(frozen=True, slots=True)
class IssuedRentSplit:
    """Frozen payer inputs for replaying a previously issued rent charge."""

    split_type: str
    valid_from: date
    valid_to: date | None
    members: tuple[IssuedRentSplitMember, ...]
    remainder_payer_id: int | None = None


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
    source_purchase_id: int | None = None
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
    expense_bill_id: int | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OilPurchaseAllocationRecord:
    """Historical per-apartment allocation snapshot recorded at the time of an oil purchase."""

    organization_id: int
    oil_purchase_id: int
    apartment_id: int
    share_pct: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    lease_id: int | None = None
    allocation_profile_id: int | None = None
    expense_bill_id: int | None = None
    payer_responsibility: str = "tenant"
    allocated_liters: Decimal = _ZERO
    allocated_amount: Decimal = _ZERO
    is_closed_unit: bool = False
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OilTankSettlementPayerRecord:
    """Per-payer split and BUILDING_SILO debt offset breakdown for an oil tank settlement."""

    organization_id: int
    settlement_id: int
    lease_payer_id: int
    payer_name: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    split_pct: Decimal = _HUNDRED
    gross_amount: Decimal = _ZERO
    offset_amount: Decimal = _ZERO
    net_amount: Decimal = _ZERO
    offset_details: list[dict[str, Any]] = field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class OilTankSettlementRecord:
    """Financial move-in or move-out oil tank settlement decoupled from physical measurement."""

    organization_id: int
    building_id: int
    apartment_id: int
    lease_id: int
    oil_tank_balance_id: int
    settlement_type: str
    settlement_date: date
    remaining_liters: Decimal
    share_pct: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    expense_bill_id: int | None = None
    currency: str = "EUR"
    valuation_method: str = "fifo_layers"
    effective_unit_price: Decimal = _ZERO
    tank_total_value: Decimal = _ZERO
    gross_amount: Decimal = _ZERO
    offset_amount: Decimal = _ZERO
    net_amount: Decimal = _ZERO
    status: str = "confirmed"
    manual_override: bool = False
    valuation_snapshot: dict[str, Any] = field(default_factory=dict)
    notes: str | None = None
    created_by_user_id: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    payers: tuple[OilTankSettlementPayerRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class ReserveFundEntryRecord:
    """Building reserve-fund ledger movement (contributions, withdrawals, replenishments, offset recoveries)."""

    organization_id: int
    building_id: int
    entry_date: date
    entry_type: str
    amount: Decimal
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    apartment_id: int | None = None
    lease_id: int | None = None
    lease_payer_id: int | None = None
    oil_tank_settlement_id: int | None = None
    payment_id: int | None = None
    party_type: str = "building"
    source_type: str = "manual"
    currency: str = "EUR"
    manual_override: bool = False
    description: str = ""
    notes: str | None = None
    created_by_user_id: int | None = None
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


@dataclass(frozen=True, slots=True)
class ApartmentOccupancyPeriodRecord:
    """Building-silo apartment occupancy period (open/closed status & occupant contacts, decoupled from leases)."""

    organization_id: int
    building_id: int
    apartment_id: int
    valid_from: date
    status: str = "occupied"
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    valid_to: date | None = None
    occupant_display_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    postal_address: str | None = None
    preferred_delivery: str = "print"
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.building_id, "building_id")
        _require_positive_int(self.apartment_id, "apartment_id")
        if self.status not in OCCUPANCY_PERIOD_STATUSES:
            raise ValueError(
                f"unsupported occupancy status {self.status!r}; "
                f"expected one of {sorted(OCCUPANCY_PERIOD_STATUSES)}"
            )
        if self.preferred_delivery not in PREFERRED_DELIVERY_METHODS:
            raise ValueError(
                f"unsupported preferred_delivery {self.preferred_delivery!r}; "
                f"expected one of {sorted(PREFERRED_DELIVERY_METHODS)}"
            )
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("valid_to must be on or after valid_from")

    def is_active_on(self, on_date: date) -> bool:
        """Return whether this occupancy period covers ``on_date`` inclusively."""
        return self.valid_from <= on_date and (self.valid_to is None or on_date <= self.valid_to)


@dataclass(frozen=True, slots=True)
class UnitJoinCodeRecord:
    """Expiring single-use hashed join code issued by a building admin to link a unit owner."""

    organization_id: int
    building_id: int
    apartment_id: int
    code_hash: str
    expires_at: datetime
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    target_role: str = "unit_owner"
    used_at: datetime | None = None
    used_by_user_id: int | None = None
    revoked_at: datetime | None = None
    created_by_user_id: int | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.building_id, "building_id")
        _require_positive_int(self.apartment_id, "apartment_id")
        code_hash = self.code_hash.strip().lower()
        if len(code_hash) != 64:
            raise ValueError("code_hash must be a 64-character SHA-256 hex digest")
        object.__setattr__(self, "code_hash", code_hash)
        if self.target_role not in UNIT_JOIN_CODE_TARGET_ROLES:
            raise ValueError(
                f"unsupported target_role {self.target_role!r}; "
                f"expected one of {sorted(UNIT_JOIN_CODE_TARGET_ROLES)}"
            )
        if self.used_at is not None and self.revoked_at is not None:
            raise ValueError("join code cannot be both used and revoked")
        if self.used_by_user_id is not None:
            _require_positive_int(self.used_by_user_id, "used_by_user_id")
        if self.created_by_user_id is not None:
            _require_positive_int(self.created_by_user_id, "created_by_user_id")


@dataclass(frozen=True, slots=True)
class BuildingLinkRequestRecord:
    """Owner request to link to an existing building discovered via opt-in address discovery."""

    organization_id: int
    building_id: int
    apartment_label: str
    requester_user_id: int
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    status: str = "pending"
    decided_by_user_id: int | None = None
    decided_at: datetime | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        _require_positive_int(self.organization_id, "organization_id")
        _require_positive_int(self.building_id, "building_id")
        _require_positive_int(self.requester_user_id, "requester_user_id")
        apartment_label = self.apartment_label.strip()
        if not apartment_label:
            raise ValueError("apartment_label must be non-empty")
        object.__setattr__(self, "apartment_label", apartment_label)
        if self.status not in BUILDING_LINK_REQUEST_STATUSES:
            raise ValueError(
                f"unsupported link request status {self.status!r}; "
                f"expected one of {sorted(BUILDING_LINK_REQUEST_STATUSES)}"
            )
        if self.status == "pending" and self.decided_at is not None:
            raise ValueError("pending link request must not set decided_at")
        if self.status in {"approved", "rejected"} and self.decided_at is None:
            raise ValueError("decided link request requires decided_at")
        if self.decided_by_user_id is not None:
            _require_positive_int(self.decided_by_user_id, "decided_by_user_id")

