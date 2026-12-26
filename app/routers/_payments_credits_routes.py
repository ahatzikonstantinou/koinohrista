"""Static ``/api/v2/payments/credits*`` and ``/api/v2/payments/inter-silo-settlements*`` routes.

Registered strictly BEFORE dynamic ``/{payment_uuid}`` routes in ``app/routers/payments.py``.
All endpoints are synchronous ``def`` handlers enforcing 3-Silo RBAC (and Dual-Silo checks for
inter-silo settlements), Zero Enumeration (HTTP 404), ``Idempotency-Key`` replay/409 protection,
strict ISO 4217 precision, and ``public_uuid`` identifiers only.
"""

from __future__ import annotations

from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.database import get_db
from app.domain.ledger import CreditEntryRecord, CreditSourceRecord, InterSiloSettlementRecord
from app.engines._common import EngineError, quantize_money
from app.iam.dependencies import (
    get_building_repository, get_current_actor, get_iam_repository,
    get_rent_repository, get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort
from app.routers._ingestion_deps import get_ledger_repository
from app.schemas.finance import (
    CreditApplyRequest, CreditRefundRequest,
    InterSiloSettlementCashRequest, InterSiloSettlementOut,
)
from app.services._property_auth import normalize_uuid_or_404, resolve_org_and_user
from app.services.credit_service import (
    CreditError, CreditNotFoundError, CreditService, CreditSourceSummary, CreditValidationError,
)
from app.services.inter_silo_settlement import InterSiloSettlementService

router = APIRouter()
_Frozen = ConfigDict(frozen=True, extra="forbid")


class CreditEntryOut(BaseModel):
    model_config = _Frozen
    public_uuid: str
    credit_source_uuid: str
    entry_type: Literal["application", "refund", "reversal"]
    amount_base: Decimal
    currency: str
    effective_date: date
    target_type: str | None = None
    target_uuid: str | None = None
    counterpart_ref: str | None = None
    reverses_entry_uuid: str | None = None
    notes: str | None = None
    created_at: datetime | None = None


class CreditSourceSummaryOut(BaseModel):
    model_config = _Frozen
    public_uuid: str
    source_type: str
    silo: Literal["building", "ownership", "tenancy"]
    currency: str
    effective_date: date
    original_amount: Decimal
    applied_amount: Decimal
    refunded_amount: Decimal
    reversed_source_amount: Decimal
    available_amount: Decimal
    is_restricted: bool
    is_eligible_free_credit: bool
    notes: str | None = None
    created_at: datetime | None = None


class CreditSourceReverseRequest(BaseModel):
    model_config = _Frozen
    reason: str = Field(..., min_length=1, max_length=500)
    amount_base: Decimal | None = Field(default=None, gt=Decimal("0"))
    reversal_date: date | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class CreditEntryReverseRequest(BaseModel):
    model_config = _Frozen
    reason: str = Field(..., min_length=1, max_length=500)
    reversal_date: date | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class InterSiloSettleRequest(BaseModel):
    model_config = _Frozen
    credit_source_uuid: str = Field(..., min_length=1, max_length=64)
    target_type: Literal["common_charge_assessment", "expense_allocation", "rent_charge_payer"]
    target_uuid: str = Field(..., min_length=1, max_length=64)
    amount_base: Decimal = Field(..., gt=Decimal("0"))
    currency: str = Field(default="EUR", min_length=3, max_length=3)
    settlement_date: date
    beneficiary_unit_owner_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    notes: str | None = Field(default=None, max_length=2000)


class InterSiloReverseRequest(BaseModel):
    model_config = _Frozen
    reason: str = Field(..., min_length=1, max_length=500)
    reversal_date: date | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


def get_finance_repository(db: Session = Depends(get_db)) -> FinanceLedgerRepositoryPort:
    return SQLAlchemyFinanceRepository(db)


def _client_ip(request: Request) -> str | None:
    return request.client.host if request.client is not None and request.client.host else None


def _handle_credit_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (SiloAccessDeniedError, CreditNotFoundError)):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    if isinstance(exc, (CreditError, EngineError)):
        return HTTPException(status_code=getattr(exc, "http_status", status.HTTP_400_BAD_REQUEST), detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _get_credit_service(
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> CreditService:
    return CreditService(
        finance_repo=finance_repo, ledger_repo=ledger_repo, building_repo=building_repo,
        iam_repo=iam_repo, rent_repo=rent_repo, policy_engine=policy_engine,
    )


def _get_inter_silo_service(
    finance_repo: Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)],
    ledger_repo: Annotated[LedgerRepositoryPort, Depends(get_ledger_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    rent_repo: Annotated[RentRepositoryPort, Depends(get_rent_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> InterSiloSettlementService:
    return InterSiloSettlementService(
        finance_repo=finance_repo, ledger_repo=ledger_repo, building_repo=building_repo,
        iam_repo=iam_repo, rent_repo=rent_repo, policy_engine=policy_engine,
    )


ActorDep = Annotated[ActorContext, Depends(get_current_actor)]
DbDep = Annotated[Session, Depends(get_db)]
FinanceDep = Annotated[FinanceLedgerRepositoryPort, Depends(get_finance_repository)]
IamDep = Annotated[IAMRepositoryPort, Depends(get_iam_repository)]
BldDep = Annotated[BuildingRepositoryPort, Depends(get_building_repository)]
CreditSvcDep = Annotated[CreditService, Depends(_get_credit_service)]
InterSiloSvcDep = Annotated[InterSiloSettlementService, Depends(_get_inter_silo_service)]
IdemHeader = Annotated[str | None, Header(alias="Idempotency-Key")]


def _summary_to_out(summary: CreditSourceSummary) -> CreditSourceSummaryOut:
    src = summary.source
    return CreditSourceSummaryOut(
        public_uuid=src.public_uuid, source_type=src.source_type, silo=src.relationship.silo,
        currency=src.currency, effective_date=src.effective_date,
        original_amount=summary.original_amount, applied_amount=summary.applied_amount,
        refunded_amount=summary.refunded_amount, reversed_source_amount=summary.reversed_source_amount,
        available_amount=summary.available_amount, is_restricted=src.is_restricted,
        is_eligible_free_credit=summary.is_eligible_free_credit, notes=src.notes, created_at=src.created_at,
    )


def _entry_to_out(entry: CreditEntryRecord, *, source_uuid: str, reverses_entry_uuid: str | None = None) -> CreditEntryOut:
    return CreditEntryOut(
        public_uuid=entry.public_uuid, credit_source_uuid=source_uuid, entry_type=entry.entry_type,
        amount_base=quantize_money(entry.amount, currency=entry.currency), currency=entry.currency,
        effective_date=entry.effective_date,
        target_type=entry.target.target_type if entry.target is not None else None,
        target_uuid=entry.target.target_uuid if entry.target is not None else None,
        counterpart_ref=entry.counterpart_ref, reverses_entry_uuid=reverses_entry_uuid,
        notes=entry.notes, created_at=entry.created_at,
    )


def _source_to_summary_out(src: CreditSourceRecord) -> CreditSourceSummaryOut:
    zero = quantize_money(Decimal("0"), currency=src.currency)
    amt = quantize_money(src.original_amount, currency=src.currency)
    return CreditSourceSummaryOut(
        public_uuid=src.public_uuid, source_type=src.source_type, silo=src.relationship.silo,
        currency=src.currency, effective_date=src.effective_date,
        original_amount=amt, applied_amount=zero, refunded_amount=zero, reversed_source_amount=zero,
        available_amount=zero if src.reverses_source_id is not None else amt,
        is_restricted=src.is_restricted, is_eligible_free_credit=src.reverses_source_id is None and not src.is_restricted,
        notes=src.notes, created_at=src.created_at,
    )


def _settlement_to_out(
    row: InterSiloSettlementRecord, *, finance_repo: FinanceLedgerRepositoryPort,
    entries_by_id: dict[int, CreditEntryRecord] | None = None,
    source_uuid: str | None = None, target_type: str | None = None, target_uuid: str | None = None,
) -> InterSiloSettlementOut:
    resolved_src_uuid, resolved_tgt_type, resolved_tgt_uuid = source_uuid or "", target_type or "", target_uuid or ""
    if not resolved_src_uuid or not resolved_tgt_type or not resolved_tgt_uuid:
        pool = entries_by_id if entries_by_id is not None else {
            e.id: e for e in finance_repo.list_credit_entries(organization_id=row.organization_id) if e.id is not None
        }
        entry = pool.get(row.credit_entry_id)
        if entry is not None:
            if not resolved_tgt_type and entry.target is not None:
                resolved_tgt_type = entry.target.target_type
            if not resolved_tgt_uuid and entry.target is not None:
                resolved_tgt_uuid = entry.target.target_uuid
            if not resolved_src_uuid:
                src = finance_repo.get_credit_source_by_id(entry.credit_source_id, organization_id=row.organization_id)
                resolved_src_uuid = src.public_uuid if src is not None else ""
    return InterSiloSettlementOut(
        public_uuid=row.public_uuid, counterpart_group_uuid=row.counterpart_group_uuid,
        credit_source_uuid=resolved_src_uuid, target_type=resolved_tgt_type, target_uuid=resolved_tgt_uuid,
        from_silo=row.from_silo, to_silo=row.to_silo,
        amount_base=quantize_money(row.amount, currency=row.currency), currency=row.currency,
        cash_status=row.cash_status, settlement_date=row.effective_date,
        cash_settled_at=row.cash_settled_at, created_at=row.created_at,
    )


def _check_currency_match(expected: str, provided: str) -> None:
    norm = provided.strip().upper()
    if norm != expected.strip().upper():
        raise CreditValidationError(f"Currency mismatch: expected {expected}, got {norm}.")


@router.get("/credits/sources/{credit_source_uuid}", response_model=CreditSourceSummaryOut)
def get_credit_source_summary(
    request: Request, credit_source_uuid: str, actor: ActorDep, service: CreditSvcDep,
) -> CreditSourceSummaryOut:
    """Return reconciled balances for one authorized credit source (404 on denied/foreign UUID)."""
    try:
        summary = service.get_credit_source_summary(actor, credit_source_uuid, ip_address=_client_ip(request))
    except (SiloAccessDeniedError, CreditError, EngineError) as exc:
        raise _handle_credit_error(exc) from exc
    return _summary_to_out(summary)


@router.post("/credits/apply", response_model=CreditEntryOut, status_code=status.HTTP_201_CREATED)
def apply_credit(
    request: Request, payload: CreditApplyRequest, actor: ActorDep, db: DbDep,
    finance_repo: FinanceDep, iam_repo: IamDep, service: CreditSvcDep,
    idempotency_key_header: IdemHeader = None,
) -> CreditEntryOut:
    """Apply available free credit to a matching open receivable inside one relationship."""
    try:
        entry = service.apply_credit(
            actor, credit_source_uuid=payload.credit_source_uuid,
            target_type=payload.target_type, target_uuid=payload.target_uuid,
            amount=payload.amount_base, effective_date=payload.entry_date,
            idempotency_key=payload.idempotency_key or idempotency_key_header,
            notes=payload.notes, ip_address=_client_ip(request),
        )
        _check_currency_match(entry.currency, payload.currency)
        org, _, _ = resolve_org_and_user(actor=actor, iam_repo=iam_repo)
        assert org.id is not None
        src = finance_repo.get_credit_source_by_id(entry.credit_source_id, organization_id=org.id)
    except (SiloAccessDeniedError, CreditError, EngineError) as exc:
        db.rollback()
        raise _handle_credit_error(exc) from exc
    db.commit()
    return _entry_to_out(entry, source_uuid=src.public_uuid if src is not None else payload.credit_source_uuid)


@router.post("/credits/refund", response_model=CreditEntryOut, status_code=status.HTTP_201_CREATED)
def refund_credit(
    request: Request, payload: CreditRefundRequest, actor: ActorDep, db: DbDep,
    finance_repo: FinanceDep, iam_repo: IamDep, service: CreditSvcDep,
    idempotency_key_header: IdemHeader = None,
) -> CreditEntryOut:
    """Refund available free credit back to the payer."""
    note_parts = [p for p in (
        payload.notes,
        f"method={payload.payment_method}" if payload.payment_method else None,
        f"ref={payload.reference_code}" if payload.reference_code else None,
    ) if p]
    try:
        entry = service.refund_credit(
            actor, credit_source_uuid=payload.credit_source_uuid, amount=payload.amount_base,
            effective_date=payload.refund_date,
            idempotency_key=payload.idempotency_key or idempotency_key_header,
            notes="; ".join(note_parts) if note_parts else None, ip_address=_client_ip(request),
        )
        _check_currency_match(entry.currency, payload.currency)
        org, _, _ = resolve_org_and_user(actor=actor, iam_repo=iam_repo)
        assert org.id is not None
        src = finance_repo.get_credit_source_by_id(entry.credit_source_id, organization_id=org.id)
    except (SiloAccessDeniedError, CreditError, EngineError) as exc:
        db.rollback()
        raise _handle_credit_error(exc) from exc
    db.commit()
    return _entry_to_out(entry, source_uuid=src.public_uuid if src is not None else payload.credit_source_uuid)


@router.post("/credits/sources/{credit_source_uuid}/reverse", response_model=CreditSourceSummaryOut, status_code=status.HTTP_201_CREATED)
def reverse_credit_source(
    request: Request, credit_source_uuid: str, payload: CreditSourceReverseRequest,
    actor: ActorDep, db: DbDep, service: CreditSvcDep, idempotency_key_header: IdemHeader = None,
) -> CreditSourceSummaryOut:
    """Append a reversal credit source up to its currently available balance."""
    try:
        rev_src = service.reverse_credit_source(
            actor, credit_source_uuid=credit_source_uuid, reason=payload.reason,
            amount=payload.amount_base, effective_date=payload.reversal_date,
            idempotency_key=payload.idempotency_key or idempotency_key_header,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, CreditError, EngineError) as exc:
        db.rollback()
        raise _handle_credit_error(exc) from exc
    db.commit()
    return _source_to_summary_out(rev_src)


@router.post("/credits/entries/{credit_entry_uuid}/reverse", response_model=CreditEntryOut, status_code=status.HTTP_201_CREATED)
def reverse_credit_entry(
    request: Request, credit_entry_uuid: str, payload: CreditEntryReverseRequest,
    actor: ActorDep, db: DbDep, finance_repo: FinanceDep, iam_repo: IamDep,
    service: CreditSvcDep, idempotency_key_header: IdemHeader = None,
) -> CreditEntryOut:
    """Append a compensating reversal entry and reopen any affected receivable."""
    try:
        rev_entry = service.reverse_credit_entry(
            actor, credit_entry_uuid=credit_entry_uuid, reason=payload.reason,
            effective_date=payload.reversal_date,
            idempotency_key=payload.idempotency_key or idempotency_key_header,
            ip_address=_client_ip(request),
        )
        org, _, _ = resolve_org_and_user(actor=actor, iam_repo=iam_repo)
        assert org.id is not None
        src = finance_repo.get_credit_source_by_id(rev_entry.credit_source_id, organization_id=org.id)
    except (SiloAccessDeniedError, CreditError, EngineError) as exc:
        db.rollback()
        raise _handle_credit_error(exc) from exc
    db.commit()
    return _entry_to_out(
        rev_entry, source_uuid=src.public_uuid if src is not None else "",
        reverses_entry_uuid=normalize_uuid_or_404(credit_entry_uuid),
    )


@router.get("/inter-silo-settlements", response_model=list[InterSiloSettlementOut])
def list_inter_silo_settlements(
    actor: ActorDep, finance_repo: FinanceDep, building_repo: BldDep, iam_repo: IamDep,
    service: InterSiloSvcDep, building_uuid: str | None = Query(default=None),
    cash_status: Literal["pending", "settled", "reversed"] | None = Query(default=None),
) -> list[InterSiloSettlementOut]:
    """List inter-silo settlements where the actor holds active dual-silo READ rights."""
    try:
        rows = service.list_inter_silo_settlements(actor, cash_status=cash_status)
        if building_uuid is not None:
            org, _, _ = resolve_org_and_user(actor=actor, iam_repo=iam_repo)
            assert org.id is not None
            bld = building_repo.get_building_by_uuid(normalize_uuid_or_404(building_uuid), organization_id=org.id)
            if bld is None or bld.id is None:
                raise SiloAccessDeniedError("Target not found.")
            rows = [r for r in rows if r.building_id == bld.id]
    except (SiloAccessDeniedError, CreditError, EngineError) as exc:
        raise _handle_credit_error(exc) from exc
    if not rows:
        return []
    entries_by_id = {
        e.id: e for e in finance_repo.list_credit_entries(organization_id=rows[0].organization_id) if e.id is not None
    }
    return [_settlement_to_out(r, finance_repo=finance_repo, entries_by_id=entries_by_id) for r in rows]


@router.post("/inter-silo-settlements", response_model=InterSiloSettlementOut, status_code=status.HTTP_201_CREATED)
def create_inter_silo_settlement(
    request: Request, payload: InterSiloSettleRequest, actor: ActorDep, db: DbDep,
    finance_repo: FinanceDep, service: InterSiloSvcDep, idempotency_key_header: IdemHeader = None,
) -> InterSiloSettlementOut:
    """Execute a manual cross-silo credit offset (``building`` <-> ``ownership``) under Dual-Silo WRITE."""
    try:
        res = service.settle_inter_silo(
            actor, credit_source_uuid=payload.credit_source_uuid,
            target_type=payload.target_type, target_uuid=payload.target_uuid,
            amount=payload.amount_base, effective_date=payload.settlement_date,
            beneficiary_unit_owner_uuid=payload.beneficiary_unit_owner_uuid,
            idempotency_key=payload.idempotency_key or idempotency_key_header,
            notes=payload.notes, ip_address=_client_ip(request),
        )
        _check_currency_match(res.currency, payload.currency)
    except (SiloAccessDeniedError, CreditError, EngineError) as exc:
        db.rollback()
        raise _handle_credit_error(exc) from exc
    db.commit()
    return _settlement_to_out(
        res.settlement, finance_repo=finance_repo,
        source_uuid=normalize_uuid_or_404(payload.credit_source_uuid),
        target_type=res.target_type, target_uuid=res.target_uuid,
    )


@router.get("/inter-silo-settlements/{settlement_uuid}", response_model=InterSiloSettlementOut)
def get_inter_silo_settlement(
    settlement_uuid: str, actor: ActorDep, finance_repo: FinanceDep, service: InterSiloSvcDep,
) -> InterSiloSettlementOut:
    """Return one inter-silo settlement only if actor passes Dual-Silo READ."""
    try:
        row = service.get_inter_silo_settlement(actor, settlement_uuid)
    except (SiloAccessDeniedError, CreditError, EngineError) as exc:
        raise _handle_credit_error(exc) from exc
    return _settlement_to_out(row, finance_repo=finance_repo)


@router.post("/inter-silo-settlements/{settlement_uuid}/cash", response_model=InterSiloSettlementOut)
def record_inter_silo_cash_settlement(
    request: Request, settlement_uuid: str, payload: InterSiloSettlementCashRequest,
    actor: ActorDep, db: DbDep, finance_repo: FinanceDep, service: InterSiloSvcDep,
) -> InterSiloSettlementOut:
    """Record actual cash transfer for a pending inter-silo credit settlement."""
    settled_at = datetime.combine(payload.settlement_date, time.min, tzinfo=timezone.utc)
    ref_parts = [p for p in (payload.reference_code, f"method={payload.payment_method}" if payload.payment_method else None) if p]
    reference = "; ".join(ref_parts)[:120] if ref_parts else None
    try:
        updated = service.record_cash_settlement(
            actor, settlement_uuid=settlement_uuid, settled_at=settled_at,
            reference=reference, ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, CreditError, EngineError) as exc:
        db.rollback()
        raise _handle_credit_error(exc) from exc
    db.commit()
    return _settlement_to_out(updated, finance_repo=finance_repo)


@router.post("/inter-silo-settlements/{settlement_uuid}/reverse", response_model=InterSiloSettlementOut)
def reverse_inter_silo_settlement(
    request: Request, settlement_uuid: str, payload: InterSiloReverseRequest,
    actor: ActorDep, db: DbDep, finance_repo: FinanceDep, service: InterSiloSvcDep,
    idempotency_key_header: IdemHeader = None,
) -> InterSiloSettlementOut:
    """Atomically reverse both sides of an unsettled inter-silo credit settlement."""
    try:
        updated, _ = service.reverse_inter_silo_settlement(
            actor, settlement_uuid=settlement_uuid, reason=payload.reason,
            effective_date=payload.reversal_date,
            idempotency_key=payload.idempotency_key or idempotency_key_header,
            ip_address=_client_ip(request),
        )
    except (SiloAccessDeniedError, CreditError, EngineError) as exc:
        db.rollback()
        raise _handle_credit_error(exc) from exc
    db.commit()
    return _settlement_to_out(updated, finance_repo=finance_repo)
