"""FastAPI v2 Expense Bills Router (``/api/v2/expenses/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``
and exposing only ``public_uuid`` identifiers.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, Response, UploadFile, status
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
from app.ingestion import MAX_INGESTION_FILE_BYTES, IngestionGuardError
from app.presenters import ExpensesPresenter, ExpensesViewModel
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.routers._ingestion_deps import get_ingestion_repository, get_ledger_repository
from app.schemas.ledger import (
    ExpenseBillCreate,
    ExpenseBillOut,
    ExpenseBillUpdate,
    ExpenseSplitRequest,
    ExpenseSplitResponse,
    RecurringExpenseGenerateRequest,
)
from app.services import (
    ExpenseError,
    ExpenseNotFoundError,
    ExpenseService,
    ExpenseSplitLineSpec,
    ExpenseView,
)

router = APIRouter(prefix="/api/v2/expenses", tags=["expenses-v2"])


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _not_found_404() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _handle_expense_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (SiloAccessDeniedError, ExpenseNotFoundError)):
        return _not_found_404()
    if isinstance(exc, (ExpenseError, EngineError, IngestionGuardError)):
        http_status = getattr(exc, "http_status", status.HTTP_400_BAD_REQUEST)
        return HTTPException(status_code=http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _get_expense_service(
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> ExpenseService:
    return ExpenseService(
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        policy_engine=policy_engine,
    )


def _expense_to_out(view: ExpenseView) -> ExpenseBillOut:
    bill = view.bill
    return ExpenseBillOut(
        public_uuid=bill.public_uuid,
        building_uuid=view.building_uuid,
        apartment_uuid=view.apartment_uuid,
        allocation_profile_uuid=view.allocation_profile_uuid,
        title=bill.title,
        category=bill.category,
        billing_year=bill.billing_year,
        billing_month=bill.billing_month,
        amount_base=bill.amount_base,
        currency=bill.base_currency,
        payer_responsibility=bill.payer_responsibility,
        bill_type=view.bill_type,
        include_in_monthly_sheet=bill.include_in_monthly_sheet,
        bill_date=bill.bill_date,
        due_date=bill.due_date,
        reminder_start_date=bill.reminder_start_date,
        provider_paid_date=bill.provider_paid_date,
        has_receipt=bool(bill.receipt_document_path),
        notes=bill.notes,
        created_at=bill.created_at,
    )


@router.get("", response_model=ExpensesViewModel)
def list_expenses(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    ingestion_repo: Annotated[IngestionRepositoryPort, Depends(get_ingestion_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    building_uuid: str = Query(...),
    year: int | None = Query(default=None, ge=2000, le=2100),
    month: int | None = Query(default=None, ge=1, le=12),
    scope: Literal["period", "year", "range", "all"] = Query(default="period"),
    date_from: date | None = Query(default=None),
    date_to: date | None = Query(default=None),
    bill_type: Literal["common_charge", "specific_bill"] | None = Query(default=None),
    future_only: bool = Query(default=False),
    unpaid_provider_only: bool = Query(default=False),
    apartment_uuid: str | None = Query(default=None),
) -> ExpensesViewModel:
    """Return Silo-scoped Expenses ViewModel for ``building_uuid``."""
    presenter = ExpensesPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        ingestion_repo=ingestion_repo,
        policy_engine=policy_engine,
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
            bill_type=bill_type,
            future_only=future_only,
            unpaid_provider_only=unpaid_provider_only,
            apartment_uuid=apartment_uuid,
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        raise _handle_expense_error(exc) from exc


@router.post("", response_model=ExpenseBillOut, status_code=status.HTTP_201_CREATED)
def create_expense(
    request: Request,
    payload: ExpenseBillCreate,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> ExpenseBillOut:
    """Create a common-charge (``BUILDING_SILO``) or specific-bill (``OWNERSHIP_SILO``) expense."""
    try:
        view = service.create_expense(
            actor,
            building_uuid=payload.building_uuid,
            apartment_uuid=payload.apartment_uuid,
            allocation_profile_uuid=payload.allocation_profile_uuid,
            title=payload.title,
            category=payload.category,
            billing_year=payload.billing_year,
            billing_month=payload.billing_month,
            amount_base=payload.amount_base,
            currency=payload.currency,
            payer_responsibility=payload.payer_responsibility,
            bill_type=payload.bill_type,
            include_in_monthly_sheet=payload.include_in_monthly_sheet,
            bill_date=payload.bill_date,
            due_date=payload.due_date,
            reminder_start_date=payload.reminder_start_date,
            provider_paid_date=payload.provider_paid_date,
            notes=payload.notes,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return _expense_to_out(view)


@router.post("/recurring", response_model=list[ExpenseBillOut], status_code=status.HTTP_201_CREATED)
def generate_recurring_expenses(
    request: Request,
    payload: RecurringExpenseGenerateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> list[ExpenseBillOut]:
    """Batch-generate future recurring expense bills from ``source_expense_uuid``."""
    try:
        views = service.generate_recurring(
            actor,
            source_expense_uuid=payload.source_expense_uuid,
            interval_months=payload.interval_months,
            end_year=payload.end_year,
            end_month=payload.end_month,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return [_expense_to_out(v) for v in views]


@router.patch("/{expense_uuid}", response_model=ExpenseBillOut)
def update_expense(
    request: Request,
    expense_uuid: str,
    payload: ExpenseBillUpdate,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> ExpenseBillOut:
    """Update an existing expense bill within its Silo."""
    kwargs: dict[str, Any] = {
        field: getattr(payload, field)
        for field in (
            "apartment_uuid",
            "allocation_profile_uuid",
            "title",
            "category",
            "billing_year",
            "billing_month",
            "amount_base",
            "payer_responsibility",
            "bill_type",
            "include_in_monthly_sheet",
            "bill_date",
            "due_date",
            "reminder_start_date",
            "provider_paid_date",
            "notes",
        )
        if field in payload.model_fields_set
    }
    try:
        view = service.update_expense(
            actor,
            expense_uuid,
            **kwargs,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return _expense_to_out(view)


@router.delete("/{expense_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_expense(
    request: Request,
    expense_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> Response:
    """Delete an unallocated expense bill within its Silo."""
    try:
        service.delete_expense(actor, expense_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{expense_uuid}/split", response_model=ExpenseSplitResponse)
def split_expense(
    request: Request,
    expense_uuid: str,
    payload: ExpenseSplitRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> ExpenseSplitResponse:
    """Split an existing expense bill 1-to-N strictly within the same Silo."""
    specs = [
        ExpenseSplitLineSpec(
            title=line.title,
            amount_base=line.amount_base,
            apartment_uuid=line.apartment_uuid,
            allocation_profile_uuid=line.allocation_profile_uuid,
            category=line.category,
            payer_responsibility=line.payer_responsibility,
        )
        for line in payload.lines
    ]
    try:
        result = service.split_expense(
            actor,
            expense_uuid=expense_uuid,
            lines=specs,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return ExpenseSplitResponse(
        source_expense_uuid=result.source_expense_uuid,
        created_expenses=[_expense_to_out(v) for v in result.created_expenses],
    )


@router.post("/{expense_uuid}/receipt", response_model=ExpenseBillOut)
def upload_expense_receipt(
    request: Request,
    expense_uuid: str,
    file: Annotated[UploadFile, File(...)],
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> ExpenseBillOut:
    """Sanitize and attach a receipt (PDF/JPEG/PNG <= 5 MB) to an expense bill."""
    file_bytes = file.file.read(MAX_INGESTION_FILE_BYTES + 1)
    try:
        view = service.upload_receipt(
            actor,
            expense_uuid=expense_uuid,
            file_bytes=file_bytes,
            filename=file.filename,
            declared_content_type=file.content_type,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError, IngestionGuardError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return _expense_to_out(view)


@router.get("/{expense_uuid}/receipt")
def download_expense_receipt(
    request: Request,
    expense_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> Response:
    """Download a Silo-authorized receipt document with path-traversal protection."""
    try:
        dl = service.download_receipt(
            actor,
            expense_uuid=expense_uuid,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        raise _handle_expense_error(exc) from exc
    return Response(
        content=dl.content,
        media_type=dl.media_type,
        headers={
            "Content-Disposition": f'inline; filename="{dl.filename}"',
            "X-Content-Type-Options": "nosniff",
        },
    )
