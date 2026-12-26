"""Pydantic schemas, Silo authorization, and UUID mappers for FastAPI v2 Bill Ingestion."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.building import ApartmentRecord, BuildingRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.domain.ingestion import BillIngestionJobRecord, OcrQuotaStatus
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyDecision, PolicyTarget, SiloPolicyEngine
from app.ingestion import ConfirmBillLine, ConfirmIngestionResult, DiscardIngestionResult
from app.presenters._helpers import normalize_utc_datetime, resolve_org_and_user
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

_FORBIDDEN_INGESTION_ROLES: frozenset[str] = frozenset(
    {"tenant", "co_tenant", "magic_link", "field_staff", "accountant", "agent"}
)


def normalize_uuid_or_404(raw_uuid: str | None) -> str:
    """Validate and canonicalize a public UUID string, raising 404 Zero Enumeration on mismatch."""
    if not isinstance(raw_uuid, str) or not raw_uuid.strip():
        raise SiloAccessDeniedError("Target not found.")
    try:
        return str(uuid.UUID(raw_uuid.strip()))
    except (ValueError, AttributeError, TypeError) as exc:
        raise SiloAccessDeniedError("Target not found.") from exc


def _reject_bool_numeric(value: Any, *, field_name: str) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be numeric, not bool.")
    return value


class OcrQuotaOut(BaseModel):
    """Monthly AI OCR quota snapshot for a building or apartment scope."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    used_count: int
    limit_count: int
    remaining_count: int
    is_exhausted: bool
    year: int | None = None
    month: int | None = None
    ai_ocr_enabled: bool | None = None


from app.schemas.ingestion import IngestionJobOut, IngestionWarningOut


class IngestionUploadResponse(BaseModel):
    """Response returned by ``POST /api/v2/ingestion/upload``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job: IngestionJobOut
    quota_status: OcrQuotaOut
    cleaned_expired_count: int = 0


class PendingIngestionListResponse(BaseModel):
    """Response returned by ``GET /api/v2/ingestion/pending``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    items: list[IngestionJobOut] = Field(default_factory=list)
    total_count: int = 0


class ConfirmBillLineIn(BaseModel):
    """Single expense bill line submitted when confirming or 1-to-N splitting an ingestion job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    title: str = Field(..., min_length=1, max_length=200)
    amount_base: Decimal | int | str | float
    billing_year: int = Field(..., ge=1900, le=2200)
    billing_month: int = Field(..., ge=1, le=12)
    payer_responsibility: Literal["tenant", "owner", "shared"] = "tenant"
    collection_mode: Literal["common_charges", "standalone"] | None = None
    silo: Literal["building", "ownership"] | None = None
    beneficiary_type: Literal["building", "unit_owner"] = "building"
    beneficiary_unit_owner_uuid: str | None = Field(default=None, max_length=64)
    apartment_uuid: str | None = Field(default=None, max_length=64)
    allocation_profile_uuid: str | None = Field(default=None, max_length=64)
    bill_date: date | None = None
    due_date: date | None = None
    reminder_start_date: date | None = None
    provider_name: str | None = Field(default=None, max_length=200)
    provider_paid_date: date | None = None
    contract_number: str | None = Field(default=None, max_length=64)
    payment_reference_code: str | None = Field(default=None, max_length=64)
    currency_original: str | None = Field(default=None, max_length=3)
    amount_original: Decimal | int | str | float | None = None
    exchange_rate_to_base: Decimal | int | str | float = Decimal("1.0000")
    base_currency: str | None = Field(default=None, max_length=3)
    notes: str | None = Field(default=None, max_length=2000)

    @field_validator("amount_base", "amount_original", "exchange_rate_to_base", mode="before")
    @classmethod
    def _reject_bools(cls, value: Any, info: Any) -> Any:
        if value is None:
            return None
        return _reject_bool_numeric(value, field_name=info.field_name)


class ConfirmIngestionRequest(BaseModel):
    """Request payload for ``POST /api/v2/ingestion/{job_id}/confirm``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    total_amount: Decimal | int | str | float | None = None
    lines: list[ConfirmBillLineIn] = Field(..., min_length=1, max_length=100)

    @field_validator("total_amount", mode="before")
    @classmethod
    def _reject_bool_total(cls, value: Any) -> Any:
        if value is None:
            return None
        return _reject_bool_numeric(value, field_name="total_amount")


