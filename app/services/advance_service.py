"""Hexagonal service for earmarked advance requests, collections, cancellations, and single settlement.

Enforces ``BUILDING_SILO`` RBAC with Zero Enumeration (HTTP 404), strict state transitions
(``draft -> issued -> settled | cancelled``), earmarked collection isolation from free credit,
exact ISO 4217 minor-unit precision, idempotency replay / 409 conflict checks, and append-only
``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamAuditLogRecord
from app.domain.ledger import (
    ADVANCE_PURPOSE_TYPES,
    EXPENSE_PAYER_RESPONSIBILITIES,
    ActualPayerRef,
    AdvanceCommitmentRecord,
    AdvanceRequestRecord,
    AdvanceSettlementRecord,
    CreditSourceRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    FinancialRelationshipKey,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines._common import (
    EngineValidationError, allocate_with_largest_remainder, currency_minor_units, quantize_money, to_decimal,
)
from app.engines._split_ledger_payers import (
    matches_charge_category, resolve_multi_unit_payer_shares, select_period_lease,
)
from app.engines.advance_engine import (
    ActualShareInput,
    AdvanceCommitmentInput,
    AdvanceSettlementPlan,
    is_future_advance_bill,
    plan_advance_cancellation,
    plan_advance_settlement,
    require_advance_transition,
)
from app.engines.allocation_engine import allocate_expense, resolve_apartment_occupancy
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.services._property_auth import ensure_utc, normalize_uuid_or_404, resolve_org_and_user
from app.services._property_helpers import UNSET


class AdvanceError(Exception):
    """Base application error for advance request operations."""

    http_status: int = 400
    error_key: str = "errors.advance_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class AdvanceNotFoundError(AdvanceError):
    """Raised when an advance request or commitment is absent in scope (HTTP 404)."""

    http_status: int = 404
    error_key: str = "errors.not_found"


class AdvanceValidationError(AdvanceError):
    """Raised when inputs, amounts, or allocation rules fail (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.advance_validation_failed"


class AdvanceOwnerConfirmation(AdvanceValidationError):
    """Occupied apartments with no eligible tenant payers need explicit approval."""

    error_key = "finance_v2.advance_confirm_owners"

    def __init__(self, apartments: list[ApartmentRecord]) -> None:
        super().__init__("Confirm the operational owners for these occupied apartments.")
        self.apartments = apartments


class AdvanceConflictError(AdvanceError):
    """Raised on invalid state transitions, duplicate settlement, or idempotency conflicts (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.advance_conflict"


@dataclass(frozen=True, slots=True)
class AdvanceRequestView:
    """Reconciled read model of an ``AdvanceRequestRecord`` and its commitments."""

    request: AdvanceRequestRecord
    commitments: tuple[AdvanceCommitmentRecord, ...]
    total_collected: Decimal
    total_remaining_requested: Decimal


@dataclass(frozen=True, slots=True)
class AdvanceCollectionResult:
    """Outcome of recording an earmarked collection against an issued commitment."""

    request: AdvanceRequestRecord
    commitment: AdvanceCommitmentRecord
    payment: PaymentRecord
    allocation: PaymentAllocationRecord


@dataclass(frozen=True, slots=True)
class AdvanceSettlementView:
    """Outcome of settling an issued advance request against one actual purchase."""

    request: AdvanceRequestRecord
    settlement: AdvanceSettlementRecord
    plan: AdvanceSettlementPlan
    commitments: tuple[AdvanceCommitmentRecord, ...]
    created_credit_sources: tuple[CreditSourceRecord, ...]
    created_expense_allocations: tuple[ExpenseAllocationRecord, ...]


@dataclass(frozen=True, slots=True)
class AdvanceCancellationView:
    """Outcome of cancelling a draft or issued advance request."""

    request: AdvanceRequestRecord
    commitments: tuple[AdvanceCommitmentRecord, ...]
    released_credit_sources: tuple[CreditSourceRecord, ...]


def _zero(currency: str) -> Decimal:
    return quantize_money(Decimal("0"), currency=currency)


def _parse_positive_amount(
    value: Decimal | int | str | float, *, currency: str, field_name: str
) -> Decimal:
    if isinstance(value, bool):
        raise AdvanceValidationError(f"{field_name} must be numeric, not bool.")
    try:
        raw = to_decimal(value, field_name=field_name)
    except EngineValidationError as exc:
        raise AdvanceValidationError(str(exc)) from exc
    if not raw.is_finite() or raw <= 0:
        raise AdvanceValidationError(f"{field_name} must be a finite positive amount.")
    quantized = quantize_money(raw, currency=currency)
    if quantized != raw:
        raise AdvanceValidationError(
            f"{field_name} exceeds allowed decimal precision for {currency}."
        )
    return quantized


def _clean_optional_str(value: str | None, *, max_len: int, field_name: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise AdvanceValidationError(f"{field_name} must be a string.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_len:
        raise AdvanceValidationError(f"{field_name} cannot exceed {max_len} characters.")
    return cleaned


def _clean_required_str(value: str | None, *, max_len: int, field_name: str) -> str:
    cleaned = _clean_optional_str(value, max_len=max_len, field_name=field_name)
    if cleaned is None:
        raise AdvanceValidationError(f"{field_name} must not be empty.")
    return cleaned


def _compute_share_pct(amount: Decimal, total: Decimal, zero: Decimal) -> Decimal:
    if total <= zero:
        return Decimal("0.0000")
    raw = quantize_money((amount / total) * Decimal("100"), decimals=4)
    return max(Decimal("0.0000"), min(Decimal("100.0000"), raw))


class AdvanceService:
    """Hexagonal service managing the full lifecycle of earmarked advance requests."""

    def __init__(
        self,
        *,
        finance_repo: FinanceLedgerRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._finance_repo = finance_repo
        self._ledger_repo = ledger_repo
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(
            iam_repo=iam_repo, building_repo=building_repo
        )
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    def _resolve_actor_ids(self, actor: ActorContext) -> tuple[int, int]:
        org, user, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        return org.id, user.id

    def _audit(
        self,
        *,
        org_id: int,
        user_id: int | None,
        action: str,
        entity_type: str,
        entity_uuid: str,
        ip: str | None = None,
        old_val: dict[str, Any] | None = None,
        new_val: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id,
                actor_user_id=user_id,
                ip_address=ip,
                action=action,
                entity_type=entity_type,
                entity_uuid=entity_uuid,
                old_value_json=old_val,
                new_value_json=new_val,
            )
        )

    def _authorize_building(
        self,
        actor: ActorContext,
        org_id: int,
        building: BuildingRecord | None,
        mode: AccessMode,
        *,
        now: datetime,
        ip_address: str | None,
    ) -> BuildingRecord:
        if building is None or building.id is None or not building.is_active:
            raise SiloAccessDeniedError("Target not found.")
        if mode == AccessMode.WRITE and (
            actor.is_magic_link or actor.active_role in {"tenant", "co_tenant"}
        ):
            raise SiloAccessDeniedError("Target not found.")
        self._policy_engine.evaluate(
            actor,
            DataSilo.BUILDING_SILO,
            PolicyTarget(building_uuid=building.public_uuid),
            mode,
            as_of=now,
            ip_address=ip_address,
        )
        return building

    def _load_authorized_request(
        self,
        actor: ActorContext,
        org_id: int,
        request_uuid: str,
        mode: AccessMode,
        *,
        now: datetime,
        ip_address: str | None,
    ) -> tuple[AdvanceRequestRecord, BuildingRecord]:
        norm_uuid = normalize_uuid_or_404(request_uuid)
        req = self._finance_repo.get_advance_request_by_uuid(norm_uuid, organization_id=org_id)
        if req is None or req.id is None:
            raise SiloAccessDeniedError("Target not found.")
        bld = self._building_repo.get_building_by_id(req.building_id, organization_id=org_id)
        bld = self._authorize_building(actor, org_id, bld, mode, now=now, ip_address=ip_address)
        return req, bld

    def _build_view(self, org_id: int, req: AdvanceRequestRecord) -> AdvanceRequestView:
        assert req.id is not None
        commitments = tuple(
            self._finance_repo.list_advance_commitments(
                organization_id=org_id, advance_request_id=req.id
            )
        )
        zero = _zero(req.currency)
        total_collected = quantize_money(
            sum((c.collected_amount for c in commitments), zero), currency=req.currency
        )
        if not commitments and req.status == "settled":
            # Imported historical settlements may contain only the reconciled totals.
            settlements = self._finance_repo.list_advance_settlements(
                organization_id=org_id, advance_request_ids=(req.id,)
            )
            if settlements:
                total_collected = settlements[0].collected_total_amount
        remaining = quantize_money(
            max(zero, req.total_requested - total_collected), currency=req.currency
        ) if req.status in {"draft", "issued"} else zero
        return AdvanceRequestView(
            request=req,
            commitments=commitments,
            total_collected=total_collected,
            total_remaining_requested=remaining,
        )

    def _resolve_profile_id(
        self,
        *,
        org_id: int,
        building_id: int,
        allocation_profile_uuid: str | None,
    ) -> int | None:
        if allocation_profile_uuid is None:
            return None
        norm_uuid = normalize_uuid_or_404(allocation_profile_uuid)
        profiles = self._building_repo.list_allocation_profiles_for_building(
            building_id, organization_id=org_id
        )
        profile = next((p for p in profiles if p.public_uuid == norm_uuid), None)
        if profile is None or profile.id is None:
            raise AdvanceValidationError("Allocation profile not found in this building.")
        if profile.allocation_method == "submeter":
            raise AdvanceValidationError(
                "Submeter profiles cannot be used to split a future advance request."
            )
        return profile.id

    def _resolve_shares_for_amount(
        self,
        *,
        org_id: int,
        building: BuildingRecord,
        total_amount: Decimal,
        currency: str,
        payer_responsibility: str,
        on_date: date,
        allocation_profile_id: int | None,
        amount_by_apartment: Mapping[int | str, Decimal | int | str] | None,
        charge_category: str = "specific_bill",
        confirmed_owner_apartments: frozenset[str] = frozenset(),
        fallback_closed_to_owner: bool = True,
    ) -> list[tuple[FinancialRelationshipKey, Decimal, str]]:
        """Resolve per-payer (FinancialRelationshipKey, share_amount, payer_name) summing to total_amount."""
        assert building.id is not None
        zero = _zero(currency)
        apartments = self._building_repo.list_apartments_for_building(
            building.id, organization_id=org_id, active_only=False
        )
        apt_by_id: dict[int, ApartmentRecord] = {a.id: a for a in apartments if a.id is not None}
        apt_by_uuid: dict[str, ApartmentRecord] = {a.public_uuid: a for a in apartments if a.id is not None}

        buckets: list[tuple[str, dict[int, Decimal]]] = []
        occupancy_periods = self._building_repo.list_occupancy_periods_for_building(
            building.id, organization_id=org_id
        )
        occupied = {
            period.apartment_id for period in occupancy_periods
            if period.status == "occupied" and period.is_active_on(on_date)
        }

        if amount_by_apartment is not None:
            if not amount_by_apartment:
                raise AdvanceValidationError("amount_by_apartment must not be empty.")
            resolved_map: dict[int, Decimal] = {}
            for raw_key, raw_amt in amount_by_apartment.items():
                if isinstance(raw_key, int):
                    apt = apt_by_id.get(raw_key)
                elif isinstance(raw_key, str):
                    apt = apt_by_uuid.get(raw_key.strip().lower())
                else:
                    apt = None
                if apt is None or apt.id is None:
                    raise AdvanceValidationError(
                        f"Apartment {raw_key!r} does not belong to building {building.public_uuid}."
                    )
                if apt.id in resolved_map:
                    raise AdvanceValidationError(f"Duplicate apartment {raw_key!r} in split.")
                if isinstance(raw_amt, bool):
                    raise AdvanceValidationError("Apartment share must be numeric, not bool.")
                try:
                    dec = to_decimal(raw_amt, field_name="apartment_share")
                except EngineValidationError as exc:
                    raise AdvanceValidationError(str(exc)) from exc
                if not dec.is_finite() or dec < 0:
                    raise AdvanceValidationError("Apartment share must be non-negative.")
                q = quantize_money(dec, currency=currency)
                if q != dec:
                    raise AdvanceValidationError(
                        f"Apartment share exceeds decimal precision for {currency}."
                    )
                resolved_map[apt.id] = q
            total_map = quantize_money(sum(resolved_map.values(), zero), currency=currency)
            if total_map != total_amount:
                raise AdvanceValidationError(
                    f"Apartment split total ({total_map}) must equal {total_amount}."
                )
            buckets.append((payer_responsibility, {k: v for k, v in resolved_map.items() if v > zero}))
        elif allocation_profile_id is not None:
            profiles = self._building_repo.list_allocation_profiles_for_building(
                building.id, organization_id=org_id
            )
            profile = next((p for p in profiles if p.id == allocation_profile_id), None)
            if profile is None:
                raise AdvanceValidationError("Allocation profile not found in this building.")
            if profile.allocation_method == "submeter":
                raise AdvanceValidationError(
                    "Submeter profiles require explicit apartment amounts."
                )
            active_apts = [a for a in apartments if a.is_active and a.id is not None]
            occupancies = resolve_apartment_occupancy(
                active_apts, occupancy_periods, on_date.year, on_date.month
            )
            try:
                alloc_res = allocate_expense(
                    total_amount,
                    active_apts,
                    occupancies,
                    profile=profile,
                    apply_closed_unit_rule=False if payer_responsibility == "owner" else None,
                )
            except EngineValidationError as exc:
                raise AdvanceValidationError(str(exc)) from exc
            if payer_responsibility == "tenant":
                t_map = {ln.apartment_id: ln.tenant_charge for ln in alloc_res.lines if ln.tenant_charge > zero}
                o_map = {ln.apartment_id: ln.owner_charge for ln in alloc_res.lines if ln.owner_charge > zero}
                if t_map:
                    buckets.append(("tenant", t_map))
                if o_map:
                    buckets.append(("owner", o_map))
            else:
                buckets.append(
                    (
                        payer_responsibility,
                        {ln.apartment_id: ln.total_charge for ln in alloc_res.lines if ln.total_charge > zero},
                    )
                )
        else:
            raise AdvanceValidationError(
                "Either an allocation profile or explicit amount_by_apartment is required."
            )

        needed_apt_ids = sorted({aid for _, mapping in buckets for aid in mapping})
        if not needed_apt_ids:
            raise AdvanceValidationError("No eligible apartments found for advance allocation.")

        owners: list[UnitOwnerRecord] = []
        leases_by_apt: dict[int, LeaseRecord] = {}
        payers_by_lease: dict[int, list[LeasePayerRecord]] = {}
        payer_role_by_lp_id: dict[int, str] = {}

        tenant_apts = {aid for resp, mapping in buckets if resp != "owner" for aid in mapping}
        needs_confirmation = []
        for apt_id in needed_apt_ids:
            lease = None
            needs_tenant = apt_id in tenant_apts and apt_id in occupied
            if needs_tenant:
                apt_leases = self._building_repo.list_leases_for_apartment(apt_id, organization_id=org_id)
                lease = select_period_lease(apt_leases, apt_id, on_date)
            if lease is not None:
                leases_by_apt[apt_id] = lease
                if lease.id is not None:
                    lps = self._building_repo.list_lease_payers(
                        lease.id, organization_id=org_id, active_only=False
                    )
                    if not any(
                        lp.id is not None and (lp.is_active or lp.valid_to is not None)
                        and lp.is_valid_on(on_date)
                        and matches_charge_category(lp.charge_category, charge_category)
                        for lp in lps
                    ):
                        leases_by_apt.pop(apt_id)
                    payers_by_lease[lease.id] = lps
                    for lp in lps:
                        if lp.id is not None:
                            payer_role_by_lp_id[lp.id] = lp.payer_role or "primary_tenant"
            if needs_tenant and apt_id not in leases_by_apt:
                apartment = apt_by_id[apt_id]
                if apartment.public_uuid not in confirmed_owner_apartments:
                    needs_confirmation.append(apartment)
            owners.extend(
                self._building_repo.list_unit_owners_for_apartment(
                    apt_id, organization_id=org_id, active_only=False, on_date=on_date
                )
            )

        if needs_confirmation:
            raise AdvanceOwnerConfirmation(needs_confirmation)
        resolved: list[tuple[FinancialRelationshipKey, Decimal, str]] = []
        for resp, mapping in buckets:
            if not mapping:
                continue
            try:
                shares = resolve_multi_unit_payer_shares(
                    mapping,
                    payer_responsibility=resp,
                    on_date=on_date,
                    currency=currency,
                    unit_owners=owners,
                    leases_by_apartment=leases_by_apt,
                    lease_payers_by_lease=payers_by_lease,
                    fallback_closed_to_owner=fallback_closed_to_owner,
                    charge_category=charge_category,
                )
            except EngineValidationError as exc:
                raise AdvanceValidationError(str(exc)) from exc
            for share in shares:
                if share.payer_responsibility == "tenant":
                    if share.lease_id is None or share.lease_payer_id is None:
                        raise AdvanceValidationError(
                            f"Apartment {share.apartment_id} has no active lease payer on {on_date}."
                        )
                    rel = FinancialRelationshipKey(
                        organization_id=org_id,
                        building_id=building.id,
                        apartment_id=share.apartment_id,
                        payer_responsibility="tenant",
                        payer_role=payer_role_by_lp_id.get(share.lease_payer_id, "primary_tenant"),
                        silo="building",
                        beneficiary_type="building",
                        beneficiary_id=building.id,
                        currency=currency,
                        lease_id=share.lease_id,
                        lease_payer_id=share.lease_payer_id,
                    )
                else:
                    if share.unit_owner_id is None:
                        raise AdvanceValidationError(
                            f"Apartment {share.apartment_id} has no active unit owner on {on_date}."
                        )
                    rel = FinancialRelationshipKey(
                        organization_id=org_id,
                        building_id=building.id,
                        apartment_id=share.apartment_id,
                        payer_responsibility="owner",
                        payer_role="owner",
                        silo="building",
                        beneficiary_type="building",
                        beneficiary_id=building.id,
                        currency=currency,
                        unit_owner_id=share.unit_owner_id,
                    )
                resolved.append((rel, share.amount_due, share.payer_name))

        return resolved

    # --- CRUD & Draft ---

    def _future_bill(
        self, *, org_id: int, building_id: int, currency: str, bill_uuid: str,
        existing_bill_id: int | None = None,
    ) -> ExpenseBillRecord:
        bill = self._ledger_repo.get_expense_bill_by_uuid(
            normalize_uuid_or_404(bill_uuid), organization_id=org_id
        )
        if bill is None or bill.id is None or bill.building_id != building_id or bill.silo != "building":
            raise SiloAccessDeniedError("Target not found.")
        bill = self._ledger_repo.lock_expense_bill(bill.id, organization_id=org_id)
        if bill is None or bill.id is None or bill.building_id != building_id or bill.silo != "building":
            raise SiloAccessDeniedError("Target not found.")
        if (
            not is_future_advance_bill(bill, currency=currency)
            or self._ledger_repo.list_expense_allocations(organization_id=org_id, expense_bill_id=bill.id)
        ):
            raise AdvanceValidationError("Select an unallocated future standalone expense.",
                                         error_key="finance_v2.advance_invalid_expense")
        if bill.allocation_profile_id is not None:
            profiles = self._building_repo.list_allocation_profiles_for_building(building_id, organization_id=org_id)
            if not any(p.id == bill.allocation_profile_id and p.allocation_method != "submeter" for p in profiles):
                raise AdvanceValidationError("Select an expense without a submeter profile.",
                                             error_key="finance_v2.advance_invalid_expense")
        if bill.id != existing_bill_id and self._ledger_repo.expense_has_advance(bill.id, organization_id=org_id):
            raise AdvanceConflictError("Expense already linked to an advance.",
                                       error_key="finance_v2.advance_linked_expense")
        return bill

    def _linked_amounts(
        self, req: AdvanceRequestRecord, total: Decimal,
        override: Mapping[int | str, Decimal | int | str] | None,
    ) -> Mapping[int | str, Decimal | int | str] | None:
        if req.expense_bill_id is None:
            return override
        if override is not None:
            raise AdvanceValidationError("Use the selected expense distribution.")
        bill = self._ledger_repo.get_expense_bill_by_id(req.expense_bill_id, organization_id=req.organization_id)
        if bill is None or bill.building_id != req.building_id or bill.silo != "building":
            raise SiloAccessDeniedError("Target not found.")
        if bill.manual_amounts is not None:
            return self._scale_manual_amounts(bill, total)
        return {bill.apartment_id: total} if bill.apartment_id is not None else None

    @staticmethod
    def _scale_manual_amounts(bill: ExpenseBillRecord, total: Decimal) -> dict[str, Decimal]:
        assert bill.manual_amounts is not None
        # Stable ordering makes rounding ties identical after a workbook round trip.
        return allocate_with_largest_remainder(
            total, dict(sorted(bill.manual_amounts.items())), decimals=currency_minor_units(bill.base_currency),
        )

    def create_draft(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        title: str,
        total_requested: Decimal | int | str | float,
        expense_bill_uuid: str | None = None,
        purpose_type: str = "oil_purchase",
        payer_responsibility: str = "tenant",
        allocation_profile_uuid: str | None = None,
        due_date: date | None = None,
        notes: str | None = None,
        idempotency_key: str | None = None,
        ip_address: str | None = None,
    ) -> AdvanceRequestView:
        """Create a draft earmarked advance request inside ``BUILDING_SILO``."""
        now = self._now()
        org_id, user_id = self._resolve_actor_ids(actor)
        bld = self._building_repo.get_building_by_uuid(
            normalize_uuid_or_404(building_uuid), organization_id=org_id
        )
        bld = self._authorize_building(
            actor, org_id, bld, AccessMode.WRITE, now=now, ip_address=ip_address
        )
        assert bld.id is not None

        cleaned_title = _clean_required_str(title, max_len=200, field_name="title")
        if purpose_type not in ADVANCE_PURPOSE_TYPES:
            raise AdvanceValidationError(f"Unsupported purpose_type: {purpose_type!r}.")
        if payer_responsibility not in EXPENSE_PAYER_RESPONSIBILITIES:
            raise AdvanceValidationError(
                f"Unsupported payer_responsibility: {payer_responsibility!r}."
            )
        currency = bld.base_currency.strip().upper()
        amount = _parse_positive_amount(
            total_requested, currency=currency, field_name="total_requested"
        )
        profile_id = self._resolve_profile_id(
            org_id=org_id, building_id=bld.id, allocation_profile_uuid=allocation_profile_uuid
        )
        cleaned_notes = _clean_optional_str(notes, max_len=1000, field_name="notes")
        cleaned_key = _clean_optional_str(idempotency_key, max_len=255, field_name="idempotency_key")

        with self._finance_repo.finance_transaction(org_id):
            existing = None
            if cleaned_key is not None:
                existing = next(
                    (
                        r
                        for r in self._finance_repo.list_advance_requests(organization_id=org_id)
                        if r.idempotency_key == cleaned_key
                    ),
                    None,
                )
            bill_id = None
            if expense_bill_uuid is not None:
                bill = self._future_bill(
                    org_id=org_id, building_id=bld.id, currency=currency, bill_uuid=expense_bill_uuid,
                    existing_bill_id=existing.expense_bill_id if existing else None,
                )
                bill_id, profile_id = bill.id, bill.allocation_profile_id
                payer_responsibility = bill.payer_responsibility
                purpose_type = "other"
            if existing is not None:
                if (
                    existing.building_id == bld.id and existing.expense_bill_id == bill_id
                    and existing.title == cleaned_title and existing.purpose_type == purpose_type
                    and existing.payer_responsibility == payer_responsibility
                    and existing.total_requested == amount and existing.allocation_profile_id == profile_id
                    and existing.due_date == due_date and existing.notes == cleaned_notes
                ):
                    return self._build_view(org_id, existing)
                raise AdvanceConflictError(
                    "Idempotency key already used with different advance request parameters."
                )

            created = self._finance_repo.create_advance_request(
                AdvanceRequestRecord(
                    organization_id=org_id,
                    building_id=bld.id,
                    title=cleaned_title,
                    expense_bill_id=bill_id,
                    purpose_type=purpose_type,
                    payer_responsibility=payer_responsibility,
                    allocation_profile_id=profile_id,
                    total_requested=amount,
                    currency=currency,
                    status="draft",
                    due_date=due_date,
                    created_by_user_id=user_id,
                    idempotency_key=cleaned_key,
                    notes=cleaned_notes,
                )
            )
            self._audit(
                org_id=org_id,
                user_id=user_id,
                action="advance_request.created",
                entity_type="advance_request",
                entity_uuid=created.public_uuid,
                ip=ip_address,
                new_val={
                    "building_uuid": bld.public_uuid,
                    "title": created.title,
                    "expense_bill_uuid": expense_bill_uuid,
                    "purpose_type": created.purpose_type,
                    "total_requested": str(created.total_requested),
                    "currency": created.currency,
                },
            )
            return self._build_view(org_id, created)

    def update_draft(
        self,
        actor: ActorContext,
        *,
        request_uuid: str,
        title: str | object = UNSET,
        expense_bill_uuid: str | object = UNSET,
        total_requested: Decimal | int | str | float | object = UNSET,
        purpose_type: str | object = UNSET,
        payer_responsibility: str | object = UNSET,
        allocation_profile_uuid: str | None | object = UNSET,
        due_date: date | None | object = UNSET,
        notes: str | None | object = UNSET,
        ip_address: str | None = None,
    ) -> AdvanceRequestView:
        """Update editable fields of a ``draft`` advance request."""
        now = self._now()
        org_id, user_id = self._resolve_actor_ids(actor)
        req, bld = self._load_authorized_request(
            actor, org_id, request_uuid, AccessMode.WRITE, now=now, ip_address=ip_address
        )
        assert req.id is not None and bld.id is not None

        with self._finance_repo.finance_transaction(org_id):
            locked = self._finance_repo.lock_advance_request(req.id, organization_id=org_id)
            if locked is None:
                raise SiloAccessDeniedError("Target not found.")
            if locked.status != "draft":
                raise AdvanceConflictError("Only draft advance requests can be edited.")

            new_title = (
                locked.title
                if title is UNSET
                else _clean_required_str(title, max_len=200, field_name="title")  # type: ignore[arg-type]
            )
            new_purpose = locked.purpose_type if purpose_type is UNSET else str(purpose_type)
            if new_purpose not in ADVANCE_PURPOSE_TYPES:
                raise AdvanceValidationError(f"Unsupported purpose_type: {new_purpose!r}.")
            new_resp = (
                locked.payer_responsibility
                if payer_responsibility is UNSET
                else str(payer_responsibility)
            )
            if new_resp not in EXPENSE_PAYER_RESPONSIBILITIES:
                raise AdvanceValidationError(f"Unsupported payer_responsibility: {new_resp!r}.")
            new_total = (
                locked.total_requested
                if total_requested is UNSET
                else _parse_positive_amount(
                    total_requested, currency=locked.currency, field_name="total_requested"  # type: ignore[arg-type]
                )
            )
            new_profile_id = (
                locked.allocation_profile_id
                if allocation_profile_uuid is UNSET
                else self._resolve_profile_id(
                    org_id=org_id,
                    building_id=bld.id,
                    allocation_profile_uuid=allocation_profile_uuid,  # type: ignore[arg-type]
                )
            )
            new_due = locked.due_date if due_date is UNSET else due_date  # type: ignore[assignment]
            bill_id = locked.expense_bill_id
            if expense_bill_uuid is not UNSET:
                bill = self._future_bill(
                    org_id=org_id, building_id=bld.id, currency=locked.currency,
                    bill_uuid=str(expense_bill_uuid), existing_bill_id=bill_id,
                )
                bill_id, new_profile_id = bill.id, bill.allocation_profile_id
                new_resp, new_purpose = bill.payer_responsibility, "other"
            elif bill_id is not None and (new_profile_id, new_resp, new_purpose) != (
                locked.allocation_profile_id, locked.payer_responsibility, locked.purpose_type
            ):
                raise AdvanceValidationError("Use the selected expense distribution.")
            new_notes = (
                locked.notes
                if notes is UNSET
                else _clean_optional_str(notes, max_len=1000, field_name="notes")  # type: ignore[arg-type]
            )

            updated = self._finance_repo.update_advance_request(
                replace(
                    locked,
                    title=new_title,
                    expense_bill_id=bill_id,
                    purpose_type=new_purpose,
                    payer_responsibility=new_resp,
                    total_requested=new_total,
                    allocation_profile_id=new_profile_id,
                    due_date=new_due,
                    notes=new_notes,
                ),
                organization_id=org_id,
            )
            assert updated is not None
            self._audit(
                org_id=org_id,
                user_id=user_id,
                action="advance_request.updated",
                entity_type="advance_request",
                entity_uuid=updated.public_uuid,
                ip=ip_address,
                old_val={"title": locked.title, "total_requested": str(locked.total_requested)},
                new_val={"title": updated.title, "total_requested": str(updated.total_requested)},
            )
            return self._build_view(org_id, updated)

    def delete_request(self, actor: ActorContext, *, request_uuid: str, ip_address: str | None = None) -> None:
        org_id, user_id = self._resolve_actor_ids(actor)
        req, _ = self._load_authorized_request(
            actor, org_id, request_uuid, AccessMode.WRITE, now=self._now(), ip_address=ip_address
        )
        assert req.id is not None
        with self._finance_repo.finance_transaction(org_id):
            locked = self._finance_repo.lock_advance_request(req.id, organization_id=org_id)
            if locked is None:
                raise SiloAccessDeniedError("Target not found.")
            if (
                locked.status not in {"draft", "cancelled"} or locked.issued_at or locked.oil_purchase_id
                or self._finance_repo.list_advance_commitments(organization_id=org_id, advance_request_id=req.id)
                or self._finance_repo.list_advance_settlements(organization_id=org_id, advance_request_ids=(req.id,))
            ):
                raise AdvanceConflictError("This advance has linked records.",
                                           error_key="finance_v2.advance_delete_blocked")
            if not self._finance_repo.delete_advance_request(locked.public_uuid, organization_id=org_id):
                raise SiloAccessDeniedError("Target not found.")
            self._audit(org_id=org_id, user_id=user_id, action="advance_request.deleted",
                        entity_type="advance_request", entity_uuid=locked.public_uuid, ip=ip_address,
                        old_val={"title": locked.title, "total_requested": str(locked.total_requested)})

    def get_advance_request(
        self,
        actor: ActorContext,
        *,
        request_uuid: str,
        ip_address: str | None = None,
    ) -> AdvanceRequestView:
        """Read one advance request and its commitments under ``BUILDING_SILO`` READ."""
        now = self._now()
        org_id, _ = self._resolve_actor_ids(actor)
        req, _ = self._load_authorized_request(
            actor, org_id, request_uuid, AccessMode.READ, now=now, ip_address=ip_address
        )
        return self._build_view(org_id, req)

    def list_advance_requests(
        self,
        actor: ActorContext,
        *,
        building_uuid: str,
        status: str | None = None,
        ip_address: str | None = None,
    ) -> list[AdvanceRequestView]:
        """List advance requests for an authorized building under ``BUILDING_SILO`` READ."""
        now = self._now()
        org_id, _ = self._resolve_actor_ids(actor)
        bld = self._building_repo.get_building_by_uuid(
            normalize_uuid_or_404(building_uuid), organization_id=org_id
        )
        bld = self._authorize_building(
            actor, org_id, bld, AccessMode.READ, now=now, ip_address=ip_address
        )
        assert bld.id is not None
        reqs = self._finance_repo.list_advance_requests(
            organization_id=org_id, building_id=bld.id, status=status
        )
        return [self._build_view(org_id, r) for r in reqs]

    # --- Issue ---

    def issue(
        self,
        actor: ActorContext,
        *,
        request_uuid: str,
        issue_date: date | None = None,
        amount_by_apartment: Mapping[int | str, Decimal | int | str] | None = None,
        fallback_closed_to_owner: bool = True,
        confirmed_owner_apartments: frozenset[str] = frozenset(),
        ip_address: str | None = None,
    ) -> AdvanceRequestView:
        """Transition a ``draft`` advance request to ``issued`` and persist per-payer commitments."""
        now = self._now()
        org_id, user_id = self._resolve_actor_ids(actor)
        req, bld = self._load_authorized_request(
            actor, org_id, request_uuid, AccessMode.WRITE, now=now, ip_address=ip_address
        )
        assert req.id is not None

        with self._finance_repo.finance_transaction(org_id):
            locked = self._finance_repo.lock_advance_request(req.id, organization_id=org_id)
            if locked is None:
                raise SiloAccessDeniedError("Target not found.")
            try:
                require_advance_transition(locked.status, "issued")
            except EngineValidationError as exc:
                raise AdvanceConflictError(str(exc)) from exc

            on_date = issue_date or now.date()
            resolved = self._resolve_shares_for_amount(
                org_id=org_id,
                building=bld,
                total_amount=locked.total_requested,
                currency=locked.currency,
                payer_responsibility=locked.payer_responsibility,
                on_date=on_date,
                allocation_profile_id=locked.allocation_profile_id,
                amount_by_apartment=self._linked_amounts(locked, locked.total_requested, amount_by_apartment),
                charge_category="oil" if locked.purpose_type == "oil_purchase" else "specific_bill",
                confirmed_owner_apartments=confirmed_owner_apartments,
                fallback_closed_to_owner=fallback_closed_to_owner,
            )
            zero = _zero(locked.currency)
            for rel, share_amount, _ in resolved:
                self._finance_repo.upsert_advance_commitment(
                    AdvanceCommitmentRecord(
                        organization_id=org_id,
                        advance_request_id=locked.id,
                        relationship=rel,
                        requested_amount=share_amount,
                        collected_amount=zero,
                        currency=locked.currency,
                    )
                )

            updated = self._finance_repo.update_advance_request(
                replace(locked, status="issued", issued_at=now),
                organization_id=org_id,
            )
            assert updated is not None
            self._audit(
                org_id=org_id,
                user_id=user_id,
                action="advance_request.issued",
                entity_type="advance_request",
                entity_uuid=updated.public_uuid,
                ip=ip_address,
                old_val={"status": "draft"},
                new_val={
                    "status": "issued",
                    "commitments_count": len(resolved),
                    "total_requested": str(updated.total_requested),
                    "confirmed_owner_apartments": sorted(confirmed_owner_apartments),
                },
            )
            return self._build_view(org_id, updated)

    # --- Earmarked Collection ---

    def record_collection(
        self,
        actor: ActorContext,
        *,
        request_uuid: str,
        commitment_uuid: str,
        amount: Decimal | int | str | float,
        payment_date: date,
        payment_method: str = "bank_transfer",
        reference_code: str | None = None,
        actual_payer: ActualPayerRef | None = None,
        notes: str | None = None,
        idempotency_key: str | None = None,
        ip_address: str | None = None,
    ) -> AdvanceCollectionResult:
        """Record an earmarked partial or full payment against an issued advance commitment.

        Does NOT create free credit; funds remain earmarked until settlement or cancellation.
        """
        now = self._now()
        org_id, user_id = self._resolve_actor_ids(actor)
        req, _ = self._load_authorized_request(
            actor, org_id, request_uuid, AccessMode.WRITE, now=now, ip_address=ip_address
        )
        assert req.id is not None

        norm_commit_uuid = normalize_uuid_or_404(commitment_uuid)
        parsed_amount = _parse_positive_amount(amount, currency=req.currency, field_name="amount")
        cleaned_method = _clean_required_str(payment_method, max_len=32, field_name="payment_method")
        cleaned_ref = _clean_optional_str(reference_code, max_len=120, field_name="reference_code")
        cleaned_notes = _clean_optional_str(notes, max_len=1000, field_name="notes")
        cleaned_key = _clean_optional_str(idempotency_key, max_len=255, field_name="idempotency_key")

        with self._finance_repo.finance_transaction(org_id):
            locked = self._finance_repo.lock_advance_request(req.id, organization_id=org_id)
            if locked is None:
                raise SiloAccessDeniedError("Target not found.")
            if locked.status != "issued":
                raise AdvanceConflictError(
                    f"Cannot record collection when advance request status is {locked.status!r}."
                )

            commitment = self._finance_repo.get_advance_commitment_by_uuid(
                norm_commit_uuid, organization_id=org_id
            )
            if commitment is None or commitment.id is None or commitment.advance_request_id != locked.id:
                raise AdvanceNotFoundError("Advance commitment not found for this request.")

            rel = commitment.relationship
            if cleaned_key is not None:
                prior_payments = self._finance_repo.list_payments_for_relationship(
                    organization_id=org_id, relationship=rel
                )
                replay_pmt = next(
                    (
                        p
                        for p in prior_payments
                        if p.idempotency_operation == "advance_collection"
                        and p.idempotency_key == cleaned_key
                    ),
                    None,
                )
                if replay_pmt is not None and replay_pmt.id is not None:
                    allocs = self._ledger_repo.list_allocations_for_payment(
                        replay_pmt.id, organization_id=org_id
                    )
                    if (
                        replay_pmt.amount_base == parsed_amount
                        and replay_pmt.payment_date == payment_date
                        and len(allocs) == 1
                        and allocs[0].advance_commitment_id == commitment.id
                    ):
                        return AdvanceCollectionResult(
                            request=locked,
                            commitment=commitment,
                            payment=replay_pmt,
                            allocation=allocs[0],
                        )
                    raise AdvanceConflictError(
                        "Idempotency key already used with different advance collection parameters."
                    )

            payment_rec = PaymentRecord(
                organization_id=org_id,
                building_id=locked.building_id,
                apartment_id=rel.apartment_id,
                payment_date=payment_date,
                amount_base=parsed_amount,
                amount_original=parsed_amount,
                currency_original=locked.currency,
                base_currency=locked.currency,
                payment_domain="common_charges",
                idempotency_operation="advance_collection",
                idempotency_key=cleaned_key,
                lease_id=rel.lease_id,
                lease_payer_id=rel.lease_payer_id,
                unit_owner_id=rel.unit_owner_id,
                payer_type="tenant" if rel.payer_responsibility == "tenant" else "owner",
                payment_method=cleaned_method,
                verification_status="verified",
                reference_code=cleaned_ref,
                actual_payer=actual_payer,
                recorded_by_user_id=user_id,
                beneficiary_type="building",
                notes=cleaned_notes,
            )
            alloc_rec = PaymentAllocationRecord(
                organization_id=org_id,
                payment_id=0,
                allocated_amount=parsed_amount,
                target_type="advance_request_payer",
                payment_domain="common_charges",
                advance_commitment_id=commitment.id,
                lease_payer_id=rel.lease_payer_id,
                unit_owner_id=rel.unit_owner_id,
                notes=cleaned_notes,
            )
            saved_pmt, saved_allocs = self._finance_repo.record_payment(payment_rec, [alloc_rec])
            new_collected = quantize_money(
                commitment.collected_amount + parsed_amount, currency=locked.currency
            )
            updated_commitment = self._finance_repo.upsert_advance_commitment(
                replace(commitment, collected_amount=new_collected)
            )
            self._audit(
                org_id=org_id,
                user_id=user_id,
                action="advance_request.collection_recorded",
                entity_type="advance_commitment",
                entity_uuid=updated_commitment.public_uuid,
                ip=ip_address,
                old_val={"collected_amount": str(commitment.collected_amount)},
                new_val={
                    "collected_amount": str(updated_commitment.collected_amount),
                    "payment_uuid": saved_pmt.public_uuid,
                    "amount": str(parsed_amount),
                },
            )
            return AdvanceCollectionResult(
                request=locked,
                commitment=updated_commitment,
                payment=saved_pmt,
                allocation=saved_allocs[0],
            )

    # --- Settlement Preview & Commit ---

    def _resolve_purchase_links(
        self,
        *,
        org_id: int,
        building_id: int,
        currency: str,
        expense_bill_uuid: str | None,
        oil_purchase_uuid: str | None,
        actual_total_amount: Decimal | int | str | float | None,
        request: AdvanceRequestRecord,
    ) -> tuple[ExpenseBillRecord | None, OilPurchaseRecord | None, Decimal]:
        if expense_bill_uuid is None and oil_purchase_uuid is None:
            raise AdvanceValidationError(
                "Settlement requires expense_bill_uuid or oil_purchase_uuid."
            )

        bill: ExpenseBillRecord | None = None
        oil: OilPurchaseRecord | None = None

        if request.expense_bill_id is not None:
            target = self._ledger_repo.get_expense_bill_by_id(request.expense_bill_id, organization_id=org_id)
            if target is None or target.building_id != building_id or target.silo != "building":
                raise SiloAccessDeniedError("Target not found.")
            if expense_bill_uuid and normalize_uuid_or_404(expense_bill_uuid) != target.public_uuid:
                raise AdvanceConflictError("Settle the selected expense only.",
                                           error_key="finance_v2.advance_linked_expense")
            expense_bill_uuid = target.public_uuid

        if expense_bill_uuid is not None:
            bill = self._ledger_repo.get_expense_bill_by_uuid(
                normalize_uuid_or_404(expense_bill_uuid), organization_id=org_id
            )
            if bill is None or bill.id is None or bill.building_id != building_id or bill.silo != "building":
                raise SiloAccessDeniedError("Target not found.")
            if bill.status == "void":
                raise AdvanceValidationError("Cannot settle an advance against a void expense bill.")
            if bill.collection_mode != "standalone":
                raise AdvanceValidationError(
                    "Settlement expense bill must use collection_mode='standalone' to avoid double-charging."
                )
            bill_currency = (
                bill.currency_original if bill.amount_original is not None else bill.base_currency
            )
            if bill_currency != currency:
                raise AdvanceValidationError(
                    f"Expense bill currency ({bill_currency}) does not match advance currency ({currency})."
                )
            existing_allocs = self._ledger_repo.list_expense_allocations(
                organization_id=org_id, expense_bill_id=bill.id
            )
            if existing_allocs:
                raise AdvanceConflictError(
                    "Expense bill already has allocations; settling against it would double-charge payers."
                )

        if oil_purchase_uuid is not None:
            oil = self._building_repo.get_oil_purchase_by_uuid(
                normalize_uuid_or_404(oil_purchase_uuid), organization_id=org_id
            )
            if oil is None or oil.id is None or oil.building_id != building_id:
                raise SiloAccessDeniedError("Target not found.")
            if oil.expense_bill_id is not None:
                raise AdvanceConflictError("Oil purchase has already been billed.")
            if actual_total_amount is not None and to_decimal(actual_total_amount) != oil.total_cost:
                raise AdvanceValidationError("Actual amount must match the oil purchase.")
            actual_total_amount = oil.total_cost

        for other in self._finance_repo.list_advance_requests(
            organization_id=org_id, building_id=building_id
        ):
            if other.id == request.id:
                continue
            if bill is not None and other.expense_bill_id == bill.id:
                raise AdvanceConflictError("Expense bill is already linked to another advance request.")
            if oil is not None and other.oil_purchase_id == oil.id:
                raise AdvanceConflictError("Oil purchase is already linked to another advance request.")

        if actual_total_amount is not None:
            total = _parse_positive_amount(
                actual_total_amount, currency=currency, field_name="actual_total_amount"
            )
        elif bill is not None:
            raw_total = bill.amount_original if bill.amount_original is not None else bill.amount_base
            total = _parse_positive_amount(raw_total, currency=currency, field_name="actual_total_amount")
        else:
            assert oil is not None
            total = _parse_positive_amount(
                oil.total_cost, currency=currency, field_name="actual_total_amount"
            )

        if bill is not None and bill.status == "draft" and bill.manual_amounts is not None:
            if any(amount == 0 for amount in self._scale_manual_amounts(bill, total).values()):
                raise AdvanceValidationError("Actual cost is too small to allocate to all selected apartments.",
                                             error_key="finance_v2.advance_manual_total_too_small")
        return bill, oil, total

    def _build_settlement_plan(
        self,
        *,
        org_id: int,
        bld: BuildingRecord,
        req: AdvanceRequestRecord,
        actual_total: Decimal,
        settlement_date: date,
        actual_shares_by_apartment: Mapping[int | str, Decimal | int | str] | None,
        fallback_closed_to_owner: bool,
        confirmed_owner_apartments: frozenset[str] = frozenset(),
    ) -> tuple[AdvanceSettlementPlan, list[AdvanceCommitmentRecord]]:
        assert req.id is not None
        commitments = self._finance_repo.list_advance_commitments(
            organization_id=org_id, advance_request_id=req.id
        )
        commit_inputs = [
            AdvanceCommitmentInput(
                commitment_id=c.id,
                relationship=c.relationship,
                requested_amount=c.requested_amount,
                collected_amount=c.collected_amount,
            )
            for c in commitments
        ]
        resolved_actual = self._resolve_shares_for_amount(
            org_id=org_id,
            building=bld,
            total_amount=actual_total,
            currency=req.currency,
            payer_responsibility=req.payer_responsibility,
            on_date=settlement_date,
            allocation_profile_id=req.allocation_profile_id,
            amount_by_apartment=self._linked_amounts(req, actual_total, actual_shares_by_apartment),
            charge_category="oil" if req.purpose_type == "oil_purchase" else "specific_bill",
            confirmed_owner_apartments=confirmed_owner_apartments,
            fallback_closed_to_owner=fallback_closed_to_owner,
        )
        actual_inputs = [
            ActualShareInput(
                relationship=rel,
                actual_share_amount=share_amt,
                payer_name=payer_name,
            )
            for rel, share_amt, payer_name in resolved_actual
        ]
        try:
            plan = plan_advance_settlement(
                commitments=commit_inputs,
                actual_shares=actual_inputs,
                actual_total_amount=actual_total,
                currency=req.currency,
            )
        except EngineValidationError as exc:
            raise AdvanceValidationError(str(exc)) from exc
        return plan, commitments

    def preview_settlement(
        self,
        actor: ActorContext,
        *,
        request_uuid: str,
        expense_bill_uuid: str | None = None,
        oil_purchase_uuid: str | None = None,
        actual_total_amount: Decimal | int | str | float | None = None,
        actual_shares_by_apartment: Mapping[int | str, Decimal | int | str] | None = None,
        settlement_date: date | None = None,
        fallback_closed_to_owner: bool = True,
        confirmed_owner_apartments: frozenset[str] = frozenset(),
        ip_address: str | None = None,
    ) -> AdvanceSettlementPlan:
        """Read-only preview of settlement deltas without mutating state."""
        now = self._now()
        org_id, _ = self._resolve_actor_ids(actor)
        req, bld = self._load_authorized_request(
            actor, org_id, request_uuid, AccessMode.READ, now=now, ip_address=ip_address
        )
        assert req.id is not None and bld.id is not None
        if req.status != "issued":
            raise AdvanceConflictError(
                f"Cannot preview settlement when advance request status is {req.status!r}."
            )
        _, _, actual_total = self._resolve_purchase_links(
            org_id=org_id,
            building_id=bld.id,
            currency=req.currency,
            expense_bill_uuid=expense_bill_uuid,
            oil_purchase_uuid=oil_purchase_uuid,
            actual_total_amount=actual_total_amount,
            request=req,
        )
        plan, _ = self._build_settlement_plan(
            org_id=org_id,
            bld=bld,
            req=req,
            actual_total=actual_total,
            settlement_date=settlement_date or now.date(),
            actual_shares_by_apartment=actual_shares_by_apartment,
            fallback_closed_to_owner=fallback_closed_to_owner,
            confirmed_owner_apartments=confirmed_owner_apartments,
        )
        return plan

    def settle(
        self,
        actor: ActorContext,
        *,
        request_uuid: str,
        expense_bill_uuid: str | None = None,
        oil_purchase_uuid: str | None = None,
        actual_total_amount: Decimal | int | str | float | None = None,
        actual_shares_by_apartment: Mapping[int | str, Decimal | int | str] | None = None,
        settlement_date: date | None = None,
        receivable_due_date: date | None = None,
        fallback_closed_to_owner: bool = True,
        confirmed_owner_apartments: frozenset[str] = frozenset(),
        notes: str | None = None,
        idempotency_key: str | None = None,
        ip_address: str | None = None,
    ) -> AdvanceSettlementView:
        """Settle an ``issued`` advance request once against one actual purchase.

        Creates free ``CreditSourceRecord`` (``source_type='advance_settlement'``) for payers with
        ``actual < collected`` and standalone ``ExpenseAllocationRecord`` receivables for payers
        with ``actual > collected``. Never double-charges the purchase.
        """
        now = self._now()
        org_id, user_id = self._resolve_actor_ids(actor)
        req, bld = self._load_authorized_request(
            actor, org_id, request_uuid, AccessMode.WRITE, now=now, ip_address=ip_address
        )
        assert req.id is not None and bld.id is not None

        cleaned_notes = _clean_optional_str(notes, max_len=1000, field_name="notes")
        cleaned_key = _clean_optional_str(idempotency_key, max_len=255, field_name="idempotency_key")
        eff_date = settlement_date or now.date()

        with self._finance_repo.finance_transaction(org_id):
            locked = self._finance_repo.lock_advance_request(req.id, organization_id=org_id)
            if locked is None:
                raise SiloAccessDeniedError("Target not found.")
            try:
                require_advance_transition(locked.status, "settled")
            except EngineValidationError as exc:
                raise AdvanceConflictError(str(exc)) from exc

            bill, oil, actual_total = self._resolve_purchase_links(
                org_id=org_id,
                building_id=bld.id,
                currency=locked.currency,
                expense_bill_uuid=expense_bill_uuid,
                oil_purchase_uuid=oil_purchase_uuid,
                actual_total_amount=actual_total_amount,
                request=locked,
            )
            plan, existing_commitments = self._build_settlement_plan(
                org_id=org_id,
                bld=bld,
                req=locked,
                actual_total=actual_total,
                settlement_date=eff_date,
                actual_shares_by_apartment=actual_shares_by_apartment,
                fallback_closed_to_owner=fallback_closed_to_owner,
                confirmed_owner_apartments=confirmed_owner_apartments,
            )

            if bill is not None and bill.status == "draft":
                # Finalize the original estimate exactly once. Only the net
                # receivables below are posted to the standalone ledger.
                finalized = replace(
                    bill, status="issued", issued_at=now, bill_date=eff_date,
                    amount_base=actual_total, amount_original=actual_total,
                    due_date=receivable_due_date or bill.due_date,
                    origin_type="oil_purchase" if oil is not None else bill.origin_type,
                    manual_amounts={
                        uuid: format(amount, "f") for uuid, amount in self._scale_manual_amounts(bill, actual_total).items()
                    } if bill.manual_amounts is not None else None,
                )
                bill = self._ledger_repo.update_expense_bill(finalized, organization_id=org_id)
                if bill is None:
                    raise SiloAccessDeniedError("Target not found.")
            receivable_bill: ExpenseBillRecord | None = bill
            if plan.total_receivables > _zero(locked.currency) and receivable_bill is None:
                receivable_bill = self._ledger_repo.create_expense_bill(
                    ExpenseBillRecord(
                        organization_id=org_id,
                        building_id=bld.id,
                        title=f"{locked.title} (Εκκαθάριση προκαταβολής)",
                        billing_year=eff_date.year,
                        billing_month=eff_date.month,
                        amount_base=plan.total_receivables,
                        amount_original=plan.total_receivables,
                        currency_original=locked.currency,
                        base_currency=locked.currency,
                        payer_responsibility=locked.payer_responsibility,
                        allocation_profile_id=locked.allocation_profile_id,
                        bill_date=eff_date,
                        due_date=receivable_due_date or locked.due_date,
                        origin_type="advance_settlement",
                        collection_mode="standalone",
                        status="issued",
                        issued_at=now,
                        silo="building",
                        beneficiary_type="building",
                        notes=cleaned_notes,
                    )
                )

            settlement_bill_id = (
                receivable_bill.id
                if receivable_bill is not None
                else (bill.id if bill is not None else None)
            )
            settlement_oil_id = oil.id if oil is not None else None

            settlement = self._finance_repo.create_advance_settlement(
                AdvanceSettlementRecord(
                    organization_id=org_id,
                    building_id=bld.id,
                    advance_request_id=locked.id,
                    expense_bill_id=settlement_bill_id,
                    oil_purchase_id=settlement_oil_id,
                    actual_total_amount=plan.actual_total_amount,
                    collected_total_amount=plan.total_collected,
                    currency=locked.currency,
                    settled_at=now,
                    recorded_by_user_id=user_id,
                    idempotency_key=cleaned_key,
                    notes=cleaned_notes,
                )
            )
            assert settlement.id is not None

            commit_by_rel = {c.relationship: c for c in existing_commitments}
            created_credits: list[CreditSourceRecord] = []
            created_allocs: list[ExpenseAllocationRecord] = []
            updated_commitments: list[AdvanceCommitmentRecord] = []
            zero = _zero(locked.currency)

            for line in plan.lines:
                credit_src_id: int | None = None
                expense_alloc_id: int | None = None

                if line.outcome == "credit":
                    credit_src = self._finance_repo.create_credit_source(
                        CreditSourceRecord(
                            organization_id=org_id,
                            relationship=line.relationship,
                            source_type="advance_settlement",
                            original_amount=line.credit_amount,
                            currency=locked.currency,
                            effective_date=eff_date,
                            advance_settlement_id=settlement.id,
                            recorded_by_user_id=user_id,
                            is_restricted=False,
                            notes=cleaned_notes or f"Advance settlement credit ({locked.public_uuid})",
                        )
                    )
                    assert credit_src.id is not None
                    credit_src_id = credit_src.id
                    created_credits.append(credit_src)
                elif line.outcome == "receivable":
                    assert receivable_bill is not None and receivable_bill.id is not None
                    rel = line.relationship
                    alloc = self._ledger_repo.create_expense_allocation(
                        ExpenseAllocationRecord(
                            organization_id=org_id,
                            building_id=bld.id,
                            expense_bill_id=receivable_bill.id,
                            apartment_id=rel.apartment_id,
                            lease_id=rel.lease_id,
                            lease_payer_id=rel.lease_payer_id,
                            unit_owner_id=rel.unit_owner_id,
                            payer_responsibility=rel.payer_responsibility,
                            payer_name=line.payer_name,
                            share_pct=_compute_share_pct(
                                line.receivable_amount, plan.total_receivables, zero
                            ),
                            currency=locked.currency,
                            amount_due=line.receivable_amount,
                            amount_paid=zero,
                            status="unpaid",
                            due_date=receivable_due_date or locked.due_date,
                            collection_mode="standalone",
                            beneficiary_type="building",
                            notes=cleaned_notes or f"Advance settlement balance ({locked.public_uuid})",
                        )
                    )
                    assert alloc.id is not None
                    expense_alloc_id = alloc.id
                    created_allocs.append(alloc)

                prior = commit_by_rel.get(line.relationship)
                commitment_rec = (
                    replace(
                        prior,
                        actual_share_amount=line.actual_share_amount,
                        settled_credit_source_id=credit_src_id,
                        settled_expense_allocation_id=expense_alloc_id,
                    )
                    if prior is not None
                    else AdvanceCommitmentRecord(
                        organization_id=org_id,
                        advance_request_id=locked.id,
                        relationship=line.relationship,
                        requested_amount=zero,
                        collected_amount=zero,
                        actual_share_amount=line.actual_share_amount,
                        currency=locked.currency,
                        settled_credit_source_id=credit_src_id,
                        settled_expense_allocation_id=expense_alloc_id,
                    )
                )
                updated_commitments.append(
                    self._finance_repo.upsert_advance_commitment(commitment_rec)
                )

            updated_req = self._finance_repo.update_advance_request(
                replace(
                    locked,
                    status="settled",
                    settled_at=now,
                    purpose_type="oil_purchase" if oil is not None else locked.purpose_type,
                    expense_bill_id=settlement_bill_id,
                    oil_purchase_id=settlement_oil_id,
                ),
                organization_id=org_id,
            )
            assert updated_req is not None
            self._audit(
                org_id=org_id,
                user_id=user_id,
                action="advance_request.settled",
                entity_type="advance_request",
                entity_uuid=updated_req.public_uuid,
                ip=ip_address,
                old_val={"status": "issued"},
                new_val={
                    "status": "settled",
                    "settlement_uuid": settlement.public_uuid,
                    "actual_total_amount": str(plan.actual_total_amount),
                    "total_collected": str(plan.total_collected),
                    "total_credits": str(plan.total_credits),
                    "total_receivables": str(plan.total_receivables),
                    "confirmed_owner_apartments": sorted(confirmed_owner_apartments),
                },
            )
            return AdvanceSettlementView(
                request=updated_req,
                settlement=settlement,
                plan=plan,
                commitments=tuple(updated_commitments),
                created_credit_sources=tuple(created_credits),
                created_expense_allocations=tuple(created_allocs),
            )

    # --- Cancellation ---

    def cancel(
        self,
        actor: ActorContext,
        *,
        request_uuid: str,
        reason: str,
        cancel_date: date | None = None,
        ip_address: str | None = None,
    ) -> AdvanceCancellationView:
        """Cancel a ``draft`` or ``issued`` advance request and release any collected funds as credit."""
        now = self._now()
        org_id, user_id = self._resolve_actor_ids(actor)
        req, _ = self._load_authorized_request(
            actor, org_id, request_uuid, AccessMode.WRITE, now=now, ip_address=ip_address
        )
        assert req.id is not None

        cleaned_reason = _clean_required_str(reason, max_len=500, field_name="reason")
        eff_date = cancel_date or now.date()

        with self._finance_repo.finance_transaction(org_id):
            locked = self._finance_repo.lock_advance_request(req.id, organization_id=org_id)
            if locked is None:
                raise SiloAccessDeniedError("Target not found.")
            try:
                require_advance_transition(locked.status, "cancelled")
            except EngineValidationError as exc:
                raise AdvanceConflictError(str(exc)) from exc

            commitments = self._finance_repo.list_advance_commitments(
                organization_id=org_id, advance_request_id=locked.id
            )
            plan = plan_advance_cancellation(
                commitments=[
                    AdvanceCommitmentInput(
                        commitment_id=c.id,
                        relationship=c.relationship,
                        requested_amount=c.requested_amount,
                        collected_amount=c.collected_amount,
                    )
                    for c in commitments
                ],
                currency=locked.currency,
            )

            released_credits: list[CreditSourceRecord] = []
            zero = _zero(locked.currency)
            for line in plan.lines:
                if line.release_credit_amount > zero:
                    src = self._finance_repo.create_credit_source(
                        CreditSourceRecord(
                            organization_id=org_id,
                            relationship=line.relationship,
                            source_type="correction",
                            original_amount=line.release_credit_amount,
                            currency=locked.currency,
                            effective_date=eff_date,
                            recorded_by_user_id=user_id,
                            is_restricted=False,
                            notes=f"Advance cancelled ({locked.public_uuid}): {cleaned_reason}",
                        )
                    )
                    released_credits.append(src)

            updated_req = self._finance_repo.update_advance_request(
                replace(
                    locked,
                    status="cancelled",
                    cancelled_at=now,
                    expense_bill_id=None,
                    oil_purchase_id=None,
                ),
                organization_id=org_id,
            )
            assert updated_req is not None
            self._audit(
                org_id=org_id,
                user_id=user_id,
                action="advance_request.cancelled",
                entity_type="advance_request",
                entity_uuid=updated_req.public_uuid,
                ip=ip_address,
                old_val={"status": locked.status},
                new_val={
                    "status": "cancelled",
                    "reason": cleaned_reason,
                    "released_total": str(plan.total_release_credits),
                    "released_credit_uuids": [c.public_uuid for c in released_credits],
                },
            )
            return AdvanceCancellationView(
                request=updated_req,
                commitments=tuple(commitments),
                released_credit_sources=tuple(released_credits),
            )
