"""FastAPI v2 Leases & Lease Payers Router (``/api/v2/leases/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``
and exposing only ``public_uuid`` identifiers.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.domain.rent import LeaseChangePreview
from app.engines._common import EngineError
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_rent_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import LeasesPresenter, LeasesViewModel
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.routers._ingestion_deps import get_ledger_repository
from app.routers._payments_credits_routes import get_finance_repository
from app.schemas.leases import (
    LeaseCreateRequest,
    LeaseDepositReceiptOut,
    LeaseDepositReceiptRequest,
    LeaseFilingHistoryOut,
    LeaseFilingHistoryUpdate,
    LeaseOut,
    LeasePayerCreateRequest,
    LeasePayerOut,
    LeasePayerUpdateRequest,
    LeaseSettlementRequest,
    LeaseTerminateRequest,
    LeaseUpdateRequest,
)
from app.services import LeaseError, LeasePayerView, LeaseService, LeaseView
from app.services._lease_rules import TenantCompositionDateConflict
from app.services.rent_settlement_service import RentSettlementPreview, RentSettlementService, SettlementDeduction

router = APIRouter(prefix="/api/v2/leases", tags=["leases-v2"])


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _not_found_404() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _handle_lease_error(exc: Exception) -> HTTPException:
    if isinstance(exc, SiloAccessDeniedError):
        return _not_found_404()
    if isinstance(exc, TenantCompositionDateConflict):
        return HTTPException(status_code=exc.http_status, detail={
            "code": exc.error_key,
            "message": str(exc),
            "earliest_effective_from": exc.earliest_effective_from.isoformat(),
        })
    if isinstance(exc, (LeaseError, EngineError)):
        http_status = getattr(exc, "http_status", status.HTTP_400_BAD_REQUEST)
        if isinstance(exc, LeaseError) and exc.error_key in {"leases.payer_overlapping", "leases.payer_issued_conflict"}:
            return HTTPException(status_code=http_status, detail={"code": exc.error_key, "message": str(exc)})
        return HTTPException(status_code=http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _get_lease_service(
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> LeaseService:
    return LeaseService(
        building_repo=building_repo,
        iam_repo=iam_repo,
        rent_repo=rent_repo,
        policy_engine=policy_engine,
    )


def _get_rent_settlement_service(
    lease_service: Annotated[LeaseService, Depends(_get_lease_service)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
) -> RentSettlementService:
    return RentSettlementService(lease_service, ledger_repo, finance_repo=finance_repo)


def _deductions(payload: LeaseSettlementRequest) -> tuple[SettlementDeduction, ...]:
    return tuple(SettlementDeduction(**item.model_dump()) for item in payload.deductions)


def _payer_to_out(view: LeasePayerView) -> LeasePayerOut:
    p = view.payer
    return LeasePayerOut(
        public_uuid=p.public_uuid,
        lease_uuid=view.lease_uuid,
        full_name=p.payer_name,
        email=p.contact_email,
        phone=p.contact_phone,
        payer_role=p.payer_role,
        charge_category=p.charge_category,
        split_type=p.split_type,
        split_value=p.split_value,
        grace_days=p.grace_days,
        valid_from=p.valid_from,
        valid_to=p.valid_to,
        is_active=p.is_active,
    )


def _lease_to_out(view: LeaseView) -> LeaseOut:
    lease = view.lease
    return LeaseOut(
        public_uuid=lease.public_uuid,
        apartment_uuid=view.apartment_uuid,
        apartment_name=view.apartment_name,
        building_uuid=view.building_uuid,
        start_date=lease.start_date,
        end_date=lease.end_date,
        monthly_rent=lease.monthly_rent,
        deposit_amount=lease.deposit_amount,
        currency=lease.currency,
        status=view.status,
        notes=lease.notes,
        payers=[_payer_to_out(p) for p in view.payers],
    )


def _finish_lease_change(
    db: Session, view: LeaseView | LeaseChangePreview
) -> LeaseOut | LeaseChangePreview:
    if isinstance(view, LeaseChangePreview):
        db.rollback()
        return view
    db.commit()
    return _lease_to_out(view)


@router.get("", response_model=LeasesViewModel)
def list_leases(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    building_uuid: str = Query(...),
    apartment_uuid: str | None = Query(default=None),
) -> LeasesViewModel:
    """Return Silo-scoped Leases ViewModel for ``building_uuid``."""
    presenter = LeasesPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
        rent_repo=rent_repo,
        ledger_repo=ledger_repo,
    )
    try:
        return presenter.present(
            actor,
            building_uuid=building_uuid,
            apartment_uuid=apartment_uuid,
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        raise _handle_lease_error(exc) from exc


@router.post("", response_model=LeaseOut, status_code=status.HTTP_201_CREATED)
def create_lease(
    request: Request,
    payload: LeaseCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[LeaseService, Depends(_get_lease_service)],
) -> LeaseOut:
    """Create a new lease and its initial contractual tenants."""
    try:
        view = service.create_lease(
            actor,
            **payload.model_dump(exclude_unset=True, exclude={"effective_from"}),
            require_history_decision=True,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return _lease_to_out(view)


@router.patch("/{lease_uuid}", response_model=LeaseOut | LeaseChangePreview)
def update_lease(
    request: Request,
    lease_uuid: str,
    payload: LeaseUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[LeaseService, Depends(_get_lease_service)],
) -> LeaseOut | LeaseChangePreview:
    """Update an existing lease."""
    kwargs = payload.model_dump(exclude_unset=True, exclude={"confirmed_preview"})
    try:
        view = service.update_lease(
            actor,
            lease_uuid,
            **kwargs,
            confirmed_preview=payload.confirmed_preview,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    return _finish_lease_change(db, view)


@router.get("/{lease_uuid}/filing-history", response_model=list[LeaseFilingHistoryOut])
def list_lease_filing_history(
    request: Request,
    lease_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[LeaseService, Depends(_get_lease_service)],
):
    try:
        return service.list_filing_history(actor, lease_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, LeaseError) as exc:
        raise _handle_lease_error(exc) from exc


@router.patch("/{lease_uuid}/filing-history/{change_uuid}", response_model=LeaseFilingHistoryOut)
def update_lease_filing_history(
    request: Request,
    lease_uuid: str,
    change_uuid: UUID,
    payload: LeaseFilingHistoryUpdate,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[LeaseService, Depends(_get_lease_service)],
):
    try:
        result = service.update_filing_history(
            actor, lease_uuid, str(change_uuid), **payload.model_dump(), ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return result


@router.post("/{lease_uuid}/settlement/preview", response_model=RentSettlementPreview)
def preview_rent_settlement(
    request: Request,
    lease_uuid: str,
    payload: LeaseSettlementRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[RentSettlementService, Depends(_get_rent_settlement_service)],
) -> RentSettlementPreview:
    try:
        return service.preview(
            actor, lease_uuid, termination_date=payload.termination_date, notes=payload.notes,
            deductions=_deductions(payload), allow_rent_offset=payload.allow_rent_offset, ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        raise _handle_lease_error(exc) from exc
    finally:
        db.rollback()


@router.post("/{lease_uuid}/deposit/receipts", response_model=LeaseDepositReceiptOut, status_code=status.HTTP_201_CREATED)
def record_lease_deposit_receipt(
    request: Request,
    lease_uuid: str,
    payload: LeaseDepositReceiptRequest,
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)],
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[RentSettlementService, Depends(_get_rent_settlement_service)],
) -> LeaseDepositReceiptOut:
    try:
        receipt = service.record_deposit_receipt(
            actor, lease_uuid, **payload.model_dump(), idempotency_key=idempotency_key, ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return LeaseDepositReceiptOut(
        public_uuid=receipt.public_uuid, amount=receipt.amount, currency=receipt.currency,
        received_on=payload.received_on, reason=receipt.reason,
    )


@router.post("/{lease_uuid}/terminate", response_model=LeaseOut)
def terminate_lease(
    request: Request,
    lease_uuid: str,
    payload: LeaseTerminateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[RentSettlementService, Depends(_get_rent_settlement_service)],
) -> LeaseOut:
    """Atomically confirm the reviewed financial closeout and terminate the lease."""
    try:
        result = service.confirm(
            actor, lease_uuid, termination_date=payload.termination_date, notes=payload.notes,
            preview_fingerprint=payload.preview_fingerprint, deductions=_deductions(payload),
            allow_rent_offset=payload.allow_rent_offset, ip_address=_client_ip(request),
            filing_reminder=payload.filing_reminder,
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return _lease_to_out(result.lease_view)


@router.post("/{lease_uuid}/payers", response_model=LeasePayerOut, status_code=status.HTTP_201_CREATED)
def create_lease_payer(
    request: Request,
    lease_uuid: str,
    payload: LeasePayerCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[LeaseService, Depends(_get_lease_service)],
) -> LeasePayerOut:
    """Add a roommate / third-party payer to a lease."""
    try:
        view = service.create_lease_payer(
            actor,
            lease_uuid,
            full_name=payload.full_name,
            payer_role=payload.payer_role,
            charge_category=payload.charge_category,
            split_type=payload.split_type,
            split_value=payload.split_value,
            grace_days=payload.grace_days,
            effective_from=payload.valid_from,
            valid_to=payload.valid_to,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return _payer_to_out(view)


@router.patch("/{lease_uuid}/payers/{payer_uuid}", response_model=LeasePayerOut)
def update_lease_payer(
    request: Request,
    lease_uuid: str,
    payer_uuid: str,
    payload: LeasePayerUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[LeaseService, Depends(_get_lease_service)],
) -> LeasePayerOut:
    """Update a lease payer's split or grace days."""
    kwargs = payload.model_dump(exclude_unset=True, exclude={"email", "phone"})
    try:
        view = service.update_lease_payer(
            actor,
            lease_uuid,
            payer_uuid,
            **kwargs,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return _payer_to_out(view)


@router.delete("/{lease_uuid}/payers/{payer_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_lease_payer(
    request: Request,
    lease_uuid: str,
    payer_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[LeaseService, Depends(_get_lease_service)],
    effective_from: date | None = Query(default=None),
) -> Response:
    """Close payer validity at the effective date."""
    try:
        service.delete_lease_payer(
            actor,
            lease_uuid,
            payer_uuid,
            effective_from=effective_from,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