class ConfirmedExpenseBillOut(BaseModel):
    """Public UUID-only summary of a draft ``ExpenseBill`` created by confirming an ingestion job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    expense_bill_uuid: str
    building_uuid: str
    apartment_uuid: str | None = None
    allocation_profile_uuid: str | None = None
    title: str
    payer_responsibility: str
    collection_mode: str
    status: str
    silo: str
    beneficiary_type: str
    beneficiary_unit_owner_uuid: str | None = None
    billing_year: int
    billing_month: int
    amount_base: Decimal
    base_currency: str
    payment_reference_code: str | None = None
    contract_number: str | None = None
    ingestion_source: str
    verification_status: str


class ConfirmIngestionResponse(BaseModel):
    """Response returned by ``POST /api/v2/ingestion/{job_id}/confirm``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job: IngestionJobOut
    created_bills: list[ConfirmedExpenseBillOut]
    total_amount: Decimal
    is_split: bool
    has_receipt_document: bool


class DiscardIngestionRequest(BaseModel):
    """Optional request payload for ``POST /api/v2/ingestion/{job_id}/discard``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str | None = Field(default=None, max_length=500)


class DiscardIngestionResponse(BaseModel):
    """Response returned by ``POST /api/v2/ingestion/{job_id}/discard``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job: IngestionJobOut
    file_deleted: bool


@dataclass(frozen=True, slots=True)
class AuthorizedIngestionContext:
    """Resolved organization, actor IDs, Silo target, and Break-Glass metadata."""

    org: IamOrganizationRecord
    user: IamUserRecord | None
    decision: PolicyDecision
    actor_user_id: int | None
    scope_type: Literal["building", "apartment"] | None = None
    scope_id: int | None = None
    scope_uuid: str | None = None
    country_code: str = "GR"


def resolve_upload_target_params(
    *,
    scope_type: Literal["building", "apartment"] | None,
    scope_uuid: str | None,
    building_uuid: str | None,
    apartment_uuid: str | None,
) -> tuple[Literal["building", "apartment"], str]:
    """Validate and resolve the target ``(scope_type, scope_uuid)`` from upload inputs."""
    clean_scope_uuid = scope_uuid.strip() if isinstance(scope_uuid, str) and scope_uuid.strip() else None
    clean_bld_uuid = building_uuid.strip() if isinstance(building_uuid, str) and building_uuid.strip() else None
    clean_apt_uuid = apartment_uuid.strip() if isinstance(apartment_uuid, str) and apartment_uuid.strip() else None

    if scope_type == "building":
        if clean_apt_uuid is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="apartment_uuid cannot be used when scope_type='building'.",
            )
        if clean_scope_uuid and clean_bld_uuid and clean_scope_uuid != clean_bld_uuid:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="scope_uuid and building_uuid do not match.",
            )
        target_uuid = clean_scope_uuid or clean_bld_uuid
        if not target_uuid:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="building_uuid or scope_uuid is required when scope_type='building'.",
            )
        return "building", target_uuid

    if scope_type == "apartment":
        if clean_bld_uuid is not None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="building_uuid cannot be used when scope_type='apartment'.",
            )
        if clean_scope_uuid and clean_apt_uuid and clean_scope_uuid != clean_apt_uuid:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="scope_uuid and apartment_uuid do not match.",
            )
        target_uuid = clean_scope_uuid or clean_apt_uuid
        if not target_uuid:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="apartment_uuid or scope_uuid is required when scope_type='apartment'.",
            )
        return "apartment", target_uuid

    if clean_scope_uuid is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="scope_type ('building' or 'apartment') is required with scope_uuid.",
        )
    if clean_bld_uuid and clean_apt_uuid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Specify either building_uuid or apartment_uuid, not both.",
        )
    if clean_bld_uuid:
        return "building", clean_bld_uuid
    if clean_apt_uuid:
        return "apartment", clean_apt_uuid
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        detail="Target scope is required (building_uuid, apartment_uuid, or scope_type + scope_uuid).",
    )


def _require_allowed_actor(
    *,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
) -> tuple[IamOrganizationRecord, IamUserRecord | None, str]:
    if actor.is_magic_link:
        raise SiloAccessDeniedError("Target not found.")
    normalized_role = actor.active_role.strip().lower()
    if normalized_role in _FORBIDDEN_INGESTION_ROLES:
        raise SiloAccessDeniedError("Target not found.")
    org, user = resolve_org_and_user(iam_repo=iam_repo, actor=actor)
    if org.id is None:
        raise SiloAccessDeniedError("Target not found.")
    return org, user, normalized_role


