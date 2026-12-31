"""Hexagonal service for recording, idempotently replaying, verifying & rejecting payments.

Enforces 3-Silo RBAC + Zero Enumeration (HTTP 404), strict Decimal validation,
``Idempotency-Key`` replay / 409 payload mismatch detection, assessment/statement
reconciliation, and append-only ``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from functools import wraps
from typing import Any, Protocol

from app.domain.building import ApartmentRecord, BuildingRecord
from app.domain.iam import IamAuditLogRecord, IamOrganizationRecord, IamUserRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CreditSourceRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines._common import quantize_money
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services import _payment_allocations as _alloc
from app.services import _payment_auth as _auth
from app.services import _payment_reconcile as _reconcile
from app.services import _payment_recording as _recording
from app.services._payment_auth import (
    PaymentAllocationView,
    PaymentConflictError,
    PaymentTargetType,
    PaymentValidationError,
    PaymentView,
)
from app.services._property_auth import ensure_utc, normalize_uuid_or_404, resolve_org_and_user

_ONE_FX = Decimal("1.000000")


class PaymentLedgerPort(LedgerRepositoryPort, Protocol):
    """Payment write operations in the caller's ledger unit of work."""

    def payment_transaction(self, organization_uuid: str) -> AbstractContextManager[None]: ...
    def payment_request_uuid(self, operation: str, key: str, *, organization_id: int) -> str | None: ...
    def payment_request(
        self, public_uuid: str, operation: str, *, organization_id: int,
    ) -> tuple[int | None, dict[str, Any]]: ...
    def verified_rent_splits(
        self, charge_id: int, *, organization_id: int, exclude_payment: str,
    ) -> list[tuple[Decimal, dict[str, str]]]: ...
    def update_payment(
        self, public_uuid: str, *, organization_id: int, amount_base: Decimal | None, payment_date: date | None,
        payment_method: str | None, reference_code: str | None, notes: str | None,
    ) -> PaymentRecord | None: ...
    def update_payment_allocation_amount(
        self, public_uuid: str, allocated_amount: Decimal, *, organization_id: int,
    ) -> PaymentAllocationRecord | None: ...
    def delete_payment_allocation(self, public_uuid: str, *, organization_id: int) -> bool: ...
    def delete_payment(self, public_uuid: str, *, organization_id: int) -> bool: ...


def _atomic_payment(method):
    @wraps(method)
    def write(self: PaymentService, actor: ActorContext, *args, **kwargs):
        with self._ledger_repo.payment_transaction(normalize_uuid_or_404(actor.organization_uuid)):
            return method(self, actor, *args, **kwargs)
    return write


