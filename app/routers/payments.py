"""FastAPI v2 Payments Router (``/api/v2/payments/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``,
``Idempotency-Key`` replay/409 guards, and ``public_uuid`` identifiers only.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.engines._common import EngineError, quantize_money
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_rent_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.pdf_generator import render_receipt_html, render_receipt_pdf
from app.presenters import PaymentsPresenter, PaymentsViewModel
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort
from app.routers._data_io_pdf import (
    load_payment_receipt_document,
    render_pdf_or_html,
    resolve_org_id_or_404,
)
from app.routers._ingestion_deps import get_ledger_repository
from app.routers._payments_credits_routes import (
    get_finance_repository,
    router as credits_router,
)
from app.schemas.ledger import (
    PaymentAllocationOut,
    PaymentCreate,
    PaymentOut,
    PaymentReject,
    PaymentUpdate,
    PaymentVerify,
)
from app.services import PaymentError, PaymentNotFoundError, PaymentService, PaymentView

router = APIRouter(prefix="/api/v2/payments", tags=["payments-v2"])


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _not_found_404() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _handle_payment_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (SiloAccessDeniedError, PaymentNotFoundError)):
        return _not_found_404()
    if isinstance(exc, (PaymentError, EngineError)):
        http_status = getattr(exc, "http_status", status.HTTP_400_BAD_REQUEST)
        return HTTPException(status_code=http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _get_payment_service(
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
) -> PaymentService:
    return PaymentService(
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        finance_repo=finance_repo,
        policy_engine=policy_engine,
        rent_repo=rent_repo,
    )


def _payment_view_to_out(view: PaymentView) -> PaymentOut:
    pmt = view.payment
    return PaymentOut(
        public_uuid=pmt.public_uuid,
        building_uuid=view.building_uuid,
        apartment_uuid=view.apartment_uuid,
        lease_uuid=view.lease_uuid,
        lease_payer_uuid=view.lease_payer_uuid,
        unit_owner_uuid=view.unit_owner_uuid,
        amount_base=quantize_money(pmt.amount_base, currency=pmt.base_currency),
        currency=pmt.base_currency,
        payment_domain=pmt.payment_domain,
        payment_date=pmt.payment_date,
        payment_method=pmt.payment_method,
        verification_status=pmt.verification_status,
        reference_code=pmt.reference_code,
        actual_payer_name=pmt.actual_payer.display_name if pmt.actual_payer else None,
        notes=pmt.notes,
        allocations=[
            PaymentAllocationOut(
                public_uuid=a.allocation.public_uuid,
                payment_uuid=pmt.public_uuid,
                payment_domain=a.allocation.payment_domain,
                target_uuid=a.target_uuid,
                assessment_uuid=a.assessment_uuid,
                expense_bill_uuid=a.expense_bill_uuid,
                allocated_amount=quantize_money(a.allocation.allocated_amount, currency=pmt.base_currency),
                target_kind=a.allocation.target_type,
                billing_year=a.allocation.billing_year,
                billing_month=a.allocation.billing_month,
            )
            for a in view.allocations
        ],
        created_at=pmt.created_at,
    )


@router.get("", response_model=PaymentsViewModel)
def list_payments(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    building_uuid: str = Query(...),
    year: int | None = Query(default=None, ge=2000, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    scope: Literal["period", "year", "range", "all"] = Query(default="period"),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    billing_year: int | None = Query(default=None, ge=2000, le=2100),
    billing_month: int | None = Query(default=None, ge=1, le=12),
    verification_status: str | None = Query(default=None),
    apartment_uuid: str | None = Query(default=None),
    lease_payer_uuid: str | None = Query(default=None),
    unit_owner_uuid: str | None = Query(default=None),
    payment_domain: str | None = Query(default=None),
) -> PaymentsViewModel:
    """Return Silo-scoped Payments & Allocations ViewModel for ``building_uuid``."""
    presenter = PaymentsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
        finance_repo=finance_repo,
    )
    try:
        return presenter.present(
            actor,
            building_uuid=building_uuid,
            year=year,
            month=month,
            scope=scope,
            date_from=date_from,
            date_to=date_to,
            billing_year=billing_year,
            billing_month=billing_month,
            verification_status=verification_status,
            apartment_uuid=apartment_uuid,
            lease_payer_uuid=lease_payer_uuid,
            unit_owner_uuid=unit_owner_uuid,
            payment_domain=payment_domain,
        )
    except (SiloAccessDeniedError, PaymentError, EngineError) as exc:
        raise _handle_payment_error(exc) from exc


@router.post("", response_model=PaymentOut, status_code=status.HTTP_201_CREATED)
def record_payment(
    request: Request,
    payload: PaymentCreate,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PaymentService, Depends(_get_payment_service)],
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> PaymentOut:
    """Record a payment with ``Idempotency-Key`` replay/409 protection."""
    try:
        view = service.record_payment(
            actor,
            building_uuid=payload.building_uuid,
            apartment_uuid=payload.apartment_uuid,
            lease_uuid=payload.lease_uuid,
            lease_payer_uuid=payload.lease_payer_uuid,
            unit_owner_uuid=payload.unit_owner_uuid,
            amount=payload.amount_base,
            currency=payload.currency,
            payment_date=payload.payment_date,
            payment_method=payload.payment_method,
            target_type=payload.target_type,
            target_uuid=payload.target_uuid,
            selected_amounts=payload.selected_amounts,
            credit_amount=payload.credit_amount,
            year=payload.year,
            month=payload.month,
            reference_code=payload.reference_code,
            actual_payer_name=payload.actual_payer_name,
            notes=payload.notes,
            idempotency_key=idempotency_key,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PaymentError, EngineError) as exc:
        db.rollback()
        raise _handle_payment_error(exc) from exc
    if not view.idempotent_replay:
        db.commit()
    return _payment_view_to_out(view)


# Register static ``/credits/*`` and ``/inter-silo-settlements*`` routes BEFORE ``/{payment_uuid}``
router.include_router(credits_router)


@router.post("/{payment_uuid}/verify", response_model=PaymentOut)
def verify_payment(
    request: Request,
    payment_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PaymentService, Depends(_get_payment_service)],
    payload: PaymentVerify | None = None,
) -> PaymentOut:
    """Verify a ``pending_review`` payment and reconcile assessments/statements."""
    try:
        view = service.verify_payment(
            actor,
            payment_uuid,
            notes=payload.notes if payload is not None else None,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PaymentError, EngineError) as exc:
        db.rollback()
        raise _handle_payment_error(exc) from exc
    db.commit()
    return _payment_view_to_out(view)


@router.post("/{payment_uuid}/reject", response_model=PaymentOut)
def reject_payment(
    request: Request,
    payment_uuid: str,
    payload: PaymentReject,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PaymentService, Depends(_get_payment_service)],
) -> PaymentOut:
    """Reject a ``pending_review`` payment with a required reason and reconcile."""
    try:
        view = service.reject_payment(
            actor,
            payment_uuid,
            reason=payload.reason,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PaymentError, EngineError) as exc:
        db.rollback()
        raise _handle_payment_error(exc) from exc
    db.commit()
    return _payment_view_to_out(view)


@router.post("/{payment_uuid}/reverse", response_model=PaymentOut)
def reverse_payment(
    request: Request,
    payment_uuid: str,
    payload: PaymentReject,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PaymentService, Depends(_get_payment_service)],
) -> PaymentOut:
    """Reverse a verified payment with a required reason and reconcile targets."""
    try:
        view = service.reverse_payment(
            actor,
            payment_uuid,
            reason=payload.reason,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PaymentError, EngineError) as exc:
        db.rollback()
        raise _handle_payment_error(exc) from exc
    db.commit()
    return _payment_view_to_out(view)


@router.patch("/{payment_uuid}", response_model=PaymentOut)
def update_payment(
    request: Request,
    payment_uuid: str,
    payload: PaymentUpdate,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PaymentService, Depends(_get_payment_service)],
) -> PaymentOut:
    """Update editable payment fields via ``PaymentService``."""
    try:
        view = service.update_payment(
            actor,
            payment_uuid,
            amount=payload.amount_base,
            payment_date=payload.payment_date,
            payment_method=payload.payment_method,
            reference_code=payload.reference_code,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PaymentError, EngineError) as exc:
        db.rollback()
        raise _handle_payment_error(exc) from exc
    db.commit()
    return _payment_view_to_out(view)


@router.delete("/{payment_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_payment(
    request: Request,
    payment_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PaymentService, Depends(_get_payment_service)],
) -> Response:
    """Delete an unlinked payment; returns 409 Conflict if linked records exist."""
    try:
        service.delete_payment(
            actor,
            payment_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PaymentError, EngineError) as exc:
        db.rollback()
        raise _handle_payment_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{payment_uuid}/allocations/{allocation_uuid}", response_model=PaymentOut)
def remove_payment_allocation(
    request: Request,
    payment_uuid: str,
    allocation_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[PaymentService, Depends(_get_payment_service)],
) -> PaymentOut:
    """Remove a linked allocation from a payment and reconcile statements."""
    try:
        view = service.remove_payment_allocation(
            actor,
            payment_uuid,
            allocation_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, PaymentError, EngineError) as exc:
        db.rollback()
        raise _handle_payment_error(exc) from exc
    db.commit()
    return _payment_view_to_out(view)


@router.get("/{payment_uuid}/pdf/receipt")
def get_payment_receipt_pdf(
    payment_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    lang: str = Query(default="el"),
    format: Literal["pdf", "html"] = Query(default="pdf"),
) -> Response:
    """Render a Silo-authorized Payment Receipt PDF (or HTML) for tenants or owners."""
    org_id = resolve_org_id_or_404(iam_repo, actor)
    try:
        doc_data = load_payment_receipt_document(
            payment_uuid=payment_uuid,
            org_id=org_id,
            actor=actor,
            iam_repo=iam_repo,
            building_repo=building_repo,
            ledger_repo=ledger_repo,
            rent_repo=rent_repo,
            policy_engine=policy_engine,
            lang=lang,
        )
    except SiloAccessDeniedError as exc:
        raise _not_found_404() from exc

    return render_pdf_or_html(
        fmt=format,
        html_renderer=render_receipt_html,
        pdf_renderer=render_receipt_pdf,
        doc_data=doc_data,
        filename=f"payment_receipt_{doc_data.year}_{doc_data.month:02d}.pdf",
    )