def _evaluate_write_silo(
    *,
    actor: ActorContext,
    org: IamOrganizationRecord,
    user: IamUserRecord | None,
    normalized_role: str,
    silo: DataSilo,
    target: PolicyTarget,
    iam_repo: IAMRepositoryPort,
    policy_engine: SiloPolicyEngine,
    ip_address: str | None,
) -> PolicyDecision:
    assert org.id is not None
    now = normalize_utc_datetime(None)
    if normalized_role == "org_admin":
        if user is None or user.id is None:
            raise SiloAccessDeniedError("Target not found.")
        org_roles = [
            r
            for r in iam_repo.list_active_user_roles(user.id, organization_id=org.id, as_of=now)
            if r.role == "org_admin" and r.scope_type == "organization"
        ]
        if not org_roles or all(r.is_read_only for r in org_roles):
            raise SiloAccessDeniedError("Target not found.")
        return PolicyDecision(
            silo=silo,
            mode=AccessMode.WRITE,
            effective_role="org_admin",
            is_read_only=False,
        )

    decision = policy_engine.evaluate(
        actor,
        silo=silo,
        target=target,
        mode=AccessMode.WRITE,
        as_of=now,
        ip_address=ip_address,
    )
    if decision.effective_role.strip().lower() in _FORBIDDEN_INGESTION_ROLES:
        raise SiloAccessDeniedError("Target not found.")
    return decision


def authorize_ingestion_scope(
    *,
    actor: ActorContext,
    scope_type: Literal["building", "apartment"],
    scope_uuid: str,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    ip_address: str | None = None,
) -> AuthorizedIngestionContext:
    """Enforce 3-Silo write authorization for a building or apartment ingestion scope."""
    org, user, normalized_role = _require_allowed_actor(actor=actor, iam_repo=iam_repo)
    assert org.id is not None
    norm_uuid = normalize_uuid_or_404(scope_uuid)

    if scope_type == "building":
        building = building_repo.get_building_by_uuid(norm_uuid, organization_id=org.id)
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")
        decision = _evaluate_write_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            silo=DataSilo.BUILDING_SILO,
            target=PolicyTarget(building_uuid=building.public_uuid),
            iam_repo=iam_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        return AuthorizedIngestionContext(
            org=org,
            user=user,
            decision=decision,
            actor_user_id=user.id if user is not None else None,
            scope_type="building",
            scope_id=building.id,
            scope_uuid=building.public_uuid,
            country_code=building.country_code,
        )

    apt = building_repo.get_apartment_by_uuid(norm_uuid, organization_id=org.id)
    if apt is None or apt.id is None or not apt.is_active:
        raise SiloAccessDeniedError("Target not found.")
    building = building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
    if building is None or building.id is None or not building.is_active:
        raise SiloAccessDeniedError("Target not found.")
    decision = _evaluate_write_silo(
        actor=actor,
        org=org,
        user=user,
        normalized_role=normalized_role,
        silo=DataSilo.OWNERSHIP_SILO,
        target=PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid),
        iam_repo=iam_repo,
        policy_engine=policy_engine,
        ip_address=ip_address,
    )
    return AuthorizedIngestionContext(
        org=org,
        user=user,
        decision=decision,
        actor_user_id=user.id if user is not None else None,
        scope_type="apartment",
        scope_id=apt.id,
        scope_uuid=apt.public_uuid,
        country_code=building.country_code,
    )


