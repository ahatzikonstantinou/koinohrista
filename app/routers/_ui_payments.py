"""Quick-payment recording helper for FastAPI v2 Thin UI Router.

Enforces 3-Silo write authorization with HTTP 404 Zero Enumeration, strict Decimal
validation, DB-backed Idempotency-Key replay protection (including 409 payload mismatch
detection), assessment/statement reconciliation, and append-only IamAuditLog recording.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from fastapi import HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.iam import IamAuditLogRecord
from app.domain.ledger import CommonChargeAssessmentRecord, PaymentAllocationRecord, PaymentRecord
from app.engines import quantize_money
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters._helpers import (
    normalize_utc_datetime,
    resolve_building_silo_scope,
    resolve_org_and_user,
    resolve_period_bounds,
)
from app.presenters._units_assessments import is_owner_active_on
from app.presenters._units_models import QuickActionTargetType
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.routers._ui_payment_allocations import (
    normalize_uuid_or_404,
    pick_lease_for_period,
    plan_quick_payment_allocations,
    reconcile_assessments_and_statements,
)

_ZERO = Decimal("0.00")
_NON_FINANCIAL_ROLES: frozenset[str] = frozenset({"field_staff", "agent", "accountant"})
_ALLOWED_PAYMENT_METHODS: frozenset[str] = frozenset(
    {"bank_transfer", "cash", "card", "standing_order", "check", "sepa", "other"}
)


def _parse_positive_money(value: Any, *, field_name: str = "amount") -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be numeric, got bool.")
    if isinstance(value, Decimal):
        dec = value
    elif isinstance(value, (int, float, str)):
        raw = value.strip() if isinstance(value, str) else value
        if raw == "":
            raise ValueError(f"{field_name} must not be empty.")
        try:
            dec = Decimal(str(raw))
        except (InvalidOperation, ValueError) as exc:
            raise ValueError(f"Invalid decimal value for {field_name}: {value!r}") from exc
    else:
        raise ValueError(f"Unsupported type for {field_name}: {type(value).__name__}")
    if not dec.is_finite():
        raise ValueError(f"{field_name} must be finite.")
    quantized = quantize_money(dec, decimals=2)
    if quantized <= _ZERO:
        raise ValueError(f"{field_name} must be greater than zero.")
    return quantized


def _strip_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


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
        return _parse_positive_money(value, field_name="amount")

    @field_validator("payment_method")
    @classmethod
    def _validate_method(cls, value: str) -> str:
        cleaned = value.strip().lower()
        if cleaned not in _ALLOWED_PAYMENT_METHODS:
            raise ValueError(
                f"payment_method must be one of {sorted(_ALLOWED_PAYMENT_METHODS)}, got {value!r}."
            )
        return cleaned

    @field_validator("target_uuid", "lease_payer_uuid", "unit_owner_uuid", "reference_code", "notes")
    @classmethod
    def _clean_optional_fields(cls, value: str | None) -> str | None:
        return _strip_optional_str(value)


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
    if raw_key is None:
        return None
    cleaned = raw_key.strip()
    if not cleaned or len(cleaned) > 128:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Idempotency-Key header must be between 1 and 128 non-whitespace characters.",
        )
    return cleaned


def _compute_request_fingerprint(payload: QuickPaymentRequest, *, effective_date: date) -> str:
    canonical = {
        "apartment_uuid": payload.apartment_uuid,
        "amount": str(payload.amount),
        "payment_date": (payload.payment_date or effective_date).isoformat(),
        "payment_method": payload.payment_method,
        "target_type": payload.target_type,
        "target_uuid": payload.target_uuid,
        "year": payload.year,
        "month": payload.month,
        "payer_type": payload.payer_type,
        "lease_payer_uuid": payload.lease_payer_uuid,
        "unit_owner_uuid": payload.unit_owner_uuid,
        "reference_code": payload.reference_code,
        "notes": payload.notes,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _resolve_magic_link_db_id(
    *, actor: ActorContext, org_id: int, iam_repo: IAMRepositoryPort
) -> int | None:
    if not actor.is_magic_link or not isinstance(actor.magic_link_scope, Mapping):
        return None
    ml_uuid = actor.magic_link_scope.get("magic_link_uuid")
    if not isinstance(ml_uuid, str) or not ml_uuid.strip():
        return None
    ml = iam_repo.get_magic_link_by_uuid(ml_uuid.strip(), organization_id=org_id)
    return ml.id if ml is not None else None


def _check_idempotent_replay(
    *,
    iam_repo: IAMRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    actor_user_id: int | None,
    actor_magic_link_id: int | None,
    idempotency_key: str,
    fingerprint: str,
) -> QuickPaymentResponse | None:
    logs = iam_repo.list_audit_logs(
        org_id,
        entity_type="payment",
        action="quick_payment_recorded",
        limit=500,
    )
    for log in logs:
        if log.actor_user_id != actor_user_id or log.actor_magic_link_id != actor_magic_link_id:
            continue
        payload_json = log.new_value_json
        if not isinstance(payload_json, Mapping):
            continue
        if payload_json.get("idempotency_key") != idempotency_key:
            continue
        if payload_json.get("request_fingerprint") != fingerprint:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Idempotency-Key was already used with a different request payload.",
            )
        if not log.entity_uuid:
            continue
        existing_pmt = ledger_repo.get_payment_by_uuid(log.entity_uuid, organization_id=org_id)
        if existing_pmt is None:
            continue
        snapshot = payload_json.get("response_snapshot")
        if isinstance(snapshot, Mapping):
            return QuickPaymentResponse.model_validate({**dict(snapshot), "idempotent_replay": True})
    return None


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
    """Authorize, idempotently record, allocate, and audit a Quick Payment."""
    if payload.lease_payer_uuid and payload.unit_owner_uuid:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Cannot specify both lease_payer_uuid and unit_owner_uuid.",
        )

    now = normalize_utc_datetime(as_of)
    effective_pmt_date = payload.payment_date or now.date()

    org, user = resolve_org_and_user(iam_repo=iam_repo, actor=actor)
    assert org.id is not None
    actor_user_id = user.id if user is not None else None
    actor_magic_link_id = _resolve_magic_link_db_id(
        actor=actor, org_id=org.id, iam_repo=iam_repo
    )
    fingerprint = _compute_request_fingerprint(payload, effective_date=effective_pmt_date)

    if idempotency_key is not None:
        replay = _check_idempotent_replay(
            iam_repo=iam_repo,
            ledger_repo=ledger_repo,
            org_id=org.id,
            actor_user_id=actor_user_id,
            actor_magic_link_id=actor_magic_link_id,
            idempotency_key=idempotency_key,
            fingerprint=fingerprint,
        )
        if replay is not None:
            return replay

    norm_apt_uuid = normalize_uuid_or_404(payload.apartment_uuid)
    apt = building_repo.get_apartment_by_uuid(norm_apt_uuid, organization_id=org.id)
    if apt is None or apt.id is None or not apt.is_active:
        raise SiloAccessDeniedError("Target not found.")
    building = building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
    if building is None or building.id is None or not building.is_active:
        raise SiloAccessDeniedError("Target not found.")

    scope = resolve_building_silo_scope(
        actor=actor,
        org_id=org.id,
        user=user,
        building=building,
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
        as_of=now,
    )
    if (
        scope.effective_role in _NON_FINANCIAL_ROLES
        or scope.is_read_only
        or apt.id not in scope.visible_apartment_ids
    ):
        raise SiloAccessDeniedError("Target not found.")

    is_building_admin = scope.effective_role in ("building_admin", "org_admin") and scope.building_silo_write
    is_owner = (
        scope.effective_role in ("unit_owner", "co_owner", "property_manager")
        and apt.id in scope.writable_apartment_ids
    )
    is_tenant = scope.effective_role == "tenant"
    if not (is_building_admin or is_owner or is_tenant):
        raise SiloAccessDeniedError("Target not found.")

    if is_tenant and (payload.payer_type == "owner" or payload.unit_owner_uuid is not None):
        raise SiloAccessDeniedError("Target not found.")

    target_year, target_month, period_start, period_end = resolve_period_bounds(
        year=payload.year,
        month=payload.month,
        reference_date=effective_pmt_date,
    )
    apt_leases = building_repo.list_leases_for_apartment(apt.id, organization_id=org.id)
    plan = plan_quick_payment_allocations(
        target_type=payload.target_type,
        target_uuid=payload.target_uuid,
        req_year=payload.year,
        req_month=payload.month,
        amount=payload.amount,
        apt=apt,
        building=building,
        org_id=org.id,
        scope=scope,
        ledger_repo=ledger_repo,
        apt_leases=apt_leases,
        target_year=target_year,
        target_month=target_month,
        period_start=period_start,
        period_end=period_end,
        is_building_admin=is_building_admin,
        is_owner=is_owner,
        is_tenant=is_tenant,
    )

    payer_type = payload.payer_type or plan.inferred_payer_type or ("tenant" if apt_leases else "owner")
    if is_tenant and payer_type == "owner":
        raise SiloAccessDeniedError("Target not found.")

    lease_id: int | None = plan.inferred_lease_id
    lease_payer_id: int | None = None
    unit_owner_id: int | None = plan.inferred_owner_id

    if payer_type == "owner":
        lease_id = None
        if payload.unit_owner_uuid is not None:
            norm_own_uuid = normalize_uuid_or_404(payload.unit_owner_uuid)
            owner = building_repo.get_unit_owner_by_uuid(norm_own_uuid, organization_id=org.id)
            if owner is None or owner.id is None or owner.apartment_id != apt.id:
                raise SiloAccessDeniedError("Target not found.")
            unit_owner_id = owner.id
        elif unit_owner_id is None:
            owners = [
                o
                for o in building_repo.list_unit_owners_for_apartment(
                    apt.id, organization_id=org.id, active_only=True
                )
                if o.id is not None and is_owner_active_on(o, effective_pmt_date) and o.ownership_type != "bare_ownership"
            ]
            if len(owners) == 1:
                unit_owner_id = owners[0].id
    else:
        unit_owner_id = None
        if lease_id is None:
            candidate_leases = list(scope.accessible_leases) if is_tenant else apt_leases
            picked = pick_lease_for_period(candidate_leases, period_start=period_start, period_end=period_end)
            lease_id = picked.id if picked is not None else None
        if payload.lease_payer_uuid is not None:
            norm_lp_uuid = normalize_uuid_or_404(payload.lease_payer_uuid)
            lp = building_repo.get_lease_payer_by_uuid(norm_lp_uuid, organization_id=org.id)
            if lp is None or lp.id is None or (lease_id is not None and lp.lease_id != lease_id):
                raise SiloAccessDeniedError("Target not found.")
            lease_payer_id = lp.id
        elif lease_id is not None:
            payers = building_repo.list_lease_payers(lease_id, organization_id=org.id, active_only=True)
            if is_tenant and actor_user_id is not None:
                matched_payer = next((p for p in payers if p.user_id == actor_user_id), None)
                lease_payer_id = matched_payer.id if matched_payer is not None else None
            elif len(payers) == 1:
                lease_payer_id = payers[0].id

    verification_status = "pending_review" if is_tenant else "verified"
    created_pmt = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=org.id,
            building_id=building.id,
            apartment_id=apt.id,
            lease_id=lease_id,
            lease_payer_id=lease_payer_id,
            unit_owner_id=unit_owner_id,
            payer_type=payer_type,
            payment_date=effective_pmt_date,
            payment_method=payload.payment_method,
            currency_original=building.base_currency,
            amount_original=payload.amount,
            exchange_rate_to_base=Decimal("1.000000"),
            base_currency=building.base_currency,
            amount_base=payload.amount,
            verification_status=verification_status,
            reference_code=payload.reference_code,
            notes=payload.notes,
        )
    )
    assert created_pmt.id is not None

    alloc_outputs: list[QuickPaymentAllocationOut] = []
    touched_assessments: dict[int, CommonChargeAssessmentRecord] = {}
    for line in plan.lines:
        rec = line.record
        alloc_lp_id = lease_payer_id if payer_type != "owner" else None
        alloc_own_id = unit_owner_id if payer_type == "owner" else None
        created_alloc = ledger_repo.create_payment_allocation(
            PaymentAllocationRecord(
                organization_id=org.id,
                payment_id=created_pmt.id,
                target_type=rec.target_type,
                common_charge_assessment_id=rec.common_charge_assessment_id,
                expense_bill_id=rec.expense_bill_id,
                lease_payer_id=alloc_lp_id if rec.lease_payer_id is None else rec.lease_payer_id,
                unit_owner_id=alloc_own_id if rec.unit_owner_id is None else rec.unit_owner_id,
                billing_year=rec.billing_year,
                billing_month=rec.billing_month,
                allocated_amount=rec.allocated_amount,
            )
        )
        alloc_outputs.append(
            QuickPaymentAllocationOut(
                allocation_uuid=created_alloc.public_uuid,
                target_type=created_alloc.target_type,
                target_uuid=line.target_uuid,
                billing_year=created_alloc.billing_year,
                billing_month=created_alloc.billing_month,
                allocated_amount=quantize_money(created_alloc.allocated_amount, decimals=2),
            )
        )
        if line.assessment is not None and line.assessment.id is not None:
            touched_assessments[line.assessment.id] = line.assessment

    if verification_status == "verified" and touched_assessments:
        reconcile_assessments_and_statements(
            ledger_repo=ledger_repo,
            building_id=building.id,
            org_id=org.id,
            touched_assessments=touched_assessments,
        )

    response = QuickPaymentResponse(
        payment_uuid=created_pmt.public_uuid,
        apartment_uuid=apt.public_uuid,
        building_uuid=building.public_uuid,
        amount=quantize_money(created_pmt.amount_base, decimals=2),
        currency=created_pmt.base_currency,
        payment_date=created_pmt.payment_date,
        payment_method=created_pmt.payment_method,
        payer_type=created_pmt.payer_type,
        verification_status=created_pmt.verification_status,
        idempotency_key=idempotency_key,
        idempotent_replay=False,
        allocations=tuple(alloc_outputs),
    )

    iam_repo.append_audit_log(
        IamAuditLogRecord(
            organization_id=org.id,
            actor_user_id=actor_user_id,
            actor_magic_link_id=actor_magic_link_id,
            ip_address=ip_address,
            action="quick_payment_recorded",
            entity_type="payment",
            entity_uuid=created_pmt.public_uuid,
            old_value_json=None,
            new_value_json={
                "idempotency_key": idempotency_key,
                "request_fingerprint": fingerprint,
                "response_snapshot": response.model_dump(mode="json"),
            },
        )
    )
    return response
