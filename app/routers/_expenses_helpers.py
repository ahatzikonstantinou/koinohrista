"""Shared dependencies, Pydantic contracts & mappers for ``/api/v2/expenses/*`` routes."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import Depends, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.countries import CountryPackError
from app.database import get_db
from app.engines._common import EngineError
from app.iam.dependencies import (
    get_building_repository,
    get_iam_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.ingestion import IngestionGuardError
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.routers._ingestion_deps import get_ledger_repository
from app.schemas.ledger import ExpenseAllocationOut, ExpenseBillOut
from app.services import ExpenseError, ExpenseNotFoundError, ExpenseService, ExpenseView, OilError
from app.services.advance_service import AdvanceError, AdvanceNotFoundError, AdvanceOwnerConfirmation, AdvanceService
from app.services.meter_service import MeteredAllocationPreview
from app.services.provider_payments import ProviderPaymentSummary, ProviderPaymentView


def get_finance_repository(db: Session = Depends(get_db)) -> FinanceLedgerRepositoryPort:
    """Provide a request-scoped ``FinanceLedgerRepositoryPort`` backed by SQLAlchemy."""
    return SQLAlchemyFinanceRepository(db)


def _get_expense_service(
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> ExpenseService:
    return ExpenseService(
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        finance_repo=finance_repo,
        policy_engine=policy_engine,
    )


def _get_advance_service(
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> AdvanceService:
    return AdvanceService(
        finance_repo=finance_repo,
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        policy_engine=policy_engine,
    )


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _not_found_404() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")


def _handle_expense_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (SiloAccessDeniedError, ExpenseNotFoundError, AdvanceNotFoundError)):
        return _not_found_404()
    if isinstance(exc, (ExpenseError, AdvanceError, OilError, EngineError, IngestionGuardError, CountryPackError)):
        http_status = getattr(exc, "http_status", status.HTTP_400_BAD_REQUEST)
        if isinstance(exc, AdvanceOwnerConfirmation):
            return HTTPException(status_code=http_status, detail={
                "error_key": exc.error_key,
                "apartments": [{"public_uuid": a.public_uuid, "name": a.name} for a in exc.apartments],
            })
        if getattr(exc, "error_key", "").startswith("finance_v2.advance_"):
            return HTTPException(status_code=http_status, detail={"error_key": exc.error_key})
        return HTTPException(status_code=http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


class MeteredExpensePreviewRequest(BaseModel):
    """Strict request payload for previewing a submeter-based expense allocation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    allocation_profile_uuid: str = Field(..., min_length=1, max_length=64)
    bill_type: Literal["estimate", "settlement", "έναντι", "εκκαθαριστικός"] = "settlement"
    reading_date: date
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    readings_by_apartment_uuid: dict[str, Decimal] = Field(..., min_length=1)
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    period_start: date | None = None
    period_end: date | None = None
    exclude_expense_uuid: str | None = Field(default=None, min_length=1, max_length=64)


class MeteredExpenseLinePreviewOut(BaseModel):
    """Single participant line in a submeter expense preview."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str
    meter_uuid: str
    meter_code: str
    unit: str
    base_reading_uuid: str
    previous_reading: Decimal
    previous_reading_date: date
    current_reading: Decimal
    rollover_max: Decimal | None = None
    consumption_delta: Decimal
    allocated_share_pct: Decimal
    allocated_amount: Decimal
    replaced: bool = False
    rolled_over: bool = False


class MeteredExpensePreviewOut(BaseModel):
    """Deterministic submeter allocation preview response."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str
    profile_uuid: str
    bill_type: str
    normalized_bill_type: Literal["estimate", "settlement"]
    reading_date: date
    period_start: date | None = None
    period_end: date | None = None
    amount: Decimal
    currency: str
    total_delta: Decimal
    preview_fingerprint: str
    lines: list[MeteredExpenseLinePreviewOut]