def authorize_job_for_mutation(
    *,
    actor: ActorContext,
    job_id: str,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ingestion_repo: IngestionRepositoryPort,
    policy_engine: SiloPolicyEngine,
    ip_address: str | None = None,
) -> tuple[AuthorizedIngestionContext, BillIngestionJobRecord]:
    """Load an ingestion job by UUID inside the actor's org and enforce Silo write access."""
    org, user, normalized_role = _require_allowed_actor(actor=actor, iam_repo=iam_repo)
    assert org.id is not None
    norm_job_uuid = normalize_uuid_or_404(job_id)

    job = ingestion_repo.get_ingestion_job_by_uuid(norm_job_uuid, organization_id=org.id)
    if job is None:
        raise SiloAccessDeniedError("Target not found.")

    if job.scope_type == "building":
        building = building_repo.get_building_by_id(job.scope_id, organization_id=org.id)
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")
        decision = _evaluate_write_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            silo=DataSilo.BUILDING_SILO,
            target=PolicyTarget(building_uuid=building.public_uuid),
            iam_repo=iam_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        return (
            AuthorizedIngestionContext(
                org=org,
                user=user,
                decision=decision,
                actor_user_id=user.id if user is not None else None,
                scope_type="building",
                scope_id=building.id,
                scope_uuid=building.public_uuid,
                country_code=building.country_code,
            ),
            job,
        )

    apt = building_repo.get_apartment_by_id(job.scope_id, organization_id=org.id)
    if apt is None or apt.id is None or not apt.is_active:
        raise SiloAccessDeniedError("Target not found.")
    building = building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
    if building is None or building.id is None or not building.is_active:
        raise SiloAccessDeniedError("Target not found.")
    decision = _evaluate_write_silo(
        actor=actor,
        org=org,
        user=user,
        normalized_role=normalized_role,
        silo=DataSilo.OWNERSHIP_SILO,
        target=PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid),
        iam_repo=iam_repo,
        policy_engine=policy_engine,
        ip_address=ip_address,
    )
    return (
        AuthorizedIngestionContext(
            org=org,
            user=user,
            decision=decision,
            actor_user_id=user.id if user is not None else None,
            scope_type="apartment",
            scope_id=apt.id,
            scope_uuid=apt.public_uuid,
            country_code=building.country_code,
        ),
        job,
    )


def _try_evaluate_write(
    *,
    actor: ActorContext,
    org: IamOrganizationRecord,
    user: IamUserRecord | None,
    normalized_role: str,
    silo: DataSilo,
    target: PolicyTarget,
    iam_repo: IAMRepositoryPort,
    policy_engine: SiloPolicyEngine,
    ip_address: str | None,
) -> PolicyDecision | None:
    try:
        return _evaluate_write_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            silo=silo,
            target=target,
            iam_repo=iam_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
    except SiloAccessDeniedError:
        return None


