"""Canonical workbook schema, sheet constants, and preview/commit DTOs for v2 import/export.

Zero framework or database dependencies (pure frozen dataclasses).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from typing import Any

SCHEMA_VERSION = "2.0"
META_SHEET_NAME = "_koinohrista_meta"

SHEET_BUILDINGS = "Κτήρια"
SHEET_APARTMENTS_OWNERS = "Διαμερίσματα & Ιδιοκτήτες"
SHEET_ALLOCATION_PROFILES = "Προφίλ Κατανομής"
SHEET_LEASES = "Μισθωτήρια"
SHEET_EXPENSE_BILLS = "Λογαριασμοί"
SHEET_PAYMENTS = "Πληρωμές"
SHEET_CARRYOVERS = "Μεταφορές Υπολοίπων"
SHEET_OIL = "Πετρέλαιο"

CANONICAL_SHEETS: tuple[str, ...] = (
    SHEET_BUILDINGS,
    SHEET_APARTMENTS_OWNERS,
    SHEET_ALLOCATION_PROFILES,
    SHEET_LEASES,
    SHEET_EXPENSE_BILLS,
    SHEET_PAYMENTS,
    SHEET_CARRYOVERS,
    SHEET_OIL,
)

IGNORED_LEGACY_SHEETS: frozenset[str] = frozenset(
    {
        "Sheet1",
        "Sheet2",
        "Επισκόπηση",
        "Οδηγίες χρήσης",
        "Απόδειξη",
        "Πίνακας κοινοχρήστων Ευδόξου",
    }
)

_ZERO = Decimal("0.0000")
_ONE_FX = Decimal("1.000000")
_THIRTY = Decimal("30.0000")
_HUNDRED = Decimal("100.0000")


@dataclass(frozen=True, slots=True)
class BuildingRow:
    """Canonical spreadsheet row representing a building."""

    name: str
    address: str = ""
    city: str = ""
    country_code: str = "GR"
    base_currency: str = "EUR"
    billing_model: str = "monthly_actual"
    rent_period_type: str = "calendar_month"
    includes_utilities: bool = True
    has_oil_tank: bool | None = None
    initial_reserve_fund: Decimal = _ZERO
    oil_tank_length_cm: Decimal | None = None
    oil_tank_width_cm: Decimal | None = None
    oil_tank_height_cm: Decimal | None = None
    oil_cm_to_liters: Decimal | None = None
    beneficiary_name: str | None = None
    iban_masked: str | None = None
    is_active: bool = True
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class ApartmentRow:
    """Canonical spreadsheet row representing an apartment/unit within a building."""

    building_address: str
    name: str
    floor: str | None = None
    sqm: Decimal | None = None
    general_mills: Decimal = _ZERO
    heating_mills: Decimal = _ZERO
    elevator_mills: Decimal = _ZERO
    unit_mode: str = "long_term"
    occupant_count: int = 1
    str_night_cap: int | None = None
    str_license_number: str | None = None
    ical_import_url: str | None = None
    property_identifiers: dict[str, Any] = field(default_factory=dict)
    utility_meters: dict[str, Any] = field(default_factory=dict)
    is_active: bool = True
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class OwnerRow:
    """Canonical spreadsheet row representing an owner/co-owner share for an apartment."""

    building_address: str
    apartment_name: str
    owner_name: str
    ownership_share_pct: Decimal = _HUNDRED
    ownership_type: str = "full_ownership"
    valid_from: date | None = None
    valid_to: date | None = None
    acquisition_reason: str = "initial"
    deed_reference: str | None = None
    preferred_currency: str | None = None
    payout_iban_masked: str | None = None
    is_active: bool = True
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class AllocationShareRow:
    """Canonical spreadsheet row representing a unit weight in a custom allocation profile."""

    building_address: str
    profile_name: str
    apartment_name: str
    share_value: Decimal
    profile_code: str = "custom"
    allocation_method: str = "per_mill"
    closed_unit_owner_pct: Decimal = _THIRTY
    is_default: bool = False
    profile_public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class LeaseRow:
    """Canonical spreadsheet row representing a tenancy or owner-occupancy period."""

    building_address: str
    apartment_name: str
    tenant_name: str
    start_date: date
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
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class ExpenseBillRow:
    """Canonical spreadsheet row representing a building or unit expense bill."""

    building_address: str
    title: str
    billing_year: int
    billing_month: int
    amount_base: Decimal
    apartment_name: str | None = None
    allocation_profile_name: str | None = None
    category: str = "general"
    payer_responsibility: str = "tenant"
    include_in_monthly_sheet: bool = True
    track_settlement: bool = False
    bill_date: date | None = None
    due_date: date | None = None
    reminder_start_date: date | None = None
    provider_name: str | None = None
    provider_paid_date: date | None = None
    currency_original: str = "EUR"
    amount_original: Decimal | None = None
    exchange_rate_to_base: Decimal = _ONE_FX
    base_currency: str = "EUR"
    notes: str | None = None
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class PaymentRow:
    """Canonical spreadsheet row representing an incoming payment and its target allocation."""

    building_address: str
    apartment_name: str
    payment_date: date
    amount_base: Decimal
    payer_name: str | None = None
    payer_type: str = "tenant"
    payment_method: str = "bank_transfer"
    target_type: str = "common_charge_assessment"
    billing_year: int | None = None
    billing_month: int | None = None
    reference_purchase_date: date | None = None
    currency_original: str = "EUR"
    amount_original: Decimal | None = None
    exchange_rate_to_base: Decimal = _ONE_FX
    base_currency: str = "EUR"
    withholding_tax_amount: Decimal = _ZERO
    verification_status: str = "verified"
    reference_code: str | None = None
    receipt_printed: bool = False
    notes: str | None = None
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class OilPurchaseRow:
    """Canonical spreadsheet row representing a heating-oil delivery invoice."""

    building_address: str
    purchase_date: date
    liters: Decimal
    price_per_liter: Decimal
    total_cost: Decimal
    supplier_name: str | None = None
    invoice_number: str | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    remaining_liters: Decimal | None = None
    provider_paid_date: date | None = None
    notes: str | None = None
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class OilTankBalanceRow:
    """Canonical spreadsheet row representing an oil tank level/valuation snapshot."""

    building_address: str
    measured_at: datetime | date
    level_cm: Decimal | None = None
    liters: Decimal = _ZERO
    unit_price: Decimal | None = None
    estimated_value: Decimal = _ZERO
    measurement_type: str = "periodic"
    apartment_name: str | None = None
    tenant_name: str | None = None
    reference_purchase_date: date | None = None
    settled_date: date | None = None
    notes: str | None = None
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class CarryoverRow:
    """Canonical spreadsheet row representing a carried-over common-charge balance."""

    building_address: str
    apartment_name: str
    billing_year: int
    billing_month: int
    tenant_name: str
    carryover_balance: Decimal
    issued_date: date | None = None
    notes: str | None = None
    public_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class WorkbookBundle:
    """Normalized intermediate workbook representation shared across importers and exporter."""

    schema_version: str = SCHEMA_VERSION
    source_format: str = "canonical_xlsx"
    exported_at: str | None = None
    buildings: tuple[BuildingRow, ...] = ()
    apartments: tuple[ApartmentRow, ...] = ()
    owners: tuple[OwnerRow, ...] = ()
    allocation_shares: tuple[AllocationShareRow, ...] = ()
    leases: tuple[LeaseRow, ...] = ()
    expense_bills: tuple[ExpenseBillRow, ...] = ()
    payments: tuple[PaymentRow, ...] = ()
    oil_purchases: tuple[OilPurchaseRow, ...] = ()
    oil_tank_balances: tuple[OilTankBalanceRow, ...] = ()
    carryovers: tuple[CarryoverRow, ...] = ()

    @property
    def is_empty(self) -> bool:
        """Whether the bundle contains zero rows across all canonical entity collections."""
        return self.total_rows == 0

    @property
    def total_rows(self) -> int:
        """Total number of entity rows across all collections in this bundle."""
        return (
            len(self.buildings)
            + len(self.apartments)
            + len(self.owners)
            + len(self.allocation_shares)
            + len(self.leases)
            + len(self.expense_bills)
            + len(self.payments)
            + len(self.oil_purchases)
            + len(self.oil_tank_balances)
            + len(self.carryovers)
        )


@dataclass(frozen=True, slots=True)
class ImportWarning:
    """Structured diagnostic message emitted during spreadsheet reading, mapping, or commit."""

    sheet_name: str
    message: str
    row_number: int | None = None
    column_name: str | None = None
    code: str = "warning"
    severity: str = "warning"


@dataclass(frozen=True, slots=True)
class ColumnMappingSuggestion:
    """Heuristic or canonical mapping proposal for a single source spreadsheet column."""

    source_column_index: int
    source_header: str
    target_field: str | None = None
    confidence: float = 0.0
    sample_values: tuple[str, ...] = ()
    is_ignored: bool = False


@dataclass(frozen=True, slots=True)
class SheetMappingPreview:
    """Preview summary for a single source worksheet."""

    source_sheet_name: str
    target_entity: str | None = None
    confidence: float = 0.0
    header_row_index: int | None = None
    data_row_count: int = 0
    is_ignored: bool = False
    ignore_reason: str | None = None
    column_mappings: tuple[ColumnMappingSuggestion, ...] = ()
    sample_rows: tuple[tuple[str, ...], ...] = ()


@dataclass(frozen=True, slots=True)
class ImportPreview:
    """Dry-run preview DTO returned before atomic import commit."""

    preview_token: str
    state_hash: str
    expires_at: datetime
    mode: str
    import_strategy: str
    source_filename: str = ""
    source_format: str = ""
    sheet_previews: tuple[SheetMappingPreview, ...] = ()
    warnings: tuple[ImportWarning, ...] = ()
    counts: dict[str, int] = field(default_factory=dict)
    can_commit: bool = True
    bundle: WorkbookBundle | None = None


@dataclass(frozen=True, slots=True)
class ImportCommitResult:
    """Summary of entities created, updated, and recalculated during an atomic import commit."""

    import_strategy: str
    mode: str
    buildings_created: int = 0
    buildings_updated: int = 0
    apartments_created: int = 0
    apartments_updated: int = 0
    owners_created: int = 0
    owners_updated: int = 0
    allocation_shares_written: int = 0
    leases_created: int = 0
    leases_updated: int = 0
    expense_bills_created: int = 0
    expense_bills_updated: int = 0
    payments_created: int = 0
    payments_updated: int = 0
    oil_purchases_created: int = 0
    oil_purchases_updated: int = 0
    oil_tank_balances_created: int = 0
    oil_tank_balances_updated: int = 0
    carryovers_recorded: int = 0
    statements_recalculated: int = 0
    warnings: tuple[ImportWarning, ...] = ()