class MeteredExpenseIssueRequest(BaseModel):
    """Strict request payload for issuing a submeter-based expense bill."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    building_uuid: str = Field(..., min_length=1, max_length=64)
    allocation_profile_uuid: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=200)
    billing_year: int = Field(..., ge=2000, le=2100)
    billing_month: int = Field(..., ge=1, le=12)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    reading_bill_type: Literal["estimate", "settlement", "έναντι", "εκκαθαριστικός"] = "settlement"
    reading_date: date
    readings_by_apartment_uuid: dict[str, Decimal] = Field(..., min_length=1)
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    payer_responsibility: Literal["tenant", "owner", "shared"] = "tenant"
    collection_mode: Literal["common_charges", "standalone"] | None = None
    period_start: date | None = None
    period_end: date | None = None
    due_date: date | None = None
    preview_fingerprint: str | None = Field(default=None, min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)
    origin_type: str = Field(default="manual", min_length=1, max_length=64)


class MeteredExpenseIssueOut(BaseModel):
    """Issued submeter expense bill paired with its frozen allocation preview."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    expense: ExpenseBillOut
    preview: MeteredExpensePreviewOut


class ExpenseMeteredCorrectionRequest(BaseModel):
    """Strict request payload for issuing an explicit metered expense correction."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(..., min_length=1, max_length=500)
    reading_bill_type: Literal["estimate", "settlement", "έναντι", "εκκαθαριστικός"] = "settlement"
    reading_date: date
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    readings_by_apartment_uuid: dict[str, Decimal] = Field(..., min_length=1)
    period_start: date | None = None
    period_end: date | None = None
    preview_fingerprint: str | None = Field(default=None, min_length=1, max_length=128)


class ExpenseProviderPaymentCreate(BaseModel):
    """Strict request payload for recording a partial or full provider payment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    payment_date: date
    amount: Decimal = Field(..., gt=Decimal("0"))
    funding_source: Literal[
        "building_cash",
        "building_bank",
        "reserve_fund",
        "manager_personal",
        "third_party",
        "other",
    ] = "building_bank"
    payment_method: str = Field(default="bank_transfer", min_length=1, max_length=50)
    payer_name: str | None = Field(default=None, max_length=200)
    reference_code: str | None = Field(default=None, max_length=120)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)
    notes: str | None = Field(default=None, max_length=2000)


class ExpenseProviderPaymentOut(BaseModel):
    """Public UUID-only projection of a single provider payment entry."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    expense_uuid: str
    building_uuid: str
    payment_date: date
    amount: Decimal
    currency: str
    funding_source: str
    payment_method: str
    payer_name: str | None = None
    reference_code: str | None = None
    reverses_payment_uuid: str | None = None
    credit_source_uuid: str | None = None
    is_reversal: bool = False
    notes: str | None = None
    created_at: datetime | None = None


class ExpenseProviderPaymentSummaryOut(BaseModel):
    """Reconciled provider payment totals and entries for an expense bill."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    expense_uuid: str
    building_uuid: str
    currency: str
    bill_amount: Decimal
    paid_amount: Decimal
    outstanding_amount: Decimal
    status: str
    funding_totals: dict[str, Decimal]
    payments: list[ExpenseProviderPaymentOut]


