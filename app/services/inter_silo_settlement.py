"""Hexagonal service for manual cross-silo credit settlements (BUILDING_SILO <-> OWNERSHIP_SILO).

Enforces dual-silo authorization via ``SiloPolicyEngine.evaluate_dual_silo``, exact
same-payer/same-apartment/same-currency isolation (no transfer between people or units),
atomic paired recording of ``CreditEntry`` + ``InterSiloSettlement`` inside one
``finance_transaction`` savepoint, separate inter-silo cash settlement tracking,
idempotency replay / 409 conflict checks, and paired append-only reversals.
Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from app.domain.building import ApartmentRecord, BuildingRecord
from app.domain.iam import IamAuditLogRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CreditEntryRecord,
    CreditSourceRecord,
    ExpenseAllocationRecord,
    FinancialRelationshipKey,
    INTER_SILO_CASH_STATUSES,
    InterSiloSettlementRecord,
    RECEIVABLE_TARGET_TYPES,
    ReceivableTargetRef,
    ReversalEntryRecord,
)
from app.engines._common import quantize_money
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services import _payment_reconcile as _reconcile
from app.services._property_auth import ensure_utc, normalize_uuid_or_404, resolve_org_and_user
from app.services.credit_service import (
    CreditConflictError,
    CreditValidationError,
    _clean_optional_str,
    _clean_required_str,
    _parse_positive_amount,
    _zero,
)

_ALLOWED_INTER_SILO: frozenset[str] = frozenset({"building", "ownership"})


@dataclass(frozen=True, slots=True)
class InterSiloSettlementResult:
    """Result of executing a manual cross-silo credit settlement."""

    settlement: InterSiloSettlementRecord
    credit_entry: CreditEntryRecord
    target_type: str
    target_uuid: str
    from_silo: str
    to_silo: str
    amount: Decimal
    currency: str
    cash_status: str


@dataclass(frozen=True, slots=True)
class _ResolvedTargetContext:
    target_ref: ReceivableTargetRef
    building_id: int
    apartment_id: int
    payer_responsibility: str
    lease_id: int | None
    lease_payer_id: int | None
    unit_owner_id: int | None
    silo: str
    beneficiary_type: str
    beneficiary_unit_owner_id: int | None
    open_balance: Decimal
    assessment: CommonChargeAssessmentRecord | None = None
    expense_allocation: ExpenseAllocationRecord | None = None


def _require_same_party_and_unit(
    *,
    source: CreditSourceRecord,
    target: _ResolvedTargetContext,
) -> None:
    rel = source.relationship
    if target.building_id != rel.building_id or target.apartment_id != rel.apartment_id:
        raise CreditValidationError("Cross-apartment or cross-building credit transfer is forbidden.")
    if target.payer_responsibility != rel.payer_responsibility:
        raise CreditValidationError("Credit transfer across different payer responsibilities is forbidden.")
    if rel.payer_responsibility == "tenant":
        if (
            target.lease_id != rel.lease_id
            or target.lease_payer_id != rel.lease_payer_id
            or target.unit_owner_id is not None
        ):
            raise CreditValidationError("Credit transfer between different tenants or leases is forbidden.")
    else:
        if target.unit_owner_id != rel.unit_owner_id or target.lease_payer_id is not None:
            raise CreditValidationError("Credit transfer between different unit owners is forbidden.")


class InterSiloSettlementService:
    """Hexagonal service for atomic manual offsets between BUILDING_SILO and OWNERSHIP_SILO."""

    def __init__(
        self,
        *,
        finance_repo: FinanceLedgerRepositoryPort,
        ledger_repo: LedgerRepositoryPort,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        rent_repo: RentRepositoryPort | None = None,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._finance_repo = finance_repo
        self._ledger_repo = ledger_repo
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._rent_repo = rent_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(
            iam_repo=iam_repo, building_repo=building_repo
        )
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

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

    def _is_source_payment_verified(self, org_id: int, source: CreditSourceRecord) -> bool:
        if source.payment_id is None:
            return True
        pmt = self._ledger_repo.get_payment_by_id(source.payment_id, organization_id=org_id)
        return pmt is not None and pmt.verification_status == "verified"

    def _resolve_owner_beneficiary_uuid(
        self,
        *,
        org_id: int,
        apartment_id: int,
        owner_id: int | None,
    ) -> str:
        if owner_id is None:
            raise SiloAccessDeniedError("Target not found.")
        owners = self._building_repo.list_unit_owners_for_apartment(
            apartment_id, organization_id=org_id, active_only=False,
        )
        owner = next((o for o in owners if o.id == owner_id), None)
        if owner is None:
            raise SiloAccessDeniedError("Target not found.")
        return owner.public_uuid

    def _authorize_dual_silo(
        self,
        actor: ActorContext,
        *,
        org_id: int,
        building_id: int,
        apartment_id: int,
        owner_beneficiary_id: int | None,
        mode: AccessMode,
        now: datetime,
    ) -> tuple[BuildingRecord, ApartmentRecord]:
        bld = self._building_repo.get_building_by_id(building_id, organization_id=org_id)
        apt = self._building_repo.get_apartment_by_id(apartment_id, organization_id=org_id)
        if (
            bld is None
            or bld.id is None
            or not bld.is_active
            or apt is None
            or apt.id is None
            or not apt.is_active
            or apt.building_id != bld.id
        ):
            raise SiloAccessDeniedError("Target not found.")
        owner_ben_uuid = self._resolve_owner_beneficiary_uuid(
            org_id=org_id, apartment_id=apt.id, owner_id=owner_beneficiary_id,
        )
        self._policy_engine.evaluate_dual_silo(
            actor,
            PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid),
            mode,
            beneficiary_uuid=owner_ben_uuid,
            as_of=now,
        )
        return bld, apt

    def _resolve_target(
        self,
        *,
        org_id: int,
        source: CreditSourceRecord,
        target_type: str,
        target_uuid: str,
        beneficiary_unit_owner_uuid: str | None,
    ) -> _ResolvedTargetContext:
        currency = source.currency
        zero = _zero(currency)
        norm_uuid = normalize_uuid_or_404(target_uuid)

        if target_type == "common_charge_assessment":
            assess = self._ledger_repo.get_assessment_by_uuid(norm_uuid, organization_id=org_id)
            if assess is None or assess.id is None:
                raise SiloAccessDeniedError("Target not found.")
            stmts = {
                s.id: s
                for s in self._ledger_repo.list_statements_for_building(
                    source.relationship.building_id, organization_id=org_id,
                )
                if s.id is not None
            }
            stmt = stmts.get(assess.statement_id)
            if stmt is None:
                raise SiloAccessDeniedError("Target not found.")
            if stmt.status in {"draft", "void"}:
                raise CreditConflictError("Common charge statement must be issued before settlement.")
            if assess.currency != currency:
                raise CreditValidationError("Assessment currency does not match credit currency.")
            due = quantize_money(assess.amount_due, currency=currency)
            cash_paid = _reconcile._compute_assessment_verified_allocs(
                ledger_repo=self._ledger_repo, assessment_id=assess.id, org_id=org_id, currency=currency,
            )
            credit_paid = _reconcile.compute_target_credit_applied(
                finance_repo=self._finance_repo,
                org_id=org_id,
                target_type="common_charge_assessment",
                target_id=assess.id,
                currency=currency,
                ledger_repo=self._ledger_repo,
            )
            open_bal = min(
                max(zero, due - quantize_money(assess.amount_paid, currency=currency)),
                max(zero, due - cash_paid - credit_paid),
            )
            return _ResolvedTargetContext(
                target_ref=ReceivableTargetRef(
                    target_type=target_type,
                    target_id=assess.id,
                    target_uuid=assess.public_uuid,
                    currency=currency,
                    due_date=assess.due_date or stmt.due_date,
                ),
                building_id=stmt.building_id,
                apartment_id=assess.apartment_id,
                payer_responsibility=assess.payer_responsibility,
                lease_id=assess.lease_id,
                lease_payer_id=assess.lease_payer_id,
                unit_owner_id=assess.unit_owner_id,
                silo="building",
                beneficiary_type="building",
                beneficiary_unit_owner_id=None,
                open_balance=open_bal,
                assessment=assess,
            )

        if target_type == "expense_allocation":
            ea = self._ledger_repo.get_expense_allocation_by_uuid(norm_uuid, organization_id=org_id)
            if ea is None or ea.id is None or ea.collection_mode != "standalone":
                raise SiloAccessDeniedError("Target not found.")
            bill = self._ledger_repo.get_expense_bill_by_id(ea.expense_bill_id, organization_id=org_id)
            if bill is None:
                raise SiloAccessDeniedError("Target not found.")
            if bill.status != "issued":
                raise CreditConflictError("Standalone expense bill must be issued before settlement.")
            if ea.currency != currency:
                raise CreditValidationError("Expense allocation currency does not match credit currency.")
            due = quantize_money(ea.amount_due, currency=currency)
            cash_paid = _reconcile._compute_expense_allocation_verified_allocs(
                ledger_repo=self._ledger_repo, expense_allocation_id=ea.id, org_id=org_id, currency=currency,
            )
            credit_paid = _reconcile.compute_target_credit_applied(
                finance_repo=self._finance_repo,
                org_id=org_id,
                target_type="expense_allocation",
                target_id=ea.id,
                currency=currency,
                ledger_repo=self._ledger_repo,
            )
            open_bal = min(
                max(zero, due - quantize_money(ea.amount_paid, currency=currency)),
                max(zero, due - cash_paid - credit_paid),
            )
            return _ResolvedTargetContext(
                target_ref=ReceivableTargetRef(
                    target_type=target_type,
                    target_id=ea.id,
                    target_uuid=ea.public_uuid,
                    currency=currency,
                    due_date=ea.due_date or bill.due_date,
                ),
                building_id=ea.building_id or bill.building_id,
                apartment_id=ea.apartment_id,
                payer_responsibility=ea.payer_responsibility,
                lease_id=ea.lease_id,
                lease_payer_id=ea.lease_payer_id,
                unit_owner_id=ea.unit_owner_id,
                silo=("building" if ea.beneficiary_type == "building" else "ownership"),
                beneficiary_type=ea.beneficiary_type,
                beneficiary_unit_owner_id=ea.beneficiary_unit_owner_id,
                open_balance=open_bal,
                expense_allocation=ea,
            )

        if target_type == "rent_charge_payer":
            if self._rent_repo is None or source.relationship.lease_id is None:
                raise SiloAccessDeniedError("Target not found.")
            charges = self._rent_repo.list_rent_charges(
                org_id, lease_id=source.relationship.lease_id,
            )
            charge_ids = [c.id for c in charges if c.id is not None]
            payers = self._rent_repo.list_charge_payers_by_charge_ids(charge_ids, organization_id=org_id)
            rcp = next((p for p in payers if p.public_uuid == norm_uuid), None)
            if rcp is None or rcp.id is None:
                raise SiloAccessDeniedError("Target not found.")
            charge = next((c for c in charges if c.id == rcp.rent_charge_id), None)
            if charge is None or charge.currency != currency:
                raise CreditValidationError("Rent charge currency does not match credit currency.")
            lease = self._building_repo.get_lease_by_id(charge.lease_id, organization_id=org_id)
            if lease is None:
                raise SiloAccessDeniedError("Target not found.")
            apt = self._building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org_id)
            if apt is None:
                raise SiloAccessDeniedError("Target not found.")

            rights = self._rent_repo.list_charge_beneficiaries(charge.id, organization_id=org_id)
            if not rights:
                raise CreditValidationError("Rent charge has no beneficiary rights.")
            chosen_right = None
            if beneficiary_unit_owner_uuid is not None:
                ben_norm = normalize_uuid_or_404(beneficiary_unit_owner_uuid)
                owners = self._building_repo.list_unit_owners_for_apartment(
                    apt.id or 0, organization_id=org_id, active_only=False,
                )
                matched_owner = next((o for o in owners if o.public_uuid == ben_norm), None)
                if matched_owner is None or matched_owner.id is None:
                    raise SiloAccessDeniedError("Target not found.")
                chosen_right = next((r for r in rights if r.beneficiary_id == matched_owner.id), None)
                if chosen_right is None:
                    raise CreditValidationError("Specified beneficiary does not hold rights on this rent charge.")
            elif len(rights) == 1:
                chosen_right = rights[0]
            else:
                raise CreditValidationError(
                    "Rent charge has multiple beneficiaries; specify beneficiary_unit_owner_uuid."
                )

            open_by_payer = self._rent_repo.list_open_payer_balances((charge.id,), organization_id=org_id)
            base_open = quantize_money(open_by_payer.get(rcp.id, zero), currency=currency)
            cash_paid = quantize_money(
                sum(
                    (
                        alloc.allocated_amount
                        for pmt, alloc in self._rent_repo.list_payments_by_charge_ids(
                            (charge.id,), organization_id=org_id,
                        )
                        if pmt.verification_status == "verified"
                        and alloc.payment_domain == "rent"
                        and alloc.rent_charge_payer_id == rcp.id
                    ),
                    zero,
                ),
                currency=currency,
            )
            pre_cred = max(zero, base_open - cash_paid)
            credit_paid = _reconcile.compute_target_credit_applied(
                finance_repo=self._finance_repo,
                org_id=org_id,
                target_type="rent_charge_payer",
                target_id=rcp.id,
                currency=currency,
                ledger_repo=self._ledger_repo,
            )
            open_bal = max(zero, pre_cred - credit_paid)
            if len(rights) > 1 and charge.amount_due > zero:
                ben_cap = quantize_money((pre_cred * chosen_right.amount_expected) / charge.amount_due, currency=currency)
                open_bal = min(open_bal, ben_cap)
            return _ResolvedTargetContext(
                target_ref=ReceivableTargetRef(
                    target_type=target_type,
                    target_id=rcp.id,
                    target_uuid=rcp.public_uuid,
                    currency=currency,
                    due_date=rcp.due_date or charge.due_date,
                ),
                building_id=apt.building_id,
                apartment_id=lease.apartment_id,
                payer_responsibility="tenant",
                lease_id=charge.lease_id,
                lease_payer_id=rcp.payer_id,
                unit_owner_id=None,
                silo="ownership",
                beneficiary_type="unit_owner",
                beneficiary_unit_owner_id=chosen_right.beneficiary_id,
                open_balance=open_bal,
            )

        if target_type == "advance_request_payer":
            ac = self._finance_repo.get_advance_commitment_by_uuid(norm_uuid, organization_id=org_id)
            if ac is None or ac.id is None:
                raise SiloAccessDeniedError("Target not found.")
            req = self._finance_repo.lock_advance_request(ac.advance_request_id, organization_id=org_id)
            if req is None:
                raise SiloAccessDeniedError("Target not found.")
            if req.status != "issued":
                raise CreditConflictError("Advance request must be issued before settlement.")
            if ac.currency != currency:
                raise CreditValidationError("Advance commitment currency does not match credit currency.")
            credit_paid = _reconcile.compute_target_credit_applied(
                finance_repo=self._finance_repo,
                org_id=org_id,
                target_type="advance_request_payer",
                target_id=ac.id,
                currency=currency,
                ledger_repo=self._ledger_repo,
            )
            open_bal = max(
                zero,
                quantize_money(ac.requested_amount, currency=currency)
                - quantize_money(ac.collected_amount, currency=currency)
                - credit_paid,
            )
            rel = ac.relationship
            return _ResolvedTargetContext(
                target_ref=ReceivableTargetRef(
                    target_type=target_type,
                    target_id=ac.id,
                    target_uuid=ac.public_uuid,
                    currency=currency,
                    due_date=req.due_date,
                ),
                building_id=rel.building_id,
                apartment_id=rel.apartment_id,
                payer_responsibility=rel.payer_responsibility,
                lease_id=rel.lease_id,
                lease_payer_id=rel.lease_payer_id,
                unit_owner_id=rel.unit_owner_id,
                silo=rel.silo,
                beneficiary_type=rel.beneficiary_type,
                beneficiary_unit_owner_id=(
                    None if rel.beneficiary_type == "building" else rel.beneficiary_id
                ),
                open_balance=open_bal,
            )

        raise CreditValidationError(f"Unsupported target_type {target_type!r}.")

    def settle_inter_silo(
        self,
        actor: ActorContext,
        *,
        credit_source_uuid: str,
        target_type: str,
        target_uuid: str,
        amount: Decimal | int | str | float,
        effective_date: date,
        beneficiary_unit_owner_uuid: str | None = None,
        idempotency_key: str | None = None,
        notes: str | None = None,
        ip_address: str | None = None,
    ) -> InterSiloSettlementResult:
        """Atomically record a manual cross-silo credit offset between BUILDING and OWNERSHIP."""
        if target_type not in RECEIVABLE_TARGET_TYPES:
            raise CreditValidationError(
                f"Unsupported target_type {target_type!r}; expected one of {sorted(RECEIVABLE_TARGET_TYPES)}."
            )
        clean_idem = _clean_optional_str(idempotency_key, max_len=200, field_name="idempotency_key")
        clean_notes = _clean_optional_str(notes, max_len=2000, field_name="notes")
        src_uuid = normalize_uuid_or_404(credit_source_uuid)
        tgt_uuid = normalize_uuid_or_404(target_uuid)

        org, user, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()

        with self._finance_repo.finance_transaction(org.id):
            source_ref = self._finance_repo.get_credit_source_by_uuid(src_uuid, organization_id=org.id)
            if source_ref is None or source_ref.id is None:
                raise SiloAccessDeniedError("Target not found.")
            source = self._finance_repo.lock_credit_source(source_ref.id, organization_id=org.id)
            if source is None or source.id is None:
                raise SiloAccessDeniedError("Target not found.")
            rel = source.relationship
            if rel.silo not in _ALLOWED_INTER_SILO:
                raise CreditValidationError(
                    "Inter-silo settlement is only supported between 'building' and 'ownership' silos."
                )
            parsed_amount = _parse_positive_amount(amount, currency=source.currency, field_name="amount")

            target = self._resolve_target(
                org_id=org.id,
                source=source,
                target_type=target_type,
                target_uuid=tgt_uuid,
                beneficiary_unit_owner_uuid=beneficiary_unit_owner_uuid,
            )
            if target.silo not in _ALLOWED_INTER_SILO or target.silo == rel.silo:
                raise CreditValidationError(
                    "Manual inter-silo settlement requires distinct 'building' and 'ownership' silos."
                )
            _require_same_party_and_unit(source=source, target=target)

            owner_ben_id = (
                rel.beneficiary_id
                if rel.silo == "ownership"
                else target.beneficiary_unit_owner_id
            )
            self._authorize_dual_silo(
                actor,
                org_id=org.id,
                building_id=rel.building_id,
                apartment_id=rel.apartment_id,
                owner_beneficiary_id=owner_ben_id,
                mode=AccessMode.WRITE,
                now=now,
            )

            # Check idempotency before balance checks so exact replay succeeds after exhaustion.
            if clean_idem is not None:
                existing = next(
                    (
                        s
                        for s in self._finance_repo.list_inter_silo_settlements(organization_id=org.id)
                        if s.idempotency_key == clean_idem
                    ),
                    None,
                )
                if existing is not None:
                    entry = next(
                        (
                            e
                            for e in self._finance_repo.list_credit_entries(
                                organization_id=org.id, credit_source_id=source.id,
                            )
                            if e.id == existing.credit_entry_id
                        ),
                        None,
                    )
                    if (
                        entry is not None
                        and existing.amount == parsed_amount
                        and existing.effective_date == effective_date
                        and existing.from_silo == rel.silo
                        and existing.to_silo == target.silo
                        and existing.notes == clean_notes
                        and entry.target is not None
                        and entry.target.target_type == target_type
                        and entry.target.target_uuid == tgt_uuid
                    ):
                        return InterSiloSettlementResult(
                            settlement=existing,
                            credit_entry=entry,
                            target_type=target_type,
                            target_uuid=tgt_uuid,
                            from_silo=existing.from_silo,
                            to_silo=existing.to_silo,
                            amount=existing.amount,
                            currency=existing.currency,
                            cash_status=existing.cash_status,
                        )
                    raise CreditConflictError(
                        "Idempotency-Key reused with different inter-silo settlement parameters."
                    )

            if source.reverses_source_id is not None:
                raise CreditConflictError("Cannot apply entries against a reversal credit source.")
            if source.is_restricted:
                raise CreditValidationError("Restricted credit source cannot be used for inter-silo settlement.")
            if not self._is_source_payment_verified(org.id, source):
                raise CreditValidationError("Source payment is not verified; credit is unavailable.")

            available = quantize_money(
                self._finance_repo.get_credit_source_available_balance(source.id, organization_id=org.id),
                currency=source.currency,
            )
            if parsed_amount > available:
                raise CreditValidationError("Insufficient available credit balance.")
            if parsed_amount > target.open_balance:
                raise CreditValidationError("Settlement amount exceeds target open balance.")

            group_uuid = str(uuid.uuid4())
            try:
                entry = self._finance_repo.create_credit_entry(
                    CreditEntryRecord(
                        organization_id=org.id,
                        credit_source_id=source.id,
                        entry_type="application",
                        amount=parsed_amount,
                        currency=source.currency,
                        effective_date=effective_date,
                        target=target.target_ref,
                        counterpart_ref=group_uuid,
                        recorded_by_user_id=user.id,
                        idempotency_key=f"{clean_idem}:credit" if clean_idem else None,
                        notes=clean_notes,
                    ),
                    allow_inter_silo=True,
                    allow_restricted=False,
                )
                assert entry.id is not None
                settlement = self._finance_repo.create_inter_silo_settlement(
                    InterSiloSettlementRecord(
                        organization_id=org.id,
                        counterpart_group_uuid=group_uuid,
                        building_id=rel.building_id,
                        apartment_id=rel.apartment_id,
                        payer_responsibility=rel.payer_responsibility,
                        lease_id=rel.lease_id,
                        lease_payer_id=rel.lease_payer_id,
                        unit_owner_id=rel.unit_owner_id,
                        from_silo=rel.silo,
                        to_silo=target.silo,
                        from_beneficiary_type=rel.beneficiary_type,
                        from_beneficiary_unit_owner_id=(
                            None if rel.beneficiary_type == "building" else rel.beneficiary_id
                        ),
                        to_beneficiary_type=target.beneficiary_type,
                        to_beneficiary_unit_owner_id=target.beneficiary_unit_owner_id,
                        credit_entry_id=entry.id,
                        amount=parsed_amount,
                        currency=source.currency,
                        effective_date=effective_date,
                        cash_status="pending",
                        recorded_by_user_id=user.id,
                        idempotency_key=clean_idem,
                        notes=clean_notes,
                    )
                )
            except ValueError as exc:
                raise CreditValidationError(str(exc)) from exc

            if target.assessment is not None:
                _reconcile.reconcile_assessment_credits(
                    ledger_repo=self._ledger_repo,
                    finance_repo=self._finance_repo,
                    org_id=org.id,
                    building_id=rel.building_id,
                    assessment=target.assessment,
                    credit_delta=parsed_amount,
                )
            elif target.expense_allocation is not None:
                _reconcile.reconcile_expense_allocation_credits(
                    ledger_repo=self._ledger_repo,
                    finance_repo=self._finance_repo,
                    org_id=org.id,
                    allocation=target.expense_allocation,
                    credit_delta=parsed_amount,
                )

            self._audit(
                org_id=org.id,
                user_id=user.id,
                action="inter_silo_settlement_created",
                entity_type="inter_silo_settlement",
                entity_uuid=settlement.public_uuid,
                ip=ip_address,
                new_val={
                    "counterpart_group_uuid": group_uuid,
                    "credit_source_uuid": source.public_uuid,
                    "credit_entry_uuid": entry.public_uuid,
                    "target_type": target_type,
                    "target_uuid": target.target_ref.target_uuid,
                    "from_silo": rel.silo,
                    "to_silo": target.silo,
                    "amount": str(parsed_amount),
                    "currency": source.currency,
                    "cash_status": settlement.cash_status,
                },
            )
            return InterSiloSettlementResult(
                settlement=settlement,
                credit_entry=entry,
                target_type=target_type,
                target_uuid=target.target_ref.target_uuid,
                from_silo=settlement.from_silo,
                to_silo=settlement.to_silo,
                amount=settlement.amount,
                currency=settlement.currency,
                cash_status=settlement.cash_status,
            )

    def record_cash_settlement(
        self,
        actor: ActorContext,
        *,
        settlement_uuid: str,
        settled_at: datetime | None = None,
        reference: str | None = None,
        ip_address: str | None = None,
    ) -> InterSiloSettlementRecord:
        """Record the separate real cash transfer between BUILDING and OWNERSHIP silos."""
        clean_ref = _clean_optional_str(reference, max_len=120, field_name="reference")
        st_uuid = normalize_uuid_or_404(settlement_uuid)
        org, user, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()
        cash_at = ensure_utc(settled_at) if settled_at is not None else now

        with self._finance_repo.finance_transaction(org.id):
            existing = self._finance_repo.get_inter_silo_settlement_by_uuid(st_uuid, organization_id=org.id)
            if existing is None or existing.id is None:
                raise SiloAccessDeniedError("Target not found.")
            owner_ben_id = (
                existing.from_beneficiary_unit_owner_id
                if existing.from_silo == "ownership"
                else existing.to_beneficiary_unit_owner_id
            )
            self._authorize_dual_silo(
                actor,
                org_id=org.id,
                building_id=existing.building_id,
                apartment_id=existing.apartment_id,
                owner_beneficiary_id=owner_ben_id,
                mode=AccessMode.WRITE,
                now=now,
            )
            if existing.cash_status == "reversed":
                raise CreditConflictError("Cannot mark a reversed inter-silo settlement as cash settled.")
            if existing.cash_status == "settled":
                if existing.cash_settlement_reference == clean_ref and (
                    settled_at is None or existing.cash_settled_at == cash_at
                ):
                    return existing
                raise CreditConflictError("Inter-silo settlement cash transfer is already recorded.")

            updated = self._finance_repo.update_inter_silo_cash_status(
                existing.public_uuid,
                organization_id=org.id,
                cash_status="settled",
                cash_settled_at=cash_at,
                cash_settlement_reference=clean_ref,
                cash_settled_by_user_id=user.id,
            )
            assert updated is not None
            self._audit(
                org_id=org.id,
                user_id=user.id,
                action="inter_silo_cash_settled",
                entity_type="inter_silo_settlement",
                entity_uuid=updated.public_uuid,
                ip=ip_address,
                old_val={"cash_status": "pending"},
                new_val={
                    "cash_status": "settled",
                    "cash_settled_at": cash_at.isoformat(),
                    "reference": clean_ref,
                    "amount": str(updated.amount),
                    "currency": updated.currency,
                },
            )
            return updated

    def reverse_inter_silo_settlement(
        self,
        actor: ActorContext,
        *,
        settlement_uuid: str,
        reason: str,
        effective_date: date | None = None,
        effective_at: datetime | None = None,
        idempotency_key: str | None = None,
        ip_address: str | None = None,
    ) -> tuple[InterSiloSettlementRecord, CreditEntryRecord]:
        """Atomically reverse both sides of an unsettled inter-silo credit settlement."""
        clean_reason = _clean_required_str(reason, max_len=500, field_name="reason")
        clean_idem = _clean_optional_str(idempotency_key, max_len=200, field_name="idempotency_key")
        st_uuid = normalize_uuid_or_404(settlement_uuid)
        org, user, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()
        rev_at = ensure_utc(effective_at) if effective_at is not None else now
        rev_date = effective_date or rev_at.date()

        with self._finance_repo.finance_transaction(org.id):
            orig = self._finance_repo.get_inter_silo_settlement_by_uuid(st_uuid, organization_id=org.id)
            if orig is None or orig.id is None:
                raise SiloAccessDeniedError("Target not found.")
            owner_ben_id = (
                orig.from_beneficiary_unit_owner_id
                if orig.from_silo == "ownership"
                else orig.to_beneficiary_unit_owner_id
            )
            self._authorize_dual_silo(
                actor,
                org_id=org.id,
                building_id=orig.building_id,
                apartment_id=orig.apartment_id,
                owner_beneficiary_id=owner_ben_id,
                mode=AccessMode.WRITE,
                now=now,
            )

            all_entries = self._finance_repo.list_credit_entries(organization_id=org.id)
            orig_entry = next((e for e in all_entries if e.id == orig.credit_entry_id), None)
            if orig_entry is None or orig_entry.id is None:
                raise SiloAccessDeniedError("Target not found.")
            source = self._finance_repo.lock_credit_source(
                orig_entry.credit_source_id, organization_id=org.id,
            )
            if source is None or source.id is None:
                raise SiloAccessDeniedError("Target not found.")

            if orig.cash_status == "reversed":
                existing_rev = next(
                    (e for e in all_entries if e.reverses_entry_id == orig_entry.id), None,
                )
                if (
                    existing_rev is not None
                    and clean_idem is not None
                    and existing_rev.idempotency_key == f"{clean_idem}:credit_rev"
                ):
                    return orig, existing_rev
                raise CreditConflictError("Inter-silo settlement has already been reversed.")
            if orig.cash_status == "settled":
                raise CreditConflictError(
                    "Cannot reverse an inter-silo settlement whose cash transfer is already settled."
                )

            rev_group_uuid = str(uuid.uuid4())
            try:
                rev_entry = self._finance_repo.create_credit_entry(
                    CreditEntryRecord(
                        organization_id=org.id,
                        credit_source_id=source.id,
                        entry_type="reversal",
                        amount=orig_entry.amount,
                        currency=orig_entry.currency,
                        effective_date=rev_date,
                        reverses_entry_id=orig_entry.id,
                        counterpart_ref=rev_group_uuid,
                        recorded_by_user_id=user.id,
                        idempotency_key=f"{clean_idem}:credit_rev" if clean_idem else None,
                        notes=f"reversal_of={orig.public_uuid}; reason={clean_reason}",
                    )
                )
            except ValueError as exc:
                raise CreditValidationError(str(exc)) from exc

            updated_settlement = self._finance_repo.update_inter_silo_cash_status(
                orig.public_uuid,
                organization_id=org.id,
                cash_status="reversed",
                cash_settled_at=None,
                cash_settlement_reference=orig.cash_settlement_reference,
                cash_settled_by_user_id=orig.cash_settled_by_user_id,
            )
            assert updated_settlement is not None

            self._finance_repo.create_reversal_entry(
                ReversalEntryRecord(
                    organization_id=org.id,
                    original_entity_type="credit_entry",
                    original_entity_id=orig_entry.id,
                    original_entity_uuid=orig_entry.public_uuid,
                    amount=orig_entry.amount,
                    currency=orig_entry.currency,
                    reason=clean_reason,
                    effective_at=rev_at,
                    relationship=source.relationship,
                    counterpart_group_uuid=rev_group_uuid,
                    recorded_by_user_id=user.id,
                    idempotency_key=f"{clean_idem}:ledger_entry" if clean_idem else None,
                )
            )
            self._finance_repo.create_reversal_entry(
                ReversalEntryRecord(
                    organization_id=org.id,
                    original_entity_type="inter_silo_settlement",
                    original_entity_id=orig.id,
                    original_entity_uuid=orig.public_uuid,
                    amount=orig.amount,
                    currency=orig.currency,
                    reason=clean_reason,
                    effective_at=rev_at,
                    relationship=source.relationship,
                    counterpart_group_uuid=rev_group_uuid,
                    recorded_by_user_id=user.id,
                    idempotency_key=f"{clean_idem}:ledger_settlement" if clean_idem else None,
                )
            )

            if orig_entry.target is not None:
                if orig_entry.target.target_type == "common_charge_assessment":
                    assess = self._ledger_repo.get_assessment_by_uuid(
                        orig_entry.target.target_uuid, organization_id=org.id,
                    )
                    if assess is not None:
                        _reconcile.reconcile_assessment_credits(
                            ledger_repo=self._ledger_repo,
                            finance_repo=self._finance_repo,
                            org_id=org.id,
                            building_id=orig.building_id,
                            assessment=assess,
                            credit_delta=-orig_entry.amount,
                        )
                elif orig_entry.target.target_type == "expense_allocation":
                    ea = self._ledger_repo.get_expense_allocation_by_uuid(
                        orig_entry.target.target_uuid, organization_id=org.id,
                    )
                    if ea is not None:
                        _reconcile.reconcile_expense_allocation_credits(
                            ledger_repo=self._ledger_repo,
                            finance_repo=self._finance_repo,
                            org_id=org.id,
                            allocation=ea,
                            credit_delta=-orig_entry.amount,
                        )

            self._audit(
                org_id=org.id,
                user_id=user.id,
                action="inter_silo_settlement_reversed",
                entity_type="inter_silo_settlement",
                entity_uuid=updated_settlement.public_uuid,
                ip=ip_address,
                old_val={"cash_status": orig.cash_status, "amount": str(orig.amount)},
                new_val={
                    "cash_status": "reversed",
                    "reversal_group_uuid": rev_group_uuid,
                    "reversal_entry_uuid": rev_entry.public_uuid,
                    "reason": clean_reason,
                },
            )
            return updated_settlement, rev_entry

    def get_inter_silo_settlement(
        self,
        actor: ActorContext,
        settlement_uuid: str,
    ) -> InterSiloSettlementRecord:
        """Return one inter-silo settlement only if actor passes dual-silo read access."""
        st_uuid = normalize_uuid_or_404(settlement_uuid)
        org, _, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        row = self._finance_repo.get_inter_silo_settlement_by_uuid(st_uuid, organization_id=org.id)
        if row is None:
            raise SiloAccessDeniedError("Target not found.")
        owner_ben_id = (
            row.from_beneficiary_unit_owner_id
            if row.from_silo == "ownership"
            else row.to_beneficiary_unit_owner_id
        )
        self._authorize_dual_silo(
            actor,
            org_id=org.id,
            building_id=row.building_id,
            apartment_id=row.apartment_id,
            owner_beneficiary_id=owner_ben_id,
            mode=AccessMode.READ,
            now=now,
        )
        return row

    def list_inter_silo_settlements(
        self,
        actor: ActorContext,
        *,
        relationship: FinancialRelationshipKey | None = None,
        counterpart_group_uuid: str | None = None,
        cash_status: str | None = None,
    ) -> list[InterSiloSettlementRecord]:
        """List only inter-silo settlements where actor holds dual-silo read access."""
        if cash_status is not None and cash_status not in INTER_SILO_CASH_STATUSES:
            raise CreditValidationError(
                f"Unsupported cash_status {cash_status!r}; expected one of {sorted(INTER_SILO_CASH_STATUSES)}."
            )
        org, _, _ = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None
        now = self._now()
        rows = self._finance_repo.list_inter_silo_settlements(
            organization_id=org.id,
            relationship=relationship,
            counterpart_group_uuid=counterpart_group_uuid,
            cash_status=cash_status,
        )
        visible: list[InterSiloSettlementRecord] = []
        for row in rows:
            owner_ben_id = (
                row.from_beneficiary_unit_owner_id
                if row.from_silo == "ownership"
                else row.to_beneficiary_unit_owner_id
            )
            try:
                self._authorize_dual_silo(
                    actor,
                    org_id=org.id,
                    building_id=row.building_id,
                    apartment_id=row.apartment_id,
                    owner_beneficiary_id=owner_ben_id,
                    mode=AccessMode.READ,
                    now=now,
                )
            except SiloAccessDeniedError:
                continue
            visible.append(row)
        return visible
