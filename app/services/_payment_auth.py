"""Exceptions, DTOs, input validators, 3-Silo guards & replay serialization for ``PaymentService``.

Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

import hashlib
import json
import re
from calendar import monthrange
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyDecision, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import LedgerRepositoryPort
from app.services._property_auth import authorize_silo

_ZERO = Decimal("0.00")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

PaymentTargetType = Literal["common_charge_assessment", "specific_bill", "rent", "mixed"]
PaymentPayerType = Literal["tenant", "co_tenant", "third_party", "owner"]

ALLOWED_PAYMENT_METHODS: frozenset[str] = frozenset(
    {"bank_transfer", "cash", "card", "standing_order", "check", "sepa", "other"}
)
ALLOWED_TARGET_TYPES: frozenset[str] = frozenset(
    {"common_charge_assessment", "specific_bill", "rent", "mixed"}
)
ALLOWED_PAYER_TYPES: frozenset[str] = frozenset({"tenant", "co_tenant", "third_party", "owner"})
_NON_FINANCIAL_ROLES: frozenset[str] = frozenset({"field_staff", "agent", "accountant", "magic_link"})


class PaymentError(Exception):
    """Base application error for payment recording, verification, and rejection."""

    http_status: int = 400
    error_key: str = "errors.payment_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class PaymentNotFoundError(PaymentError):
    """Raised when a target payment does not exist in scope (HTTP 404)."""

    http_status: int = 404
    error_key: str = "errors.not_found"


class PaymentValidationError(PaymentError):
    """Raised when payment inputs or business invariants fail (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.payment_validation_failed"


class PaymentConflictError(PaymentError):
    """Raised on Idempotency-Key payload mismatch or invalid verification transition (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.payment_conflict"


@dataclass(frozen=True, slots=True)
class PaymentAllocationView:
    """Public-UUID projection of a single ``PaymentAllocationRecord``."""

    allocation: PaymentAllocationRecord
    target_uuid: str | None = None
    assessment_uuid: str | None = None
    expense_bill_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class PaymentView:
    """Public-UUID projection of a recorded, verified, or rejected ``PaymentRecord``."""

    payment: PaymentRecord
    building_uuid: str
    apartment_uuid: str
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    idempotency_key: str | None = None
    idempotent_replay: bool = False
    allocations: tuple[PaymentAllocationView, ...] = ()


@dataclass(frozen=True, slots=True)
class PaymentActorScope:
    """Resolved write permissions for an actor on an apartment's payments."""

    is_building_admin: bool
    is_owner: bool
    is_tenant: bool
    accessible_leases: tuple[LeaseRecord, ...]
    accessible_lease_ids: frozenset[int]


def normalize_idempotency_key(raw_key: str | None) -> str | None:
    """Validate an optional ``Idempotency-Key`` string."""
    if raw_key is None:
        return None
    if not isinstance(raw_key, str):
        raise PaymentValidationError("Idempotency-Key must be a string.")
    cleaned = raw_key.strip()
    if not cleaned or len(cleaned) > 128:
        raise PaymentValidationError("Idempotency-Key header must be between 1 and 128 non-whitespace characters.")
    return cleaned


def parse_positive_money(value: Any, *, field_name: str = "amount") -> Decimal:
    """Parse a strictly positive finite monetary amount quantized to 2 decimals."""
    if isinstance(value, bool):
        raise PaymentValidationError(f"{field_name} must be numeric, got bool.")
    try:
        dec = to_decimal(value, field_name=field_name)
    except EngineValidationError as exc:
        raise PaymentValidationError(str(exc)) from exc
    if not dec.is_finite():
        raise PaymentValidationError(f"{field_name} must be finite.")
    quantized = quantize_money(dec, decimals=2)
    if quantized <= _ZERO:
        raise PaymentValidationError(f"{field_name} must be greater than zero.")
    return quantized


def clean_optional_str(value: str | None, *, max_len: int, field_name: str) -> str | None:
    """Strip an optional string, returning ``None`` when blank."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise PaymentValidationError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        raise PaymentValidationError(f"{field_name} cannot exceed {max_len} characters.")
    return cleaned


def clean_required_reason(value: str | None, *, max_len: int = 500) -> str:
    """Validate a required non-empty rejection reason."""
    if not isinstance(value, str) or not value.strip():
        raise PaymentValidationError("reason must not be empty.")
    cleaned = value.strip()
    if len(cleaned) > max_len:
        raise PaymentValidationError(f"reason cannot exceed {max_len} characters.")
    return cleaned


def validate_payment_method(value: str) -> str:
    """Validate and normalize a payment method slug."""
    if not isinstance(value, str):
        raise PaymentValidationError("payment_method must be a string.")
    cleaned = value.strip().lower()
    if cleaned not in ALLOWED_PAYMENT_METHODS:
        raise PaymentValidationError(
            f"payment_method must be one of {sorted(ALLOWED_PAYMENT_METHODS)}, got {value!r}."
        )
    return cleaned


def validate_currency(value: str | None, *, expected: str) -> str:
    """Validate optional 3-letter ISO currency matching the building's base currency."""
    if value is None or not str(value).strip():
        return expected
    cleaned = str(value).strip().upper()
    if not _CURRENCY_RE.match(cleaned):
        raise PaymentValidationError(f"Invalid 3-letter ISO currency: {value!r}")
    if cleaned != expected:
        raise PaymentValidationError(
            f"Payment currency {cleaned!r} must match building base currency {expected!r}."
        )
    return cleaned


def resolve_period_bounds(*, year: int | None, month: int | None, reference_date: date) -> tuple[int, int, date, date]:
    """Resolve and validate ``(year, month)`` plus inclusive start/end dates."""
    target_year = reference_date.year if year is None else year
    target_month = reference_date.month if month is None else month
    if isinstance(target_year, bool) or not isinstance(target_year, int) or not (1900 <= target_year <= 2200):
        raise PaymentValidationError(f"year must be an integer between 1900 and 2200, got {target_year!r}")
    if isinstance(target_month, bool) or not isinstance(target_month, int) or not (1 <= target_month <= 12):
        raise PaymentValidationError(f"month must be an integer between 1 and 12, got {target_month!r}")
    return (
        target_year,
        target_month,
        date(target_year, target_month, 1),
        date(target_year, target_month, monthrange(target_year, target_month)[1]),
    )


def compute_request_fingerprint(
    *, apartment_uuid: str, amount: Decimal, effective_date: date, payment_method: str,
    target_type: str, target_uuid: str | None, year: int | None, month: int | None,
    payer_type: str | None, lease_payer_uuid: str | None, unit_owner_uuid: str | None,
    reference_code: str | None, notes: str | None,
) -> str:
    """Compute canonical SHA-256 fingerprint for ``Idempotency-Key`` payload mismatch checks."""
    canonical = {
        "apartment_uuid": apartment_uuid,
        "amount": str(amount),
        "payment_date": effective_date.isoformat(),
        "payment_method": payment_method,
        "target_type": target_type,
        "target_uuid": target_uuid,
        "year": year,
        "month": month,
        "payer_type": payer_type,
        "lease_payer_uuid": lease_payer_uuid,
        "unit_owner_uuid": unit_owner_uuid,
        "reference_code": reference_code,
        "notes": notes,
    }
    return hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def serialize_payment_view(view: PaymentView) -> dict[str, Any]:
    """Serialize ``PaymentView`` into JSON-safe dict for audit snapshot replay."""
    return {
        "building_uuid": view.building_uuid,
        "apartment_uuid": view.apartment_uuid,
        "lease_uuid": view.lease_uuid,
        "lease_payer_uuid": view.lease_payer_uuid,
        "unit_owner_uuid": view.unit_owner_uuid,
        "idempotency_key": view.idempotency_key,
        "allocations": [
            {
                "public_uuid": a.allocation.public_uuid,
                "target_type": a.allocation.target_type,
                "target_uuid": a.target_uuid,
                "assessment_uuid": a.assessment_uuid,
                "expense_bill_uuid": a.expense_bill_uuid,
                "billing_year": a.allocation.billing_year,
                "billing_month": a.allocation.billing_month,
                "allocated_amount": str(quantize_money(a.allocation.allocated_amount, decimals=2)),
            }
            for a in view.allocations
        ],
    }


def deserialize_replay_view(*, payment: PaymentRecord, snapshot: Mapping[str, Any], idempotency_key: str) -> PaymentView:
    """Reconstruct an idempotent-replay ``PaymentView`` from an audit snapshot."""
    raw_allocs = snapshot.get("allocations")
    alloc_views: list[PaymentAllocationView] = []
    if isinstance(raw_allocs, list):
        for item in raw_allocs:
            if not isinstance(item, Mapping):
                continue
            rec = PaymentAllocationRecord(
                organization_id=payment.organization_id,
                payment_id=payment.id or 0,
                public_uuid=str(item.get("public_uuid") or ""),
                target_type=str(item.get("target_type") or "common_charge_assessment"),
                billing_year=item.get("billing_year"),
                billing_month=item.get("billing_month"),
                allocated_amount=Decimal(str(item.get("allocated_amount") or "0.00")),
            )
            alloc_views.append(
                PaymentAllocationView(
                    allocation=rec,
                    target_uuid=item.get("target_uuid"),
                    assessment_uuid=item.get("assessment_uuid"),
                    expense_bill_uuid=item.get("expense_bill_uuid"),
                )
            )
    return PaymentView(
        payment=payment,
        building_uuid=str(snapshot.get("building_uuid") or ""),
        apartment_uuid=str(snapshot.get("apartment_uuid") or ""),
        lease_uuid=snapshot.get("lease_uuid"),
        lease_payer_uuid=snapshot.get("lease_payer_uuid"),
        unit_owner_uuid=snapshot.get("unit_owner_uuid"),
        idempotency_key=idempotency_key,
        idempotent_replay=True,
        allocations=tuple(alloc_views),
    )


def _eval_optional_write(
    policy_engine: SiloPolicyEngine,
    actor: ActorContext,
    silo: DataSilo,
    target: PolicyTarget,
    as_of: datetime,
    ip_address: str | None,
) -> PolicyDecision | None:
    try:
        dec = policy_engine.evaluate(actor, silo, target, AccessMode.WRITE, as_of=as_of, ip_address=ip_address)
    except SiloAccessDeniedError:
        return None
    return None if dec.is_read_only else dec


def resolve_payment_actor_scope(
    *, actor: ActorContext, org: IamOrganizationRecord, user: IamUserRecord, role: str,
    building: BuildingRecord, apartment: ApartmentRecord, apt_leases: Sequence[LeaseRecord],
    iam_repo: IAMRepositoryPort, policy_engine: SiloPolicyEngine, now: datetime, ip_address: str | None,
) -> PaymentActorScope:
    """Authorize payment write access across the 3 Silos with Zero Enumeration."""
    if actor.is_magic_link or role in _NON_FINANCIAL_ROLES:
        raise SiloAccessDeniedError("Target not found.")

    if role in ("org_admin", "building_admin"):
        dec = authorize_silo(
            actor=actor, org=org, user=user, normalized_role=role,
            silo=DataSilo.BUILDING_SILO, target=PolicyTarget(building_uuid=building.public_uuid),
            mode=AccessMode.WRITE, iam_repo=iam_repo, policy_engine=policy_engine, now=now, ip_address=ip_address,
        )
        if dec.is_read_only:
            raise SiloAccessDeniedError("Target not found.")
        return PaymentActorScope(True, False, False, (), frozenset())

    if role in ("unit_owner", "co_owner", "property_manager"):
        dec = policy_engine.evaluate(
            actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apartment.public_uuid),
            AccessMode.WRITE, as_of=now, ip_address=ip_address,
        )
        if dec.is_read_only:
            raise SiloAccessDeniedError("Target not found.")
        return PaymentActorScope(False, True, False, tuple(apt_leases), frozenset())

    if role in ("tenant", "co_tenant", "emergency_delegate"):
        if role == "emergency_delegate":
            dec_bld = _eval_optional_write(
                policy_engine, actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=building.public_uuid), now, ip_address
            )
            if dec_bld is not None and dec_bld.effective_role == "building_admin":
                return PaymentActorScope(True, False, False, (), frozenset())
            dec_own = _eval_optional_write(
                policy_engine, actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apartment.public_uuid), now, ip_address
            )
            if dec_own is not None and dec_own.effective_role in ("unit_owner", "co_owner", "property_manager"):
                return PaymentActorScope(False, True, False, tuple(apt_leases), frozenset())

        matched: list[LeaseRecord] = []
        for lease in apt_leases:
            if not lease.is_active or lease.id is None:
                continue
            dec_t = _eval_optional_write(
                policy_engine, actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease.public_uuid), now, ip_address
            )
            if dec_t is not None and dec_t.effective_role in ("tenant", "co_tenant"):
                matched.append(lease)
        if matched:
            return PaymentActorScope(
                False, False, True, tuple(matched), frozenset(ls.id for ls in matched if ls.id is not None)
            )

    raise SiloAccessDeniedError("Target not found.")