def list_authorized_pending_jobs(
    *,
    actor: ActorContext,
    building_uuid: str | None,
    apartment_uuid: str | None,
    source_type: str | None,
    limit: int,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    policy_engine: SiloPolicyEngine,
    list_pending_fn: Any,
    ip_address: str | None = None,
) -> tuple[int, list[BillIngestionJobRecord], bool]:
    """Resolve Silo-authorized ``pending_review`` jobs for ``GET /api/v2/ingestion/pending``."""
    org, user, normalized_role = _require_allowed_actor(actor=actor, iam_repo=iam_repo)
    assert org.id is not None
    via_break_glass = False

    if apartment_uuid is not None:
        norm_apt_uuid = normalize_uuid_or_404(apartment_uuid)
        apt = building_repo.get_apartment_by_uuid(norm_apt_uuid, organization_id=org.id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        building = building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")
        if building_uuid is not None and normalize_uuid_or_404(building_uuid) != building.public_uuid:
            raise SiloAccessDeniedError("Target not found.")
        decision = _evaluate_write_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            silo=DataSilo.OWNERSHIP_SILO,
            target=PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid),
            iam_repo=iam_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        via_break_glass = decision.via_break_glass
        jobs = list_pending_fn(
            organization_id=org.id,
            scope_type="apartment",
            scope_id=apt.id,
            source_type=source_type,
            limit=limit,
        )
        return org.id, jobs, via_break_glass

    if building_uuid is not None:
        norm_bld_uuid = normalize_uuid_or_404(building_uuid)
        building = building_repo.get_building_by_uuid(norm_bld_uuid, organization_id=org.id)
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")

        bld_dec = _try_evaluate_write(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            silo=DataSilo.BUILDING_SILO,
            target=PolicyTarget(building_uuid=building.public_uuid),
            iam_repo=iam_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        if bld_dec is not None:
            via_break_glass = bld_dec.via_break_glass
            jobs = list_pending_fn(
                organization_id=org.id,
                scope_type="building",
                scope_id=building.id,
                source_type=source_type,
                limit=limit,
            )
            return org.id, jobs, via_break_glass

        apts = building_repo.list_apartments_for_building(
            building.id, organization_id=org.id, active_only=True
        )
        writable_apt_ids: set[int] = set()
        for apt in apts:
            if apt.id is None:
                continue
            apt_dec = _try_evaluate_write(
                actor=actor,
                org=org,
                user=user,
                normalized_role=normalized_role,
                silo=DataSilo.OWNERSHIP_SILO,
                target=PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apt.public_uuid),
                iam_repo=iam_repo,
                policy_engine=policy_engine,
                ip_address=ip_address,
            )
            if apt_dec is not None:
                writable_apt_ids.add(apt.id)
                via_break_glass = via_break_glass or apt_dec.via_break_glass

        if not writable_apt_ids:
            raise SiloAccessDeniedError("Target not found.")
        all_apt_jobs = list_pending_fn(
            organization_id=org.id,
            scope_type="apartment",
            source_type=source_type,
            limit=max(limit, 200),
        )
        filtered = [j for j in all_apt_jobs if j.scope_id in writable_apt_ids][:limit]
        return org.id, filtered, via_break_glass

    # No specific building or apartment filter -> aggregate only Silo-authorized scopes in org
    all_buildings = building_repo.list_buildings(organization_id=org.id, active_only=True)
    writable_bld_ids: set[int] = set()
    writable_apt_ids: set[int] = set()
    for bld in all_buildings:
        if bld.id is None:
            continue
        bld_dec = _try_evaluate_write(
            actor=actor,
            org=org,
            user=user,
            normalized_role=normalized_role,
            silo=DataSilo.BUILDING_SILO,
            target=PolicyTarget(building_uuid=bld.public_uuid),
            iam_repo=iam_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        if bld_dec is not None:
            writable_bld_ids.add(bld.id)
            via_break_glass = via_break_glass or bld_dec.via_break_glass
        if normalized_role in {"unit_owner", "co_owner", "property_manager", "org_admin", "emergency_delegate"}:
            for apt in building_repo.list_apartments_for_building(
                bld.id, organization_id=org.id, active_only=True
            ):
                if apt.id is None:
                    continue
                apt_dec = _try_evaluate_write(
                    actor=actor,
                    org=org,
                    user=user,
                    normalized_role=normalized_role,
                    silo=DataSilo.OWNERSHIP_SILO,
                    target=PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid),
                    iam_repo=iam_repo,
                    policy_engine=policy_engine,
                    ip_address=ip_address,
                )
                if apt_dec is not None:
                    writable_apt_ids.add(apt.id)
                    via_break_glass = via_break_glass or apt_dec.via_break_glass

    if not writable_bld_ids and not writable_apt_ids:
        raise SiloAccessDeniedError("Target not found.")

    all_pending = list_pending_fn(
        organization_id=org.id,
        source_type=source_type,
        limit=max(limit * 2, 200),
    )
    filtered_jobs = [
        j
        for j in all_pending
        if (j.scope_type == "building" and j.scope_id in writable_bld_ids)
        or (j.scope_type == "apartment" and j.scope_id in writable_apt_ids)
    ][:limit]
    return org.id, filtered_jobs, via_break_glass


