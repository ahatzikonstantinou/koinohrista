"""FastAPI v2 Unified Bill Ingestion Router (``/api/v2/ingestion/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``
and exposing only ``public_uuid`` identifiers.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.engines._common import EngineError
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.ingestion import (
    MAX_INGESTION_FILE_BYTES,
    IngestionDuplicateError,
    IngestionGuardError,
    IngestionService,
    IngestionServiceError,
)
from app.plugins.ocr import BaseOcrProvider
from app.presenters import IngestionContextViewModel, IngestionPresenter
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.routers._ingestion_deps import (
    get_connector_registry,
    get_ingestion_repository,
    get_ingestion_service,
    get_ledger_repository,
    get_ocr_provider,
    get_supply_account_service,
    get_supply_crypto_service,
)
from app.routers._ingestion_helpers import (
    ConfirmIngestionRequest,
    ConfirmIngestionResponse,
    DiscardIngestionRequest,
    DiscardIngestionResponse,
    IngestionUploadResponse,
    PendingIngestionListResponse,
    authorize_ingestion_scope,
    authorize_job_for_mutation,
    confirm_result_to_response,
    discard_result_to_response,
    job_to_out,
    list_authorized_pending_jobs,
    quota_to_out,
    resolve_confirm_lines,
    resolve_upload_target_params,
)
from app.routers._supply_accounts_routes import supply_accounts_router

router = APIRouter(prefix="/api/v2/ingestion", tags=["ingestion-v2"])
router.include_router(supply_accounts_router)


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _not_found_404() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _service_http_exception(exc: IngestionServiceError) -> HTTPException:
    if isinstance(exc, IngestionDuplicateError):
        return HTTPException(
            status_code=exc.http_status,
            detail=f"{exc} (existing_job_id={exc.existing_job.public_uuid})",
        )
    return HTTPException(status_code=exc.http_status, detail=str(exc))


def _resolve_magic_link_id(
    actor: ActorContext,
    *,
    org_id: int,
    iam_repo: IAMRepositoryPort,
) -> int | None:
    if not actor.is_magic_link or not isinstance(actor.magic_link_scope, dict):
        return None
    raw_uuid = actor.magic_link_scope.get("magic_link_uuid")
    if not isinstance(raw_uuid, str) or not raw_uuid.strip():
        return None
    ml = iam_repo.get_magic_link_by_uuid(raw_uuid.strip(), organization_id=org_id)
    return ml.id if ml is not None else None


@router.get("/context", response_model=IngestionContextViewModel)
def get_ingestion_context(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ingestion_repo: Annotated[IngestionRepositoryPort, Depends(get_ingestion_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    ocr_provider: Annotated[BaseOcrProvider, Depends(get_ocr_provider)],
    building_uuid: str = Query(...),
    apartment_uuid: str | None = Query(default=None),
    year: int | None = Query(default=None, ge=1900, le=2200),
    month: int | None = Query(default=None, ge=1, le=12),
) -> IngestionContextViewModel:
    """Return Zero-Dead-UI Bill Ingestion context, AI OCR quota badge, and Silo split options."""
    presenter = IngestionPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ingestion_repo=ingestion_repo,
        policy_engine=policy_engine,
        ocr_provider=ocr_provider,
    )
    try:
        return presenter.present(
            actor,
            building_uuid=building_uuid,
            apartment_uuid=apartment_uuid,
            year=year,
            month=month,
        )
    except SiloAccessDeniedError as exc:
        raise _not_found_404() from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc


@router.post("/upload", response_model=IngestionUploadResponse)
def upload_bill_for_ingestion(
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[IngestionService, Depends(get_ingestion_service)],
    file: UploadFile = File(...),
    scope_type: Literal["building", "apartment"] | None = Form(default=None),
    scope_uuid: str | None = Form(default=None),
    building_uuid: str | None = Form(default=None),
    apartment_uuid: str | None = Form(default=None),
    source_type: Literal["camera_ocr", "email_inbox", "provider_api"] = Form(default="camera_ocr"),
    country_code: str | None = Form(default=None),
) -> IngestionUploadResponse:
    """Stage an uploaded PDF/JPEG/PNG bill (<=5 MB), run 2-Tier OCR, and return ``pending_review`` job."""
    eff_building_uuid = building_uuid or request.query_params.get("building_uuid")
    eff_apartment_uuid = apartment_uuid or request.query_params.get("apartment_uuid")
    resolved_scope_type, resolved_scope_uuid = resolve_upload_target_params(
        scope_type=scope_type,
        scope_uuid=scope_uuid,
        building_uuid=eff_building_uuid,
        apartment_uuid=eff_apartment_uuid,
    )

    ip_address = _client_ip(request)
    try:
        ctx = authorize_ingestion_scope(
            actor=actor,
            scope_type=resolved_scope_type,
            scope_uuid=resolved_scope_uuid,
            iam_repo=iam_repo,
            building_repo=building_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc

    assert ctx.org.id is not None and ctx.scope_type is not None and ctx.scope_id is not None
    raw_bytes = file.file.read(MAX_INGESTION_FILE_BYTES + 1)
    effective_country = (country_code.strip() if isinstance(country_code, str) and country_code.strip() else ctx.country_code)

    try:
        result = service.upload_and_extract(
            organization_id=ctx.org.id,
            scope_type=ctx.scope_type,
            scope_id=ctx.scope_id,
            file_bytes=raw_bytes,
            source_type=source_type,
            country_code=effective_country,
            filename=file.filename,
            declared_content_type=file.content_type,
            created_by_user_id=ctx.actor_user_id,
            actor_magic_link_id=_resolve_magic_link_id(actor, org_id=ctx.org.id, iam_repo=iam_repo),
            ip_address=ip_address,
        )
    except IngestionGuardError as exc:
        db.rollback()
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc
    except IngestionServiceError as exc:
        db.rollback()
        raise _service_http_exception(exc) from exc
    except Exception:
        db.rollback()
        raise

    db.commit()
    return IngestionUploadResponse(
        job=job_to_out(result.job, org_id=ctx.org.id, building_repo=building_repo),
        quota_status=quota_to_out(
            result.quota_status,
            ai_ocr_enabled=service.ocr_provider.ai_ocr_enabled,
        ),
        cleaned_expired_count=result.cleaned_expired_count,
    )


@router.get("/pending", response_model=PendingIngestionListResponse)
def list_pending_ingestion_jobs(
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[IngestionService, Depends(get_ingestion_service)],
    building_uuid: str | None = Query(default=None),
    apartment_uuid: str | None = Query(default=None),
    source_type: Literal["camera_ocr", "email_inbox", "provider_api"] | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
) -> PendingIngestionListResponse:
    """List Silo-scoped ``pending_review`` bill ingestion jobs."""
    try:
        org_id, jobs, via_break_glass = list_authorized_pending_jobs(
            actor=actor,
            building_uuid=building_uuid,
            apartment_uuid=apartment_uuid,
            source_type=source_type,
            limit=limit,
            iam_repo=iam_repo,
            building_repo=building_repo,
            policy_engine=policy_engine,
            list_pending_fn=service.list_pending_reviews,
            ip_address=_client_ip(request),
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc
    except IngestionServiceError as exc:
        db.rollback()
        raise _service_http_exception(exc) from exc

    if via_break_glass:
        db.commit()

    bld_cache: dict[int, object] = {}
    apt_cache: dict[int, object] = {}
    items = [
        job_to_out(
            job,
            org_id=org_id,
            building_repo=building_repo,
            bld_cache=bld_cache,  # type: ignore[arg-type]
            apt_cache=apt_cache,  # type: ignore[arg-type]
        )
        for job in jobs
    ]
    return PendingIngestionListResponse(items=items, total_count=len(items))


@router.post("/{job_id}/confirm", response_model=ConfirmIngestionResponse)
def confirm_ingestion_job(
    job_id: str,
    payload: ConfirmIngestionRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ingestion_repo: Annotated[IngestionRepositoryPort, Depends(get_ingestion_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[IngestionService, Depends(get_ingestion_service)],
) -> ConfirmIngestionResponse:
    """Confirm a ``pending_review`` job into 1 or N ``ExpenseBill`` rows (1-to-N Split)."""
    ip_address = _client_ip(request)
    try:
        ctx, job = authorize_job_for_mutation(
            actor=actor,
            job_id=job_id,
            iam_repo=iam_repo,
            building_repo=building_repo,
            ingestion_repo=ingestion_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        assert ctx.org.id is not None
        lines = resolve_confirm_lines(
            lines_in=payload.lines,
            org_id=ctx.org.id,
            building_repo=building_repo,
        )
        result = service.confirm_job(
            organization_id=ctx.org.id,
            job_uuid=job.public_uuid,
            lines=lines,
            total_amount=payload.total_amount,
            actor_user_id=ctx.actor_user_id,
            actor_magic_link_id=_resolve_magic_link_id(actor, org_id=ctx.org.id, iam_repo=iam_repo),
            ip_address=ip_address,
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc
    except IngestionServiceError as exc:
        db.rollback()
        raise _service_http_exception(exc) from exc
    except Exception:
        db.rollback()
        raise

    db.commit()
    return confirm_result_to_response(
        result,
        org_id=ctx.org.id,
        building_repo=building_repo,
    )


@router.post("/{job_id}/discard", response_model=DiscardIngestionResponse)
def discard_ingestion_job(
    job_id: str,
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ingestion_repo: Annotated[IngestionRepositoryPort, Depends(get_ingestion_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    service: Annotated[IngestionService, Depends(get_ingestion_service)],
    payload: DiscardIngestionRequest | None = Body(default=None),
) -> DiscardIngestionResponse:
    """Discard a ``pending_review`` job, delete its staged file, and record an audit log."""
    ip_address = _client_ip(request)
    try:
        ctx, job = authorize_job_for_mutation(
            actor=actor,
            job_id=job_id,
            iam_repo=iam_repo,
            building_repo=building_repo,
            ingestion_repo=ingestion_repo,
            policy_engine=policy_engine,
            ip_address=ip_address,
        )
        assert ctx.org.id is not None
        result = service.discard_job(
            organization_id=ctx.org.id,
            job_uuid=job.public_uuid,
            reason=payload.reason if payload is not None else None,
            actor_user_id=ctx.actor_user_id,
            actor_magic_link_id=_resolve_magic_link_id(actor, org_id=ctx.org.id, iam_repo=iam_repo),
            ip_address=ip_address,
        )
    except SiloAccessDeniedError as exc:
        db.rollback()
        raise _not_found_404() from exc
    except IngestionServiceError as exc:
        db.rollback()
        raise _service_http_exception(exc) from exc
    except Exception:
        db.rollback()
        raise

    db.commit()
    return discard_result_to_response(
        result,
        org_id=ctx.org.id,
        building_repo=building_repo,
    )
