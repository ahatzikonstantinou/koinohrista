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
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseBillRecord,
)
from app.engines._billing_rules import validate_period_bounds
from app.engines._common import EngineValidationError, currency_minor_units, quantize_money, to_decimal
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyDecision, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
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
    """Result of calculating, issuing, or reissuing a building's monthly common-charge statement."""

    statement: CommonChargeStatementRecord
    building_uuid: str
    assessments: tuple[CommonChargeAssessmentView, ...]
    total_amount: Decimal
    total_tenant_charge: Decimal
    total_owner_charge: Decimal
    bill_count: int
    post_issue_correction_mode: Literal["reissue", "carryover_adjustment"] = "reissue"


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
    occupancy_periods: tuple[ApartmentOccupancyPeriodRecord, ...]
    profiles: tuple[AllocationProfileRecord, ...]
    unit_owners: tuple[UnitOwnerRecord, ...]
    bills: tuple[ExpenseBillRecord, ...]
    apt_uuid_by_id: dict[int, str]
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


def build_assessment_views(
    *,
    assessments: list[CommonChargeAssessmentRecord] | tuple[CommonChargeAssessmentRecord, ...],
    apt_uuid_by_id: Mapping[int, str],
    owner_uuid_by_id: Mapping[int, str],
    lease_uuid_by_id: Mapping[int, str] | None = None,
    payer_uuid_by_id: Mapping[int, str] | None = None,
) -> tuple[CommonChargeAssessmentView, ...]:
    """Project assessment records into public-UUID views."""
    lease_map = lease_uuid_by_id or {}
    payer_map = payer_uuid_by_id or {}
    return tuple(
        CommonChargeAssessmentView(
            assessment=a,
            apartment_uuid=apt_uuid_by_id.get(a.apartment_id, ""),
            lease_uuid=lease_map.get(a.lease_id) if a.lease_id is not None else None,
            lease_payer_uuid=payer_map.get(a.lease_payer_id) if a.lease_payer_id is not None else None,
            unit_owner_uuid=owner_uuid_by_id.get(a.unit_owner_id) if a.unit_owner_id is not None else None,
        )
        for a in assessments
    )


def build_statement_view(
    *,
    statement: CommonChargeStatementRecord,
    building: BuildingRecord,
    assessments: list[CommonChargeAssessmentRecord] | tuple[CommonChargeAssessmentRecord, ...],
    inputs: BuildingCalculationInputs,
    total_amount: Decimal | None = None,
    total_tenant_charge: Decimal | None = None,
    total_owner_charge: Decimal | None = None,
) -> StatementCalculationView:
    """Build a ``StatementCalculationView`` from persisted statement and assessments."""
    decimals = currency_minor_units(statement.currency)
    zero = quantize_money(_ZERO_MONEY, decimals=decimals)
    resolved_tenant = (
        total_tenant_charge
        if total_tenant_charge is not None
        else quantize_money(sum((a.amount_due for a in assessments if a.payer_responsibility == "tenant"), zero), decimals=decimals)
    )
    resolved_owner = (
        total_owner_charge
        if total_owner_charge is not None
        else quantize_money(sum((a.amount_due for a in assessments if a.payer_responsibility == "owner"), zero), decimals=decimals)
    )
    resolved_total = quantize_money(
        total_amount if total_amount is not None else statement.total_amount, decimals=decimals
    )
    mode: Literal["reissue", "carryover_adjustment"] = (
        "carryover_adjustment" if building.post_issue_correction_mode == "carryover_adjustment" else "reissue"
    )
    return StatementCalculationView(
        statement=statement,
        building_uuid=building.public_uuid,
        assessments=build_assessment_views(
            assessments=assessments,
            apt_uuid_by_id=inputs.apt_uuid_by_id,
            owner_uuid_by_id=inputs.owner_uuid_by_id,
        ),
        total_amount=resolved_total,
        total_tenant_charge=resolved_tenant,
        total_owner_charge=resolved_owner,
        bill_count=len(inputs.bills),
        post_issue_correction_mode=mode,
    )


def parse_uuid_or_404(raw_uuid: str) -> str:
    """Normalize UUID string or raise Zero Enumeration."""
    return normalize_uuid_or_404(raw_uuid)
