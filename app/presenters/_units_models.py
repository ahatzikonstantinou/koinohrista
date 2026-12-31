"""Frozen Pydantic v2 ViewModel schemas for ``UnitsPresenter``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.presenters.context import DensityMode, SiloName

UnitSortMode = Literal["default", "overdue_first", "balance_desc", "name"]
SettlementStatus = Literal["unpaid", "partially_paid", "paid"]
RentStatus = Literal["not_applicable", "unpaid", "partially_paid", "paid"]
OccupancyStatus = Literal["Α", "Κ"]
OccupancyKind = Literal["occupied", "vacant", "owner_occupied"]
QuickActionTargetType = Literal["common_charge_assessment", "specific_bill", "rent", "mixed"]


class UnitContactViewModel(BaseModel):
    """Contact details exposed per role/silo without requiring an IAM user account."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    display_name: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    postal_address: str | None = None
    preferred_delivery: str = "print"

_ZERO = Decimal("0.00")


class UnitQuickActionViewModel(BaseModel):
    """One-tap smart-prefilled quick action on a unit card or summary row."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    action_type: Literal["record_payment", "view_unit"]
    label_key: str
    silo: SiloName
    smart_prefill_amount: Decimal | None = None
    smart_prefill_currency: str | None = None
    smart_prefill_date: date | None = None
    smart_prefill_method: str | None = None
    smart_prefill_target_type: QuickActionTargetType | None = None
    smart_prefill_target_uuid: str | None = None
    is_read_only: bool = False
    route: str
    guide_id: str = "unit-quick-action"


class UnitRentCycleViewModel(BaseModel):
    """One public rent cycle/share exposed by the unit card."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    charge_uuid: str
    lease_uuid: str
    lease_payer_uuid: str
    payer_name: str | None = None
    period_start: date
    period_end: date
    due_date: date | None = None
    amount_due: Decimal
    amount_paid: Decimal
    pending_review_amount: Decimal = _ZERO
    settled_amount: Decimal = _ZERO
    balance_due: Decimal
    currency: str = "EUR"
    is_overdue: bool = False
    days_overdue: int | None = None
    can_record_payment: bool = False


class UnitCategoryBreakdownItem(BaseModel):
    """Silo-safe balance breakdown used by both the list and the drawer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category: Literal["rent", "common_charges", "specific_bills"]
    amount_due: Decimal
    amount_paid: Decimal
    pending_review_amount: Decimal = _ZERO
    balance_due: Decimal
    item_count: int = 0
    can_record_payment: bool = False
    currency: str = "EUR"


class UnitCapabilitiesViewModel(BaseModel):
    """Explicit action capabilities for a unit, independent of UI role labels."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    can_view: bool = True
    can_record_payment: bool = False
    can_view_lease: bool = False
    can_view_ownership: bool = False


class UnitSummaryItem(BaseModel):
    """Single unit summary entry in ``UnitsListViewModel`` (Bento card or Compact Grid row)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    apartment_name: str
    has_linked_owner: bool = True
    floor: str | None = None
    sqm: Decimal | None = None
    unit_mode: str = "long_term"
    occupancy_status: OccupancyStatus
    occupancy_kind: OccupancyKind = "vacant"
    occupancy_valid_from: date | None = None
    is_occupied: bool
    is_first_month: bool = False
    show_manager_tabs: bool = False
    show_owner_tabs: bool = False
    display_payer_name: str | None = None
    lease_uuid: str | None = None
    show_financials: bool = True
    currency: str | None = None
    common_charges_balance_due: Decimal | None = None
    specific_bills_balance_due: Decimal | None = None
    rent_balance_due: Decimal | None = None
    total_balance_due: Decimal | None = None
    pending_review_amount: Decimal | None = None
    overdue_amount: Decimal | None = None
    has_overdue: bool = False
    max_days_overdue: int | None = None
    unpaid_assessments_count: int = 0
    unpaid_specific_bills_count: int = 0
    status: SettlementStatus | None = None
    is_read_only: bool = False
    quick_action: UnitQuickActionViewModel | None = None
    category_breakdown: tuple[UnitCategoryBreakdownItem, ...] = ()
    capabilities: UnitCapabilitiesViewModel = UnitCapabilitiesViewModel()
    route: str
    guide_id: str = "unit-summary-card"


class UnitsListViewModel(BaseModel):
    """Top-level Adaptive Units List ViewModel for ``(building_uuid, year, month)``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    building_name: str
    active_role: str
    effective_role: str
    is_magic_link: bool = False
    year: int
    month: int
    reference_date: date
    density: DensityMode = "bento_cards"
    sort: UnitSortMode = "default"
    overdue_only: bool = False
    apartment_count: int = 0
    displayed_count: int = 0
    occupied_apartment_count: int = 0
    overdue_units_count: int = 0
    show_financials: bool = True
    can_collect_common_charges: bool = False
    can_collect_rent: bool = False
    country_code: str = "GR"
    base_currency: str = "EUR"
    reporting_currency: str = "EUR"
    visible_silos: tuple[SiloName, ...] = ()
    total_common_charges_due: Decimal | None = None
    total_specific_bills_due: Decimal | None = None
    total_rent_due: Decimal | None = None
    total_balance_due: Decimal | None = None
    items: tuple[UnitSummaryItem, ...] = ()