def resolve_confirm_lines(
    *,
    lines_in: Sequence[ConfirmBillLineIn],
    org_id: int,
    building_repo: BuildingRepositoryPort,
) -> list[ConfirmBillLine]:
    """Translate API UUID-based ``ConfirmBillLineIn`` entries into ``ConfirmBillLine`` DTOs."""
    apt_cache: dict[str, int] = {}
    prof_cache: dict[str, int] = {}
    owner_cache: dict[str, int] = {}
    resolved: list[ConfirmBillLine] = []

    for line in lines_in:
        apt_id: int | None = None
        if line.apartment_uuid is not None and line.apartment_uuid.strip():
            norm_apt = normalize_uuid_or_404(line.apartment_uuid)
            if norm_apt not in apt_cache:
                apt = building_repo.get_apartment_by_uuid(norm_apt, organization_id=org_id)
                if apt is None or apt.id is None or not apt.is_active:
                    raise SiloAccessDeniedError("Target not found.")
                apt_cache[norm_apt] = apt.id
            apt_id = apt_cache[norm_apt]

        prof_id: int | None = None
        if line.allocation_profile_uuid is not None and line.allocation_profile_uuid.strip():
            norm_prof = normalize_uuid_or_404(line.allocation_profile_uuid)
            if norm_prof not in prof_cache:
                prof = building_repo.get_allocation_profile_by_uuid(norm_prof, organization_id=org_id)
                if prof is None or prof.id is None:
                    raise SiloAccessDeniedError("Target not found.")
                prof_cache[norm_prof] = prof.id
            prof_id = prof_cache[norm_prof]

        beneficiary_owner_id: int | None = None
        if line.beneficiary_unit_owner_uuid is not None and line.beneficiary_unit_owner_uuid.strip():
            norm_owner = normalize_uuid_or_404(line.beneficiary_unit_owner_uuid)
            if norm_owner not in owner_cache:
                owner = building_repo.get_unit_owner_by_uuid(norm_owner, organization_id=org_id)
                if owner is None or owner.id is None:
                    raise SiloAccessDeniedError("Target not found.")
                owner_cache[norm_owner] = owner.id
            beneficiary_owner_id = owner_cache[norm_owner]

        resolved.append(
            ConfirmBillLine(
                title=line.title,
                amount_base=line.amount_base,
                billing_year=line.billing_year,
                billing_month=line.billing_month,
                payer_responsibility=line.payer_responsibility,
                collection_mode=line.collection_mode,
                silo=line.silo,
                beneficiary_type=line.beneficiary_type,
                beneficiary_unit_owner_id=beneficiary_owner_id,
                apartment_id=apt_id,
                allocation_profile_id=prof_id,
                bill_date=line.bill_date,
                due_date=line.due_date,
                reminder_start_date=line.reminder_start_date,
                provider_name=line.provider_name,
                provider_paid_date=line.provider_paid_date,
                contract_number=line.contract_number,
                payment_reference_code=line.payment_reference_code,
                currency_original=line.currency_original,
                amount_original=line.amount_original,
                exchange_rate_to_base=line.exchange_rate_to_base,
                base_currency=line.base_currency,
                notes=line.notes,
            )
        )
    return resolved


def quota_to_out(status_obj: OcrQuotaStatus, *, ai_ocr_enabled: bool | None = None) -> OcrQuotaOut:
    """Serialize ``OcrQuotaStatus`` domain record into ``OcrQuotaOut``."""
    return OcrQuotaOut(
        used_count=status_obj.used_count,
        limit_count=status_obj.limit_count,
        remaining_count=status_obj.remaining_count,
        is_exhausted=status_obj.is_exhausted,
        year=status_obj.year,
        month=status_obj.month,
        ai_ocr_enabled=ai_ocr_enabled,
    )


def _warnings_to_out(raw_warnings: Sequence[Mapping[str, Any]]) -> list[IngestionWarningOut]:
    out: list[IngestionWarningOut] = []
    for item in raw_warnings:
        raw_details = item.get("details")
        out.append(
            IngestionWarningOut(
                code=str(item.get("code") or "warning"),
                severity=str(item.get("severity") or "warning"),
                message_key=str(item["message_key"]) if item.get("message_key") is not None else None,
                message=str(item.get("message") or ""),
                field=str(item["field"]) if item.get("field") is not None else None,
                details=dict(raw_details) if isinstance(raw_details, Mapping) else {},
            )
        )
    return out


def job_to_out(
    job: BillIngestionJobRecord,
    *,
    org_id: int,
    building_repo: BuildingRepositoryPort,
    bld_cache: dict[int, BuildingRecord | None] | None = None,
    apt_cache: dict[int, ApartmentRecord | None] | None = None,
) -> IngestionJobOut:
    """Serialize ``BillIngestionJobRecord`` using public UUIDs only."""
    b_cache = bld_cache if bld_cache is not None else {}
    a_cache = apt_cache if apt_cache is not None else {}

    scope_uuid: str | None = None
    scope_label: str | None = None
    if job.scope_type == "building":
        if job.scope_id not in b_cache:
            b_cache[job.scope_id] = building_repo.get_building_by_id(job.scope_id, organization_id=org_id)
        bld = b_cache[job.scope_id]
        if bld is not None:
            scope_uuid = bld.public_uuid
            scope_label = bld.name
    else:
        if job.scope_id not in a_cache:
            a_cache[job.scope_id] = building_repo.get_apartment_by_id(job.scope_id, organization_id=org_id)
        apt = a_cache[job.scope_id]
        if apt is not None:
            scope_uuid = apt.public_uuid
            scope_label = apt.name

    return IngestionJobOut(
        job_id=job.public_uuid,
        scope_type=job.scope_type,  # type: ignore[arg-type]
        scope_uuid=scope_uuid,
        scope_label=scope_label,
        source_type=job.source_type,
        parser_tier=job.parser_tier,
        status=job.status,
        file_sha256=job.file_sha256,
        has_staged_file=bool(job.staging_file_path),
        extracted_payload=dict(job.extracted_payload_json),
        validation_warnings=_warnings_to_out(job.validation_warnings_json),
        created_at=job.created_at,
        expires_at=job.expires_at,
    )


