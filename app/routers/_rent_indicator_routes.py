"""Organization-scoped indicator management and public publication status."""

from __future__ import annotations

from datetime import date, datetime, timezone
import os
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from sqlalchemy.orm import Session, sessionmaker

from app.countries.registry import CountryRegistry
from app.countries.rental_policy import IndicatorSourceProfile
from app.database import get_db
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.iam.dependencies import get_current_actor, get_iam_repository, get_silo_policy_engine
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.rent_interfaces import IndicatorVersionConflictError
from app.repositories.rent_repo import SQLAlchemyIndicatorRepository
from app.schemas.rent import (
    IndicatorCode, IndicatorManualOut, IndicatorManualRequest, IndicatorObservationOut,
    IndicatorProfileOut, IndicatorProfileRequest, IndicatorPublicationOut, IndicatorRefreshRequest,
    IndicatorSourceUrl, IndicatorStatusOut, ReferenceMonth,
)
from app.services._property_auth import normalize_uuid_or_404, resolve_org_and_user
from app.services.indicator_fetcher import MAX_INDICATOR_DOCUMENT_BYTES, IndicatorDocument
from app.services.indicator_parsers import IndicatorParseError
from app.services.indicator_service import (
    IndicatorDraftNotFoundError, IndicatorService, IndicatorValidationError, ManualIndicatorValue,
    StaleIndicatorDraftError, expected_indicator_periods,
)

router = APIRouter(prefix="/rent-billing/indicators")
_Actor = Annotated[ActorContext, Depends(get_current_actor)]
_DB = Annotated[Session, Depends(get_db)]
_IAM = Annotated[IAMRepositoryPort, Depends(get_iam_repository)]
_Policy = Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)]


def _offline() -> bool:
    return os.getenv("RENT_INDICATORS_OFFLINE", "").strip().lower() in {"1", "true", "yes", "on"}


def _enabled_series() -> set[str]:
    return {code.strip() for code in os.getenv("RENT_INDICATOR_SERIES", "").split(",") if code.strip()}


def _profile(country: str, code: str) -> IndicatorSourceProfile:
    if country in CountryRegistry.list_available():
        for profile in CountryRegistry.load(country).indicator_source_profiles:
            if profile.series_code == code:
                return profile
    raise SiloAccessDeniedError("Target not found.")


def _indicator_service(db: _DB) -> IndicatorService:
    return IndicatorService(sessionmaker(bind=db.get_bind(), expire_on_commit=False), online=not _offline())


_Service = Annotated[IndicatorService, Depends(_indicator_service)]


def _authorize(
    actor: ActorContext, iam: IAMRepositoryPort, policy: SiloPolicyEngine, *,
    write: bool = False, publish: bool = False,
) -> tuple[IamOrganizationRecord, IamUserRecord, bool]:
    org, user, role = resolve_org_and_user(actor=actor, iam_repo=iam)
    if role != "org_admin" or (publish and not user.is_platform_admin):
        raise SiloAccessDeniedError("Target not found.")
    access = policy.evaluate(actor, DataSilo.OWNERSHIP_SILO, mode=AccessMode.WRITE if write else AccessMode.READ)
    return org, user, not access.is_read_only


@router.get("", response_model=IndicatorStatusOut)
def indicator_status(
    actor: _Actor, db: _DB, iam: _IAM, policy: _Policy,
    reference_period: Annotated[ReferenceMonth | None, Query()] = None,
) -> IndicatorStatusOut:
    _, user, can_write = _authorize(actor, iam, policy)
    offline, enabled = _offline(), _enabled_series()
    now = datetime.now(timezone.utc)
    repository = SQLAlchemyIndicatorRepository(db)
    profiles = []
    for country in CountryRegistry.list_available():
        for profile in CountryRegistry.load(country).indicator_source_profiles:
            period = reference_period or expected_indicator_periods(profile, now=now, lookback_months=1)[0]
            codes = tuple(metric.series_code for metric in profile.mapping.metrics)
            observations = tuple(
                row for code in codes
                if (row := repository.get_latest_validated_observation(code, period.year, period.month)) is not None
            )
            available = {row.series_code for row in observations}
            active_series = tuple(code for code in codes if code in enabled)
            missing = tuple(code for code in codes if code not in available)
            profiles.append(IndicatorProfileOut(
                country_code=country, profile_code=profile.series_code, source_code=profile.source_code,
                official_url=profile.official_url, format=profile.format, reference_period=period,
                status="missing" if missing else "available", observations=observations, missing_series=missing,
                enabled_series=active_series, can_refresh=can_write and not offline and bool(active_series),
            ))
    return IndicatorStatusOut(
        offline=offline, can_submit_value=can_write, can_publish=can_write and user.is_platform_admin,
        profiles=tuple(profiles),
    )


