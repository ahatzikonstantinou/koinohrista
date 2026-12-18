"""Hexagonal service for recording, idempotently replaying, verifying & rejecting payments.

Enforces 3-Silo RBAC + Zero Enumeration (HTTP 404), strict Decimal validation,
``Idempotency-Key`` replay / 409 payload mismatch detection, assessment/statement
reconciliation, and append-only ``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain.building import ApartmentRecord, BuildingRecord
from app.domain.iam import IamAuditLogRecord, IamOrganizationRecord, IamUserRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services import _payment_allocations as _alloc
from app.services import _payment_auth as _auth
from app.services._payment_auth import (
    ALLOWED_PAYER_TYPES,
    ALLOWED_TARGET_TYPES,
    PaymentActorScope,
    PaymentAllocationView,
    PaymentConflictError,
    PaymentTargetType,
    PaymentValidationError,
    PaymentView,
)
from app.services._property_auth import ensure_utc, normalize_uuid_or_404, resolve_org_and_user

_ONE_FX = Decimal("1.000000")
_IDEMPOTENCY_AUDIT_ACTIONS: frozenset[str] = frozenset({"quick_payment_recorded", "payment_recorded"})


class PaymentService:
    """Hexagonal service for payment recording, idempotent replay, and review workflow."""

    def __init__(
        self,
        *,
        ledger_repo: LedgerRepositoryPort,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._ledger_repo = ledger_repo
        self._building_repo = building_repo
        self._iam_repo = iam_repo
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

    def _check_idempotent_replay(
        self, *, org_id: int, actor_user_id: int, idempotency_key: str, fingerprint: str
    ) -> PaymentView | None:
        logs = self._iam_repo.list_audit_logs(org_id, entity_type="payment", limit=500)
        for log in logs:
            if log.action not in _IDEMPOTENCY_AUDIT_ACTIONS:
                continue
            if log.actor_user_id != actor_user_id or log.actor_magic_link_id is not None:
                continue
            payload_json = log.new_value_json
            if not isinstance(payload_json, Mapping) or payload_json.get("idempotency_key") != idempotency_key:
                continue
            if payload_json.get("request_fingerprint") != fingerprint:
                raise PaymentConflictError("Idempotency-Key was already used with a different request payload.")
            if not log.entity_uuid:
                continue
            existing_pmt = self._ledger_repo.get_payment_by_uuid(log.entity_uuid, organization_id=org_id)
            if existing_pmt is None:
                continue
            snapshot = payload_json.get("payment_snapshot")
            if isinstance(snapshot, Mapping):
                return _auth.deserialize_replay_view(
                    payment=existing_pmt, snapshot=snapshot, idempotency_key=idempotency_key
                )
        return None

    def _resolve_target_apartment(
        self, *, org_id: int, building_uuid: str | None, apartment_uuid: str | None, lease_uuid: str | None
    ) -> tuple[BuildingRecord, ApartmentRecord]:
        if apartment_uuid is None and lease_uuid is None:
            raise PaymentValidationError("Either apartment_uuid or lease_uuid must be provided.")
        if apartment_uuid is not None:
            apt = self._building_repo.get_apartment_by_uuid(normalize_uuid_or_404(apartment_uuid), organization_id=org_id)
            if apt is None or apt.id is None or not apt.is_active:
                raise SiloAccessDeniedError("Target not found.")
        else:
            assert lease_uuid is not None
            lease = self._building_repo.get_lease_by_uuid(normalize_uuid_or_404(lease_uuid), organization_id=org_id)
            if lease is None or lease.id is None:
                raise SiloAccessDeniedError("Target not found.")
            apt = self._building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org_id)
            if apt is None or apt.id is None or not apt.is_active:
                raise SiloAccessDeniedError("Target not found.")

        bld = self._building_repo.get_building_by_id(apt.building_id, organization_id=org_id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")
        if building_uuid is not None and bld.public_uuid != normalize_uuid_or_404(building_uuid):
            raise SiloAccessDeniedError("Target not found.")
        return bld, apt

    def record_payment(
        self, actor: ActorContext, *, apartment_uuid: str | None = None, building_uuid: str | None = None,
        amount: Decimal | int | str | float, payment_date: date | None = None,
        payment_method: str = "bank_transfer", currency: str | None = None,
        target_type: PaymentTargetType = "mixed", target_uuid: str | None = None,
        year: int | None = None, month: int | None = None, payer_type: str | None = None,
        lease_uuid: str | None = None, lease_payer_uuid: str | None = None,
        unit_owner_uuid: str | None = None, reference_code: str | None = None,
        notes: str | None = None, idempotency_key: str | None = None,
        audit_action: str = "payment_recorded", ip_address: str | None = None,
    ) -> PaymentView:
        """Authorize, validate, idempotently record, allocate, reconcile & audit a payment."""
        norm_idem_key = _auth.normalize_idempotency_key(idempotency_key)
        parsed_amount = _auth.parse_positive_money(amount, field_name="amount")
        cleaned_method = _auth.validate_payment_method(payment_method)
        if target_type not in ALLOWED_TARGET_TYPES:
            raise PaymentValidationError(f"Unsupported target_type {target_type!r}.")
        if payer_type is not None and payer_type not in ALLOWED_PAYER_TYPES:
            raise PaymentValidationError(f"Unsupported payer_type {payer_type!r}.")
        cleaned_target_uuid = _auth.clean_optional_str(target_uuid, max_len=64, field_name="target_uuid")
        cleaned_lp_uuid = _auth.clean_optional_str(lease_payer_uuid, max_len=64, field_name="lease_payer_uuid")
        cleaned_own_uuid = _auth.clean_optional_str(unit_owner_uuid, max_len=64, field_name="unit_owner_uuid")
        cleaned_ref = _auth.clean_optional_str(reference_code, max_len=128, field_name="reference_code")
        cleaned_notes = _auth.clean_optional_str(notes, max_len=2000, field_name="notes")
        if cleaned_lp_uuid and cleaned_own_uuid:
            raise PaymentValidationError("Cannot specify both lease_payer_uuid and unit_owner_uuid.")

        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()
        effective_date = payment_date or now.date()

        bld, apt = self._resolve_target_apartment(
            org_id=org.id, building_uuid=building_uuid, apartment_uuid=apartment_uuid, lease_uuid=lease_uuid
        )
        assert bld.id is not None and apt.id is not None
        _auth.validate_currency(currency, expected=bld.base_currency)

        fingerprint = _auth.compute_request_fingerprint(
            apartment_uuid=apt.public_uuid, amount=parsed_amount, effective_date=effective_date,
            payment_method=cleaned_method, target_type=target_type, target_uuid=cleaned_target_uuid,
            year=year, month=month, payer_type=payer_type, lease_payer_uuid=cleaned_lp_uuid,
            unit_owner_uuid=cleaned_own_uuid, reference_code=cleaned_ref, notes=cleaned_notes,
        )
        if norm_idem_key is not None:
            replay = self._check_idempotent_replay(
                org_id=org.id, actor_user_id=user.id, idempotency_key=norm_idem_key, fingerprint=fingerprint
            )
            if replay is not None:
                return replay

        apt_leases = self._building_repo.list_leases_for_apartment(apt.id, organization_id=org.id)
        if lease_uuid is not None:
            norm_ls_uuid = normalize_uuid_or_404(lease_uuid)
            if not any(ls.public_uuid == norm_ls_uuid for ls in apt_leases):
                raise SiloAccessDeniedError("Target not found.")
            if target_type == "rent" and cleaned_target_uuid is None:
                cleaned_target_uuid = norm_ls_uuid

        scope = _auth.resolve_payment_actor_scope(
            actor=actor, org=org, user=user, role=role, building=bld, apartment=apt,
            apt_leases=apt_leases, iam_repo=self._iam_repo, policy_engine=self._policy_engine,
            now=now, ip_address=ip_address,
        )
        if scope.is_tenant and (payer_type == "owner" or cleaned_own_uuid is not None):
            raise SiloAccessDeniedError("Target not found.")

        target_year, target_month, period_start, period_end = _auth.resolve_period_bounds(
            year=year, month=month, reference_date=effective_date
        )
        plan = _alloc.plan_payment_allocations(
            target_type=target_type, target_uuid=cleaned_target_uuid, req_year=year, req_month=month,
            amount=parsed_amount, apt=apt, building=bld, org_id=org.id, scope=scope,
            ledger_repo=self._ledger_repo, apt_leases=apt_leases, target_year=target_year,
            target_month=target_month, period_start=period_start, period_end=period_end,
        )

        eff_payer_type = payer_type or plan.inferred_payer_type or ("tenant" if apt_leases else "owner")
        if scope.is_tenant and eff_payer_type == "owner":
            raise SiloAccessDeniedError("Target not found.")

        lease_id, lease_payer_id, unit_owner_id = self._resolve_payer_fks(
            org_id=org.id, apt_id=apt.id, eff_payer_type=eff_payer_type, plan=plan,
            scope=scope, apt_leases=apt_leases, effective_date=effective_date,
            period_start=period_start, period_end=period_end,
            cleaned_lp_uuid=cleaned_lp_uuid, cleaned_own_uuid=cleaned_own_uuid, actor_user_id=user.id,
        )

        verification_status = "pending_review" if scope.is_tenant else "verified"
        created_pmt = self._ledger_repo.create_payment(
            PaymentRecord(
                organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
                lease_id=lease_id, lease_payer_id=lease_payer_id, unit_owner_id=unit_owner_id,
                payer_type=eff_payer_type, payment_date=effective_date, payment_method=cleaned_method,
                currency_original=bld.base_currency, amount_original=parsed_amount,
                exchange_rate_to_base=_ONE_FX, base_currency=bld.base_currency, amount_base=parsed_amount,
                verification_status=verification_status, reference_code=cleaned_ref, notes=cleaned_notes,
            )
        )
        assert created_pmt.id is not None

        alloc_views: list[PaymentAllocationView] = []
        touched_assessments: dict[int, CommonChargeAssessmentRecord] = {}
        for line in plan.lines:
            rec = line.record
            created_alloc = self._ledger_repo.create_payment_allocation(
                PaymentAllocationRecord(
                    organization_id=org.id, payment_id=created_pmt.id, target_type=rec.target_type,
                    common_charge_assessment_id=rec.common_charge_assessment_id, expense_bill_id=rec.expense_bill_id,
                    lease_payer_id=(lease_payer_id if eff_payer_type != "owner" else None) if rec.lease_payer_id is None else rec.lease_payer_id,
                    unit_owner_id=(unit_owner_id if eff_payer_type == "owner" else None) if rec.unit_owner_id is None else rec.unit_owner_id,
                    billing_year=rec.billing_year, billing_month=rec.billing_month, allocated_amount=rec.allocated_amount,
                )
            )
            alloc_views.append(
                PaymentAllocationView(
                    allocation=created_alloc,
                    target_uuid=line.target_uuid,
                    assessment_uuid=line.target_uuid if created_alloc.target_type == "common_charge_assessment" else None,
                    expense_bill_uuid=line.target_uuid if created_alloc.target_type == "specific_bill" else None,
                )
            )
            if line.assessment is not None and line.assessment.id is not None:
                touched_assessments[line.assessment.id] = line.assessment

        if verification_status == "verified" and touched_assessments:
            _alloc.reconcile_assessments_and_statements(
                ledger_repo=self._ledger_repo, building_id=bld.id, org_id=org.id, touched_assessments=touched_assessments
            )

        view = self._build_view(
            org_id=org.id, building=bld, apartment=apt, payment=created_pmt,
            allocations=tuple(alloc_views), idempotency_key=norm_idem_key, idempotent_replay=False,
        )
        self._audit(
            org_id=org.id, user_id=user.id, action=audit_action, entity_uuid=created_pmt.public_uuid, ip=ip_address,
            new_val={
                "idempotency_key": norm_idem_key,
                "request_fingerprint": fingerprint,
                "payment_snapshot": _auth.serialize_payment_view(view),
            },
        )
        return view

    def _resolve_payer_fks(
        self, *, org_id: int, apt_id: int, eff_payer_type: str, plan: _alloc.AllocationPlan,
        scope: PaymentActorScope, apt_leases: Sequence[Any], effective_date: date,
        period_start: date, period_end: date, cleaned_lp_uuid: str | None,
        cleaned_own_uuid: str | None, actor_user_id: int,
    ) -> tuple[int | None, int | None, int | None]:
        if eff_payer_type == "owner":
            unit_owner_id = plan.inferred_owner_id
            if cleaned_own_uuid is not None:
                owner = self._building_repo.get_unit_owner_by_uuid(normalize_uuid_or_404(cleaned_own_uuid), organization_id=org_id)
                if owner is None or owner.id is None or owner.apartment_id != apt_id:
                    raise SiloAccessDeniedError("Target not found.")
                unit_owner_id = owner.id
            elif unit_owner_id is None:
                owners = [
                    o for o in self._building_repo.list_unit_owners_for_apartment(apt_id, organization_id=org_id, active_only=True)
                    if o.id is not None and _alloc.is_owner_active_on(o, effective_date) and o.ownership_type != "bare_ownership"
                ]
                if len(owners) == 1:
                    unit_owner_id = owners[0].id
            return None, None, unit_owner_id

        lease_id = plan.inferred_lease_id
        if lease_id is None:
            candidates = scope.accessible_leases if scope.is_tenant else apt_leases
            picked = _alloc.pick_lease_for_period(candidates, period_start=period_start, period_end=period_end)
            lease_id = picked.id if picked is not None else None
        lease_payer_id: int | None = None
        if cleaned_lp_uuid is not None:
            lp = self._building_repo.get_lease_payer_by_uuid(normalize_uuid_or_404(cleaned_lp_uuid), organization_id=org_id)
            if lp is None or lp.id is None or (lease_id is not None and lp.lease_id != lease_id):
                raise SiloAccessDeniedError("Target not found.")
            lease_payer_id = lp.id
        elif lease_id is not None:
            payers = self._building_repo.list_lease_payers(lease_id, organization_id=org_id, active_only=True)
            if scope.is_tenant:
                matched = next((p for p in payers if p.user_id == actor_user_id), None)
                lease_payer_id = matched.id if matched is not None else None
            elif len(payers) == 1:
                lease_payer_id = payers[0].id
        return lease_id, lease_payer_id, None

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

    def _load_payment_for_review(
        self, actor: ActorContext, payment_uuid: str, *, ip_address: str | None
    ) -> tuple[IamOrganizationRecord, IamUserRecord, PaymentRecord, BuildingRecord, ApartmentRecord, list[PaymentAllocationRecord]]:
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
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
        _auth.authorize_payment_review(
            actor=actor, org=org, user=user, role=role, payment=pmt, allocations=allocs,
            building=bld, apartment=apt, ledger_repo=self._ledger_repo, iam_repo=self._iam_repo,
            policy_engine=self._policy_engine, now=now, ip_address=ip_address,
        )
        if pmt.verification_status != "pending_review":
            raise PaymentConflictError(
                f"Only pending_review payments can be verified or rejected (current status: {pmt.verification_status})."
            )
        return org, user, pmt, bld, apt, allocs

    def _reconcile_and_project_allocations(
        self, *, org_id: int, building_id: int, allocs: Sequence[PaymentAllocationRecord]
    ) -> tuple[PaymentAllocationView, ...]:
        assess_by_id: dict[int, CommonChargeAssessmentRecord] = {}
        if any(a.common_charge_assessment_id is not None for a in allocs):
            for stmt in self._ledger_repo.list_statements_for_building(building_id, organization_id=org_id):
                if stmt.id is not None:
                    for assess in self._ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id):
                        if assess.id is not None:
                            assess_by_id[assess.id] = assess

        touched: dict[int, CommonChargeAssessmentRecord] = {}
        views: list[PaymentAllocationView] = []
        for alloc in allocs:
            assess_uuid: str | None = None
            bill_uuid: str | None = None
            if alloc.common_charge_assessment_id is not None:
                assess = assess_by_id.get(alloc.common_charge_assessment_id)
                if assess is not None and assess.id is not None:
                    assess_uuid = assess.public_uuid
                    touched[assess.id] = assess
            elif alloc.expense_bill_id is not None:
                bill = self._ledger_repo.get_expense_bill_by_id(alloc.expense_bill_id, organization_id=org_id)
                if bill is not None:
                    bill_uuid = bill.public_uuid
            views.append(
                PaymentAllocationView(
                    allocation=alloc, target_uuid=assess_uuid or bill_uuid,
                    assessment_uuid=assess_uuid, expense_bill_uuid=bill_uuid,
                )
            )
        if touched:
            _alloc.reconcile_assessments_and_statements(
                ledger_repo=self._ledger_repo, building_id=building_id, org_id=org_id, touched_assessments=touched
            )
        return tuple(views)

    def verify_payment(
        self, actor: ActorContext, payment_uuid: str, *, notes: str | None = None, ip_address: str | None = None
    ) -> PaymentView:
        """Verify a ``pending_review`` payment, reconcile assessments/statements, and audit."""
        cleaned_notes = _auth.clean_optional_str(notes, max_len=2000, field_name="notes")
        org, user, pmt, bld, apt, allocs = self._load_payment_for_review(actor, payment_uuid, ip_address=ip_address)
        assert org.id is not None and bld.id is not None
        updated = self._ledger_repo.update_payment_verification(pmt.public_uuid, "verified", organization_id=org.id)
        final_pmt = updated or replace(pmt, verification_status="verified")
        alloc_views = self._reconcile_and_project_allocations(org_id=org.id, building_id=bld.id, allocs=allocs)
        self._audit(
            org_id=org.id, user_id=user.id, action="payment_verified", entity_uuid=final_pmt.public_uuid, ip=ip_address,
            old_val={"verification_status": "pending_review"},
            new_val={"verification_status": "verified", **({"notes": cleaned_notes} if cleaned_notes else {})},
        )
        return self._build_view(org_id=org.id, building=bld, apartment=apt, payment=final_pmt, allocations=alloc_views)

    def reject_payment(
        self, actor: ActorContext, payment_uuid: str, *, reason: str, ip_address: str | None = None
    ) -> PaymentView:
        """Reject a ``pending_review`` payment with a required reason, reconcile, and audit."""
        cleaned_reason = _auth.clean_required_reason(reason)
        org, user, pmt, bld, apt, allocs = self._load_payment_for_review(actor, payment_uuid, ip_address=ip_address)
        assert org.id is not None and bld.id is not None
        updated = self._ledger_repo.update_payment_verification(pmt.public_uuid, "rejected", organization_id=org.id)
        final_pmt = updated or replace(pmt, verification_status="rejected")
        alloc_views = self._reconcile_and_project_allocations(org_id=org.id, building_id=bld.id, allocs=allocs)
        self._audit(
            org_id=org.id, user_id=user.id, action="payment_rejected", entity_uuid=final_pmt.public_uuid, ip=ip_address,
            old_val={"verification_status": "pending_review"},
            new_val={"verification_status": "rejected", "reason": cleaned_reason},
        )
        return self._build_view(org_id=org.id, building=bld, apartment=apt, payment=final_pmt, allocations=alloc_views)
