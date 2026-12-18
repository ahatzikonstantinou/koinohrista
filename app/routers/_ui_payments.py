"""Thin FastAPI v2 wrapper delegating Quick Payments to hexagonal ``PaymentService``."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.engines import quantize_money
from app.iam.interfaces import ActorContext
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters._units_models import QuickActionTargetType
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services._payment_auth import (
    PaymentError,
    PaymentValidationError,
    clean_optional_str,
    normalize_idempotency_key as _service_normalize_idempotency_key,
    parse_positive_money,
    validate_payment_method,
)
from app.services.payment_service import PaymentService


class QuickPaymentRequest(BaseModel):
    """Validated payload for 1-tap / delayed-commit Quick Payment recording."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    apartment_uuid: str = Field(..., min_length=1, max_length=64)
    amount: Decimal
    payment_date: date | None = None
    payment_method: str = Field(default="bank_transfer", min_length=1, max_length=32)
    target_type: QuickActionTargetType = "mixed"
    target_uuid: str | None = Field(default=None, max_length=64)
    year: int | None = Field(default=None, ge=1900, le=2200)
    month: int | None = Field(default=None, ge=1, le=12)
    payer_type: Literal["tenant", "co_tenant", "third_party", "owner"] | None = None
    lease_payer_uuid: str | None = Field(default=None, max_length=64)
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
    def _validate_amount(cls, value: Any) -> Decimal:
        try:
            return parse_positive_money(value, field_name="amount")
        except PaymentValidationError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("payment_method")
    @classmethod
    def _validate_method(cls, value: str) -> str:
        try:
            return validate_payment_method(value)
        except PaymentValidationError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("target_uuid", "lease_payer_uuid", "unit_owner_uuid", "reference_code", "notes")
    @classmethod
    def _clean_optional_fields(cls, value: str | None) -> str | None:
        try:
            return clean_optional_str(value, max_len=1000, field_name="field")
        except PaymentValidationError as exc:
            raise ValueError(str(exc)) from exc


class QuickPaymentAllocationOut(BaseModel):
    """Single allocation line produced by Quick Payment recording."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    allocation_uuid: str
    target_type: str
    target_uuid: str | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    allocated_amount: Decimal


class QuickPaymentResponse(BaseModel):
    """Response returned after recording (or idempotently replaying) a Quick Payment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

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


def execute_quick_payment(
    *,
    payload: QuickPaymentRequest,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    policy_engine: SiloPolicyEngine,
    idempotency_key: str | None = None,
    ip_address: str | None = None,
    as_of: datetime | None = None,
) -> QuickPaymentResponse:
    """Delegate Quick Payment recording to ``PaymentService`` and project API response."""
    svc = PaymentService(
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        policy_engine=policy_engine,
        now_fn=(lambda: as_of) if as_of is not None else None,
    )
    try:
        view = svc.record_payment(
            actor,
            apartment_uuid=payload.apartment_uuid,
            amount=payload.amount,
            payment_date=payload.payment_date,
            payment_method=payload.payment_method,
            target_type=payload.target_type,
            target_uuid=payload.target_uuid,
            year=payload.year,
            month=payload.month,
            payer_type=payload.payer_type,
            lease_payer_uuid=payload.lease_payer_uuid,
            unit_owner_uuid=payload.unit_owner_uuid,
            reference_code=payload.reference_code,
            notes=payload.notes,
            idempotency_key=idempotency_key,
            audit_action="quick_payment_recorded",
            ip_address=ip_address,
        )
    except PaymentError as exc:
        raise HTTPException(status_code=exc.http_status, detail=str(exc)) from exc

    return QuickPaymentResponse(
        payment_uuid=view.payment.public_uuid,
        apartment_uuid=view.apartment_uuid,
        building_uuid=view.building_uuid,
        amount=quantize_money(view.payment.amount_base, decimals=2),
        currency=view.payment.base_currency,
        payment_date=view.payment.payment_date,
        payment_method=view.payment.payment_method,
        payer_type=view.payment.payer_type,
        verification_status=view.payment.verification_status,
        idempotency_key=view.idempotency_key,
        idempotent_replay=view.idempotent_replay,
        allocations=tuple(
            QuickPaymentAllocationOut(
                allocation_uuid=a.allocation.public_uuid,
                target_type=a.allocation.target_type,
                target_uuid=a.target_uuid,
                billing_year=a.allocation.billing_year,
                billing_month=a.allocation.billing_month,
                allocated_amount=quantize_money(a.allocation.allocated_amount, decimals=2),
            )
            for a in view.allocations
        ),
    )