class ExpenseProviderPaymentReverseRequest(BaseModel):
    """Strict request payload for an append-only reversal of a provider payment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(..., min_length=1, max_length=500)
    payment_date: date | None = None
    amount: Decimal | None = Field(default=None, gt=Decimal("0"))
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=120)
    reverse_credit_source_uuid: str | None = Field(default=None, min_length=1, max_length=64)


def _provider_payment_to_out(view: ProviderPaymentView) -> ExpenseProviderPaymentOut:
    p = view.payment
    return ExpenseProviderPaymentOut(
        public_uuid=p.public_uuid,
        expense_uuid=view.expense_uuid,
        building_uuid=view.building_uuid,
        payment_date=p.payment_date,
        amount=p.amount,
        currency=p.currency,
        funding_source=p.funding_source,
        payment_method=p.payment_method,
        payer_name=p.payer_name,
        reference_code=p.reference_code,
        reverses_payment_uuid=view.reverses_payment_uuid,
        credit_source_uuid=view.credit_source_uuid,
        is_reversal=view.is_reversal,
        notes=p.notes,
        created_at=p.created_at,
    )


def _provider_summary_to_out(summary: ProviderPaymentSummary) -> ExpenseProviderPaymentSummaryOut:
    return ExpenseProviderPaymentSummaryOut(
        expense_uuid=summary.expense_uuid,
        building_uuid=summary.building_uuid,
        currency=summary.currency,
        bill_amount=summary.bill_amount,
        paid_amount=summary.paid_amount,
        outstanding_amount=summary.outstanding_amount,
        status=summary.status,
        funding_totals=summary.funding_totals,
        payments=[_provider_payment_to_out(v) for v in summary.payments],
    )


def _preview_to_out(preview: MeteredAllocationPreview) -> MeteredExpensePreviewOut:
    return MeteredExpensePreviewOut(
        building_uuid=preview.building_uuid,
        profile_uuid=preview.profile_uuid,
        bill_type=preview.bill_type,
        normalized_bill_type=preview.normalized_bill_type,
        reading_date=preview.reading_date,
        period_start=preview.period_start,
        period_end=preview.period_end,
        amount=preview.amount,
        currency=preview.currency,
        total_delta=preview.total_delta,
        preview_fingerprint=preview.preview_fingerprint,
        lines=[
            MeteredExpenseLinePreviewOut(
                apartment_uuid=line.apartment_uuid,
                meter_uuid=line.meter_uuid,
                meter_code=line.meter_code,
                unit=line.unit,
                base_reading_uuid=line.base_reading_uuid,
                previous_reading=line.previous_reading,
                previous_reading_date=line.previous_reading_date,
                current_reading=line.current_reading,
                rollover_max=line.rollover_max,
                consumption_delta=line.consumption_delta,
                allocated_share_pct=line.allocated_share_pct,
                allocated_amount=line.allocated_amount,
                replaced=line.replaced,
                rolled_over=line.rolled_over,
            )
            for line in preview.lines
        ],
    )


def _expense_to_out(
    view: ExpenseView,
    *,
    building_repo: BuildingRepositoryPort | None = None,
) -> ExpenseBillOut:
    bill = view.bill
    payer_uuid_by_id: dict[int, str] = {}
    owner_uuid_by_id: dict[int, str] = {}
    if building_repo is not None and view.allocations:
        if bill.lease_id is not None and any(a.lease_payer_id is not None for a in view.allocations):
            payer_uuid_by_id = {
                lp.id: lp.public_uuid
                for lp in building_repo.list_lease_payers(
                    bill.lease_id, organization_id=bill.organization_id, active_only=False
                )
                if lp.id is not None
            }
        if bill.apartment_id is not None and any(a.unit_owner_id is not None for a in view.allocations):
            owner_uuid_by_id = {
                uo.id: uo.public_uuid
                for uo in building_repo.list_unit_owners_for_apartment(
                    bill.apartment_id, organization_id=bill.organization_id, active_only=False
                )
                if uo.id is not None
            }

    return ExpenseBillOut(
        public_uuid=bill.public_uuid,
        building_uuid=view.building_uuid,
        apartment_uuid=view.apartment_uuid,
        allocation_profile_uuid=view.allocation_profile_uuid,
        lease_uuid=view.lease_uuid,
        title=bill.title,
        category=bill.category,
        billing_year=bill.billing_year,
        billing_month=bill.billing_month,
        amount_base=bill.amount_base,
        currency=bill.base_currency,
        payer_responsibility=bill.payer_responsibility,
        collection_mode="standalone" if bill.collection_mode == "standalone" else "common_charges",
        status="draft" if bill.status == "draft" else ("void" if bill.status == "void" else "issued"),
        silo="ownership" if bill.silo == "ownership" else "building",
        bill_type=view.bill_type,
        include_in_monthly_sheet=(bill.collection_mode == "common_charges"),
        entry_direction="refund" if bill.entry_direction == "refund" else "charge",
        origin_type=bill.origin_type,
        manual_override=bill.manual_override,
        desync_warning=view.desync_warning,
        bill_date=bill.bill_date,
        due_date=bill.due_date,
        reminder_start_date=bill.reminder_start_date,
        provider_paid_date=bill.provider_paid_date,
        has_receipt=bool(bill.receipt_document_path),
        notes=bill.notes,
        allocations=[
            ExpenseAllocationOut(
                public_uuid=a.public_uuid,
                lease_payer_uuid=payer_uuid_by_id.get(a.lease_payer_id) if a.lease_payer_id is not None else None,
                unit_owner_uuid=owner_uuid_by_id.get(a.unit_owner_id) if a.unit_owner_id is not None else None,
                payer_responsibility=a.payer_responsibility,
                payer_name=a.payer_name,
                share_pct=a.share_pct,
                currency=a.currency,
                amount_due=a.amount_due,
                paid_amount=a.amount_paid,
                balance_due=a.balance_due,
                status=a.status,
                due_date=a.due_date,
            )
            for a in view.allocations
        ],
        created_at=bill.created_at,
    )