class StatementExpenseBreakdownLine(BaseModel):
    """Strictly read-only monthly-sheet expense line inside a period assessment (no per-bill FIFO)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bill_uuid: str
    title: str
    origin_type: str = "manual"
    collection_mode: Literal["common_charges", "standalone"] = "common_charges"
    display_group: Literal["general", "heating"]
    bill_total_amount: Decimal
    apartment_share_amount: Decimal | None = None
    effective_share_pct: Decimal | None = None
    currency: str = "EUR"
    bill_date: date | None = None
    provider_name: str | None = None
    provider_paid_date: date | None = None
    is_provider_paid: bool = False
    has_receipt_document: bool = False
    is_read_only: Literal[True] = True


class UnpaidPeriodAssessmentItem(BaseModel):
    """Consolidated common-charge assessment for one ``(year, month)`` period instance."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assessment_uuid: str
    statement_uuid: str
    year: int
    month: int
    statement_status: str
    payer_responsibility: Literal["tenant", "owner"]
    payer_name: str | None = None
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    status: SettlementStatus
    amount_due: Decimal
    amount_paid: Decimal
    pending_review_amount: Decimal = _ZERO
    balance_due: Decimal
    currency: str = "EUR"
    due_date: date | None = None
    is_overdue: bool = False
    days_overdue: int | None = None
    silo: SiloName = "BUILDING_SILO"
    is_read_only: bool = False
    can_record_payment: bool = False
    allows_per_bill_settlement: Literal[False] = False
    expense_breakdown: tuple[StatementExpenseBreakdownLine, ...] = ()
    guide_id: str = "unit-period-assessment"


