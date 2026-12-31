"""Exceptions, DTOs, input validators, 3-Silo guards & replay serialization for ``PaymentService``.

Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

import re
from calendar import monthrange
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.engines.split_ledger_engine import build_specific_bill_liabilities
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort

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
TENANT_PAYMENT_ROLES = frozenset({"tenant", "co_tenant"})
_PROPERTY_PAYMENT_ROLES = frozenset({"unit_owner", "co_owner", "property_manager"})
_OWNER_ROLES = frozenset({"unit_owner", "co_owner"})
_ACTIVE_OWNERSHIP_TYPES = frozenset({"full_ownership", "usufruct"})
_SINGLE_PAYMENT_DOMAINS = frozenset({"common_charges", "private_bill", "rent"})
_SUPPORTED_PAYMENT_DOMAINS = _SINGLE_PAYMENT_DOMAINS | {"combined"}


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
    expense_allocation_uuid: str | None = None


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
    is_org_admin: bool = False
    accessible_payer_ids: frozenset[int] = frozenset()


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


def resolve_payment_actor_scope(
    *, actor: ActorContext, building: BuildingRecord, apartment: ApartmentRecord,
    apt_leases: Sequence[LeaseRecord], target_type: PaymentTargetType,
    policy_engine: SiloPolicyEngine, building_repo: BuildingRepositoryPort, user_id: int,
    now: datetime, ip_address: str | None,
) -> PaymentActorScope:
    """Limit allocation candidates before checking the individual payment targets."""
    role = actor.active_role
    if actor.is_magic_link:
        raise SiloAccessDeniedError("Target not found.")
    target = PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apartment.public_uuid)
    if role in TENANT_PAYMENT_ROLES:
        matched: list[LeaseRecord] = []
        payer_ids: set[int] = set()
        for lease in apt_leases:
            if lease.id is None:
                continue
            own_payers = {
                p.id for p in building_repo.list_lease_payers(
                    lease.id, organization_id=apartment.organization_id, active_only=False,
                )
                if p.id is not None and p.user_id == user_id
            }
            if not own_payers:
                continue
            try:
                policy_engine.evaluate(
                    actor, DataSilo.TENANCY_SILO,
                    PolicyTarget(building.public_uuid, apartment.public_uuid, lease.public_uuid, min(own_payers)),
                    AccessMode.WRITE, as_of=now, ip_address=ip_address,
                )
            except SiloAccessDeniedError:
                continue
            matched.append(lease)
            payer_ids.update(own_payers)
        if matched:
            return PaymentActorScope(
                False, False, True, tuple(matched), frozenset(ls.id for ls in matched if ls.id is not None),
                accessible_payer_ids=frozenset(payer_ids),
            )
        raise SiloAccessDeniedError("Target not found.")

    if target_type == "rent":
        silos = (DataSilo.OWNERSHIP_SILO,)
    elif target_type == "common_charge_assessment":
        silos = (DataSilo.BUILDING_SILO,)
    elif target_type == "specific_bill":
        silos = (DataSilo.OWNERSHIP_SILO, DataSilo.BUILDING_SILO)
    else:
        silos = (DataSilo.BUILDING_SILO, DataSilo.OWNERSHIP_SILO)
    for silo in silos:
        try:
            decision = policy_engine.evaluate_payment_write(actor, silo, target, as_of=now, ip_address=ip_address)
        except SiloAccessDeniedError:
            continue
        return PaymentActorScope(
            decision.effective_role == "building_admin", decision.effective_role in _PROPERTY_PAYMENT_ROLES,
            False, tuple(apt_leases), frozenset(), is_org_admin=decision.effective_role == "org_admin",
        )
    raise SiloAccessDeniedError("Target not found.")


def _building_local_date(building: BuildingRecord, now: datetime) -> date:
    try:
        return now.astimezone(ZoneInfo(building.time_zone)).date()
    except ZoneInfoNotFoundError as exc:
        raise SiloAccessDeniedError("Target not found.") from exc


def _validate_actual_payer(
    *,
    payment: PaymentRecord,
    apartment: ApartmentRecord,
    leases: Mapping[int, LeaseRecord],
    building_repo: BuildingRepositoryPort,
) -> None:
    """Validate distinct actual payer references stay within the target apartment."""
    ap = payment.actual_payer
    if ap is None:
        return
    org_id = payment.organization_id
    assert apartment.id is not None
    if ap.lease_payer_id is not None:
        apt_payer_ids: set[int] = set()
        for lid in leases:
            for lp in building_repo.list_lease_payers(lid, organization_id=org_id, active_only=False):
                if lp.id is not None:
                    apt_payer_ids.add(lp.id)
        if ap.lease_payer_id not in apt_payer_ids:
            raise SiloAccessDeniedError("Target not found.")
        if ap.party_kind == "obligor" and ap.lease_payer_id != payment.lease_payer_id:
            raise SiloAccessDeniedError("Target not found.")
    if ap.unit_owner_id is not None:
        apt_owner_ids = {
            o.id
            for o in building_repo.list_unit_owners_for_apartment(
                apartment.id, organization_id=org_id, active_only=False,
            )
            if o.id is not None
        }
        if ap.unit_owner_id not in apt_owner_ids:
            raise SiloAccessDeniedError("Target not found.")
        if ap.party_kind == "obligor" and ap.unit_owner_id != payment.unit_owner_id:
            raise SiloAccessDeniedError("Target not found.")


def _bill_has_tenant_share(
    bill: ExpenseBillRecord,
    lease: LeaseRecord | None,
    payer_id: int | None,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
) -> bool:
    if bill.payer_responsibility not in {"tenant", "shared"} or lease is None or lease.id is None or payer_id is None:
        return False
    if bill.id is not None:
        stored_eas = ledger_repo.list_expense_allocations(
            organization_id=bill.organization_id, expense_bill_id=bill.id,
        )
        if stored_eas:
            return any(
                ea.apartment_id == lease.apartment_id
                and ea.collection_mode == "standalone"
                and ea.payer_responsibility == "tenant"
                and ea.lease_payer_id == payer_id
                and ea.amount_due > _ZERO
                for ea in stored_eas
            )
    if bill.apartment_id is None:
        return False
    on_date = bill.bill_date or date(bill.billing_year, bill.billing_month, 1)
    if lease.is_owner_occupied or lease.start_date > on_date or (lease.end_date is not None and lease.end_date < on_date):
        return False
    owners = building_repo.list_unit_owners_for_apartment(
        bill.apartment_id, organization_id=bill.organization_id, on_date=on_date,
    ) if bill.payer_responsibility == "shared" else ()
    try:
        shares = build_specific_bill_liabilities(
            bill, unit_owners=owners, lease=lease, on_date=on_date,
            lease_payers=building_repo.list_lease_payers(lease.id, organization_id=bill.organization_id, active_only=False),
        )
    except EngineValidationError:
        return False
    return any(s.lease_payer_id == payer_id and s.amount_due > _ZERO for s in shares)


def authorize_payment_targets(
    *, actor: ActorContext, payment: PaymentRecord, allocations: Sequence[PaymentAllocationRecord],
    building: BuildingRecord, apartment: ApartmentRecord, policy_engine: SiloPolicyEngine,
    ledger_repo: LedgerRepositoryPort, building_repo: BuildingRepositoryPort, rent_repo: RentRepositoryPort | None,
    now: datetime, ip_address: str | None, submitting: bool = False, actor_user_id: int | None = None,
) -> None:
    """Re-verify every allocation target, apartment boundary, silo, and beneficiary."""
    org_id = payment.organization_id
    domain = payment.payment_domain
    combined = domain == "combined"
    tenant = actor.active_role in TENANT_PAYMENT_ROLES
    if (
        actor.is_magic_link or domain not in _SUPPORTED_PAYMENT_DOMAINS
        or building.organization_id != org_id or apartment.organization_id != org_id
        or building.id != payment.building_id or apartment.id != payment.apartment_id
        or apartment.building_id != building.id
        or (combined and not allocations)
        or (tenant and (not submitting or not allocations or payment.payer_type not in TENANT_PAYMENT_ROLES))
    ):
        raise SiloAccessDeniedError("Target not found.")

    local_date = _building_local_date(building, now)
    leases = {
        lease.id: lease
        for lease in building_repo.list_leases_for_apartment(payment.apartment_id, organization_id=org_id)
        if lease.id is not None
    }
    payment_lease = leases.get(payment.lease_id) if payment.lease_id is not None else None
    if (payment.lease_id is not None or domain == "rent") and payment_lease is None:
        raise SiloAccessDeniedError("Target not found.")
    _validate_actual_payer(
        payment=payment, apartment=apartment, leases=leases, building_repo=building_repo,
    )

    apt_owners_all = (
        {
            o.id: o
            for o in building_repo.list_unit_owners_for_apartment(
                apartment.id, organization_id=org_id, active_only=False,
            )
            if o.id is not None
        }
        if (payment.beneficiary_type == "unit_owner" or domain in {"rent", "private_bill", "combined"})
        else {}
    )
    if payment.beneficiary_type == "unit_owner":
        if payment.beneficiary_unit_owner_id not in apt_owners_all:
            raise SiloAccessDeniedError("Target not found.")

    assessment_ids = {a.common_charge_assessment_id for a in allocations if a.common_charge_assessment_id is not None}
    assessments: dict[int, CommonChargeAssessmentRecord] = {}
    if assessment_ids:
        for stmt in ledger_repo.list_statements_for_building(payment.building_id, organization_id=org_id):
            if stmt.id is not None:
                assessments.update({
                    a.id: a for a in ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id)
                    if a.id in assessment_ids and a.apartment_id == payment.apartment_id
                })

    rent_payer_ids = {a.rent_charge_payer_id for a in allocations if a.rent_charge_payer_id is not None}
    rent_payers: dict[int, tuple[int, int, int]] = {}
    rent_beneficiaries: dict[int, set[int]] = {}
    if domain in {"rent", "combined"} and rent_payer_ids and rent_repo is not None:
        rent_lease_ids = (payment.lease_id,) if payment.lease_id is not None else tuple(leases)
        for lease_id in rent_lease_ids:
            for charge in rent_repo.list_rent_charges(org_id, lease_id=lease_id):
                if charge.id is None:
                    continue
                matched_shares = [
                    share for share in rent_repo.list_charge_payers(charge.id, organization_id=org_id)
                    if share.id in rent_payer_ids
                ]
                if not matched_shares:
                    continue
                for share in matched_shares:
                    assert share.id is not None
                    rent_payers[share.id] = (share.payer_id, charge.lease_id, charge.id)
                rent_beneficiaries[charge.id] = {
                    b.beneficiary_id for b in rent_repo.list_charge_beneficiaries(charge.id, organization_id=org_id)
                }

    targets: set[tuple[DataSilo, PolicyTarget]] = set()
    required_owner_ben_ids: set[int] = set()
    rent_target_ben_sets: list[set[int]] = []
    for allocation in allocations:
        eff_domain = allocation.payment_domain
        if (
            allocation.organization_id != org_id or allocation.payment_id != (payment.id or 0)
            or (eff_domain != domain if not combined else eff_domain not in _SINGLE_PAYMENT_DOMAINS)
        ):
            raise SiloAccessDeniedError("Target not found.")
        silo = DataSilo.OWNERSHIP_SILO
        lease = payment_lease
        payer_id = None
        if eff_domain == "rent" and allocation.target_type == "rent":
            rent_info = rent_payers.get(allocation.rent_charge_payer_id)
            if rent_info is None:
                raise SiloAccessDeniedError("Target not found.")
            payer_id, charge_lease_id, charge_id = rent_info
            lease = leases.get(charge_lease_id)
            if (
                lease is None
                or payment.lease_id not in {None, charge_lease_id}
                or payment.lease_payer_id not in {None, payer_id}
                or allocation.lease_payer_id not in {None, payer_id}
            ):
                raise SiloAccessDeniedError("Target not found.")
            charge_bens = rent_beneficiaries.get(charge_id, set())
            if payment.beneficiary_type == "unit_owner":
                assert payment.beneficiary_unit_owner_id is not None
                if payment.beneficiary_unit_owner_id not in charge_bens:
                    raise SiloAccessDeniedError("Target not found.")
                required_owner_ben_ids.add(payment.beneficiary_unit_owner_id)
            elif charge_bens:
                rent_target_ben_sets.append(charge_bens)
        elif eff_domain == "private_bill" and allocation.target_type == "specific_bill":
            bill_id = allocation.expense_bill_id
            bill = ledger_repo.get_expense_bill_by_id(bill_id, organization_id=org_id) if bill_id is not None else None
            if (
                bill is None or bill.building_id != building.id
                or bill.collection_mode != "standalone" or bill.status != "issued"
                or bill.entry_direction == "refund"
                or (bill.apartment_id is not None and bill.apartment_id != apartment.id)
                or (bill.apartment_id is None and allocation.expense_allocation_id is None)
            ):
                raise SiloAccessDeniedError("Target not found.")
            if allocation.expense_allocation_id is not None:
                ea = ledger_repo.get_expense_allocation_by_id(
                    allocation.expense_allocation_id, organization_id=org_id,
                )
                if (
                    ea is None or ea.expense_bill_id != bill.id or ea.apartment_id != apartment.id
                    or ea.collection_mode != "standalone" or ea.building_id not in (None, building.id)
                    or ea.beneficiary_type != bill.beneficiary_type
                    or ea.beneficiary_unit_owner_id != bill.beneficiary_unit_owner_id
                ):
                    raise SiloAccessDeniedError("Target not found.")
                if ea.lease_id is not None and lease is None:
                    lease = leases.get(ea.lease_id)
                if tenant and (ea.payer_responsibility != "tenant" or ea.lease_payer_id != allocation.lease_payer_id):
                    raise SiloAccessDeniedError("Target not found.")
            if payment.beneficiary_type == "unit_owner":
                if not combined and bill.beneficiary_type != "unit_owner":
                    raise SiloAccessDeniedError("Target not found.")
                if bill.beneficiary_type == "unit_owner" and bill.beneficiary_unit_owner_id != payment.beneficiary_unit_owner_id:
                    raise SiloAccessDeniedError("Target not found.")
            if bill.beneficiary_type == "unit_owner" and bill.beneficiary_unit_owner_id is not None:
                required_owner_ben_ids.add(bill.beneficiary_unit_owner_id)
            if bill.silo == "ownership" or bill.beneficiary_type == "unit_owner":
                silo = DataSilo.OWNERSHIP_SILO
            elif bill.silo == "building" and bill.beneficiary_type == "building":
                building_target = PolicyTarget(building.public_uuid, apartment.public_uuid)
                try:
                    policy_engine.evaluate(
                        actor, DataSilo.BUILDING_SILO, building_target, AccessMode.WRITE, as_of=now,
                    )
                except SiloAccessDeniedError:
                    silo = DataSilo.OWNERSHIP_SILO
                else:
                    silo = DataSilo.BUILDING_SILO
                    if bill.lease_id is not None and lease is None:
                        lease = leases.get(bill.lease_id)
            elif bill.payer_responsibility == "owner":
                silo = DataSilo.OWNERSHIP_SILO
            if tenant:
                payer_id = allocation.lease_payer_id
                if not _bill_has_tenant_share(bill, lease, payer_id, building_repo, ledger_repo):
                    raise SiloAccessDeniedError("Target not found.")
        elif eff_domain == "common_charges" and allocation.target_type == "common_charge_assessment":
            if not combined and payment.beneficiary_type == "unit_owner":
                raise SiloAccessDeniedError("Target not found.")
            assessment = assessments.get(allocation.common_charge_assessment_id)
            if assessment is None:
                raise SiloAccessDeniedError("Target not found.")
            silo = DataSilo.BUILDING_SILO
            if assessment.payer_responsibility == "tenant":
                if tenant and assessment.lease_id is None and assessment.lease_payer_id is None:
                    lease = payment_lease
                    payer_id = allocation.lease_payer_id
                    if lease is None or allocation.billing_year is None or allocation.billing_month is None:
                        raise SiloAccessDeniedError("Target not found.")
                    period_start = date(allocation.billing_year, allocation.billing_month, 1)
                    if lease.start_date > period_start or (lease.end_date is not None and lease.end_date < period_start):
                        raise SiloAccessDeniedError("Target not found.")
                else:
                    lease = leases.get(assessment.lease_id)
                    payer_id = assessment.lease_payer_id
                if assessment.lease_id is not None and lease is None:
                    raise SiloAccessDeniedError("Target not found.")
            elif assessment.payer_responsibility == "owner":
                lease = None
            else:
                raise SiloAccessDeniedError("Target not found.")
        elif eff_domain == "common_charges" and allocation.target_type in {"oil", "oil_buy_in", "reserve_fund", "opening_balance"}:
            if not combined and payment.beneficiary_type == "unit_owner":
                raise SiloAccessDeniedError("Target not found.")
            silo = DataSilo.BUILDING_SILO
        else:
            raise SiloAccessDeniedError("Target not found.")

        if tenant and (
            payer_id is None or payer_id != payment.lease_payer_id or payer_id != allocation.lease_payer_id
            or lease is None or lease.id != payment.lease_id
        ):
            raise SiloAccessDeniedError("Target not found.")
        targets.add((silo, PolicyTarget(
            building.public_uuid, apartment.public_uuid, lease.public_uuid if lease else None,
            payer_id if tenant else None,
        )))

    if not targets:
        silo = (
            DataSilo.BUILDING_SILO if domain == "common_charges"
            else DataSilo.OWNERSHIP_SILO
        )
        targets.add((silo, PolicyTarget(building.public_uuid, apartment.public_uuid)))

    if payment.beneficiary_type == "unit_owner" and allocations and payment.beneficiary_unit_owner_id not in required_owner_ben_ids:
        raise SiloAccessDeniedError("Target not found.")

    silos_used = {silo for silo, _ in targets}
    if combined and {DataSilo.BUILDING_SILO, DataSilo.OWNERSHIP_SILO} <= silos_used and not tenant:
        dual_target = PolicyTarget(building.public_uuid, apartment.public_uuid)
        beneficiaries_to_check: list[str] = [building.public_uuid]
        for owner_id in sorted(required_owner_ben_ids):
            owner_rec = apt_owners_all.get(owner_id)
            if owner_rec is None:
                raise SiloAccessDeniedError("Target not found.")
            beneficiaries_to_check.append(owner_rec.public_uuid)
        for ben_uuid in beneficiaries_to_check:
            policy_engine.evaluate_dual_silo(
                actor, dual_target, AccessMode.WRITE, beneficiary_uuid=ben_uuid, as_of=now, session_roles_only=True,
            )
    else:
        for silo, target in targets:
            policy_engine.evaluate_payment_write(
                actor, silo, target, tenant_submission=submitting, as_of=now, ip_address=ip_address,
            )

    if actor.active_role in _OWNER_ROLES and not tenant and (required_owner_ben_ids or rent_target_ben_sets):
        if actor_user_id is None:
            raise SiloAccessDeniedError("Target not found.")
        actor_owner_ids = {
            o.id
            for o in building_repo.list_unit_owners_for_apartment(
                apartment.id, organization_id=org_id, active_only=True, on_date=local_date,
            )
            if o.id is not None and o.user_id == actor_user_id and o.ownership_type in _ACTIVE_OWNERSHIP_TYPES
        }
        if not required_owner_ben_ids <= actor_owner_ids:
            raise SiloAccessDeniedError("Target not found.")
        for ben_set in rent_target_ben_sets:
            if not (actor_owner_ids & ben_set):
                raise SiloAccessDeniedError("Target not found.")
