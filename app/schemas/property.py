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


class BuildingJurisdictionInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    city: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=32)
    country_code: str | None = Field(default=None, min_length=2, max_length=8)
    subdivision: str | None = Field(default=None, max_length=64)
    locality: str | None = Field(default=None, max_length=128)
    time_zone: str | None = Field(default=None, max_length=64)


class BuildingJurisdictionOut(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    country_code: str
    subdivision: str | None
    locality: str | None
    time_zone: str
    base_currency: str
    jurisdiction_source: str
    jurisdiction_effective_from: date
    policy_version: str


class BuildingJurisdictionChoice(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    subdivision: str | None
    locality: str | None


class BuildingJurisdictionPreviewOut(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    jurisdiction: BuildingJurisdictionOut | None
    choices: list[BuildingJurisdictionChoice]
    exception_countries: tuple[str, ...]


class BuildingCreateRequest(BuildingJurisdictionInput):
    """Request payload for ``POST /api/v2/buildings``."""

    name: str = Field(..., min_length=1, max_length=200)
    address: str | None = Field(default=None, max_length=300)
    expected_jurisdiction: BuildingJurisdictionOut | None = None
    has_oil_tank: bool = False
    post_issue_correction_mode: Literal["reissue", "carryover_adjustment"] = "reissue"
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
    post_issue_correction_mode: Literal["reissue", "carryover_adjustment"] | None = None
    reserve_fund_target: Decimal | None = Field(default=None, ge=Decimal("0"))
    oil_tank_length_cm: Decimal | None = Field(default=None, gt=Decimal("0"))
    oil_tank_width_cm: Decimal | None = Field(default=None, gt=Decimal("0"))
    oil_tank_capacity_liters: Decimal | None = Field(default=None, gt=Decimal("0"))
    oil_tank_height_cm: Decimal | None = Field(default=None, gt=Decimal("0"))
    iban: str | None = Field(default=None, max_length=64)
    clear_iban: bool = False
    totp_code: str | None = Field(default=None, max_length=16)
    current_password: str | None = Field(default=None, max_length=256)


class BuildingOut(BuildingJurisdictionOut):
    """Public Building representation (UUID-only, masked IBAN)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    address: str | None = None
    city: str | None = None
    postal_code: str | None = None
    has_oil_tank: bool
    post_issue_correction_mode: Literal["reissue", "carryover_adjustment"] = "reissue"
    reserve_fund_target: Decimal | None = None
    oil_tank_length_cm: Decimal | None = None
    oil_tank_width_cm: Decimal | None = None
    oil_tank_capacity_liters: Decimal | None = None
    oil_tank_height_cm: Decimal | None = None
    iban_masked: str | None = None
    has_iban: bool = False


# ---------------------------------------------------------------------------
# Allocation Profiles, Shares (1000‰) & Submeter Participants
# ---------------------------------------------------------------------------

AllocationMethodLiteral = Literal["per_mill", "per_occupant", "per_sqm", "per_sqft", "equal", "submeter"]
DefaultCollectionModeLiteral = Literal["common_charges", "standalone"]


class AllocationProfileShareInput(BaseModel):
    """Single apartment share within a non-submeter allocation profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    share_value: Decimal = Field(..., ge=Decimal("0"))


class SubmeterParticipantInput(BaseModel):
    """Single apartment participation entry within a ``submeter`` allocation profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    is_active: bool = True


class AllocationProfileCreateRequest(BaseModel):
    """Request payload for creating an allocation profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., min_length=1, max_length=150)
    allocation_method: AllocationMethodLiteral = "per_mill"
    default_collection_mode: DefaultCollectionModeLiteral = "common_charges"
    closed_unit_owner_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    is_default: bool = False
    shares: list[AllocationProfileShareInput] = Field(default_factory=list)
    participants: list[SubmeterParticipantInput] = Field(default_factory=list)


class AllocationProfileUpdateRequest(BaseModel):
    """Request payload for updating an allocation profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=150)
    allocation_method: AllocationMethodLiteral | None = None
    default_collection_mode: DefaultCollectionModeLiteral | None = None
    closed_unit_owner_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    is_default: bool | None = None
    shares: list[AllocationProfileShareInput] | None = None
    participants: list[SubmeterParticipantInput] | None = None


class AllocationProfileShareOut(BaseModel):
    """Public share representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    apartment_name: str | None = None
    share_value: Decimal


class SubmeterParticipantOut(BaseModel):
    """Public submeter participant representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    apartment_name: str | None = None
    is_active: bool = True


class SubmeterOut(BaseModel):
    """Public physical submeter representation with optional initial reading baseline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    profile_uuid: str
    apartment_uuid: str
    meter_label: str | None = None
    unit_of_measure: str
    rollover_max: Decimal | None = None
    installed_at: date
    retired_at: date | None = None
    is_active: bool = True
    initial_reading: Decimal | None = None
    initial_reading_date: date | None = None
    has_billed_readings: bool = False


class AllocationProfileOut(BaseModel):
    """Public allocation profile representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    name: str
    allocation_method: AllocationMethodLiteral
    default_collection_mode: DefaultCollectionModeLiteral = "common_charges"
    closed_unit_owner_pct: Decimal
    is_default: bool
    shares: list[AllocationProfileShareOut] = Field(default_factory=list)
    participants: list[SubmeterParticipantOut] = Field(default_factory=list)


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
    occupant_count: int | None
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
    contact_email: str | None = Field(default=None, max_length=254)
    contact_phone: str | None = Field(default=None, max_length=64)
    postal_address: str | None = Field(default=None, max_length=500)
    preferred_delivery: Literal["email", "print", "messaging"] = "print"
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
    contact_email: str | None = Field(default=None, max_length=254)
    contact_phone: str | None = Field(default=None, max_length=64)
    postal_address: str | None = Field(default=None, max_length=500)
    preferred_delivery: Literal["email", "print", "messaging"] | None = None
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
    contact_email: str | None = None
    contact_phone: str | None = None
    postal_address: str | None = None
    preferred_delivery: Literal["email", "print", "messaging"] = "print"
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
    allocation_profile_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    level_before_cm: Decimal | None = Field(default=None, ge=Decimal("0"))
    liters_before: Decimal | None = Field(default=None, ge=Decimal("0"))
    level_after_cm: Decimal | None = Field(default=None, ge=Decimal("0"))
    liters_after: Decimal | None = Field(default=None, ge=Decimal("0"))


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
    allocation_profile_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    level_before_cm: Decimal | None = Field(default=None, ge=Decimal("0"))
    liters_before: Decimal | None = Field(default=None, ge=Decimal("0"))
    level_after_cm: Decimal | None = Field(default=None, ge=Decimal("0"))
    liters_after: Decimal | None = Field(default=None, ge=Decimal("0"))


class OilPurchaseLinkedBalanceOut(BaseModel):
    """Compact linked oil tank balance snapshot returned with an oil purchase."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    measurement_date: date
    height_cm: Decimal | None = None
    liters: Decimal
    estimated_value: Decimal | None = None
    measurement_type: str
    notes: str | None = None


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
    before_balance: OilPurchaseLinkedBalanceOut | None = None
    after_balance: OilPurchaseLinkedBalanceOut | None = None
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
    measurement_type: str = "periodic"
    source_purchase_uuid: str | None = None
    notes: str | None = None
    created_at: datetime | None = None


# ---------------------------------------------------------------------------
# Heating Oil Move-In / Move-Out Settlements & Building Reserve Fund
# ---------------------------------------------------------------------------

OilSettlementValuationMethodLiteral = Literal["fifo_layers", "weighted_average", "manual"]
OilSettlementTypeLiteral = Literal["move_in", "move_out"]
OilSettlementDirectionLiteral = Literal["charge", "refund"]
OilSettlementStatusLiteral = Literal["confirmed", "settled", "void"]
OilDebtTargetTypeLiteral = Literal["expense_allocation", "common_charge_assessment", "specific_bill"]
ReserveEntryTypeLiteral = Literal["contribution", "withdrawal", "replenishment", "offset_recovery"]
ReservePartyTypeLiteral = Literal["building", "owner", "tenant"]


class OilMoveInPreviewRequest(BaseModel):
    """Request payload for previewing a Move-In oil tank settlement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_uuid: str = Field(..., min_length=1, max_length=64)
    settlement_date: date
    level_cm: Decimal | None = Field(default=None, ge=Decimal("0"))
    remaining_liters: Decimal | None = Field(default=None, ge=Decimal("0"))
    share_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    allocation_profile_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    valuation_method: OilSettlementValuationMethodLiteral = "fifo_layers"
    unit_price: Decimal | None = Field(default=None, gt=Decimal("0"))
    fallback_unit_price: Decimal | None = Field(default=None, gt=Decimal("0"))
    override_gross_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    charge_category: str = Field(default="oil", min_length=1, max_length=64)
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=500)


class OilMoveInConfirmRequest(OilMoveInPreviewRequest):
    """Request payload for confirming a reviewed Move-In oil tank settlement."""

    preview_fingerprint: str = Field(..., min_length=1, max_length=128)


class OilMoveOutPreviewRequest(BaseModel):
    """Request payload for previewing a Move-Out oil tank settlement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_uuid: str = Field(..., min_length=1, max_length=64)
    settlement_date: date
    level_cm: Decimal | None = Field(default=None, ge=Decimal("0"))
    remaining_liters: Decimal | None = Field(default=None, ge=Decimal("0"))
    valuation_method: Literal["fifo_layers"] = "fifo_layers"
    fallback_unit_price: Decimal | None = Field(default=None, gt=Decimal("0"))
    override_gross_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    charge_category: str = Field(default="oil", min_length=1, max_length=64)
    due_date: date | None = None
    allow_offset: bool = True
    prioritize_oil_debts: bool = True
    selected_offsets: dict[str, Decimal] | None = None
    notes: str | None = Field(default=None, max_length=500)


class OilMoveOutConfirmRequest(OilMoveOutPreviewRequest):
    """Request payload for confirming a reviewed Move-Out oil tank settlement."""

    preview_fingerprint: str = Field(..., min_length=1, max_length=128)


class OilSettlementUpdateRequest(BaseModel):
    """Request payload for updating or manually overriding an oil tank settlement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    settlement_date: date | None = None
    level_cm: Decimal | None = Field(default=None, ge=Decimal("0"))
    remaining_liters: Decimal | None = Field(default=None, ge=Decimal("0"))
    share_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    move_in_date: date | None = None
    default_share_pct: Decimal | None = Field(default=None, ge=Decimal("0"), le=Decimal("100"))
    allocation_profile_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    valuation_method: OilSettlementValuationMethodLiteral | None = None
    unit_price: Decimal | None = Field(default=None, gt=Decimal("0"))
    fallback_unit_price: Decimal | None = Field(default=None, gt=Decimal("0"))
    override_gross_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    gross_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    offset_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    net_amount: Decimal | None = Field(default=None, ge=Decimal("0"))
    effective_unit_price: Decimal | None = Field(default=None, ge=Decimal("0"))
    allow_offset: bool | None = None
    prioritize_oil_debts: bool | None = None
    selected_offsets: dict[str, Decimal] | None = None
    due_date: date | None = None
    status: OilSettlementStatusLiteral | None = None
    notes: str | None = Field(default=None, max_length=500)
    manual_override: bool = False


class OilSettlementValuationLayerOut(BaseModel):
    """Purchase layer (N -> N-1) included in an oil settlement valuation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    purchase_date: date | None = None
    liters_used: Decimal
    unit_price: Decimal
    layer_tank_value: Decimal
    share_pct: Decimal
    share_source: str
    tenant_liters: Decimal
    tenant_amount: Decimal


class OilDebtOffsetApplicationOut(BaseModel):
    """Applied portion of a Move-Out refund against an open BUILDING_SILO debt."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_type: OilDebtTargetTypeLiteral
    target_uuid: str | None = None
    origin_type: str
    due_date: date
    original_outstanding: Decimal
    applied_amount: Decimal
    remaining_outstanding: Decimal
    description: str = ""


class OilSettlementEligibleDebtOut(BaseModel):
    """Open BUILDING_SILO obligation eligible for Move-Out offset."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    target_type: OilDebtTargetTypeLiteral
    target_uuid: str
    expense_bill_uuid: str | None = None
    lease_payer_uuid: str | None = None
    payer_name: str
    origin_type: str
    due_date: date
    outstanding_amount: Decimal
    currency: str
    description: str = ""


class OilSettlementPreviewPayerOut(BaseModel):
    """Per-payer split and offset breakdown in an oil settlement preview."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_payer_uuid: str | None = None
    payer_name: str
    split_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    currency: str
    due_date: date | None = None
    offsets: list[OilDebtOffsetApplicationOut] = Field(default_factory=list)


class OilSettlementPlannedReserveMovementOut(BaseModel):
    """Planned reserve-fund movement for a Move-Out settlement preview."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_date: date
    entry_type: Literal["withdrawal", "offset_recovery"]
    source_type: Literal["oil_move_out", "oil_move_out_offset"]
    party_type: ReservePartyTypeLiteral
    amount: Decimal
    currency: str
    description: str = ""


class OilSettlementPreviewOut(BaseModel):
    """Read-only Move-In or Move-Out oil tank settlement preview."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str
    apartment_uuid: str
    lease_uuid: str
    settlement_type: OilSettlementTypeLiteral
    direction: OilSettlementDirectionLiteral
    settlement_date: date
    currency: str
    level_cm: Decimal | None = None
    remaining_liters: Decimal
    valuation_method: str
    effective_unit_price: Decimal
    tank_total_value: Decimal
    effective_share_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    layers: list[OilSettlementValuationLayerOut] = Field(default_factory=list)
    payers: list[OilSettlementPreviewPayerOut] = Field(default_factory=list)
    reserve_movements: list[OilSettlementPlannedReserveMovementOut] = Field(default_factory=list)
    eligible_debts: list[OilSettlementEligibleDebtOut] = Field(default_factory=list)
    fingerprint: str


class ReserveFundEntryCreateRequest(BaseModel):
    """Request payload for creating a manual building reserve-fund entry."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_date: date
    entry_type: ReserveEntryTypeLiteral
    amount: Decimal = Field(..., gt=Decimal("0"))
    party_type: ReservePartyTypeLiteral = "building"
    apartment_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    lease_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    lease_payer_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    description: str = Field(default="", max_length=500)
    notes: str | None = Field(default=None, max_length=1000)
    manual_override: bool = True


class ReserveFundEntryUpdateRequest(BaseModel):
    """Request payload for updating a building reserve-fund entry."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    entry_date: date | None = None
    entry_type: ReserveEntryTypeLiteral | None = None
    amount: Decimal | None = Field(default=None, gt=Decimal("0"))
    party_type: ReservePartyTypeLiteral | None = None
    description: str | None = Field(default=None, max_length=500)
    notes: str | None = Field(default=None, max_length=1000)
    manual_override: bool | None = None
    force_manual_override: bool = False


class ReserveFundEntryOut(BaseModel):
    """Public building reserve-fund ledger entry representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    apartment_uuid: str | None = None
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    settlement_uuid: str | None = None
    entry_date: date
    entry_type: str
    party_type: str
    source_type: str
    currency: str
    amount: Decimal
    manual_override: bool
    description: str
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class ReserveFundBalanceOut(BaseModel):
    """Calculated building reserve-fund balance breakdown."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    initial_reserve_fund: Decimal
    total_contributions: Decimal
    total_withdrawals: Decimal
    closing_balance: Decimal
    owner_portion_balance: Decimal
    tenant_portion_balance: Decimal
    building_portion_balance: Decimal
    target_minimum_balance: Decimal | None = None
    replenishment_needed: Decimal
    entries_processed: int


class ReserveFundSummaryOut(BaseModel):
    """Building reserve-fund summary with balance and ledger entries."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str
    currency: str
    balance: ReserveFundBalanceOut
    entries: list[ReserveFundEntryOut] = Field(default_factory=list)


class OilSettlementPayerOut(BaseModel):
    """Persisted per-payer breakdown for an oil tank settlement."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    lease_payer_uuid: str | None = None
    payer_name: str
    split_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    offset_details: list[OilDebtOffsetApplicationOut] = Field(default_factory=list)


class OilSettlementOut(BaseModel):
    """Persisted Move-In or Move-Out oil tank settlement representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    apartment_uuid: str
    lease_uuid: str
    balance_uuid: str | None = None
    expense_bill_uuid: str | None = None
    settlement_type: OilSettlementTypeLiteral
    settlement_date: date
    currency: str
    valuation_method: str
    remaining_liters: Decimal
    effective_unit_price: Decimal
    tank_total_value: Decimal
    share_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    status: str
    manual_override: bool
    desync_warning: str | None = None
    notes: str | None = None
    payers: list[OilSettlementPayerOut] = Field(default_factory=list)
    reserve_entries: list[ReserveFundEntryOut] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None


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


# ---------------------------------------------------------------------------
# Apartment Occupancy Periods (BUILDING_SILO)
# ---------------------------------------------------------------------------

OccupancyStatusLiteral = Literal["occupied", "vacant", "owner_occupied"]
PreferredDeliveryLiteral = Literal["email", "print", "messaging"]


class OccupancyPeriodCreateRequest(BaseModel):
    """Request payload for creating an apartment occupancy period."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: OccupancyStatusLiteral = "occupied"
    valid_from: date
    valid_to: date | None = None
    occupant_display_name: str | None = Field(default=None, max_length=200)
    contact_email: str | None = Field(default=None, max_length=254)
    contact_phone: str | None = Field(default=None, max_length=64)
    postal_address: str | None = Field(default=None, max_length=500)
    preferred_delivery: PreferredDeliveryLiteral = "print"
    notes: str | None = Field(default=None, max_length=1000)


class OccupancyPeriodUpdateRequest(BaseModel):
    """Request payload for updating an apartment occupancy period."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    status: OccupancyStatusLiteral | None = None
    valid_from: date | None = None
    valid_to: date | None = None
    occupant_display_name: str | None = Field(default=None, max_length=200)
    contact_email: str | None = Field(default=None, max_length=254)
    contact_phone: str | None = Field(default=None, max_length=64)
    postal_address: str | None = Field(default=None, max_length=500)
    preferred_delivery: PreferredDeliveryLiteral | None = None
    notes: str | None = Field(default=None, max_length=1000)


class OccupancyPeriodOut(BaseModel):
    """Public apartment occupancy period representation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    apartment_uuid: str
    status: OccupancyStatusLiteral
    valid_from: date
    valid_to: date | None = None
    occupant_display_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    postal_address: str | None = None
    preferred_delivery: PreferredDeliveryLiteral = "print"
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


# ---------------------------------------------------------------------------
# Unit Join Codes & Opt-in Address Discovery / Link Requests
# ---------------------------------------------------------------------------


class UnitJoinCodeCreateRequest(BaseModel):
    """Request payload for issuing a single-use owner join code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    expires_in_days: int = Field(default=7, ge=1, le=90)


class UnitJoinCodeIssuedOut(BaseModel):
    """Returned once when a join code is created (includes plaintext code)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    apartment_uuid: str
    code: str
    target_role: str = "unit_owner"
    expires_at: datetime


class UnitJoinCodeRedeemRequest(BaseModel):
    """Request payload for redeeming a unit join code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str = Field(..., min_length=1, max_length=128)


class UnitJoinCodeRedeemOut(BaseModel):
    """Result of redeeming a unit join code."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    apartment_uuid: str
    granted_role: str = "unit_owner"
    role_created: bool = True


class AddressDiscoveryRequest(BaseModel):
    """Zero-enumeration opt-in address discovery check."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    address: str = Field(..., min_length=1, max_length=300)
    city: str | None = Field(default=None, max_length=120)
    postal_code: str | None = Field(default=None, max_length=32)
    country_code: str | None = Field(default=None, min_length=2, max_length=8)


class AddressDiscoveryOut(BaseModel):
    """Strict zero-enumeration response: NO names, orgs, or IDs exposed."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    match_found: bool
    request_token: str | None = None


class BuildingLinkRequestCreate(BaseModel):
    """Submit a link request using an opaque discovery token."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    request_token: str = Field(..., min_length=1, max_length=2048)
    apartment_label: str = Field(..., min_length=1, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)


class BuildingLinkRequestDecisionRequest(BaseModel):
    """Approve or reject a pending building link request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision: Literal["approved", "rejected"]
    apartment_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    notes: str | None = Field(default=None, max_length=1000)


class BuildingLinkRequestReceipt(BaseModel):
    """Requester confirmation without matched building or organization metadata."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    status: Literal["pending"] = "pending"


class BuildingLinkRequestOut(BaseModel):
    """Public view of a building link request."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    building_uuid: str
    apartment_label: str
    requester_email: str | None = None
    status: Literal["pending", "approved", "rejected", "cancelled"]
    decided_at: datetime | None = None
    notes: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