class SpecificBillPayerSettlementItem(BaseModel):
    """Per-payer settlement share inside a tracked ``specific_bill``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    payer_responsibility: Literal["tenant", "owner"]
    payer_name: str
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    ownership_type: str | None = None
    share_pct: Decimal
    amount_due: Decimal
    amount_paid: Decimal
    pending_review_amount: Decimal = _ZERO
    balance_due: Decimal
    currency: str = "EUR"
    due_date: date | None = None
    status: SettlementStatus


class SpecificBillDueItem(BaseModel):
    """Issued standalone expense receivable (``collection_mode='standalone'``, ``status='issued'``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bill_uuid: str
    title: str
    payer_responsibility: Literal["tenant", "owner", "shared"]
    lease_uuid: str | None = None
    entry_direction: Literal["charge", "refund"] = "charge"
    origin_type: str = "manual"
    manual_override: bool = False
    billing_year: int
    billing_month: int
    bill_date: date | None = None
    due_date: date | None = None
    is_overdue: bool = False
    days_overdue: int | None = None
    total_bill_amount: Decimal
    amount_due: Decimal
    amount_paid: Decimal
    pending_review_amount: Decimal = _ZERO
    balance_due: Decimal
    currency: str = "EUR"
    status: SettlementStatus
    provider_name: str | None = None
    provider_paid_date: date | None = None
    is_provider_paid: bool = False
    has_receipt_document: bool = False
    silo: SiloName
    is_read_only: bool = False
    can_record_payment: bool = False
    payer_settlements: tuple[SpecificBillPayerSettlementItem, ...] = ()
    guide_id: str = "unit-specific-bill"


class UnitOwnerSummaryItem(BaseModel):
    """Co-ownership summary entry exposed strictly within ``OWNERSHIP_SILO``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    unit_owner_uuid: str
    owner_name: str
    ownership_type: str
    ownership_share_pct: Decimal
    is_operational: bool
    valid_from: date | None = None
    valid_to: date | None = None
    preferred_currency: str | None = None
    contact_email: str | None = None
    contact_phone: str | None = None
    postal_address: str | None = None
    preferred_delivery: str = "print"
    can_manage_payment_profile: bool = False


class UnitRentSummaryViewModel(BaseModel):
    """Period rent balance summary exposed strictly within ``OWNERSHIP_SILO`` / ``TENANCY_SILO``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_uuid: str
    tenant_name: str
    start_date: date
    end_date: date | None = None
    is_owner_occupied: bool = False
    currency: str = "EUR"
    monthly_rent: Decimal
    amount_due: Decimal
    amount_paid: Decimal
    pending_review_amount: Decimal = _ZERO
    balance_due: Decimal
    status: RentStatus
    is_read_only: bool = False
    can_record_payment: bool = False
    cycles: tuple[UnitRentCycleViewModel, ...] = ()


class UnitActiveLeaseViewModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    lease_uuid: str
    tenant_name: str
    start_date: date
    end_date: date | None
    monthly_rent: Decimal
    currency: str


class QuickRentTarget(BaseModel):
    """One issued rent charge and payer with a remaining balance."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    charge_uuid: str
    lease_uuid: str
    lease_payer_uuid: str
    payer_name: str
    period_start: date
    balance_due: Decimal
    currency: str


class UnitPayerBalanceSummary(BaseModel):
    """Per-obligor balance & credit isolation row (no cross-party netting)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    payer_responsibility: Literal["tenant", "owner"]
    payer_name: str
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    common_charges_due: Decimal = _ZERO
    specific_bills_due: Decimal = _ZERO
    rent_due: Decimal = _ZERO
    total_due: Decimal = _ZERO
    free_credit_available: Decimal = _ZERO
    restricted_credit_amount: Decimal = _ZERO
    currency: str = "EUR"


class UnitCardViewModel(BaseModel):
    """Detailed Tenant / Co-Owner Unit Card separating period assessments vs specific bills."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    building_name: str
    apartment_uuid: str
    apartment_name: str
    floor: str | None = None
    sqm: Decimal | None = None
    unit_mode: str = "long_term"
    occupant_count: int | None = None
    property_identifiers: dict[str, Any] = Field(default_factory=dict)
    active_role: str
    effective_role: str
    is_magic_link: bool = False
    year: int
    month: int
    reference_date: date
    occupancy_status: OccupancyStatus
    occupancy_kind: OccupancyKind = "vacant"
    occupancy_valid_from: date | None = None
    is_occupied: bool
    is_first_month: bool = False
    occupant_contact: UnitContactViewModel | None = None
    owner_contacts: tuple[UnitContactViewModel, ...] = ()
    show_manager_tabs: bool = False
    show_owner_tabs: bool = False
    can_manage_occupancy: bool = False
    can_view_ownership_fields: bool = False
    can_edit_ownership_fields: bool = False
    can_offset_tenant_expense: bool = False
    can_view_oil_settlements: bool = False
    can_view_rent: bool = False
    can_collect_common_charges: bool = False
    can_collect_rent: bool = False
    display_payer_name: str | None = None
    show_financials: bool = True
    country_code: str = "GR"
    base_currency: str = "EUR"
    reporting_currency: str = "EUR"
    billing_model: str = "monthly_actual"
    visible_silos: tuple[SiloName, ...] = ()
    is_read_only: bool = False
    actor_is_bare_owner: bool = False
    bare_ownership_excluded: bool = False
    owners: tuple[UnitOwnerSummaryItem, ...] = ()
    active_lease: UnitActiveLeaseViewModel | None = None
    rent_summary: UnitRentSummaryViewModel | None = None
    rent_cycles: tuple[UnitRentCycleViewModel, ...] = ()
    category_breakdown: tuple[UnitCategoryBreakdownItem, ...] = ()
    capabilities: UnitCapabilitiesViewModel = UnitCapabilitiesViewModel()
    quick_rent_targets: tuple[QuickRentTarget, ...] = ()
    payer_balances: tuple[UnitPayerBalanceSummary, ...] = ()
    unpaid_period_assessments: tuple[UnpaidPeriodAssessmentItem, ...] = ()
    settled_period_assessments: tuple[UnpaidPeriodAssessmentItem, ...] = ()
    specific_bills: tuple[SpecificBillDueItem, ...] = ()
    common_charges_balance_due: Decimal | None = None
    specific_bills_balance_due: Decimal | None = None
    rent_balance_due: Decimal | None = None
    total_balance_due: Decimal | None = None
    pending_review_amount: Decimal | None = None
    overdue_amount: Decimal | None = None
    has_overdue: bool = False
    quick_action: UnitQuickActionViewModel | None = None
