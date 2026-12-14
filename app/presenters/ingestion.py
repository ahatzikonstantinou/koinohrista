"""IngestionPresenter — Zero Dead UI Visibility, Silo Targets & AI OCR Quota Status.

Strict Zero Dead UI rules:
- ``can_upload=True`` for writable roles (``org_admin``, ``building_admin``, ``unit_owner``/``co_owner``
  with ``full_ownership``/``usufruct``, ``property_manager``, writable ``emergency_delegate``) even when
  ``ai_ocr_enabled=False`` (``DisabledOcrProvider``/``LocalOcrProvider``) for Tier 1 & offline archiving.
- **Only** ``ocr_quota`` is hidden (``None``) when ``ai_ocr_enabled=False``; exhausted quota stays non-blocking.
- ``tenant``, ``field_staff``, ``accountant``, ``agent``, ``bare_ownership`` & read-only grants hide everything.

Zero SQLAlchemy, zero FastAPI, and zero Starlette dependencies.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.building import AllocationProfileRecord, ApartmentRecord, BuildingRecord
from app.engines import EngineValidationError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.plugins.ocr import BaseOcrProvider, create_ocr_provider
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
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

OCR_QUOTA_WARNING_THRESHOLD: int = 3
_PENDING_COUNT_QUERY_LIMIT: int = 500

OcrQuotaState = Literal["ok", "warning", "exhausted"]
IngestionScopeType = Literal["building", "apartment"]

_FORBIDDEN_INGESTION_ROLES: frozenset[str] = frozenset(
    {"tenant", "co_tenant", "magic_link", "field_staff", "accountant", "agent"}
)
_OWNER_OR_PM_ROLES: frozenset[str] = frozenset({"unit_owner", "co_owner", "property_manager"})

__all__ = [
    "IngestionAllocationProfileOption",
    "IngestionApartmentOption",
    "IngestionContextViewModel",
    "IngestionPresenter",
    "IngestionScopeTargetOption",
    "IngestionScopeType",
    "OCR_QUOTA_WARNING_THRESHOLD",
    "OcrQuotaBadgeViewModel",
    "OcrQuotaState",
    "resolve_ocr_quota_state",
]


def _reject_bool_int(value: Any, *, field_name: str) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer, got bool.")
    return value


def _normalize_uuid_or_denied(raw_uuid: str) -> str:
    try:
        return str(uuid.UUID(raw_uuid.strip()))
    except (ValueError, AttributeError, TypeError) as exc:
        raise SiloAccessDeniedError("Target not found.") from exc


def resolve_ocr_quota_state(
    remaining: int,
    *,
    warning_threshold: int = OCR_QUOTA_WARNING_THRESHOLD,
) -> OcrQuotaState:
    """Classify remaining monthly AI OCR quota units into ``ok``, ``warning``, or ``exhausted``."""
    if isinstance(remaining, bool) or not isinstance(remaining, int):
        raise EngineValidationError("remaining quota count must be an integer.")
    if isinstance(warning_threshold, bool) or not isinstance(warning_threshold, int) or warning_threshold < 0:
        raise EngineValidationError("warning_threshold must be a non-negative integer.")
    if remaining <= 0:
        return "exhausted"
    if remaining <= warning_threshold:
        return "warning"
    return "ok"


class OcrQuotaBadgeViewModel(BaseModel):
    """Non-blocking monthly AI OCR quota badge snapshot (rendered only when ``ai_ocr_enabled=True``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    remaining: int = Field(..., ge=0)
    limit: int = Field(..., ge=0)
    used: int = Field(default=0, ge=0)
    state: OcrQuotaState
    year: int = Field(..., ge=1900, le=2200)
    month: int = Field(..., ge=1, le=12)
    scope_type: IngestionScopeType
    scope_uuid: str = Field(..., min_length=1, max_length=64)

    @field_validator("remaining", "limit", "used", "year", "month", mode="before")
    @classmethod
    def _validate_ints(cls, value: Any, info: Any) -> Any:
        return _reject_bool_int(value, field_name=info.field_name)


class IngestionScopeTargetOption(BaseModel):
    """Authorized upload scope target (building or apartment ``public_uuid``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope_type: IngestionScopeType
    scope_uuid: str = Field(..., min_length=1, max_length=64)
    label: str = Field(..., min_length=1, max_length=200)


class IngestionApartmentOption(BaseModel):
    """Silo-authorized apartment option for ``1-to-N Split`` line assignment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=200)
    floor: str | None = None


