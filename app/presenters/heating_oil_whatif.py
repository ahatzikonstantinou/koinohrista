"""HeatingOilWhatIfPresenter — Bidirectional Heating Oil Calculator & Live What-If Allocation.

Calls ``app/engines/inventory_settlement_engine.py`` for bidirectional calculation
(``liters``, ``unit_price``, ``total_cost``) and live per-apartment allocation preview
without persisting anything to the database, enforcing ``BUILDING_SILO`` RBAC,
Zero Enumeration (``SiloAccessDeniedError``), and the ``has_oil_tank`` guard
(``ModuleDisabledError`` / HTTP 400).

Zero SQLAlchemy, zero FastAPI, and zero Starlette dependencies.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.building import AllocationProfileRecord, ApartmentRecord, LeaseRecord
from app.engines import (
    calculate_oil_purchase_fields,
    preview_oil_purchase_allocation,
    quantize_money,
    require_oil_tank_enabled,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters._helpers import (
    BuildingSiloScope,
    normalize_utc_datetime,
    resolve_building_effective_config,
    resolve_building_in_org,
    resolve_building_silo_scope,
    resolve_org_and_user,
    resolve_period_bounds,
    resolve_user_locale_inputs,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

_ZERO = Decimal("0.00")
_NON_FINANCIAL_ROLES: frozenset[str] = frozenset({"field_staff", "agent"})

ComputedOilField = Literal["liters", "unit_price", "total_cost", "none"]

__all__ = [
    "ComputedOilField",
    "HeatingOilWhatIfPresenter",
    "OilWhatIfApartmentShare",
    "OilWhatIfRequest",
    "OilWhatIfViewModel",
]


def _validate_optional_decimal(value: Any, *, field_name: str) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be numeric, got bool")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, float, str)):
        raw = value.strip() if isinstance(value, str) else value
        if raw == "":
            return None
        try:
            dec = Decimal(str(raw))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid decimal value for {field_name}: {value!r}") from exc
    else:
        raise ValueError(f"Unsupported type for {field_name}: {type(value).__name__}")
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite")
    return dec


class OilWhatIfRequest(BaseModel):
    """Input payload for bidirectional oil calculation & live What-If preview."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    year: int | None = Field(default=None, ge=1900, le=2200)
    month: int | None = Field(default=None, ge=1, le=12)
    liters: Decimal | None = None
    unit_price: Decimal | None = None
    total_cost: Decimal | None = None
    allocation_profile_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    closed_unit_owner_pct: Decimal | None = None
    manual_share_overrides: dict[str, Decimal] | None = None

    @field_validator("building_uuid")
    @classmethod
    def _clean_building_uuid(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("building_uuid must not be empty.")
        return cleaned

    @field_validator("allocation_profile_uuid")
    @classmethod
    def _clean_profile_uuid(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @field_validator("liters", "unit_price", "total_cost", "closed_unit_owner_pct", mode="before")
    @classmethod
    def _clean_numeric(cls, value: Any, info: Any) -> Decimal | None:
        return _validate_optional_decimal(value, field_name=info.field_name)

    @field_validator("manual_share_overrides", mode="before")
    @classmethod
    def _clean_manual_overrides(cls, value: Any) -> dict[str, Decimal] | None:
        if value is None:
            return None
        if not isinstance(value, dict):
            raise ValueError("manual_share_overrides must be a mapping of apartment_uuid -> weight")
        cleaned: dict[str, Decimal] = {}
        for k, v in value.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError("manual_share_overrides keys must be non-empty apartment UUIDs")
            dec = _validate_optional_decimal(v, field_name=f"manual_share_overrides[{k}]")
            if dec is None:
                raise ValueError(f"manual_share_overrides[{k}] must not be null")
            cleaned[k.strip()] = dec
        return cleaned


class OilWhatIfApartmentShare(BaseModel):
    """Per-apartment live What-If allocation line (strictly Silo-filtered)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    apartment_name: str
    floor: str | None = None
    occupancy_status: Literal["Α", "Κ"]
    is_occupied: bool
    nominal_weight: Decimal
    adjusted_weight: Decimal
    effective_share_pct: Decimal
    total_charge: Decimal
    tenant_charge: Decimal
    owner_charge: Decimal
    payer_responsibility: Literal["tenant", "owner"]


class OilWhatIfViewModel(BaseModel):
    """Side-effect-free bidirectional calculation and per-unit What-If preview."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    building_name: str
    active_role: str
    effective_role: str
    year: int
    month: int
    country_code: str = "GR"
    currency: str = "EUR"
    measurement_system: str = "metric"
    has_oil_tank: Literal[True] = True
    is_what_if: Literal[True] = True
    is_read_only: bool = True
    liters: Decimal
    unit_price: Decimal
    total_cost: Decimal
    computed_field: ComputedOilField
    allocation_method: str = "per_mill"
    closed_unit_owner_pct: Decimal = Decimal("30.00")
    closed_unit_rule_applied: bool = False
    used_manual_overrides: bool = False
    total_allocated: Decimal = _ZERO
    total_tenant_charge: Decimal = _ZERO
    total_owner_charge: Decimal = _ZERO
    visible_apartments_count: int = 0
    total_apartments_count: int = 0
    shares: tuple[OilWhatIfApartmentShare, ...] = ()
    guide_id: str = "heating-oil-whatif-preview"


class HeatingOilWhatIfPresenter:
    """Pure hexagonal presenter for bidirectional oil calculation & live What-If previews."""

    def __init__(
        self,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        policy_engine: SiloPolicyEngine,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._policy_engine = policy_engine

    def preview(
        self,
        actor: ActorContext,
        request: OilWhatIfRequest,
        *,
        as_of: datetime | None = None,
    ) -> OilWhatIfViewModel:
        """Compute bidirectional purchase values and live per-apartment oil allocation."""
        now = normalize_utc_datetime(as_of)
        ref_date = now.date()
        target_year, target_month, _, _ = resolve_period_bounds(
            year=request.year, month=request.month, reference_date=ref_date
        )

        org, user = resolve_org_and_user(iam_repo=self._iam_repo, actor=actor)
        assert org.id is not None
        building = resolve_building_in_org(
            building_repo=self._building_repo,
            org_id=org.id,
            building_uuid=request.building_uuid,
        )
        assert building.id is not None

        scope = resolve_building_silo_scope(
            actor=actor,
            org_id=org.id,
            user=user,
            building=building,
            iam_repo=self._iam_repo,
            building_repo=self._building_repo,
            policy_engine=self._policy_engine,
            as_of=now,
        )
        if (
            "BUILDING_SILO" not in scope.allowed_silos
            or scope.effective_role in _NON_FINANCIAL_ROLES
        ):
            raise SiloAccessDeniedError("Target not found.")

        _, user_locale_input = resolve_user_locale_inputs(actor=actor, user=user)
        effective_config = resolve_building_effective_config(
            building=building, user_locale_input=user_locale_input
        )
        require_oil_tank_enabled(config=effective_config, building=building)

        all_apts = [
            apt
            for apt in self._building_repo.list_apartments_for_building(
                building.id, organization_id=org.id, active_only=True
            )
            if apt.id is not None
        ]
        all_leases: list[LeaseRecord] = []
        for apt in all_apts:
            assert apt.id is not None
            all_leases.extend(
                self._building_repo.list_leases_for_apartment(apt.id, organization_id=org.id)
            )

        mapped_overrides = self._resolve_manual_overrides(
            overrides=request.manual_share_overrides,
            scope=scope,
            all_apts=all_apts,
        )
        selected_profile = self._resolve_heating_profile(
            building_id=building.id,
            org_id=org.id,
            requested_profile_uuid=request.allocation_profile_uuid,
        )

        is_read_only = not scope.building_silo_write
        if not all_apts:
            calc = calculate_oil_purchase_fields(
                liters=request.liters,
                price_per_liter=request.unit_price,
                total_cost=request.total_cost,
            )
            computed_field: ComputedOilField = (
                "unit_price" if calc.computed_field == "price_per_liter" else calc.computed_field
            )
            eff_closed_pct = quantize_money(
                request.closed_unit_owner_pct
                if request.closed_unit_owner_pct is not None
                else effective_config.closed_unit_owner_pct,
                decimals=2,
            )
            return OilWhatIfViewModel(
                organization_uuid=org.public_uuid,
                building_uuid=building.public_uuid,
                building_name=building.name,
                active_role=actor.active_role,
                effective_role=scope.effective_role,
                year=target_year,
                month=target_month,
                country_code=effective_config.country_code,
                currency=effective_config.base_currency,
                measurement_system=effective_config.measurement_system,
                is_read_only=is_read_only,
                liters=calc.liters,
                unit_price=calc.price_per_liter,
                total_cost=calc.total_cost,
                computed_field=computed_field,
                allocation_method=selected_profile.allocation_method if selected_profile else "per_mill",
                closed_unit_owner_pct=eff_closed_pct,
                closed_unit_rule_applied=False,
                used_manual_overrides=mapped_overrides is not None,
                total_allocated=_ZERO,
                total_tenant_charge=_ZERO,
                total_owner_charge=_ZERO,
                visible_apartments_count=0,
                total_apartments_count=0,
                shares=(),
            )

        preview_res = preview_oil_purchase_allocation(
            all_apts,
            all_leases,
            year=target_year,
            month=target_month,
            liters=request.liters,
            price_per_liter=request.unit_price,
            total_cost=request.total_cost,
            profile=selected_profile,
            building=building,
            config=effective_config,
            closed_unit_owner_pct=request.closed_unit_owner_pct,
            manual_share_overrides=mapped_overrides,
        )

        apt_by_id = {apt.id: apt for apt in all_apts if apt.id is not None}
        shares: list[OilWhatIfApartmentShare] = []
        for line in preview_res.allocation.lines:
            if line.apartment_id not in scope.visible_apartment_ids:
                continue
            apt = apt_by_id.get(line.apartment_id)
            if apt is None:
                continue
            is_occupied = line.status == "Α"
            shares.append(
                OilWhatIfApartmentShare(
                    apartment_uuid=apt.public_uuid,
                    apartment_name=apt.name,
                    floor=apt.floor,
                    occupancy_status="Α" if is_occupied else "Κ",
                    is_occupied=is_occupied,
                    nominal_weight=line.nominal_weight,
                    adjusted_weight=line.adjusted_weight,
                    effective_share_pct=line.effective_share_pct,
                    total_charge=line.total_charge,
                    tenant_charge=line.tenant_charge,
                    owner_charge=line.owner_charge,
                    payer_responsibility="tenant" if is_occupied else "owner",
                )
            )

        calc = preview_res.calculation
        computed_field = (
            "unit_price" if calc.computed_field == "price_per_liter" else calc.computed_field
        )
        alloc = preview_res.allocation
        return OilWhatIfViewModel(
            organization_uuid=org.public_uuid,
            building_uuid=building.public_uuid,
            building_name=building.name,
            active_role=actor.active_role,
            effective_role=scope.effective_role,
            year=target_year,
            month=target_month,
            country_code=effective_config.country_code,
            currency=effective_config.base_currency,
            measurement_system=effective_config.measurement_system,
            is_read_only=is_read_only,
            liters=calc.liters,
            unit_price=calc.price_per_liter,
            total_cost=calc.total_cost,
            computed_field=computed_field,
            allocation_method=alloc.allocation_method,
            closed_unit_owner_pct=alloc.closed_unit_owner_pct,
            closed_unit_rule_applied=alloc.closed_unit_rule_applied,
            used_manual_overrides=preview_res.used_manual_overrides,
            total_allocated=alloc.total_allocated,
            total_tenant_charge=alloc.total_tenant_charge,
            total_owner_charge=alloc.total_owner_charge,
            visible_apartments_count=len(shares),
            total_apartments_count=len(all_apts),
            shares=tuple(shares),
        )

    def _resolve_heating_profile(
        self,
        *,
        building_id: int,
        org_id: int,
        requested_profile_uuid: str | None,
    ) -> AllocationProfileRecord | None:
        profiles = self._building_repo.list_allocation_profiles_for_building(
            building_id, organization_id=org_id
        )
        if requested_profile_uuid is not None:
            try:
                norm_prof_uuid = str(uuid.UUID(requested_profile_uuid.strip()))
            except (ValueError, AttributeError, TypeError) as exc:
                raise SiloAccessDeniedError("Target not found.") from exc
            matched = next((p for p in profiles if p.public_uuid == norm_prof_uuid), None)
            if matched is None:
                raise SiloAccessDeniedError("Target not found.")
            return matched

        heating_profiles = [
            p for p in profiles if p.code.strip().lower() in ("heating", "oil")
        ]
        if not heating_profiles:
            return None
        return next((p for p in heating_profiles if p.is_default), heating_profiles[0])

    @staticmethod
    def _resolve_manual_overrides(
        *,
        overrides: dict[str, Decimal] | None,
        scope: BuildingSiloScope,
        all_apts: list[ApartmentRecord],
    ) -> dict[int, Decimal] | None:
        if overrides is None:
            return None
        apt_by_uuid = {
            apt.public_uuid: apt
            for apt in all_apts
            if apt.id is not None and apt.id in scope.visible_apartment_ids
        }
        mapped: dict[int, Decimal] = {}
        for raw_uuid, weight in overrides.items():
            try:
                norm_uuid = str(uuid.UUID(raw_uuid.strip()))
            except (ValueError, AttributeError, TypeError) as exc:
                raise SiloAccessDeniedError("Target not found.") from exc
            apt = apt_by_uuid.get(norm_uuid)
            if apt is None or apt.id is None:
                raise SiloAccessDeniedError("Target not found.")
            mapped[apt.id] = weight
        return mapped
