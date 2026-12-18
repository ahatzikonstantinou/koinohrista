"""Authorization, DTOs, exceptions, and calculation helpers for ``CommonChargesService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from app.countries import CountryRegistry, EffectiveConfig
from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
)
from app.engines._billing_rules import validate_period_bounds
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyDecision, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services._property_auth import authorize_silo, normalize_uuid_or_404

_ZERO_MONEY = Decimal("0.00")
_FORBIDDEN_CHARGES_WRITE_ROLES: frozenset[str] = frozenset(
    {"field_staff", "accountant", "agent", "tenant", "co_tenant", "magic_link", "unit_owner", "co_owner", "property_manager"}
)
PayerKey = tuple[int, str, int | None, int | None]


class CommonChargesError(Exception):
    """Base application error for common-charge calculation, issuance, and adjustments."""

    http_status: int = 400
    error_key: str = "errors.common_charges_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class CommonChargesNotFoundError(CommonChargesError):
    """Raised when a target statement or period does not exist in scope (HTTP 404)."""

    http_status: int = 404
    error_key: str = "errors.not_found"


class CommonChargesValidationError(CommonChargesError):
    """Raised when common-charge inputs or domain rules fail (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.common_charges_validation_failed"


class CommonChargesConflictError(CommonChargesError):
    """Raised when statement status conflicts with the requested operation (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.common_charges_conflict"


@dataclass(frozen=True, slots=True)
class CommonChargeAssessmentView:
    """Public-UUID projection of a ``CommonChargeAssessmentRecord``."""

    assessment: CommonChargeAssessmentRecord
    apartment_uuid: str
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class StatementCalculationView:
    """Result of calculating or issuing a building's monthly common-charge statement."""

    statement: CommonChargeStatementRecord
    building_uuid: str
    assessments: tuple[CommonChargeAssessmentView, ...]
    total_amount: Decimal
    total_tenant_charge: Decimal
    total_owner_charge: Decimal
    bill_count: int


@dataclass(frozen=True, slots=True)
class AdjustmentDeltaLine:
    """Single transferred debit or credit delta line from ``recalculate_adjustment``."""

    apartment_uuid: str
    payer_responsibility: str
    lease_payer_uuid: str | None
    unit_owner_uuid: str | None
    old_amount: Decimal
    new_amount: Decimal
    delta: Decimal
    transfer_kind: Literal["debit_expense", "credit_payment", "unchanged"]
    created_record_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class RecalculateAdjustmentResult:
    """Summary of adjustment deltas transferred from an issued/paid period to an open month."""

    building_uuid: str
    source_year: int
    source_month: int
    target_year: int
    target_month: int
    transferred_count: int
    lines: tuple[AdjustmentDeltaLine, ...]


@dataclass(frozen=True, slots=True)
class ManualAdjustmentResult:
    """Result of applying a manual +/- adjustment to one apartment/payer in an open month."""

    building_uuid: str
    apartment_uuid: str
    year: int
    month: int
    payer_responsibility: Literal["tenant", "owner"]
    amount: Decimal
    transfer_kind: Literal["debit_expense", "credit_payment"]
    created_record_uuid: str
    reason: str


@dataclass(frozen=True, slots=True)
class BuildingCalculationInputs:
    """Loaded building entities needed for statement calculation or delta recomputation."""

    effective_config: EffectiveConfig
    apartments: tuple[ApartmentRecord, ...]
    leases: tuple[LeaseRecord, ...]
    profiles: tuple[AllocationProfileRecord, ...]
    unit_owners: tuple[UnitOwnerRecord, ...]
    lease_payers: tuple[LeasePayerRecord, ...]
    bills: tuple[ExpenseBillRecord, ...]
    apt_uuid_by_id: dict[int, str]
    lease_uuid_by_id: dict[int, str]
    payer_uuid_by_id: dict[int, str]
    owner_uuid_by_id: dict[int, str]


def validate_period(year: int, month: int, *, label: str = "billing") -> tuple[date, date]:
    """Validate period bounds, translating ``EngineValidationError`` to HTTP 422."""
    try:
        return validate_period_bounds(year, month, label=label)
    except EngineValidationError as exc:
        raise CommonChargesValidationError(str(exc)) from exc


def effective_bill_date_for_period(year: int, month: int, *, ref_date: date) -> date:
    """Choose a valid date inside ``(year, month)`` (today if in the same month, else the 1st)."""
    if ref_date.year == year and ref_date.month == month:
        return ref_date
    return date(year, month, min(1, monthrange(year, month)[1]))


def parse_non_zero_money(value: Decimal | int | str | float, *, field_name: str = "amount") -> Decimal:
    """Parse a non-zero monetary amount (positive or negative) quantized to 2 decimals."""
    if isinstance(value, bool):
        raise CommonChargesValidationError(f"{field_name} must be numeric, not bool.")
    try:
        dec = to_decimal(value, field_name=field_name)
    except EngineValidationError as exc:
        raise CommonChargesValidationError(str(exc)) from exc
    quantized = quantize_money(dec, decimals=2)
    if quantized != dec:
        raise CommonChargesValidationError(f"{field_name} cannot have more than 2 decimal places.")
    if quantized == _ZERO_MONEY:
        raise CommonChargesValidationError(f"{field_name} must not be zero.")
    return quantized


def clean_required_reason(value: str | None, *, max_len: int = 500) -> str:
    """Validate a required adjustment reason string."""
    if not isinstance(value, str) or not value.strip():
        raise CommonChargesValidationError("reason must not be empty.")
    cleaned = value.strip()
    if len(cleaned) > max_len:
        raise CommonChargesValidationError(f"reason cannot exceed {max_len} characters.")
    return cleaned


def authorize_building_charges_write(
    *,
    actor: ActorContext,
    org: IamOrganizationRecord,
    user: IamUserRecord,
    role: str,
    building: BuildingRecord,
    iam_repo: IAMRepositoryPort,
    policy_engine: SiloPolicyEngine,
    now: datetime,
    ip_address: str | None,
) -> PolicyDecision:
    """Enforce ``BUILDING_SILO`` WRITE access for common-charge operations."""
    if role in _FORBIDDEN_CHARGES_WRITE_ROLES:
        raise SiloAccessDeniedError("Target not found.")
    decision = authorize_silo(
        actor=actor,
        org=org,
        user=user,
        normalized_role=role,
        silo=DataSilo.BUILDING_SILO,
        target=PolicyTarget(building_uuid=building.public_uuid),
        mode=AccessMode.WRITE,
        iam_repo=iam_repo,
        policy_engine=policy_engine,
        now=now,
        ip_address=ip_address,
    )
    if decision.effective_role.strip().lower() in _FORBIDDEN_CHARGES_WRITE_ROLES:
        raise SiloAccessDeniedError("Target not found.")
    return decision


def resolve_effective_config(building: BuildingRecord, user: IamUserRecord) -> EffectiveConfig:
    """Resolve CountryRegistry cascade config for a building and acting user."""
    building_overrides: dict[str, Any] = {
        "base_currency": building.base_currency,
        "billing_model": building.billing_model,
        "rent_period_type": building.rent_period_type,
        "includes_utilities": building.includes_utilities,
        **building.module_overrides,
    }
    user_locale = {
        "ui_language": user.ui_language,
        "reporting_currency": user.reporting_currency,
        "tax_residence_country": user.tax_residence_country,
        "locale_country_code": user.locale_country_code,
    }
    return CountryRegistry.resolve(
        building.country_code,
        building_overrides=building_overrides,
        user_locale=user_locale,
    )


def load_building_calculation_inputs(
    *,
    org_id: int,
    building: BuildingRecord,
    user: IamUserRecord,
    year: int,
    month: int,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
) -> BuildingCalculationInputs:
    """Load apartments, leases, profiles, owners, payers, and active monthly-sheet bills."""
    assert building.id is not None
    effective_config = resolve_effective_config(building, user)
    apartments = tuple(building_repo.list_apartments_for_building(building.id, organization_id=org_id, active_only=True))
    if not apartments:
        raise CommonChargesValidationError("Building has no active apartments.")

    leases_list: list[LeaseRecord] = []
    owners_list: list[UnitOwnerRecord] = []
    active_payers_list: list[LeasePayerRecord] = []
    all_payers_list: list[LeasePayerRecord] = []
    seen_lease_ids: set[int] = set()

    for apt in apartments:
        if apt.id is None:
            continue
        owners_list.extend(building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org_id, active_only=False))
        for lease in building_repo.list_leases_for_apartment(apt.id, organization_id=org_id):
            leases_list.append(lease)
            if lease.id is not None and lease.id not in seen_lease_ids:
                seen_lease_ids.add(lease.id)
                lease_all_payers = building_repo.list_lease_payers(lease.id, organization_id=org_id, active_only=False)
                all_payers_list.extend(lease_all_payers)
                if lease.is_active:
                    active_payers_list.extend(p for p in lease_all_payers if p.is_active)

    profiles = tuple(building_repo.list_allocation_profiles_for_building(building.id, organization_id=org_id))
    bills = tuple(
        b
        for b in ledger_repo.list_expense_bills(
            building.id,
            billing_year=year,
            billing_month=month,
            include_in_monthly_sheet=True,
            organization_id=org_id,
        )
        if b.verification_status != "rejected"
    )
    return BuildingCalculationInputs(
        effective_config=effective_config,
        apartments=apartments,
        leases=tuple(leases_list),
        profiles=profiles,
        unit_owners=tuple(owners_list),
        lease_payers=tuple(active_payers_list),
        bills=bills,
        apt_uuid_by_id={a.id: a.public_uuid for a in apartments if a.id is not None},
        lease_uuid_by_id={l.id: l.public_uuid for l in leases_list if l.id is not None},
        payer_uuid_by_id={p.id: p.public_uuid for p in all_payers_list if p.id is not None},
        owner_uuid_by_id={o.id: o.public_uuid for o in owners_list if o.id is not None},
    )


def build_assessment_views(
    *,
    assessments: list[CommonChargeAssessmentRecord] | tuple[CommonChargeAssessmentRecord, ...],
    apt_uuid_by_id: Mapping[int, str],
    lease_uuid_by_id: Mapping[int, str],
    payer_uuid_by_id: Mapping[int, str],
    owner_uuid_by_id: Mapping[int, str],
) -> tuple[CommonChargeAssessmentView, ...]:
    """Project assessment records into public-UUID views."""
    return tuple(
        CommonChargeAssessmentView(
            assessment=a,
            apartment_uuid=apt_uuid_by_id.get(a.apartment_id, ""),
            lease_uuid=lease_uuid_by_id.get(a.lease_id) if a.lease_id is not None else None,
            lease_payer_uuid=payer_uuid_by_id.get(a.lease_payer_id) if a.lease_payer_id is not None else None,
            unit_owner_uuid=owner_uuid_by_id.get(a.unit_owner_id) if a.unit_owner_id is not None else None,
        )
        for a in assessments
    )


def parse_uuid_or_404(raw_uuid: str) -> str:
    """Normalize UUID string or raise Zero Enumeration."""
    return normalize_uuid_or_404(raw_uuid)
