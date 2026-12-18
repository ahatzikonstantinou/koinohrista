"""FastAPI v2 Leases & Lease Payers Router (``/api/v2/leases/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``
and exposing only ``public_uuid`` identifiers.
"""

from __future__ import annotations

from typing import Annotated, Any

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
from app.presenters import LeasesPresenter, LeasesViewModel
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.schemas.leases import (
    LeaseCreateRequest,
    LeaseOut,
    LeasePayerCreateRequest,
    LeasePayerOut,
    LeasePayerUpdateRequest,
    LeaseRenewRequest,
    LeaseTerminateRequest,
    LeaseUpdateRequest,
)
from app.services import LeaseError, LeasePayerView, LeaseService, LeaseView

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
    if isinstance(exc, (LeaseError, EngineError)):
        http_status = getattr(exc, "http_status", status.HTTP_400_BAD_REQUEST)
        return HTTPException(status_code=http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _get_lease_service(
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> LeaseService:
    return LeaseService(
        building_repo=building_repo,
        iam_repo=iam_repo,
        policy_engine=policy_engine,
    )


def _payer_to_out(view: LeasePayerView) -> LeasePayerOut:
    p = view.payer
    return LeasePayerOut(
        public_uuid=p.public_uuid,
        lease_uuid=view.lease_uuid,
        full_name=p.payer_name,
        email=None,
        phone=None,
        payer_role=p.payer_role,
        charge_category=p.charge_category,
        split_type=p.split_type,
        split_value=p.split_value,
        grace_days=p.grace_days,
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


@router.get("", response_model=LeasesViewModel)
def list_leases(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    building_uuid: str = Query(...),
    apartment_uuid: str | None = Query(default=None),
) -> LeasesViewModel:
    """Return Silo-scoped Leases ViewModel for ``building_uuid``."""
    presenter = LeasesPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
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
    """Create a new lease (and optional initial payers) for an apartment."""
    try:
        view = service.create_lease(
            actor,
            apartment_uuid=payload.apartment_uuid,
            start_date=payload.start_date,
            end_date=payload.end_date,
            monthly_rent=payload.monthly_rent,
            deposit_amount=payload.deposit_amount,
            currency=payload.currency,
            notes=payload.notes,
            payers=[p.model_dump() for p in payload.payers],
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return _lease_to_out(view)


@router.patch("/{lease_uuid}", response_model=LeaseOut)
def update_lease(
    request: Request,
    lease_uuid: str,
    payload: LeaseUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[LeaseService, Depends(_get_lease_service)],
) -> LeaseOut:
    """Update an existing lease."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in ("start_date", "end_date", "monthly_rent", "deposit_amount", "currency", "notes")
        if field in payload.model_fields_set
    }
    try:
        view = service.update_lease(
            actor,
            lease_uuid,
            **kwargs,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return _lease_to_out(view)


@router.post("/{lease_uuid}/renew", response_model=LeaseOut)
def renew_lease(
    request: Request,
    lease_uuid: str,
    payload: LeaseRenewRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[LeaseService, Depends(_get_lease_service)],
) -> LeaseOut:
    """Renew an active lease with a new end date and optional new monthly rent."""
    try:
        view = service.renew_lease(
            actor,
            lease_uuid,
            new_end_date=payload.new_end_date,
            new_monthly_rent=payload.new_monthly_rent,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return _lease_to_out(view)


@router.post("/{lease_uuid}/terminate", response_model=LeaseOut)
def terminate_lease(
    request: Request,
    lease_uuid: str,
    payload: LeaseTerminateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[LeaseService, Depends(_get_lease_service)],
) -> LeaseOut:
    """Terminate an active lease on ``termination_date``."""
    try:
        view = service.terminate_lease(
            actor,
            lease_uuid,
            termination_date=payload.termination_date,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError, EngineError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return _lease_to_out(view)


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
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in ("full_name", "payer_role", "charge_category", "split_type", "split_value", "grace_days")
        if field in payload.model_fields_set
    }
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
) -> Response:
    """Remove a payer from a lease."""
    try:
        service.delete_lease_payer(
            actor,
            lease_uuid,
            payer_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, LeaseError) as exc:
        db.rollback()
        raise _handle_lease_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