def authorize_payment_review(
    *, actor: ActorContext, org: IamOrganizationRecord, user: IamUserRecord, role: str,
    payment: PaymentRecord, allocations: Sequence[PaymentAllocationRecord], building: BuildingRecord,
    apartment: ApartmentRecord, ledger_repo: LedgerRepositoryPort, iam_repo: IAMRepositoryPort,
    policy_engine: SiloPolicyEngine, now: datetime, ip_address: str | None,
) -> None:
    """Authorize ``verify_payment`` / ``reject_payment`` strictly within 3-Silo boundaries."""
    if actor.is_magic_link or role in _NON_FINANCIAL_ROLES or role in ("tenant", "co_tenant"):
        raise SiloAccessDeniedError("Target not found.")

    assert org.id is not None and building.id is not None
    touches_rent = any(a.target_type == "rent" for a in allocations) or (
        payment.lease_id is not None and not allocations
    )
    touches_owner_item = payment.payer_type == "owner"
    touches_tenant_assessment = False
    touches_specific_bill = False

    assess_by_id: dict[int, CommonChargeAssessmentRecord] = {}
    if any(a.common_charge_assessment_id is not None for a in allocations):
        for stmt in ledger_repo.list_statements_for_building(building.id, organization_id=org.id):
            if stmt.id is not None:
                for assess in ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org.id):
                    if assess.id is not None:
                        assess_by_id[assess.id] = assess

    for alloc in allocations:
        if alloc.common_charge_assessment_id is not None:
            assess = assess_by_id.get(alloc.common_charge_assessment_id)
            if assess is not None and assess.payer_responsibility == "owner":
                touches_owner_item = True
            else:
                touches_tenant_assessment = True
        elif alloc.expense_bill_id is not None:
            touches_specific_bill = True
            bill = ledger_repo.get_expense_bill_by_id(alloc.expense_bill_id, organization_id=org.id)
            if bill is not None and bill.payer_responsibility == "owner":
                touches_owner_item = True

    if role == "org_admin":
        authorize_silo(
            actor=actor, org=org, user=user, normalized_role=role,
            silo=DataSilo.BUILDING_SILO, target=PolicyTarget(building_uuid=building.public_uuid),
            mode=AccessMode.WRITE, iam_repo=iam_repo, policy_engine=policy_engine, now=now, ip_address=ip_address,
        )
        return

    can_building = False
    can_owner = False
    if role == "building_admin":
        can_building = _eval_optional_write(
            policy_engine, actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=building.public_uuid), now, ip_address
        ) is not None
    elif role in ("unit_owner", "co_owner", "property_manager"):
        can_owner = _eval_optional_write(
            policy_engine, actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apartment.public_uuid), now, ip_address
        ) is not None
    elif role == "emergency_delegate":
        dec_bld = _eval_optional_write(
            policy_engine, actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=building.public_uuid), now, ip_address
        )
        can_building = dec_bld is not None and dec_bld.effective_role == "building_admin"
        dec_own = _eval_optional_write(
            policy_engine, actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apartment.public_uuid), now, ip_address
        )
        can_owner = dec_own is not None and dec_own.effective_role in ("unit_owner", "co_owner", "property_manager")

    if touches_rent or touches_owner_item:
        if not can_owner or (touches_tenant_assessment and not can_building):
            raise SiloAccessDeniedError("Target not found.")
        return
    if touches_tenant_assessment:
        if not can_building:
            raise SiloAccessDeniedError("Target not found.")
        return
    if (touches_specific_bill or not allocations) and (can_building or can_owner):
        return
    raise SiloAccessDeniedError("Target not found.")