@router.post("/refresh", response_model=IndicatorPublicationOut)
def refresh_indicators(
    payload: IndicatorRefreshRequest, actor: _Actor, db: _DB, iam: _IAM, policy: _Policy, service: _Service,
) -> IndicatorPublicationOut:
    _authorize(actor, iam, policy, write=True)
    profile = _profile(payload.country_code, payload.profile_code)
    codes = _enabled_series().intersection(metric.series_code for metric in profile.mapping.metrics)
    if not codes:
        raise HTTPException(status_code=409, detail="indicator_series_disabled")
    if _offline():
        raise HTTPException(status_code=409, detail="indicator_refresh_offline")
    db.rollback()
    try:
        result = service.check_publication(profile, payload.reference_period, series_codes=codes, refresh=True)
    except IndicatorVersionConflictError as exc:
        raise HTTPException(status_code=409, detail="indicator_version_conflict") from exc
    return IndicatorPublicationOut.model_validate(result)


@router.post("/import", response_model=IndicatorPublicationOut)
def import_indicator_document(
    actor: _Actor, db: _DB, iam: _IAM, policy: _Policy, service: _Service,
    country_code: Annotated[str, Form(pattern=r"^[A-Z]{2}$")],
    profile_code: Annotated[IndicatorCode, Form()],
    reference_period: Annotated[ReferenceMonth, Form()],
    source_url: Annotated[IndicatorSourceUrl, Form()],
    file: Annotated[UploadFile, File()],
) -> IndicatorPublicationOut:
    _authorize(actor, iam, policy, write=True, publish=True)
    profile = _profile(country_code, profile_code)
    db.rollback()
    content = file.file.read(MAX_INDICATOR_DOCUMENT_BYTES + 1)
    if len(content) > MAX_INDICATOR_DOCUMENT_BYTES:
        raise HTTPException(status_code=413, detail="indicator_file_too_large")
    document = IndicatorDocument(
        content, source_url, file.content_type or "", "utf-8", datetime.now(timezone.utc),
    )
    try:
        rows = service.import_document(profile, reference_period, document)
    except (IndicatorValidationError, IndicatorParseError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except IndicatorVersionConflictError as exc:
        raise HTTPException(status_code=409, detail="indicator_version_conflict") from exc
    return IndicatorPublicationOut(reference_period=reference_period, status="available", observations=rows)


def _present_manual(candidate_uuid: str, value: ManualIndicatorValue) -> IndicatorManualOut:
    return IndicatorManualOut(
        candidate_uuid=candidate_uuid, series_code=value.series_code, reference_period=value.reference_period,
        published_on=value.published_on, application_period=value.application_period,
        source_url=value.source_url, value=value.value,
    )


@router.post("/manual", response_model=IndicatorManualOut, status_code=201)
def submit_indicator_value(
    payload: IndicatorManualRequest, actor: _Actor, db: _DB, iam: _IAM, policy: _Policy, service: _Service,
) -> IndicatorManualOut:
    org, user, _ = _authorize(actor, iam, policy, write=True)
    profile = _profile(payload.country_code, payload.profile_code)
    value = ManualIndicatorValue(**payload.model_dump(exclude={"country_code", "profile_code"}))
    db.rollback()
    try:
        candidate = service.submit_manual_value(profile, org.id, value, actor_user_id=user.id)
    except IndicatorValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _present_manual(candidate, service.get_manual_value(org.id, candidate))


@router.get("/manual/{candidate_uuid}", response_model=IndicatorManualOut)
def get_indicator_value(
    candidate_uuid: str, actor: _Actor, iam: _IAM, policy: _Policy, service: _Service,
) -> IndicatorManualOut:
    org, _, _ = _authorize(actor, iam, policy)
    candidate = normalize_uuid_or_404(candidate_uuid)
    try:
        return _present_manual(candidate, service.get_manual_value(org.id, candidate))
    except IndicatorDraftNotFoundError as exc:
        raise SiloAccessDeniedError("Target not found.") from exc


@router.post("/manual/{candidate_uuid}/validate", response_model=IndicatorObservationOut)
def validate_indicator_value(
    candidate_uuid: str, payload: IndicatorProfileRequest,
    actor: _Actor, db: _DB, iam: _IAM, policy: _Policy, service: _Service,
) -> IndicatorObservationOut:
    org, user, _ = _authorize(actor, iam, policy, write=True, publish=True)
    candidate = normalize_uuid_or_404(candidate_uuid)
    profile = _profile(payload.country_code, payload.profile_code)
    db.rollback()
    try:
        observation = service.validate_manual_value(profile, org.id, candidate, actor_user_id=user.id)
    except IndicatorDraftNotFoundError as exc:
        raise SiloAccessDeniedError("Target not found.") from exc
    except (StaleIndicatorDraftError, IndicatorVersionConflictError) as exc:
        raise HTTPException(status_code=409, detail="indicator_version_conflict") from exc
    except IndicatorValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return IndicatorObservationOut.model_validate(observation)
