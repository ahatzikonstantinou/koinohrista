"""FastAPI v2 Expense Bills & Earmarked Advances Router (``/api/v2/expenses/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``
and exposing only ``public_uuid`` identifiers. Static ``/metered/*`` and
``/advances*`` routes are registered strictly before dynamic ``/{expense_uuid}``.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Header, Query, Request, Response, UploadFile, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.engines._common import EngineError
from app.iam.dependencies import (
    get_building_repository, get_current_actor, get_iam_repository, get_rent_repository, get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.ingestion import MAX_INGESTION_FILE_BYTES, IngestionGuardError
from app.presenters import ExpensesPresenter, ExpensesViewModel
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.ingestion_interfaces import IngestionRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.routers._expenses_advances_routes import router as advances_router
from app.routers._expenses_helpers import (
    ExpenseMeteredCorrectionRequest, ExpenseProviderPaymentCreate, ExpenseProviderPaymentOut,
    ExpenseProviderPaymentReverseRequest, ExpenseProviderPaymentSummaryOut, MeteredExpenseIssueOut,
    MeteredExpenseIssueRequest, MeteredExpenseLinePreviewOut, MeteredExpensePreviewOut,
    MeteredExpensePreviewRequest, _client_ip, _expense_to_out, _get_expense_service,
    _handle_expense_error, _preview_to_out, _provider_payment_to_out, _provider_summary_to_out,
    get_finance_repository,
)
from app.routers._ingestion_deps import get_ingestion_repository, get_ledger_repository
from app.routers._payments_credits_routes import CreditSvcDep, _handle_credit_error
from app.schemas.ledger import (
    ExpenseBillCreate, ExpenseBillOut, ExpenseBillUpdate, ExpenseSplitRequest,
    ExpenseSplitResponse, RecurringExpenseGenerateRequest, TenantExpenseOffsetRequest,
)
from app.services import ExpenseError, ExpenseService, ExpenseSplitLineSpec
from app.services.credit_service import CreditError
from app.services.tenant_expense_offset import record_tenant_expense_offset

router = APIRouter(prefix="/api/v2/expenses", tags=["expenses-v2"])
__all__ = [
    "ExpenseMeteredCorrectionRequest", "ExpenseProviderPaymentCreate", "ExpenseProviderPaymentOut",
    "ExpenseProviderPaymentReverseRequest", "ExpenseProviderPaymentSummaryOut", "MeteredExpenseIssueOut",
    "MeteredExpenseIssueRequest", "MeteredExpenseLinePreviewOut", "MeteredExpensePreviewOut",
    "MeteredExpensePreviewRequest", "get_finance_repository", "router",
]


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
    collection_mode: Literal["common_charges", "standalone"] | None = Query(default=None),
    status: Literal["draft", "issued", "void"] | None = Query(default=None),
    future_only: bool = Query(default=False),
    unpaid_provider_only: bool = Query(default=False),
    apartment_uuid: str | None = Query(default=None),
) -> ExpensesViewModel:
    effective_mode = collection_mode or (
        ("standalone" if bill_type == "specific_bill" else "common_charges") if bill_type else None
    )
    presenter = ExpensesPresenter(
        iam_repo=iam_repo, building_repo=building_repo, ledger_repo=ledger_repo,
        ingestion_repo=ingestion_repo, policy_engine=policy_engine,
    )
    try:
        return presenter.present(
            actor, building_uuid=building_uuid, year=year, month=month, scope=scope,
            date_from=date_from, date_to=date_to, collection_mode=effective_mode, status=status,
            future_only=future_only, unpaid_provider_only=unpaid_provider_only, apartment_uuid=apartment_uuid,
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        raise _handle_expense_error(exc) from exc


@router.post("/metered/preview", response_model=MeteredExpensePreviewOut)
def preview_metered_expense(
    request: Request,
    payload: MeteredExpensePreviewRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> MeteredExpensePreviewOut:
    try:
        preview = service.preview_metered_expense(
            actor, building_uuid=payload.building_uuid, allocation_profile_uuid=payload.allocation_profile_uuid,
            bill_type=payload.bill_type, reading_date=payload.reading_date, amount_base=payload.amount_base,
            readings_by_apartment_uuid=payload.readings_by_apartment_uuid, currency=payload.currency,
            period_start=payload.period_start, period_end=payload.period_end,
            exclude_expense_uuid=payload.exclude_expense_uuid, ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        raise _handle_expense_error(exc) from exc
    return _preview_to_out(preview)


@router.post("/metered/issue", response_model=MeteredExpenseIssueOut, status_code=status.HTTP_201_CREATED)
def issue_metered_expense(
    request: Request,
    payload: MeteredExpenseIssueRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> MeteredExpenseIssueOut:
    try:
        view, preview, _ = service.issue_metered_expense(
            actor, building_uuid=payload.building_uuid, allocation_profile_uuid=payload.allocation_profile_uuid,
            title=payload.title, billing_year=payload.billing_year, billing_month=payload.billing_month,
            amount_base=payload.amount_base, reading_bill_type=payload.reading_bill_type,
            reading_date=payload.reading_date, readings_by_apartment_uuid=payload.readings_by_apartment_uuid,
            currency=payload.currency, payer_responsibility=payload.payer_responsibility,
            collection_mode=payload.collection_mode,
            period_start=payload.period_start, period_end=payload.period_end, due_date=payload.due_date,
            preview_fingerprint=payload.preview_fingerprint, notes=payload.notes,
            origin_type=payload.origin_type, ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return MeteredExpenseIssueOut(expense=_expense_to_out(view, building_repo=building_repo), preview=_preview_to_out(preview))


# Register static ``/advances`` routes strictly BEFORE dynamic ``/{expense_uuid}``
router.include_router(advances_router)


@router.post("", response_model=ExpenseBillOut, status_code=status.HTTP_201_CREATED)
def create_expense(
    request: Request,
    payload: ExpenseBillCreate,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> ExpenseBillOut:
    try:
        view = service.create_expense(
            actor, building_uuid=payload.building_uuid, apartment_uuid=payload.apartment_uuid,
            allocation_profile_uuid=payload.allocation_profile_uuid, lease_uuid=payload.lease_uuid,
            title=payload.title, category=payload.category, billing_year=payload.billing_year,
            billing_month=payload.billing_month, amount_base=payload.amount_base, currency=payload.currency,
            payer_responsibility=payload.payer_responsibility,
            collection_mode=payload.collection_mode,
            silo=payload.silo,
            manual_amounts=payload.manual_amounts,
            status=payload.status,
            bill_type=payload.bill_type,
            include_in_monthly_sheet=payload.include_in_monthly_sheet, bill_date=payload.bill_date,
            due_date=payload.due_date, reminder_start_date=payload.reminder_start_date,
            provider_paid_date=payload.provider_paid_date, notes=payload.notes, ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return _expense_to_out(view, building_repo=building_repo)


@router.post("/tenant-rent-offset", status_code=status.HTTP_201_CREATED)
def create_tenant_expense_offset(
    payload: TenantExpenseOffsetRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    expense_service: Annotated[ExpenseService, Depends(_get_expense_service)],
    credit_service: CreditSvcDep,
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    idempotency_key: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=80)],
) -> dict[str, str]:
    try:
        bill_uuid = record_tenant_expense_offset(
            actor, expense_service=expense_service, credit_service=credit_service,
            building_repo=building_repo, ledger_repo=ledger_repo, finance_repo=finance_repo,
            rent_repo=rent_repo, iam_repo=iam_repo, policy_engine=policy_engine,
            **payload.model_dump(), idempotency_key=idempotency_key, ip_address=_client_ip(request),
        )
    except CreditError as exc:
        db.rollback()
        raise _handle_credit_error(exc) from exc
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return {"expense_uuid": bill_uuid}


@router.post("/recurring", response_model=list[ExpenseBillOut], status_code=status.HTTP_201_CREATED)
def generate_recurring_expenses(
    request: Request,
    payload: RecurringExpenseGenerateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> list[ExpenseBillOut]:
    try:
        views = service.generate_recurring(
            actor, source_expense_uuid=payload.source_expense_uuid, interval_months=payload.interval_months,
            end_year=payload.end_year, end_month=payload.end_month, ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return [_expense_to_out(v) for v in views]


@router.get("/{expense_uuid}", response_model=ExpenseBillOut)
def get_expense(
    request: Request,
    expense_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> ExpenseBillOut:
    try:
        view = service.get_expense(actor, expense_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        raise _handle_expense_error(exc) from exc
    return _expense_to_out(view, building_repo=building_repo)


@router.patch("/{expense_uuid}", response_model=ExpenseBillOut)
def update_expense(
    request: Request,
    expense_uuid: str,
    payload: ExpenseBillUpdate,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> ExpenseBillOut:
    editable = (
        "apartment_uuid", "allocation_profile_uuid", "lease_uuid", "title", "category",
        "billing_year", "billing_month", "amount_base", "payer_responsibility", "collection_mode",
        "bill_type", "include_in_monthly_sheet", "bill_date", "due_date", "reminder_start_date",
        "provider_paid_date", "notes", "manual_amounts",
    )
    kwargs: dict[str, Any] = {f: getattr(payload, f) for f in editable if f in payload.model_fields_set}
    if "manual_override" in payload.model_fields_set and payload.manual_override is not None:
        kwargs["manual_override"] = payload.manual_override
    try:
        view = service.update_expense(actor, expense_uuid, **kwargs, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return _expense_to_out(view, building_repo=building_repo)


@router.delete("/{expense_uuid}", status_code=status.HTTP_204_NO_CONTENT)
def delete_expense(
    request: Request,
    expense_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> Response:
    try:
        service.delete_expense(actor, expense_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{expense_uuid}/issue", response_model=ExpenseBillOut)
def issue_expense(
    request: Request,
    expense_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> ExpenseBillOut:
    try:
        view = service.issue_expense(actor, expense_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return _expense_to_out(view, building_repo=building_repo)


@router.post("/{expense_uuid}/correct", response_model=MeteredExpenseIssueOut, status_code=status.HTTP_201_CREATED)
def correct_metered_expense(
    request: Request,
    expense_uuid: str,
    payload: ExpenseMeteredCorrectionRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> MeteredExpenseIssueOut:
    try:
        view, preview, _ = service.correct_metered_expense(
            actor, original_expense_uuid=expense_uuid, reason=payload.reason,
            reading_bill_type=payload.reading_bill_type, reading_date=payload.reading_date,
            amount_base=payload.amount_base, readings_by_apartment_uuid=payload.readings_by_apartment_uuid,
            period_start=payload.period_start, period_end=payload.period_end,
            preview_fingerprint=payload.preview_fingerprint, ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return MeteredExpenseIssueOut(expense=_expense_to_out(view, building_repo=building_repo), preview=_preview_to_out(preview))


@router.get("/{expense_uuid}/provider-payments", response_model=ExpenseProviderPaymentSummaryOut)
def list_provider_payments(
    request: Request,
    expense_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> ExpenseProviderPaymentSummaryOut:
    try:
        summary = service.list_provider_payments(actor, expense_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        raise _handle_expense_error(exc) from exc
    return _provider_summary_to_out(summary)


@router.post("/{expense_uuid}/provider-payments", response_model=ExpenseProviderPaymentOut, status_code=status.HTTP_201_CREATED)
def record_provider_payment(
    request: Request,
    expense_uuid: str,
    payload: ExpenseProviderPaymentCreate,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
    idempotency_key_header: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ExpenseProviderPaymentOut:
    try:
        view = service.record_provider_payment(
            actor, expense_uuid, payment_date=payload.payment_date, amount=payload.amount,
            funding_source=payload.funding_source, payment_method=payload.payment_method,
            payer_name=payload.payer_name, reference_code=payload.reference_code,
            idempotency_key=payload.idempotency_key or idempotency_key_header,
            notes=payload.notes, ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return _provider_payment_to_out(view)


@router.post("/{expense_uuid}/provider-payments/{provider_payment_uuid}/reverse", response_model=ExpenseProviderPaymentOut, status_code=status.HTTP_201_CREATED)
def reverse_provider_payment(
    request: Request,
    expense_uuid: str,
    provider_payment_uuid: str,
    payload: ExpenseProviderPaymentReverseRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
    idempotency_key_header: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ExpenseProviderPaymentOut:
    try:
        view = service.reverse_provider_payment(
            actor, expense_uuid, provider_payment_uuid, reason=payload.reason,
            payment_date=payload.payment_date, amount=payload.amount,
            idempotency_key=payload.idempotency_key or idempotency_key_header,
            reverse_credit_source_uuid=payload.reverse_credit_source_uuid, ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return _provider_payment_to_out(view)


@router.post("/{expense_uuid}/split", response_model=ExpenseSplitResponse)
def split_expense(
    request: Request,
    expense_uuid: str,
    payload: ExpenseSplitRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    service: Annotated[ExpenseService, Depends(_get_expense_service)],
) -> ExpenseSplitResponse:
    specs = [
        ExpenseSplitLineSpec(
            title=line.title, amount_base=line.amount_base, apartment_uuid=line.apartment_uuid,
            allocation_profile_uuid=line.allocation_profile_uuid, category=line.category,
            payer_responsibility=line.payer_responsibility,
        )
        for line in payload.lines
    ]
    try:
        result = service.split_expense(actor, expense_uuid=expense_uuid, lines=specs, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, ExpenseError, EngineError) as exc:
        db.rollback()
        raise _handle_expense_error(exc) from exc
    db.commit()
    return ExpenseSplitResponse(
        source_expense_uuid=result.source_expense_uuid,
        created_expenses=[_expense_to_out(v, building_repo=building_repo) for v in result.created_expenses],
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
    file_bytes = file.file.read(MAX_INGESTION_FILE_BYTES + 1)
    try:
        view = service.upload_receipt(
            actor, expense_uuid=expense_uuid, file_bytes=file_bytes,
            filename=file.filename, declared_content_type=file.content_type, ip_address=_client_ip(request),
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
    try:
        dl = service.download_receipt(actor, expense_uuid=expense_uuid, ip_address=_client_ip(request))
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
