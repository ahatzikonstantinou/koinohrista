"""Thin FastAPI v2 wrapper delegating UI Uncollected view & Quick Payments to hexagonal services."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.engines import quantize_money
from app.engines._common import EngineError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import PaymentsPresenter, PaymentsViewModel
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services._payment_auth import (
    TENANT_PAYMENT_ROLES, PaymentError, PaymentValidationError, clean_optional_str,
    normalize_idempotency_key as _service_normalize_idempotency_key, validate_payment_method,
)
from app.services._property_auth import normalize_uuid_or_404, resolve_org_and_user
from app.services.advance_service import AdvanceError, AdvanceService
from app.services.payment_service import PaymentService

QuickPaymentTargetLiteral = Literal[
    "common_charge_assessment", "specific_bill", "expense_allocation", "rent", "advance_commitment"
]
UncollectedKindLiteral = Literal["all", "common_charges", "standalone", "advances"]
_Frozen = ConfigDict(frozen=True, extra="forbid")


class QuickPaymentRequest(BaseModel):
    """Validated payload for 1-tap / delayed-commit Quick Payment & Advance Collection recording."""

    model_config = _Frozen
    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    amount: Decimal = Field(gt=0)
    payment_date: date | None = None
    payment_method: str = Field(default="bank_transfer", min_length=1, max_length=32)
    target_type: QuickPaymentTargetLiteral
    target_uuid: str = Field(min_length=1, max_length=64, pattern=r"\S")
    advance_request_uuid: str | None = Field(default=None, max_length=64)
    year: int | None = Field(default=None, ge=1900, le=2200)
    month: int | None = Field(default=None, ge=1, le=12)
    payer_type: Literal["tenant", "co_tenant", "third_party", "owner"] | None = None
    lease_payer_uuid: str | None = Field(default=None, max_length=64)
    tenant_declaration: bool = False
    unit_owner_uuid: str | None = Field(default=None, max_length=64)
    reference_code: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("apartment_uuid")
    @classmethod
    def _clean_apartment_uuid(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("apartment_uuid must not be empty.")
        return cleaned

    @field_validator("amount", mode="before")
    @classmethod
    def _validate_amount(cls, value: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError("amount must be numeric.")
        return value

    @field_validator("payment_method")
    @classmethod
    def _validate_method(cls, value: str) -> str:
        try:
            return validate_payment_method(value)
        except PaymentValidationError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("advance_request_uuid", "lease_payer_uuid", "unit_owner_uuid", "reference_code", "notes")
    @classmethod
    def _clean_optional_fields(cls, value: str | None) -> str | None:
        try:
            return clean_optional_str(value, max_len=1000, field_name="field")
        except PaymentValidationError as exc:
            raise ValueError(str(exc)) from exc

    @model_validator(mode="after")
    def _validate_exclusive_payer_refs(self) -> QuickPaymentRequest:
        if self.lease_payer_uuid is not None and self.unit_owner_uuid is not None:
            raise ValueError("Specify at most one of lease_payer_uuid or unit_owner_uuid.")
        return self


class QuickPaymentAllocationOut(BaseModel):
    model_config = _Frozen
    allocation_uuid: str
    target_type: str
    target_uuid: str | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    allocated_amount: Decimal


class QuickPaymentResponse(BaseModel):
    model_config = _Frozen
    payment_uuid: str
    apartment_uuid: str
    building_uuid: str
    amount: Decimal
    currency: str
    payment_date: date
    payment_method: str
    payer_type: str
    verification_status: str
    idempotency_key: str | None = None
    idempotent_replay: bool = False
    allocations: tuple[QuickPaymentAllocationOut, ...] = ()


def normalize_idempotency_key(raw_key: str | None) -> str | None:
    """Validate optional ``Idempotency-Key`` HTTP header."""
    try:
        return _service_normalize_idempotency_key(raw_key)
    except PaymentValidationError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc


def present_ui_payments(
    *,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    finance_repo: FinanceLedgerRepositoryPort,
    policy_engine: SiloPolicyEngine,
    building_uuid: str,
    year: int | None = None,
    month: int | None = None,
    scope: Literal["period", "year", "range", "all"] = "period",
    date_from: date | None = None,
    date_to: date | None = None,
    billing_year: int | None = None,
    billing_month: int | None = None,
    verification_status: str | None = None,
    apartment_uuid: str | None = None,
    lease_payer_uuid: str | None = None,
    unit_owner_uuid: str | None = None,
    payment_domain: str | None = None,
    uncollected_kind: UncollectedKindLiteral | None = None,
) -> PaymentsViewModel:
    """Assemble Silo-scoped Payer Ledger & Uncollected ViewModel with optional kind filtering."""
    presenter = PaymentsPresenter(
        iam_repo=iam_repo, building_repo=building_repo, ledger_repo=ledger_repo,
        policy_engine=policy_engine, finance_repo=finance_repo,
    )
    try:
        vm = presenter.present(
            actor, building_uuid=building_uuid, year=year, month=month, scope=scope,
            date_from=date_from, date_to=date_to, billing_year=billing_year,
            billing_month=billing_month, verification_status=verification_status,
            apartment_uuid=apartment_uuid, lease_payer_uuid=lease_payer_uuid,
            unit_owner_uuid=unit_owner_uuid, payment_domain=payment_domain,
        )
    except SiloAccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found") from exc
    except EngineError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc

    if uncollected_kind in (None, "all"):
        return vm
    if uncollected_kind in ("common_charges", "standalone"):
        return vm.model_copy(update={
            "open_receivables": tuple(r for r in vm.open_receivables if r.collection_mode == uncollected_kind),
            "earmarked_advances": (),
        })
    return vm.model_copy(update={"open_receivables": ()})


def _execute_advance_quick_collection(
    *,
    payload: QuickPaymentRequest,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    finance_repo: FinanceLedgerRepositoryPort,
    policy_engine: SiloPolicyEngine,
    idempotency_key: str | None,
    ip_address: str | None,
    as_of: datetime | None,
) -> QuickPaymentResponse:
    if actor.is_magic_link or actor.active_role in TENANT_PAYMENT_ROLES:
        raise SiloAccessDeniedError("Target not found.")
    org, _, _ = resolve_org_and_user(actor=actor, iam_repo=iam_repo)
    assert org.id is not None
    commitment = finance_repo.get_advance_commitment_by_uuid(
        normalize_uuid_or_404(payload.target_uuid), organization_id=org.id
    )
    if commitment is None or commitment.id is None:
        raise SiloAccessDeniedError("Target not found.")
    rel = commitment.relationship
    bld = building_repo.get_building_by_id(rel.building_id, organization_id=org.id)
    apt = building_repo.get_apartment_by_uuid(normalize_uuid_or_404(payload.apartment_uuid), organization_id=org.id)
    if bld is None or apt is None or apt.id != rel.apartment_id:
        raise SiloAccessDeniedError("Target not found.")
    req = next((r for r in finance_repo.list_advance_requests(organization_id=org.id, building_id=rel.building_id) if r.id == commitment.advance_request_id), None)
    if req is None or (payload.advance_request_uuid is not None and normalize_uuid_or_404(payload.advance_request_uuid) != req.public_uuid):
        raise SiloAccessDeniedError("Target not found.")
    if payload.lease_payer_uuid is not None:
        norm_lp = normalize_uuid_or_404(payload.lease_payer_uuid)
        if rel.lease_id is None or rel.lease_payer_id is None or not any(
            lp.id == rel.lease_payer_id and lp.public_uuid == norm_lp
            for lp in building_repo.list_lease_payers(rel.lease_id, organization_id=org.id, active_only=False)
        ):
            raise SiloAccessDeniedError("Target not found.")
    if payload.unit_owner_uuid is not None:
        norm_own = normalize_uuid_or_404(payload.unit_owner_uuid)
        if rel.unit_owner_id is None or not any(
            o.id == rel.unit_owner_id and o.public_uuid == norm_own
            for o in building_repo.list_unit_owners_for_apartment(rel.apartment_id, organization_id=org.id, active_only=False)
        ):
            raise SiloAccessDeniedError("Target not found.")

    is_replay = idempotency_key is not None and any(
        p.idempotency_operation == "advance_collection" and p.idempotency_key == idempotency_key
        for p in finance_repo.list_payments_for_relationship(organization_id=org.id, relationship=rel)
    )
    eff_date = payload.payment_date or (as_of.date() if as_of is not None else date.today())
    if not is_replay and req.status == "issued":
        q_amount = quantize_money(payload.amount, currency=req.currency)
        remaining = quantize_money(max(Decimal("0"), commitment.requested_amount - commitment.collected_amount), currency=req.currency)
        if q_amount != payload.amount or q_amount > remaining:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Invalid or excess advance collection amount.",
            )

    adv_svc = AdvanceService(
        finance_repo=finance_repo, ledger_repo=ledger_repo, building_repo=building_repo,
        iam_repo=iam_repo, policy_engine=policy_engine, now_fn=(lambda: as_of) if as_of is not None else None,
    )
    try:
        res = adv_svc.record_collection(
            actor, request_uuid=req.public_uuid, commitment_uuid=commitment.public_uuid,
            amount=payload.amount, payment_date=eff_date, payment_method=payload.payment_method,
            reference_code=payload.reference_code, notes=payload.notes,
            idempotency_key=idempotency_key, ip_address=ip_address,
        )
    except AdvanceError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc

    return QuickPaymentResponse(
        payment_uuid=res.payment.public_uuid, apartment_uuid=apt.public_uuid, building_uuid=bld.public_uuid,
        amount=quantize_money(res.payment.amount_base, currency=res.payment.base_currency),
        currency=res.payment.base_currency, payment_date=res.payment.payment_date,
        payment_method=res.payment.payment_method, payer_type=res.payment.payer_type,
        verification_status=res.payment.verification_status, idempotency_key=idempotency_key,
        idempotent_replay=is_replay,
        allocations=(QuickPaymentAllocationOut(
            allocation_uuid=res.allocation.public_uuid, target_type="advance_commitment",
            target_uuid=res.commitment.public_uuid, billing_year=payload.year, billing_month=payload.month,
            allocated_amount=quantize_money(res.allocation.allocated_amount, currency=res.payment.base_currency),
        ),),
    )


def execute_quick_payment(
    *,
    payload: QuickPaymentRequest,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    policy_engine: SiloPolicyEngine,
    rent_repo: RentRepositoryPort,
    finance_repo: FinanceLedgerRepositoryPort | None = None,
    idempotency_key: str | None = None,
    ip_address: str | None = None,
    as_of: datetime | None = None,
) -> QuickPaymentResponse:
    """Delegate Quick Payment or earmarked Advance Collection to hexagonal services."""
    if payload.target_type == "advance_commitment":
        if finance_repo is None:
            raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Finance repository unavailable.")
        return _execute_advance_quick_collection(
            payload=payload, actor=actor, iam_repo=iam_repo, building_repo=building_repo,
            ledger_repo=ledger_repo, finance_repo=finance_repo, policy_engine=policy_engine,
            idempotency_key=idempotency_key, ip_address=ip_address, as_of=as_of,
        )

    effective_target_type: Literal["common_charge_assessment", "specific_bill", "rent"] = (
        "specific_bill" if payload.target_type == "expense_allocation" else payload.target_type
    )
    svc = PaymentService(
        ledger_repo=ledger_repo, building_repo=building_repo, iam_repo=iam_repo,
        finance_repo=finance_repo,
        policy_engine=policy_engine, rent_repo=rent_repo, now_fn=(lambda: as_of) if as_of is not None else None,
    )
    try:
        view = svc.record_payment(
            actor, apartment_uuid=payload.apartment_uuid, amount=payload.amount,
            payment_date=payload.payment_date, payment_method=payload.payment_method,
            target_type=effective_target_type, selected_amounts={payload.target_uuid: payload.amount},
            year=payload.year, month=payload.month, payer_type=payload.payer_type,
            lease_payer_uuid=payload.lease_payer_uuid, unit_owner_uuid=payload.unit_owner_uuid,
            reference_code=payload.reference_code, notes=payload.notes, idempotency_key=idempotency_key,
            audit_action="quick_payment_recorded", ip_address=ip_address,
        )
    except PaymentError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc

    return QuickPaymentResponse(
        payment_uuid=view.payment.public_uuid, apartment_uuid=view.apartment_uuid, building_uuid=view.building_uuid,
        amount=quantize_money(view.payment.amount_base, currency=view.payment.base_currency),
        currency=view.payment.base_currency, payment_date=view.payment.payment_date,
        payment_method=view.payment.payment_method, payer_type=view.payment.payer_type,
        verification_status=view.payment.verification_status, idempotency_key=view.idempotency_key,
        idempotent_replay=view.idempotent_replay,
        allocations=tuple(
            QuickPaymentAllocationOut(
                allocation_uuid=a.allocation.public_uuid, target_type=a.allocation.target_type,
                target_uuid=a.target_uuid, billing_year=a.allocation.billing_year,
                billing_month=a.allocation.billing_month,
                allocated_amount=quantize_money(a.allocation.allocated_amount, currency=view.payment.base_currency),
            )
            for a in view.allocations
        ),
    )