class IngestionAllocationProfileOption(BaseModel):
    """Building allocation profile option for ``BUILDING_SILO`` confirmation & ``1-to-N Split``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allocation_profile_uuid: str = Field(..., min_length=1, max_length=64)
    name: str = Field(..., min_length=1, max_length=200)
    code: str = Field(..., min_length=1, max_length=64)
    allocation_method: str = Field(..., min_length=1, max_length=64)
    is_default: bool = False


class IngestionContextViewModel(BaseModel):
    """Zero-Dead-UI Bill Ingestion context, AI OCR quota badge, and Silo split options."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    building_uuid: str
    building_name: str
    country_code: str = "GR"
    base_currency: str = "EUR"
    active_role: str
    effective_role: str
    year: int = Field(..., ge=1900, le=2200)
    month: int = Field(..., ge=1, le=12)
    can_upload: bool
    ai_ocr_enabled: bool
    ocr_quota: OcrQuotaBadgeViewModel | None = None
    pending_count: int = Field(default=0, ge=0)
    default_scope_type: IngestionScopeType | None = None
    default_scope_uuid: str | None = None
    upload_targets: tuple[IngestionScopeTargetOption, ...] = ()
    split_apartments: tuple[IngestionApartmentOption, ...] = ()
    allocation_profiles: tuple[IngestionAllocationProfileOption, ...] = ()

    @field_validator("year", "month", "pending_count", mode="before")
    @classmethod
    def _validate_ints(cls, value: Any, info: Any) -> Any:
        return _reject_bool_int(value, field_name=info.field_name)

    @field_validator("can_upload", "ai_ocr_enabled", mode="before")
    @classmethod
    def _validate_strict_bool(cls, value: Any, info: Any) -> bool:
        if not isinstance(value, bool):
            raise ValueError(f"{info.field_name} must be an explicit bool.")
        return value

    @model_validator(mode="after")
    def _enforce_zero_dead_ui_invariants(self) -> IngestionContextViewModel:
        if not self.can_upload:
            if self.ai_ocr_enabled or self.ocr_quota is not None or self.pending_count != 0:
                raise ValueError("AI OCR, quota, and pending_count must be hidden when can_upload is False.")
            if self.default_scope_type is not None or self.default_scope_uuid is not None:
                raise ValueError("default_scope must be None when can_upload is False.")
            if self.upload_targets or self.split_apartments or self.allocation_profiles:
                raise ValueError("Target collections must be empty when can_upload is False.")
        elif not self.ai_ocr_enabled and self.ocr_quota is not None:
            raise ValueError("ocr_quota must be None when ai_ocr_enabled is False (Zero Dead UI).")
        elif self.ai_ocr_enabled and self.ocr_quota is None:
            raise ValueError("ocr_quota is required when can_upload and ai_ocr_enabled are True.")
        return self


_WritablePlan = tuple[
    IngestionScopeType,
    int,
    str,
    tuple[IngestionScopeTargetOption, ...],
    tuple[IngestionApartmentOption, ...],
    tuple[IngestionAllocationProfileOption, ...],
    int,
]