class PaymentService:
    """Hexagonal service for payment recording, idempotent replay, and review workflow."""

    def __init__(
        self,
        *,
        ledger_repo: PaymentLedgerPort,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        rent_repo: RentRepositoryPort | None = None,
        finance_repo: FinanceLedgerRepositoryPort | None = None,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._ledger_repo = ledger_repo
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._rent_repo = rent_repo
        self._finance_repo = finance_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    def _audit(
        self, *, org_id: int, user_id: int | None, action: str, entity_uuid: str,
        ip: str | None = None, old_val: dict[str, Any] | None = None, new_val: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id, actor_user_id=user_id, ip_address=ip,
                action=action, entity_type="payment", entity_uuid=entity_uuid,
                old_value_json=old_val, new_value_json=new_val,
            )
        )

    @_atomic_payment
    def record_payment(
        self, actor: ActorContext, *, apartment_uuid: str | None = None, building_uuid: str | None = None,
        amount: Decimal | int | str | float, payment_date: date | None = None,
        payment_method: str = "bank_transfer", currency: str | None = None,
        target_type: PaymentTargetType = "mixed", target_uuid: str | None = None,
        selected_amounts: Mapping[str, Decimal | int | str | float] | None = None,
        credit_amount: Decimal | int | str | float = 0,
        year: int | None = None, month: int | None = None, payer_type: str | None = None,
        lease_uuid: str | None = None, lease_payer_uuid: str | None = None,
        unit_owner_uuid: str | None = None, reference_code: str | None = None,
        actual_payer_name: str | None = None,
        notes: str | None = None, idempotency_key: str | None = None,
        audit_action: str = "payment_recorded", ip_address: str | None = None,
    ) -> PaymentView:
        """Authorize and record a payment in the ledger transaction."""
        return _recording.record_payment(
            self, actor, apartment_uuid=apartment_uuid, building_uuid=building_uuid,
            amount=amount, payment_date=payment_date, payment_method=payment_method,
            currency=currency, target_type=target_type, target_uuid=target_uuid,
            selected_amounts=selected_amounts, credit_amount=credit_amount, year=year, month=month,
            payer_type=payer_type, lease_uuid=lease_uuid, lease_payer_uuid=lease_payer_uuid,
            unit_owner_uuid=unit_owner_uuid, reference_code=reference_code, notes=notes,
            actual_payer_name=actual_payer_name,
            idempotency_key=idempotency_key, audit_action=audit_action, ip_address=ip_address,
        )

    def _build_view(
        self, *, org_id: int, building: BuildingRecord, apartment: ApartmentRecord,
        payment: PaymentRecord, allocations: tuple[PaymentAllocationView, ...],
        idempotency_key: str | None = None, idempotent_replay: bool = False,
    ) -> PaymentView:
        lease_uuid = None
        lease_payer_uuid = None
        unit_owner_uuid = None
        if payment.lease_id is not None and apartment.id is not None:
            for ls in self._building_repo.list_leases_for_apartment(apartment.id, organization_id=org_id):
                if ls.id == payment.lease_id:
                    lease_uuid = ls.public_uuid
                    break
            if payment.lease_payer_id is not None:
                for lp in self._building_repo.list_lease_payers(payment.lease_id, organization_id=org_id, active_only=False):
                    if lp.id == payment.lease_payer_id:
                        lease_payer_uuid = lp.public_uuid
                        break
        if payment.unit_owner_id is not None and apartment.id is not None:
            for own in self._building_repo.list_unit_owners_for_apartment(apartment.id, organization_id=org_id, active_only=False):
                if own.id == payment.unit_owner_id:
                    unit_owner_uuid = own.public_uuid
                    break
        return PaymentView(
            payment=payment, building_uuid=building.public_uuid, apartment_uuid=apartment.public_uuid,
            lease_uuid=lease_uuid, lease_payer_uuid=lease_payer_uuid, unit_owner_uuid=unit_owner_uuid,
            idempotency_key=idempotency_key, idempotent_replay=idempotent_replay, allocations=allocations,
        )

    def _authorize_targets(
        self, actor: ActorContext, payment: PaymentRecord, allocations: Sequence[PaymentAllocationRecord],
        building: BuildingRecord, apartment: ApartmentRecord, *, now: datetime, ip_address: str | None,
        submitting: bool = False, actor_user_id: int | None = None,
    ) -> None:
        resolved_user_id = actor_user_id
        if resolved_user_id is None and actor.user_uuid and not actor.is_magic_link:
            found_user = self._iam_repo.get_user_by_uuid(actor.user_uuid)
            resolved_user_id = found_user.id if found_user is not None else None
        _auth.authorize_payment_targets(
            actor=actor, payment=payment, allocations=allocations, building=building, apartment=apartment,
            ledger_repo=self._ledger_repo, building_repo=self._building_repo, rent_repo=self._rent_repo,
            policy_engine=self._policy_engine, now=now, ip_address=ip_address, submitting=submitting,
            actor_user_id=resolved_user_id,
        )

    def _load_authorized_payment(
        self, actor: ActorContext, payment_uuid: str, *, ip_address: str | None, submitting: bool = False,
    ) -> tuple[IamOrganizationRecord, IamUserRecord, PaymentRecord, BuildingRecord, ApartmentRecord, list[PaymentAllocationRecord]]:
        org, user, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        pmt = self._ledger_repo.get_payment_by_uuid(normalize_uuid_or_404(payment_uuid), organization_id=org.id)
        if pmt is None or pmt.id is None:
            raise SiloAccessDeniedError("Target not found.")
        bld = self._building_repo.get_building_by_id(pmt.building_id, organization_id=org.id)
        apt = self._building_repo.get_apartment_by_id(pmt.apartment_id, organization_id=org.id)
        if bld is None or bld.id is None or not bld.is_active or apt is None or apt.id is None or apt.building_id != bld.id:
            raise SiloAccessDeniedError("Target not found.")
        allocs = self._ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org.id)
        self._authorize_targets(
            actor, pmt, allocs, bld, apt, now=now, ip_address=ip_address, submitting=submitting,
            actor_user_id=user.id,
        )
        return org, user, pmt, bld, apt, allocs

    def _project(
        self, payment: PaymentRecord, allocs: Sequence[PaymentAllocationRecord],
    ) -> tuple[tuple[PaymentAllocationView, ...], dict[int, CommonChargeAssessmentRecord]]:
        org_id = payment.organization_id
        wanted = {a.common_charge_assessment_id for a in allocs if a.common_charge_assessment_id is not None}
        assessments = {}
        if wanted:
            for stmt in self._ledger_repo.list_statements_for_building(payment.building_id, organization_id=org_id):
                if stmt.id is not None:
                    for assess in self._ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id):
                        if assess.id in wanted:
                            assessments[assess.id] = assess
        shares = [a.rent_charge_payer_id for a in allocs if a.rent_charge_payer_id is not None]
        rents = self._ledger_repo.rent_targets(shares, organization_id=org_id) if shares else {}
        views = []
        for alloc in allocs:
            assess = assessments.get(alloc.common_charge_assessment_id)
            bill = self._ledger_repo.get_expense_bill_by_id(
                alloc.expense_bill_id, organization_id=org_id,
            ) if alloc.expense_bill_id is not None else None
            ea = self._ledger_repo.get_expense_allocation_by_id(
                alloc.expense_allocation_id, organization_id=org_id,
            ) if alloc.expense_allocation_id is not None else None
            views.append(PaymentAllocationView(
                allocation=alloc,
                target_uuid=(
                    assess.public_uuid if assess
                    else ea.public_uuid if ea
                    else bill.public_uuid if bill
                    else rents.get(alloc.rent_charge_payer_id)
                ),
                assessment_uuid=assess.public_uuid if assess else None,
                expense_bill_uuid=bill.public_uuid if bill else None,
                expense_allocation_uuid=ea.public_uuid if ea else None,
            ))
        return tuple(views), assessments

    def _recheck(
        self, payment: PaymentRecord, lines: Sequence[PaymentAllocationView], building: BuildingRecord,
        apartment: ApartmentRecord, already_paid: Mapping[str, Decimal],
        *, actor: ActorContext, user: IamUserRecord, ip: str | None,
    ) -> None:
        """Check only new money, against exactly the authorized targets. Never rerun FIFO."""
        org_id = payment.organization_id
        if not lines or payment.base_currency != building.base_currency or payment.exchange_rate_to_base != _ONE_FX:
            raise PaymentConflictError("Payment scope or currency changed.")
        amounts: dict[str, Decimal] = {}
        for line in lines:
            a = line.allocation
            extra = a.allocated_amount - already_paid.get(a.public_uuid, Decimal(0))
            if extra > 0:
                target_key = line.expense_allocation_uuid or line.target_uuid
                if not target_key or target_key in amounts:
                    raise PaymentConflictError("Invalid payment targets.")
                amounts[target_key] = extra
        if not amounts:
            return
        leases = self._building_repo.list_leases_for_apartment(payment.apartment_id, organization_id=org_id)
        assert user.id is not None
        if payment.payment_domain == "combined":
            self._recheck_combined(payment, lines, building, apartment, leases, already_paid)
            return
        scope = _auth.resolve_payment_actor_scope(
            actor=actor, building=building, apartment=apartment, target_type=lines[0].allocation.target_type,
            apt_leases=leases, policy_engine=self._policy_engine, building_repo=self._building_repo, user_id=user.id,
            now=self._now(), ip_address=ip,
        )
        try:
            if payment.payment_domain == "rent":
                plan = _alloc.plan_rent_target(
                    rent_repo=self._rent_repo, org_id=org_id, scope=scope, ledger_repo=self._ledger_repo,
                    building_id=payment.building_id, leases=[ls for ls in leases if ls.id == payment.lease_id],
                    lease_payer_id=payment.lease_payer_id, target_uuid=None, selected_amounts=amounts,
                    period_start=payment.payment_date, period_end=payment.payment_date,
                    amount=sum(amounts.values()), currency=payment.base_currency,
                )
                if {a.record.rent_charge_payer_id for a in plan.lines} != {
                    line.allocation.rent_charge_payer_id for line in lines if line.target_uuid in amounts
                }:
                    raise PaymentConflictError("Rent payer changed.")
            else:
                _alloc.plan_payment_allocations(
                    target_type=lines[0].allocation.target_type, target_uuid=None, selected_amounts=amounts,
                    req_year=payment.payment_date.year, req_month=payment.payment_date.month,
                    amount=sum(amounts.values()), apt=apartment, building=building, org_id=org_id, scope=scope,
                    ledger_repo=self._ledger_repo, apt_leases=leases, building_repo=self._building_repo,
                    lease_id_filter=payment.lease_id, payer_id=payment.lease_payer_id,
                    owner_id=payment.unit_owner_id, payer_type=payment.payer_type,
                )
        except PaymentValidationError as exc:
            raise PaymentConflictError("Payment exceeds the current outstanding balance.") from exc

    def _recheck_combined(
        self, payment: PaymentRecord, lines: Sequence[PaymentAllocationView], building: BuildingRecord,
        apartment: ApartmentRecord, leases: Sequence[Any], already_paid: Mapping[str, Decimal],
    ) -> None:
        """Recheck each line of a combined receipt in its own domain without rerunning FIFO."""
        org_id = payment.organization_id
        full_scope = _auth.PaymentActorScope(
            is_building_admin=True, is_owner=True, is_tenant=False,
            accessible_leases=tuple(leases), accessible_lease_ids=frozenset(), is_org_admin=True,
        )
        by_domain: dict[str, list[PaymentAllocationView]] = {}
        for line in lines:
            extra = line.allocation.allocated_amount - already_paid.get(line.allocation.public_uuid, Decimal(0))
            if extra > 0:
                if not line.target_uuid:
                    raise PaymentConflictError("Invalid payment targets.")
                by_domain.setdefault(line.allocation.payment_domain, []).append(line)
        try:
            for dom, dom_lines in by_domain.items():
                amounts: dict[str, Decimal] = {}
                for line in dom_lines:
                    key = line.expense_allocation_uuid or line.target_uuid
                    extra = line.allocation.allocated_amount - already_paid.get(line.allocation.public_uuid, Decimal(0))
                    if not key or key in amounts:
                        raise PaymentConflictError("Invalid payment targets.")
                    amounts[key] = extra
                if dom == "rent":
                    rent_leases = [ls for ls in leases if payment.lease_id is None or ls.id == payment.lease_id]
                    plan = _alloc.plan_rent_target(
                        rent_repo=self._rent_repo, org_id=org_id, scope=full_scope, ledger_repo=self._ledger_repo,
                        building_id=payment.building_id, leases=rent_leases, lease_payer_id=None,
                        target_uuid=None, selected_amounts=amounts,
                        period_start=payment.payment_date, period_end=payment.payment_date,
                        amount=sum(amounts.values()), currency=payment.base_currency,
                    )
                    if {a.record.rent_charge_payer_id for a in plan.lines} != {
                        line.allocation.rent_charge_payer_id for line in dom_lines
                    }:
                        raise PaymentConflictError("Rent payer changed.")
                else:
                    target_type = "specific_bill" if dom == "private_bill" else "common_charge_assessment"
                    _alloc.plan_payment_allocations(
                        target_type=target_type, target_uuid=None, selected_amounts=amounts,
                        req_year=payment.payment_date.year, req_month=payment.payment_date.month,
                        amount=sum(amounts.values()), apt=apartment, building=building, org_id=org_id,
                        scope=full_scope, ledger_repo=self._ledger_repo, apt_leases=leases,
                        building_repo=self._building_repo, lease_id_filter=None,
                        payer_id=None, owner_id=None, payer_type=None,
                    )
        except PaymentValidationError as exc:
            raise PaymentConflictError("Payment exceeds the current outstanding balance.") from exc

    def _save_change(
        self, *, before: PaymentView, after: PaymentView, assessments: dict[int, CommonChargeAssessmentRecord],
        user_id: int | None, action: str, ip: str | None, detail: dict[str, Any],
    ) -> PaymentView:
        payment = after.payment
        org_id = payment.organization_id
        previous = self._ledger_repo.payment_snapshot(payment.public_uuid, organization_id=org_id) or _recording.payment_snapshot(self, before)
        snapshot = _recording.payment_snapshot(self, after, previous)
        if assessments:
            # Remove the old contribution from the cached paid amount before reconciling.
            for view, sign in ((before, -1), (after, 1)):
                if view.payment.verification_status != "verified":
                    continue
                for line in view.allocations:
                    key = line.allocation.common_charge_assessment_id
                    if key in assessments:
                        assess = assessments[key]
                        assessments[key] = replace(assess, amount_paid=assess.amount_paid + sign * line.allocation.allocated_amount)
            _reconcile.reconcile_assessments_and_statements(
                ledger_repo=self._ledger_repo, building_id=payment.building_id, org_id=org_id,
                touched_assessments=assessments, finance_repo=self._finance_repo,
            )
        _reconcile.reconcile_expense_allocations(
            ledger_repo=self._ledger_repo, org_id=org_id, before_payment=before, after_payment=after,
            finance_repo=self._finance_repo,
        )
        if action == "payment_reversed" and self._finance_repo is not None and payment.id is not None:
            for src in self._finance_repo.list_credit_sources(
                organization_id=org_id, currency=payment.base_currency, include_restricted=True,
            ):
                if src.payment_id != payment.id or src.reverses_source_id is not None or src.id is None:
                    continue
                locked = self._finance_repo.lock_credit_source(src.public_uuid, organization_id=org_id)
                if locked is None or locked.id is None:
                    continue
                avail = self._finance_repo.get_credit_source_available_balance(locked.id, organization_id=org_id)
                orig_q = quantize_money(locked.original_amount, currency=locked.currency)
                if avail < orig_q:
                    raise PaymentConflictError(
                        "Cannot reverse payment whose surplus credit has already been applied or refunded."
                    )
                if avail > Decimal("0"):
                    self._finance_repo.create_credit_source(
                        CreditSourceRecord(
                            organization_id=org_id,
                            relationship=locked.relationship,
                            source_type=locked.source_type,
                            original_amount=avail,
                            currency=locked.currency,
                            effective_date=payment.payment_date,
                            reverses_source_id=locked.id,
                            recorded_by_user_id=user_id,
                            idempotency_key=f"pmt-surplus-rev:{payment.public_uuid}:{locked.public_uuid}",
                            notes=str(detail.get("reason") or f"Reversal of payment {payment.public_uuid}"),
                        )
                    )
        _reconcile.sync_oil_move_in_reserve_entries(
            ledger_repo=self._ledger_repo, building_repo=self._building_repo,
            org_id=org_id, user_id=user_id, payment_view=after,
        )
        self._audit(
            org_id=org_id, user_id=user_id, action=action, entity_uuid=payment.public_uuid, ip=ip,
            old_val=previous, new_val={**detail, "verification_status": payment.verification_status,
                                      "credit_amount": snapshot["credit_amount"], "payment_snapshot": snapshot},
        )
        return after

    @_atomic_payment
    def _review(
        self, actor: ActorContext, payment_uuid: str, *, action: str, ip: str | None, detail: dict[str, Any],
    ) -> PaymentView:
        org, user, pmt, bld, apt, allocs = self._load_authorized_payment(actor, payment_uuid, ip_address=ip)
        assert org.id is not None
        required = "verified" if action == "payment_reversed" else "pending_review"
        if pmt.verification_status != required:
            raise PaymentConflictError(f"Payment must be {required} for this operation.")
        lines, assessments = self._project(pmt, allocs)
        before = self._build_view(org_id=org.id, building=bld, apartment=apt, payment=pmt, allocations=lines)
        if action == "payment_verified":
            creator, _ = self._ledger_repo.payment_request(
                pmt.public_uuid, pmt.idempotency_operation, organization_id=org.id,
            )
            if creator == user.id:
                raise SiloAccessDeniedError("Target not found.")
            if sum(a.allocated_amount for a in allocs) > pmt.amount_base:
                raise PaymentConflictError("Allocations exceed the receipt.")
            self._recheck(pmt, lines, bld, apt, {}, actor=actor, user=user, ip=ip)
        # Reversals retain the full receipt and its links. Only verified rows contribute to cash.
        status = "verified" if action == "payment_verified" else "rejected"
        updated = self._ledger_repo.update_payment_verification(pmt.public_uuid, status, organization_id=org.id)
        if updated is None:
            raise PaymentConflictError("Payment changed during review.")
        return self._save_change(
            before=before, after=replace(before, payment=updated), assessments=assessments,
            user_id=user.id, action=action, ip=ip, detail=detail,
        )

    def verify_payment(
        self, actor: ActorContext, payment_uuid: str, *, notes: str | None = None, ip_address: str | None = None,
    ) -> PaymentView:
        notes = _auth.clean_optional_str(notes, max_len=2000, field_name="notes")
        return self._review(actor, payment_uuid, action="payment_verified", ip=ip_address,
                            detail={"notes": notes} if notes else {})

    def reject_payment(
        self, actor: ActorContext, payment_uuid: str, *, reason: str, ip_address: str | None = None,
    ) -> PaymentView:
        return self._review(actor, payment_uuid, action="payment_rejected", ip=ip_address,
                            detail={"reason": _auth.clean_required_reason(reason)})

    def reverse_payment(
        self, actor: ActorContext, payment_uuid: str, *, reason: str, ip_address: str | None = None,
    ) -> PaymentView:
        return self._review(actor, payment_uuid, action="payment_reversed", ip=ip_address,
                            detail={"reason": _auth.clean_required_reason(reason)})

    @staticmethod
    def has_linked_records(allocs: Sequence[PaymentAllocationRecord]) -> bool:
        """Return True if any allocation links to an assessment, specific bill, or rent lease."""
        return any(
            a.common_charge_assessment_id is not None
            or a.expense_bill_id is not None
            or a.target_type == "rent"
            for a in allocs
        )

    @staticmethod
    def _require_editable(payment: PaymentRecord) -> None:
        # Preserve the audit trail for receipts from the retired collection workflow.
        if payment.idempotency_operation == "share_collection":
            raise PaymentConflictError("Reverse the delegated receipt to correct it.")
        if payment.verification_status == "rejected" or payment.receipt_document_path or payment.receipt_file_metadata_flag:
            raise PaymentConflictError("This payment cannot be edited or deleted.")

    @_atomic_payment
    def update_payment(
        self, actor: ActorContext, payment_uuid: str, *, amount: Decimal | int | str | float | None = None,
        payment_date: date | None = None, payment_method: str | None = None, reference_code: str | None = None,
        notes: str | None = None, ip_address: str | None = None,
    ) -> PaymentView:
        org, user, pmt, bld, apt, allocs = self._load_authorized_payment(actor, payment_uuid, ip_address=ip_address)
        assert org.id is not None
        self._require_editable(pmt)
        parsed = _recording.payment_amount(amount, pmt.base_currency) if amount is not None else pmt.amount_base
        lines, assessments = self._project(pmt, allocs)
        before = self._build_view(org_id=org.id, building=bld, apartment=apt, payment=pmt, allocations=lines)
        revised = list(lines)
        if parsed != pmt.amount_base:
            credit = pmt.amount_base - sum(a.allocated_amount for a in allocs)
            remaining = parsed - credit
            if not lines or credit < 0 or remaining <= 0 or pmt.exchange_rate_to_base != _ONE_FX:
                raise PaymentConflictError("Amount change would alter the reserved credit or exchange rate.")
            revised = []
            for index, line in enumerate(lines):
                if not remaining:
                    break
                value = remaining if index == len(lines) - 1 else min(remaining, line.allocation.allocated_amount)
                revised.append(replace(line, allocation=replace(line.allocation, allocated_amount=value)))
                remaining -= value
            paid = {a.public_uuid: a.allocated_amount for a in allocs} if pmt.verification_status == "verified" else {}
            self._recheck(pmt, revised, bld, apt, paid, actor=actor, user=user, ip=ip_address)

        updated = self._ledger_repo.update_payment(
            pmt.public_uuid, amount_base=parsed if amount is not None else None, payment_date=payment_date,
            payment_method=_auth.validate_payment_method(payment_method) if payment_method is not None else None,
            reference_code=(_auth.clean_optional_str(reference_code, max_len=128, field_name="reference_code") or "")
            if reference_code is not None else None,
            notes=(_auth.clean_optional_str(notes, max_len=2000, field_name="notes") or "") if notes is not None else None,
            organization_id=org.id,
        )
        if updated is None:
            raise PaymentConflictError("Payment changed during update.")
        for index, old in enumerate(allocs):
            if index >= len(revised):
                if not self._ledger_repo.delete_payment_allocation(old.public_uuid, organization_id=org.id):
                    raise PaymentConflictError("Allocation changed during update.")
            elif old.allocated_amount != revised[index].allocation.allocated_amount:
                saved = self._ledger_repo.update_payment_allocation_amount(
                    old.public_uuid, revised[index].allocation.allocated_amount, organization_id=org.id,
                )
                if saved is None:
                    raise PaymentConflictError("Allocation changed during update.")
                revised[index] = replace(revised[index], allocation=saved)
        return self._save_change(
            before=before, after=replace(before, payment=updated, allocations=tuple(revised)), assessments=assessments,
            user_id=user.id, action="payment_updated", ip=ip_address, detail={},
        )

    @_atomic_payment
    def remove_payment_allocation(
        self, actor: ActorContext, payment_uuid: str, allocation_uuid: str, *, ip_address: str | None = None,
    ) -> PaymentView:
        uuid = normalize_uuid_or_404(allocation_uuid)
        org, user, pmt, bld, apt, allocs = self._load_authorized_payment(actor, payment_uuid, ip_address=ip_address)
        assert org.id is not None
        if not any(a.public_uuid == uuid for a in allocs):
            raise SiloAccessDeniedError("Target not found.")
        self._require_editable(pmt)
        lines, assessments = self._project(pmt, allocs)
        before = self._build_view(org_id=org.id, building=bld, apartment=apt, payment=pmt, allocations=lines)
        if not self._ledger_repo.delete_payment_allocation(uuid, organization_id=org.id):
            raise PaymentConflictError("Allocation changed during removal.")
        return self._save_change(
            before=before, after=replace(before, allocations=tuple(a for a in lines if a.allocation.public_uuid != uuid)),
            assessments=assessments, user_id=user.id, action="payment_allocation_removed", ip=ip_address,
            detail={"allocation_uuid": uuid},
        )

    @_atomic_payment
    def delete_payment(self, actor: ActorContext, payment_uuid: str, *, ip_address: str | None = None) -> None:
        org, user, pmt, bld, apt, allocs = self._load_authorized_payment(actor, payment_uuid, ip_address=ip_address)
        assert org.id is not None
        self._require_editable(pmt)
        if self.has_linked_records(allocs):
            raise PaymentConflictError("Cannot delete a linked payment.")
        lines, _ = self._project(pmt, allocs)
        previous = _recording.payment_snapshot(self, self._build_view(
            org_id=org.id, building=bld, apartment=apt, payment=pmt, allocations=lines,
        ))
        if not self._ledger_repo.delete_payment(pmt.public_uuid, organization_id=org.id):
            raise PaymentConflictError("Cannot delete a linked payment.")
        self._audit(
            org_id=org.id, user_id=user.id, action="payment_deleted", entity_uuid=pmt.public_uuid,
            ip=ip_address, old_val=previous,
        )
