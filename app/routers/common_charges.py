"""FastAPI v2 Common Charges Router (``/api/v2/common-charges/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``
and exposing only ``public_uuid`` identifiers.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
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
from app.presenters import CommonChargesPresenter, CommonChargesViewModel
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.routers._ingestion_deps import get_ledger_repository
from app.routers._payments_credits_routes import get_finance_repository
from app.schemas.ledger import (
    CommonChargeAssessmentOut,
    CommonChargeCalculateRequest,
    CommonChargeIssueRequest,
    CommonChargeManualAdjustmentRequest,
    CommonChargeManualAdjustmentResponse,
    CommonChargeRecalculateAdjustmentRequest,
    CommonChargeReissueRequest,
    CommonChargeStatementOut,
    RecalculateAdjustmentLine,
    RecalculateAdjustmentResponse,
)
from app.services import (
    CommonChargesError,
    CommonChargesNotFoundError,
    CommonChargesService,
    StatementCalculationView,
)

router = APIRouter(prefix="/api/v2/common-charges", tags=["common-charges-v2"])


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _not_found_404() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _handle_charges_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (SiloAccessDeniedError, CommonChargesNotFoundError)):
        return _not_found_404()
    if isinstance(exc, (CommonChargesError, EngineError)):
        http_status = getattr(exc, "http_status", status.HTTP_400_BAD_REQUEST)
        return HTTPException(status_code=http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _get_common_charges_service(
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> CommonChargesService:
    return CommonChargesService(
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        finance_repo=finance_repo,
        policy_engine=policy_engine,
    )


def _statement_view_to_out(view: StatementCalculationView) -> CommonChargeStatementOut:
    stmt = view.statement
    return CommonChargeStatementOut(
        public_uuid=stmt.public_uuid,
        building_uuid=view.building_uuid,
        year=stmt.year,
        month=stmt.month,
        status=stmt.status,
        revision_number=stmt.revision_number,
        post_issue_correction_mode=view.post_issue_correction_mode,
        currency=stmt.currency,
        total_amount=view.total_amount,
        total_tenant_charge=view.total_tenant_charge,
        total_owner_charge=view.total_owner_charge,
        bill_count=view.bill_count,
        due_date=stmt.due_date,
        issued_at=stmt.issued_at,
        notes=stmt.notes,
        assessments=[
            CommonChargeAssessmentOut(
                public_uuid=a.assessment.public_uuid,
                apartment_uuid=a.apartment_uuid,
                lease_uuid=a.lease_uuid,
                lease_payer_uuid=a.lease_payer_uuid,
                unit_owner_uuid=a.unit_owner_uuid,
                payer_responsibility=a.assessment.payer_responsibility,
                amount_due=a.assessment.amount_due,
                amount_paid=a.assessment.amount_paid,
                status=a.assessment.status,
            )
            for a in view.assessments
        ],
    )


@router.get("", response_model=CommonChargesViewModel)
def get_common_charges(
    response: Response,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    building_uuid: str = Query(...),
    year: int | None = Query(default=None, ge=2000, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
) -> CommonChargesViewModel:
    """Return Silo-scoped Common Charges ViewModel for ``building_uuid``."""
    response.headers["Cache-Control"] = "private, no-store"
    presenter = CommonChargesPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
    )
    try:
        return presenter.present(
            actor,
            building_uuid=building_uuid,
            year=year,
            month=month,
        )
    except (SiloAccessDeniedError, CommonChargesError, EngineError) as exc:
        raise _handle_charges_error(exc) from exc


@router.post("/calculate", response_model=CommonChargeStatementOut)
def calculate_common_charges(
    request: Request,
    payload: CommonChargeCalculateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[CommonChargesService, Depends(_get_common_charges_service)],
) -> CommonChargeStatementOut:
    """Calculate or refresh a ``draft`` common-charge statement and its per-payer assessments."""
    try:
        view = service.calculate_statement(
            actor,
            building_uuid=payload.building_uuid,
            year=payload.year,
            month=payload.month,
            due_date=payload.due_date,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, CommonChargesError, EngineError) as exc:
        db.rollback()
        raise _handle_charges_error(exc) from exc
    db.commit()
    return _statement_view_to_out(view)


@router.post("/statements/{statement_uuid}/reissue", response_model=CommonChargeStatementOut)
def reissue_common_charges_statement(
    request: Request,
    statement_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[CommonChargesService, Depends(_get_common_charges_service)],
    payload: CommonChargeReissueRequest | None = None,
) -> CommonChargeStatementOut:
    """Reissue an issued common-charge statement (``revision_number += 1``) when allowed by building policy."""
    try:
        view = service.reissue_statement(
            actor,
            statement_uuid=statement_uuid,
            notes=payload.notes if payload is not None else None,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, CommonChargesError, EngineError) as exc:
        db.rollback()
        raise _handle_charges_error(exc) from exc
    db.commit()
    return _statement_view_to_out(view)


@router.post("/{statement_uuid}/issue", response_model=CommonChargeStatementOut)
def issue_common_charges_statement(
    request: Request,
    statement_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[CommonChargesService, Depends(_get_common_charges_service)],
    payload: CommonChargeIssueRequest | None = None,
) -> CommonChargeStatementOut:
    """Transition a ``draft`` common-charge statement to ``issued``."""
    try:
        view = service.issue_statement(
            actor,
            statement_uuid=statement_uuid,
            notes=payload.notes if payload is not None else None,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, CommonChargesError, EngineError) as exc:
        db.rollback()
        raise _handle_charges_error(exc) from exc
    db.commit()
    return _statement_view_to_out(view)


@router.post("/recalculate-adjustment", response_model=RecalculateAdjustmentResponse)
def recalculate_common_charges_adjustment(
    request: Request,
    payload: CommonChargeRecalculateAdjustmentRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[CommonChargesService, Depends(_get_common_charges_service)],
) -> RecalculateAdjustmentResponse:
    """Transfer debit/credit adjustment deltas from an issued/paid period into an open target month."""
    try:
        result = service.recalculate_adjustment(
            actor,
            building_uuid=payload.building_uuid,
            source_year=payload.source_year,
            source_month=payload.source_month,
            target_year=payload.target_year,
            target_month=payload.target_month,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, CommonChargesError, EngineError) as exc:
        db.rollback()
        raise _handle_charges_error(exc) from exc
    db.commit()
    return RecalculateAdjustmentResponse(
        building_uuid=result.building_uuid,
        source_year=result.source_year,
        source_month=result.source_month,
        target_year=result.target_year,
        target_month=result.target_month,
        transferred_count=result.transferred_count,
        lines=[
            RecalculateAdjustmentLine(
                apartment_uuid=ln.apartment_uuid,
                payer_responsibility=ln.payer_responsibility,
                lease_payer_uuid=ln.lease_payer_uuid,
                unit_owner_uuid=ln.unit_owner_uuid,
                old_amount=ln.old_amount,
                new_amount=ln.new_amount,
                delta=ln.delta,
                transfer_kind=ln.transfer_kind,
                created_record_uuid=ln.created_record_uuid,
            )
            for ln in result.lines
        ],
    )


@router.post("/manual-adjustment", response_model=CommonChargeManualAdjustmentResponse, status_code=status.HTTP_201_CREATED)
def manual_common_charges_adjustment(
    request: Request,
    payload: CommonChargeManualAdjustmentRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[CommonChargesService, Depends(_get_common_charges_service)],
) -> CommonChargeManualAdjustmentResponse:
    """Apply a targeted +/- adjustment to one apartment/payer in an open month."""
    try:
        result = service.manual_adjustment(
            actor,
            building_uuid=payload.building_uuid,
            apartment_uuid=payload.apartment_uuid,
            year=payload.year,
            month=payload.month,
            payer_responsibility=payload.payer_responsibility,
            amount=payload.amount,
            reason=payload.reason,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, CommonChargesError, EngineError) as exc:
        db.rollback()
        raise _handle_charges_error(exc) from exc
    db.commit()
    return CommonChargeManualAdjustmentResponse(
        building_uuid=result.building_uuid,
        apartment_uuid=result.apartment_uuid,
        year=result.year,
        month=result.month,
        payer_responsibility=result.payer_responsibility,
        amount=result.amount,
        transfer_kind=result.transfer_kind,
        created_record_uuid=result.created_record_uuid,
        reason=result.reason,
    )