class IngestionPresenter:
    """Pure hexagonal presenter assembling Zero-Dead-UI Bill Ingestion context & quota state."""

    def __init__(
        self,
        iam_repo: IAMRepositoryPort,
        building_repo: BuildingRepositoryPort,
        ingestion_repo: IngestionRepositoryPort,
        policy_engine: SiloPolicyEngine,
        ocr_provider: BaseOcrProvider | None = None,
    ) -> None:
        self._iam_repo = iam_repo
        self._building_repo = building_repo
        self._ingestion_repo = ingestion_repo
        self._policy_engine = policy_engine
        self._ocr_provider: BaseOcrProvider = (
            ocr_provider if ocr_provider is not None else create_ocr_provider()
        )

    def present(
        self,
        actor: ActorContext,
        *,
        building_uuid: str | None = None,
        apartment_uuid: str | None = None,
        year: int | None = None,
        month: int | None = None,
        ai_ocr_enabled: bool | None = None,
        as_of: datetime | None = None,
    ) -> IngestionContextViewModel:
        """Resolve Silo-safe ``IngestionContextViewModel`` enforcing Zero Dead UI & 404 Zero Enumeration."""
        if ai_ocr_enabled is not None and not isinstance(ai_ocr_enabled, bool):
            raise EngineValidationError("ai_ocr_enabled must be a boolean or None.")

        now = normalize_utc_datetime(as_of)
        target_year, target_month, _, _ = resolve_period_bounds(
            year=year, month=month, reference_date=now.date()
        )
        org, user = resolve_org_and_user(iam_repo=self._iam_repo, actor=actor)
        assert org.id is not None

        building, target_apt = self._resolve_target_entities(
            org_id=org.id, building_uuid=building_uuid, apartment_uuid=apartment_uuid
        )
        assert building.id is not None

        scope = resolve_building_silo_scope(
            actor=actor, org_id=org.id, user=user, building=building,
            iam_repo=self._iam_repo, building_repo=self._building_repo,
            policy_engine=self._policy_engine, as_of=now,
        )
        if target_apt is not None and target_apt.id not in scope.visible_apartment_ids:
            raise SiloAccessDeniedError("Target not found.")

        _, user_locale_input = resolve_user_locale_inputs(actor=actor, user=user)
        effective_config = resolve_building_effective_config(
            building=building, user_locale_input=user_locale_input
        )
        base_fields = {
            "organization_uuid": org.public_uuid,
            "building_uuid": building.public_uuid,
            "building_name": building.name,
            "country_code": effective_config.country_code,
            "base_currency": effective_config.base_currency,
            "active_role": actor.active_role,
            "effective_role": scope.effective_role,
            "year": target_year,
            "month": target_month,
        }

        plan = self._resolve_writable_plan(
            actor=actor, org_id=org.id, building=building, target_apt=target_apt, scope=scope
        )
        if plan is None:
            return IngestionContextViewModel(
                **base_fields, can_upload=False, ai_ocr_enabled=False, ocr_quota=None, pending_count=0
            )

        scope_type, scope_id, scope_uuid, targets, split_apts, profiles, pending_count = plan
        provider_ai_enabled = (
            bool(self._ocr_provider.ai_ocr_enabled) if ai_ocr_enabled is None else ai_ocr_enabled
        )
        quota_vm: OcrQuotaBadgeViewModel | None = None
        if provider_ai_enabled:
            q = self._ingestion_repo.get_monthly_quota(
                org.id, scope_type, scope_id, target_year, target_month
            )
            quota_vm = OcrQuotaBadgeViewModel(
                remaining=q.remaining_count, limit=q.limit_count, used=q.used_count,
                state=resolve_ocr_quota_state(q.remaining_count),
                year=target_year, month=target_month, scope_type=scope_type, scope_uuid=scope_uuid,
            )

        return IngestionContextViewModel(
            **base_fields, can_upload=True, ai_ocr_enabled=provider_ai_enabled,
            ocr_quota=quota_vm, pending_count=pending_count,
            default_scope_type=scope_type, default_scope_uuid=scope_uuid,
            upload_targets=targets, split_apartments=split_apts, allocation_profiles=profiles,
        )

    def _resolve_target_entities(
        self, *, org_id: int, building_uuid: str | None, apartment_uuid: str | None
    ) -> tuple[BuildingRecord, ApartmentRecord | None]:
        clean_bld = building_uuid.strip() if isinstance(building_uuid, str) and building_uuid.strip() else None
        clean_apt = apartment_uuid.strip() if isinstance(apartment_uuid, str) and apartment_uuid.strip() else None
        if clean_bld is None and clean_apt is None:
            raise EngineValidationError("Either building_uuid or apartment_uuid is required.")

        if clean_apt is not None:
            apt = self._building_repo.get_apartment_by_uuid(_normalize_uuid_or_denied(clean_apt), organization_id=org_id)
            if apt is None or apt.id is None or not apt.is_active:
                raise SiloAccessDeniedError("Target not found.")
            building = self._building_repo.get_building_by_id(apt.building_id, organization_id=org_id)
            if building is None or building.id is None or not building.is_active:
                raise SiloAccessDeniedError("Target not found.")
            if clean_bld is not None and _normalize_uuid_or_denied(clean_bld) != building.public_uuid:
                raise SiloAccessDeniedError("Target not found.")
            return building, apt

        assert clean_bld is not None
        return resolve_building_in_org(building_repo=self._building_repo, org_id=org_id, building_uuid=clean_bld), None

    def _resolve_writable_plan(
        self,
        *,
        actor: ActorContext,
        org_id: int,
        building: BuildingRecord,
        target_apt: ApartmentRecord | None,
        scope: BuildingSiloScope,
    ) -> _WritablePlan | None:
        if actor.is_magic_link or scope.is_read_only:
            return None
        active_norm = actor.active_role.strip().lower()
        eff_norm = scope.effective_role.strip().lower()
        if active_norm in _FORBIDDEN_INGESTION_ROLES or eff_norm in _FORBIDDEN_INGESTION_ROLES:
            return None
        assert building.id is not None

        if eff_norm == "org_admin":
            if target_apt is not None:
                return self._single_apt_plan(org_id=org_id, apt=target_apt)
            all_apts = scope.visible_apartments
            targets = (
                IngestionScopeTargetOption(scope_type="building", scope_uuid=building.public_uuid, label=building.name),
                *(IngestionScopeTargetOption(scope_type="apartment", scope_uuid=a.public_uuid, label=a.name) for a in all_apts),
            )
            return (
                "building", building.id, building.public_uuid, targets,
                self._to_apartment_options(all_apts),
                self._load_profile_options(building.id, org_id=org_id),
                self._count_pending_single(org_id=org_id, scope_type="building", scope_id=building.id),
            )

        if eff_norm == "building_admin":
            if target_apt is not None:
                return None  # Building_Admin is isolated from individual owners' OWNERSHIP_SILO
            targets = (IngestionScopeTargetOption(scope_type="building", scope_uuid=building.public_uuid, label=building.name),)
            return (
                "building", building.id, building.public_uuid, targets,
                self._to_apartment_options(scope.visible_apartments),
                self._load_profile_options(building.id, org_id=org_id),
                self._count_pending_single(org_id=org_id, scope_type="building", scope_id=building.id),
            )

        if eff_norm in _OWNER_OR_PM_ROLES and "OWNERSHIP_SILO" in scope.allowed_silos:
            writable_apts = tuple(a for a in scope.visible_apartments if a.id is not None and a.id in scope.writable_apartment_ids)
            if not writable_apts:
                return None
            if target_apt is not None:
                if target_apt.id is None or target_apt.id not in scope.writable_apartment_ids:
                    return None
                return self._single_apt_plan(org_id=org_id, apt=target_apt)
            primary = writable_apts[0]
            assert primary.id is not None
            targets = tuple(IngestionScopeTargetOption(scope_type="apartment", scope_uuid=a.public_uuid, label=a.name) for a in writable_apts)
            writable_ids = frozenset(a.id for a in writable_apts if a.id is not None)
            return (
                "apartment", primary.id, primary.public_uuid, targets,
                self._to_apartment_options(writable_apts), (),
                self._count_pending_apartments(org_id=org_id, apartment_ids=writable_ids),
            )

        return None

    def _single_apt_plan(self, *, org_id: int, apt: ApartmentRecord) -> _WritablePlan:
        assert apt.id is not None
        return (
            "apartment", apt.id, apt.public_uuid,
            (IngestionScopeTargetOption(scope_type="apartment", scope_uuid=apt.public_uuid, label=apt.name),),
            (IngestionApartmentOption(apartment_uuid=apt.public_uuid, name=apt.name, floor=apt.floor),),
            (),
            self._count_pending_single(org_id=org_id, scope_type="apartment", scope_id=apt.id),
        )

    @staticmethod
    def _to_apartment_options(apartments: tuple[ApartmentRecord, ...]) -> tuple[IngestionApartmentOption, ...]:
        return tuple(IngestionApartmentOption(apartment_uuid=a.public_uuid, name=a.name, floor=a.floor) for a in apartments)

    def _load_profile_options(self, building_id: int, *, org_id: int) -> tuple[IngestionAllocationProfileOption, ...]:
        profiles: list[AllocationProfileRecord] = self._building_repo.list_allocation_profiles_for_building(
            building_id, organization_id=org_id
        )
        return tuple(
            IngestionAllocationProfileOption(
                allocation_profile_uuid=p.public_uuid,
                name=p.name,
                code=p.code,
                allocation_method=p.allocation_method,
                is_default=p.is_default,
            )
            for p in profiles
        )

    def _count_pending_single(self, *, org_id: int, scope_type: IngestionScopeType, scope_id: int) -> int:
        return len(
            self._ingestion_repo.list_ingestion_jobs(
                org_id, scope_type=scope_type, scope_id=scope_id, status="pending_review", limit=_PENDING_COUNT_QUERY_LIMIT
            )
        )

    def _count_pending_apartments(self, *, org_id: int, apartment_ids: frozenset[int]) -> int:
        if len(apartment_ids) == 1:
            return self._count_pending_single(org_id=org_id, scope_type="apartment", scope_id=next(iter(apartment_ids)))
        jobs = self._ingestion_repo.list_ingestion_jobs(
            org_id, scope_type="apartment", status="pending_review", limit=_PENDING_COUNT_QUERY_LIMIT
        )
        return sum(1 for j in jobs if j.scope_id in apartment_ids)