def confirm_result_to_response(
    result: ConfirmIngestionResult,
    *,
    org_id: int,
    building_repo: BuildingRepositoryPort,
) -> ConfirmIngestionResponse:
    """Serialize ``ConfirmIngestionResult`` using public UUIDs only."""
    bld_cache: dict[int, BuildingRecord | None] = {}
    apt_cache: dict[int, ApartmentRecord | None] = {}
    prof_uuid_by_id: dict[int, str] = {}
    owner_uuid_by_id: dict[int, str] = {}

    bills_out: list[ConfirmedExpenseBillOut] = []
    for bill in result.created_bills:
        if bill.building_id not in bld_cache:
            bld_cache[bill.building_id] = building_repo.get_building_by_id(
                bill.building_id, organization_id=org_id
            )
            for prof in building_repo.list_allocation_profiles_for_building(
                bill.building_id, organization_id=org_id
            ):
                if prof.id is not None:
                    prof_uuid_by_id[prof.id] = prof.public_uuid
            for apt_row in building_repo.list_apartments_for_building(
                bill.building_id, organization_id=org_id, active_only=False
            ):
                if apt_row.id is None:
                    continue
                for owner in building_repo.list_unit_owners_for_apartment(
                    apt_row.id, organization_id=org_id, active_only=False
                ):
                    if owner.id is not None:
                        owner_uuid_by_id[owner.id] = owner.public_uuid
        bld = bld_cache[bill.building_id]
        building_uuid = bld.public_uuid if bld is not None else ""

        apt_uuid: str | None = None
        if bill.apartment_id is not None:
            if bill.apartment_id not in apt_cache:
                apt_cache[bill.apartment_id] = building_repo.get_apartment_by_id(
                    bill.apartment_id, organization_id=org_id
                )
            apt = apt_cache[bill.apartment_id]
            apt_uuid = apt.public_uuid if apt is not None else None

        prof_uuid = (
            prof_uuid_by_id.get(bill.allocation_profile_id)
            if bill.allocation_profile_id is not None
            else None
        )
        beneficiary_owner_uuid = (
            owner_uuid_by_id.get(bill.beneficiary_unit_owner_id)
            if bill.beneficiary_unit_owner_id is not None
            else None
        )
        bills_out.append(
            ConfirmedExpenseBillOut(
                expense_bill_uuid=bill.public_uuid,
                building_uuid=building_uuid,
                apartment_uuid=apt_uuid,
                allocation_profile_uuid=prof_uuid,
                title=bill.title,
                payer_responsibility=bill.payer_responsibility,
                collection_mode=bill.collection_mode,
                status=bill.status,
                silo=bill.silo,
                beneficiary_type=bill.beneficiary_type,
                beneficiary_unit_owner_uuid=beneficiary_owner_uuid,
                billing_year=bill.billing_year,
                billing_month=bill.billing_month,
                amount_base=bill.amount_base,
                base_currency=bill.base_currency,
                payment_reference_code=bill.payment_reference_code,
                contract_number=bill.contract_number,
                ingestion_source=bill.ingestion_source,
                verification_status=bill.verification_status,
            )
        )

    return ConfirmIngestionResponse(
        job=job_to_out(
            result.job,
            org_id=org_id,
            building_repo=building_repo,
            bld_cache=bld_cache,
            apt_cache=apt_cache,
        ),
        created_bills=bills_out,
        total_amount=result.total_amount,
        is_split=result.is_split,
        has_receipt_document=bool(result.receipt_document_path),
    )


def discard_result_to_response(
    result: DiscardIngestionResult,
    *,
    org_id: int,
    building_repo: BuildingRepositoryPort,
) -> DiscardIngestionResponse:
    """Serialize ``DiscardIngestionResult`` using public UUIDs only."""
    return DiscardIngestionResponse(
        job=job_to_out(result.job, org_id=org_id, building_repo=building_repo),
        file_deleted=result.file_deleted,
    )
