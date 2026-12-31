"""Allocation planning and assessment/statement reconciliation for ``PaymentService``.

Delegates installment, FIFO, manual, combined-target, and single-surplus reconciliation
to ``app.engines.receipt_engine``.
Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    FinancialRelationshipKey,
    PaymentAllocationRecord,
)
from app.engines._common import EngineValidationError, quantize_money
from app.engines.receipt_engine import ReceiptTarget, plan_receipt_allocations
from app.engines.split_ledger_engine import SpecificBillPayerSettlement, settle_specific_bill
from app.iam.interfaces import SiloAccessDeniedError
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services._payment_auth import PaymentActorScope, PaymentTargetType, PaymentValidationError
from app.services._payment_reconcile import compute_assessment_verified_paid
from app.services._property_auth import normalize_uuid_or_404

_ZERO = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class PlannedAllocationLine:
    """Single planned allocation line plus optional target UUID and assessment record."""

    record: PaymentAllocationRecord
    target_uuid: str | None = None
    assessment: CommonChargeAssessmentRecord | None = None
    expense_bill_uuid: str | None = None
    expense_allocation_uuid: str | None = None
    advance_commitment_uuid: str | None = None
    remaining_balance: Decimal | None = None


@dataclass(frozen=True, slots=True)
class AllocationPlan:
    """Result of Silo-authorized allocation planning for a payment."""

    lines: tuple[PlannedAllocationLine, ...]
    inferred_payer_type: str | None = None
    inferred_lease_id: int | None = None
    inferred_owner_id: int | None = None
    inferred_lease_payer_id: int | None = None
    credit_amount: Decimal = _ZERO
    payment_domain: str | None = None
    collector_key: str | None = None
    surplus_relationship: FinancialRelationshipKey | None = None
    allocation_mode: str = "fifo"


def is_owner_active_on(owner: UnitOwnerRecord, on_date: date) -> bool:
    """Return True if ``owner`` is active on ``on_date``."""
    if not owner.is_active:
        return False
    if owner.valid_from is not None and owner.valid_from > on_date:
        return False
    if owner.valid_to is not None and owner.valid_to < on_date:
        return False
    return True


def pick_lease_for_period(
    leases: Sequence[LeaseRecord], *, period_start: date, period_end: date
) -> LeaseRecord | None:
    """Select the active lease overlapping the target period, or any active lease."""
    for ls in leases:
        if ls.is_active and ls.start_date <= period_end and (ls.end_date is None or ls.end_date >= period_start):
            return ls
    return next((ls for ls in leases if ls.is_active), None)


def _is_bill_allowed_for_actor(bill: ExpenseBillRecord, *, scope: PaymentActorScope) -> bool:
    if scope.is_org_admin:
        return True
    if scope.is_owner and (bill.silo == "ownership" or bill.payer_responsibility == "owner"):
        return True
    if scope.is_building_admin and bill.silo == "building":
        return True
    if scope.is_tenant and bill.payer_responsibility in ("tenant", "shared"):
        return True
    return False


def _build_relationship(
    *,
    org_id: int,
    building_id: int,
    apartment_id: int,
    payer_responsibility: str,
    silo: str,
    beneficiary_type: str,
    beneficiary_id: int,
    currency: str,
    lease_id: int | None = None,
    lease_payer_id: int | None = None,
    unit_owner_id: int | None = None,
) -> FinancialRelationshipKey:
    try:
        return FinancialRelationshipKey(
            organization_id=org_id,
            building_id=building_id,
            apartment_id=apartment_id,
            payer_responsibility=payer_responsibility,
            payer_role="unit_owner" if payer_responsibility == "owner" else "tenant",
            silo=silo,
            beneficiary_type=beneficiary_type,
            beneficiary_id=beneficiary_id,
            currency=currency,
            lease_id=lease_id if payer_responsibility == "tenant" else None,
            lease_payer_id=lease_payer_id if payer_responsibility == "tenant" else None,
            unit_owner_id=unit_owner_id if payer_responsibility == "owner" else None,
        )
    except ValueError as exc:
        raise PaymentValidationError(str(exc)) from exc


def _load_assessment_balances(
    *, ledger_repo: LedgerRepositoryPort, building_id: int, apt_id: int, org_id: int, scope: PaymentActorScope
) -> list[tuple[CommonChargeStatementRecord, CommonChargeAssessmentRecord, Decimal]]:
    if not (scope.is_org_admin or scope.is_building_admin or scope.is_tenant):
        return []
    stmts = ledger_repo.list_statements_for_building(building_id, organization_id=org_id)
    results: list[tuple[CommonChargeStatementRecord, CommonChargeAssessmentRecord, Decimal]] = []
    for stmt in sorted(stmts, key=lambda s: (s.year, s.month, s.id or 0)):
        if stmt.id is None or stmt.status not in {"issued", "partially_paid", "paid"}:
            continue
        for assess in ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id):
            if assess.id is None or assess.apartment_id != apt_id:
                continue
            if scope.is_tenant:
                if assess.payer_responsibility != "tenant":
                    continue
                if assess.lease_id is None and assess.lease_payer_id is None:
                    period_start = date(stmt.year, stmt.month, 1)
                    if not any(
                        lease.apartment_id == apt_id and lease.start_date <= period_start
                        and (lease.end_date is None or lease.end_date >= period_start)
                        for lease in scope.accessible_leases
                    ):
                        continue
                elif assess.lease_id not in scope.accessible_lease_ids or assess.lease_payer_id not in scope.accessible_payer_ids:
                    continue
            eff_paid = compute_assessment_verified_paid(
                ledger_repo=ledger_repo, assessment_id=assess.id, base_amount_paid=assess.amount_paid,
                org_id=org_id, currency=assess.currency,
            )
            bal = max(_ZERO, quantize_money(assess.amount_due, currency=assess.currency) - eff_paid)
            results.append((stmt, assess, bal))
    return results


def _load_eligible_standalone_bills(
    *, ledger_repo: LedgerRepositoryPort, building_id: int, apt_id: int, org_id: int, scope: PaymentActorScope
) -> list[ExpenseBillRecord]:
    """Load issued standalone bills targeting ``apt_id`` directly or via standalone allocations."""
    direct = ledger_repo.list_expense_bills(
        building_id, collection_mode="standalone", status="issued", apartment_id=apt_id, organization_id=org_id,
    )
    by_id: dict[int, ExpenseBillRecord] = {
        b.id: b for b in direct if b.id is not None and b.entry_direction != "refund" and _is_bill_allowed_for_actor(b, scope=scope)
    }
    standalone_eas = ledger_repo.list_expense_allocations(
        organization_id=org_id, apartment_id=apt_id, collection_mode="standalone",
    )
    extra_bill_ids = sorted({ea.expense_bill_id for ea in standalone_eas if ea.expense_bill_id not in by_id})
    if extra_bill_ids:
        for b in ledger_repo.list_expense_bills_by_ids(extra_bill_ids, organization_id=org_id):
            if (
                b.id is not None
                and b.building_id == building_id
                and b.collection_mode == "standalone"
                and b.status == "issued"
                and b.entry_direction != "refund"
                and _is_bill_allowed_for_actor(b, scope=scope)
            ):
                by_id[b.id] = b
    return sorted(by_id.values(), key=lambda b: (b.bill_date or date(b.billing_year, b.billing_month, 1), b.id or 0))


def _finish_plan(
    candidates: list[tuple[ReceiptTarget, PlannedAllocationLine]],
    *,
    amount: Decimal,
    currency: str,
    credit_amount: Decimal,
    selected_amounts: Mapping[str, Decimal] | None,
    allow_overpayment: bool = False,
    surplus_relationship: FinancialRelationshipKey | None = None,
) -> AllocationPlan:
    """Materialize planned receipt lines via ``receipt_engine.plan_receipt_allocations``."""
    if selected_amounts is not None:
        if not selected_amounts.keys() <= {target.target_uuid for target, _ in candidates}:
            raise SiloAccessDeniedError("Target not found.")
        candidates = [pair for pair in candidates if pair[0].target_uuid in selected_amounts]
    if not candidates and not (allow_overpayment or credit_amount == amount):
        raise PaymentValidationError("No eligible payment target.")
    try:
        result = plan_receipt_allocations(
            amount,
            [target for target, _ in candidates],
            currency=currency,
            selected_amounts=selected_amounts,
            credit_amount=credit_amount,
            allow_overpayment=allow_overpayment,
            surplus_relationship=surplus_relationship,
        )
    except EngineValidationError as exc:
        raise PaymentValidationError(str(exc)) from exc

    by_uuid = {target.target_uuid: line for target, line in candidates}
    planned_lines = tuple(
        replace(
            by_uuid[r_line.target.target_uuid],
            record=replace(by_uuid[r_line.target.target_uuid].record, allocated_amount=r_line.allocated_amount),
            remaining_balance=r_line.remaining_balance,
        )
        for r_line in result.lines
    )
    ref_rel = result.lines[0].target.relationship if result.lines else result.surplus_relationship
    if result.payment_domain == "combined":
        ref_rel = next((
            line.target.relationship for line in result.lines
            if line.target.relationship.lease_payer_id is not None
        ), ref_rel)
    assert ref_rel is not None
    return AllocationPlan(
        lines=planned_lines,
        inferred_payer_type="owner" if ref_rel.payer_responsibility == "owner" else "tenant",
        inferred_lease_id=ref_rel.lease_id,
        inferred_owner_id=ref_rel.unit_owner_id,
        inferred_lease_payer_id=ref_rel.lease_payer_id,
        credit_amount=result.surplus_credit,
        payment_domain=result.payment_domain,
        collector_key=result.collector_key,
        surplus_relationship=result.surplus_relationship,
        allocation_mode=result.allocation_mode,
    )


def verified_rent_paid(
    ledger_repo: LedgerRepositoryPort, *, org_id: int, building_id: int, apartment_id: int,
    lease_id: int, currency: str, share_ids: set[int],
) -> dict[int, Decimal]:
    """Group only confirmed installments by issued payer share, independently of payment date."""
    paid: dict[int, Decimal] = {}
    for payment in ledger_repo.list_payments(
        building_id, apartment_id=apartment_id, organization_id=org_id, verification_status="verified",
    ):
        if payment.payment_domain not in {"rent", "combined"} or payment.lease_id != lease_id or payment.id is None:
            continue
        for line in ledger_repo.list_allocations_for_payment(payment.id, organization_id=org_id):
            key = line.rent_charge_payer_id
            if key is None or key not in share_ids or line.payment_domain != "rent":
                continue
            if payment.base_currency != currency:
                raise PaymentValidationError("Payment and target currencies must match.")
            paid[key] = paid.get(key, _ZERO) + line.allocated_amount
    return paid


def _rent_collector_and_beneficiary(
    rent_repo: RentRepositoryPort, *, charge_id: int, org_id: int, lease_id: int, collector_override: str | None
) -> tuple[int, str]:
    bens = sorted(
        rent_repo.list_charge_beneficiaries(charge_id, organization_id=org_id),
        key=lambda b: b.beneficiary_id,
    )
    primary_owner_id = bens[0].beneficiary_id if bens else lease_id
    if collector_override:
        return primary_owner_id, collector_override
    if len(bens) == 1:
        return primary_owner_id, f"unit_owner:{primary_owner_id}"
    if len(bens) > 1:
        return primary_owner_id, "unit_owners:" + ",".join(str(b.beneficiary_id) for b in bens)
    return primary_owner_id, f"unit_owner:{primary_owner_id}"


def _build_rent_candidates(
    *,
    rent_repo: RentRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    building_id: int,
    scope: PaymentActorScope,
    eligible: Mapping[int, LeaseRecord],
    charges: Sequence,
    lease_payer_id: int | None,
    currency: str,
    automatic: bool,
    collector_key: str | None = None,
) -> list[tuple[ReceiptTarget, PlannedAllocationLine]]:
    charge_ids = [charge.id for charge in charges if charge.id is not None]
    balances = rent_repo.list_open_payer_balances(charge_ids, organization_id=org_id)
    lease = eligible[charges[0].lease_id]
    paid = verified_rent_paid(
        ledger_repo, org_id=org_id, building_id=building_id, apartment_id=lease.apartment_id,
        lease_id=charges[0].lease_id, currency=currency, share_ids=set(balances),
    )
    applied_credit = rent_repo.list_applied_rent_credit(charge_ids, organization_id=org_id)
    for share_id in balances:
        balances[share_id] -= paid.get(share_id, _ZERO) + applied_credit.get(share_id, _ZERO)

    candidates: list[tuple[ReceiptTarget, PlannedAllocationLine]] = []
    matched_share = False
    for charge in charges:
        assert charge.id is not None
        owner_ben_id, resolved_collector = _rent_collector_and_beneficiary(
            rent_repo, charge_id=charge.id, org_id=org_id, lease_id=charge.lease_id, collector_override=collector_key,
        )
        for share in rent_repo.list_charge_payers(charge.id, organization_id=org_id):
            if lease_payer_id is not None and share.payer_id != lease_payer_id:
                continue
            if scope.is_tenant and share.payer_id not in scope.accessible_payer_ids:
                continue
            assert share.id is not None
            matched_share = True
            balance = max(_ZERO, quantize_money(balances.get(share.id, _ZERO), currency=charge.currency))
            if automatic and balance <= _ZERO:
                continue
            rel = _build_relationship(
                org_id=org_id, building_id=building_id, apartment_id=lease.apartment_id,
                payer_responsibility="tenant", silo="ownership", beneficiary_type="unit_owner",
                beneficiary_id=owner_ben_id, currency=charge.currency,
                lease_id=charge.lease_id, lease_payer_id=share.payer_id,
            )
            target = ReceiptTarget(
                target_uuid=charge.public_uuid, period_start=charge.period_start,
                open_balance=balance, currency=charge.currency, payment_domain="rent",
                relationship=rel, collector_key=resolved_collector,
                due_date=charge.due_date, target_type="rent",
            )
            record = PaymentAllocationRecord(
                organization_id=org_id, payment_id=0, target_type="rent", payment_domain="rent",
                rent_charge_payer_id=share.id, lease_payer_id=share.payer_id, allocated_amount=_ZERO,
                billing_year=charge.period_start.year, billing_month=charge.period_start.month,
            )
            candidates.append((target, PlannedAllocationLine(record, charge.public_uuid)))
    if not matched_share:
        raise SiloAccessDeniedError("Target not found.")
    return candidates


def plan_rent_target(
    *, rent_repo: RentRepositoryPort | None, org_id: int, scope: PaymentActorScope, leases: Sequence[LeaseRecord],
    target_uuid: str | None, lease_payer_id: int | None, period_start: date, period_end: date,
    amount: Decimal, currency: str, credit_amount: Decimal = _ZERO,
    selected_amounts: Mapping[str, Decimal] | None = None,
    ledger_repo: LedgerRepositoryPort, building_id: int,
    allow_overpayment: bool = False, collector_key: str | None = None,
) -> AllocationPlan:
    """Plan a charge selection or FIFO through the requested month for one lease."""
    if rent_repo is None or (scope.is_building_admin and not scope.is_owner and not scope.is_org_admin):
        raise SiloAccessDeniedError("Target not found.")
    eligible = {
        lease.id: lease for lease in leases if lease.id is not None and lease.organization_id == org_id
        and (not scope.is_tenant or lease.id in scope.accessible_lease_ids)
    }
    automatic = selected_amounts is None and target_uuid is None
    if target_uuid is not None:
        if selected_amounts is not None:
            raise PaymentValidationError("Choose either a single charge or an allocation list.")
        target_uuid = normalize_uuid_or_404(target_uuid)
        charge = rent_repo.get_rent_charge_by_uuid(target_uuid, organization_id=org_id)
        if charge is not None:
            charges = [charge]
        else:
            lease = next((item for item in eligible.values() if item.public_uuid == target_uuid), None)
            if lease is None:
                raise SiloAccessDeniedError("Target not found.")
            automatic = True
            charges = rent_repo.list_rent_charges(org_id, lease_id=lease.id, period_end=period_end + timedelta(days=1))
    elif selected_amounts is not None:
        charges = rent_repo.list_rent_charges_by_uuids(tuple(selected_amounts), organization_id=org_id)
    else:
        matches = [
            lease for lease in eligible.values()
            if lease.start_date <= period_end and (lease.end_date is None or lease.end_date >= period_start)
        ]
        if len(eligible) == 1:
            matches = list(eligible.values())
        if len(matches) > 1:
            raise PaymentValidationError("Select one lease.")
        if not matches:
            raise SiloAccessDeniedError("Target not found.")
        charges = rent_repo.list_rent_charges(org_id, lease_id=matches[0].id, period_end=period_end + timedelta(days=1))

    if not charges or any(c.lease_id not in eligible for c in charges):
        raise SiloAccessDeniedError("Target not found.")
    if len({c.lease_id for c in charges}) != 1:
        raise PaymentValidationError("Select one lease.")
    if automatic:
        charges = [c for c in charges if c.currency == currency]
        if not charges:
            raise PaymentValidationError("Payment and target currencies must match.")

    candidates = _build_rent_candidates(
        rent_repo=rent_repo, ledger_repo=ledger_repo, org_id=org_id, building_id=building_id,
        scope=scope, eligible=eligible, charges=charges, lease_payer_id=lease_payer_id,
        currency=currency, automatic=automatic, collector_key=collector_key,
    )
    return _finish_plan(
        candidates, amount=amount, currency=currency, credit_amount=credit_amount,
        selected_amounts=selected_amounts, allow_overpayment=allow_overpayment,
    )


def _bill_balances(
    bill: ExpenseBillRecord, *, apt_id: int, apt_leases: Sequence[LeaseRecord],
    building_repo: BuildingRepositoryPort, ledger_repo: LedgerRepositoryPort,
) -> list[tuple[SpecificBillPayerSettlement, ExpenseAllocationRecord | None]]:
    """Resolve the liable shares on the bill date, preferring stored standalone ``ExpenseAllocation`` rows."""
    org_id = bill.organization_id
    assert bill.id is not None
    bill_date = bill.bill_date or date(bill.billing_year, bill.billing_month, 1)
    if bill.lease_id is not None:
        lease = next((ls for ls in apt_leases if ls.id == bill.lease_id), None)
    else:
        leases = [
            ls for ls in apt_leases if not ls.is_owner_occupied and bill.payer_responsibility != "owner"
            and ls.start_date <= bill_date and (ls.end_date is None or ls.end_date >= bill_date)
        ]
        if len(leases) > 1:
            raise PaymentValidationError("Multiple leases cover the bill date.")
        lease = leases[0] if leases else None
    stored_eas = [
        ea for ea in ledger_repo.list_expense_allocations(
            organization_id=org_id, expense_bill_id=bill.id, apartment_id=apt_id, collection_mode="standalone",
        )
    ]
    stored_by_id = {ea.id: ea for ea in stored_eas if ea.id is not None}
    payers = building_repo.list_lease_payers(
        lease.id, organization_id=org_id, active_only=False,
    ) if (not stored_eas and lease and lease.id is not None) else ()
    owners = building_repo.list_unit_owners_for_apartment(
        apt_id, organization_id=org_id, on_date=bill_date,
    ) if (not stored_eas and bill.payer_responsibility != "tenant") else ()
    allocations = ledger_repo.list_allocations_for_target(expense_bill_id=bill.id, organization_id=org_id)
    payments = [
        payment for key in {line.payment_id for line in allocations}
        if (payment := ledger_repo.get_payment_by_id(key, organization_id=org_id)) is not None
    ]
    try:
        res = settle_specific_bill(
            bill, unit_owners=owners, lease=lease, lease_payers=payers,
            expense_allocations=stored_eas or None, payments=payments, allocations=allocations,
            apartment_id=apt_id,
        )
        return [
            (ps, stored_by_id.get(ps.expense_allocation_id) if ps.expense_allocation_id is not None else None)
            for ps in res.payer_settlements
        ]
    except EngineValidationError as exc:
        raise PaymentValidationError(str(exc)) from exc


def _collect_assessment_candidates(
    *,
    ledger_repo: LedgerRepositoryPort,
    building: BuildingRecord,
    apt: ApartmentRecord,
    org_id: int,
    scope: PaymentActorScope,
    requested: str | None,
    cutoff: tuple[int, int] | None,
    automatic: bool,
    matches_payer,
    collector_key: str | None,
) -> list[tuple[ReceiptTarget, PlannedAllocationLine]]:
    assert building.id is not None and apt.id is not None
    currency = building.base_currency
    candidates: list[tuple[ReceiptTarget, PlannedAllocationLine]] = []
    for stmt, assess, balance in _load_assessment_balances(
        ledger_repo=ledger_repo, building_id=building.id, apt_id=apt.id, org_id=org_id, scope=scope,
    ):
        if requested is not None and assess.public_uuid != requested:
            continue
        if not matches_payer(assess.payer_responsibility, assess.lease_id, assess.lease_payer_id, assess.unit_owner_id):
            continue
        if cutoff and (stmt.year, stmt.month) > cutoff:
            continue
        if automatic and (balance <= _ZERO or assess.currency != currency):
            continue
        if stmt.currency != assess.currency:
            raise PaymentValidationError("Statement and assessment currencies must match.")
        rel = _build_relationship(
            org_id=org_id, building_id=building.id, apartment_id=apt.id,
            payer_responsibility=assess.payer_responsibility, silo="building",
            beneficiary_type="building", beneficiary_id=building.id, currency=assess.currency,
            lease_id=assess.lease_id, lease_payer_id=assess.lease_payer_id, unit_owner_id=assess.unit_owner_id,
        )
        target = ReceiptTarget(
            target_uuid=assess.public_uuid, period_start=date(stmt.year, stmt.month, 1),
            open_balance=balance, currency=assess.currency, payment_domain="common_charges",
            relationship=rel, collector_key=collector_key or f"building:{building.id}",
            due_date=assess.due_date or stmt.due_date, target_type="common_charge_assessment",
        )
        record = PaymentAllocationRecord(
            organization_id=org_id, payment_id=0, target_type="common_charge_assessment",
            payment_domain="common_charges", common_charge_assessment_id=assess.id,
            lease_payer_id=assess.lease_payer_id, unit_owner_id=assess.unit_owner_id,
            billing_year=stmt.year, billing_month=stmt.month, allocated_amount=_ZERO,
        )
        candidates.append((target, PlannedAllocationLine(record, assess.public_uuid, assess)))
    return candidates


def _collect_standalone_candidates(
    *,
    ledger_repo: LedgerRepositoryPort,
    building_repo: BuildingRepositoryPort,
    building: BuildingRecord,
    apt: ApartmentRecord,
    apt_leases: Sequence[LeaseRecord],
    org_id: int,
    scope: PaymentActorScope,
    requested: str | None,
    selected_amounts: Mapping[str, Decimal] | None,
    cutoff: tuple[int, int] | None,
    automatic: bool,
    matches_payer,
    collector_key: str | None,
) -> list[tuple[ReceiptTarget, PlannedAllocationLine]]:
    assert building.id is not None and apt.id is not None
    currency = building.base_currency
    candidates: list[tuple[ReceiptTarget, PlannedAllocationLine]] = []
    for bill in _load_eligible_standalone_bills(
        ledger_repo=ledger_repo, building_id=building.id, apt_id=apt.id, org_id=org_id, scope=scope,
    ):
        if cutoff and (bill.billing_year, bill.billing_month) > cutoff:
            continue
        if automatic and bill.base_currency != currency:
            continue
        bill_date = bill.bill_date or date(bill.billing_year, bill.billing_month, 1)
        ben_id = building.id if bill.beneficiary_type == "building" else bill.beneficiary_unit_owner_id
        assert ben_id is not None
        for settled, ea in _bill_balances(
            bill, apt_id=apt.id, apt_leases=apt_leases, building_repo=building_repo, ledger_repo=ledger_repo,
        ):
            share = settled.share
            if ea is not None:
                eff_paid = max(quantize_money(ea.amount_paid, currency=bill.base_currency), settled.verified_paid)
                bal = max(_ZERO, quantize_money(share.amount_due, currency=bill.base_currency) - eff_paid)
            else:
                bal = settled.balance_due
            if requested is not None:
                if ea is not None and ea.public_uuid == requested:
                    match_key = ea.public_uuid
                elif bill.public_uuid == requested:
                    match_key = bill.public_uuid
                else:
                    continue
            elif selected_amounts is not None:
                if ea is not None and ea.public_uuid in selected_amounts:
                    if bill.public_uuid in selected_amounts:
                        raise PaymentValidationError("Duplicate payment target.")
                    match_key = ea.public_uuid
                elif bill.public_uuid in selected_amounts:
                    match_key = bill.public_uuid
                else:
                    continue
            else:
                if bal <= _ZERO:
                    continue
                match_key = ea.public_uuid if ea is not None else bill.public_uuid

            if not matches_payer(share.payer_responsibility, share.lease_id, share.lease_payer_id, share.unit_owner_id):
                continue
            rel = _build_relationship(
                org_id=org_id, building_id=building.id, apartment_id=apt.id,
                payer_responsibility=share.payer_responsibility, silo=bill.silo,
                beneficiary_type=bill.beneficiary_type, beneficiary_id=ben_id, currency=bill.base_currency,
                lease_id=share.lease_id, lease_payer_id=share.lease_payer_id, unit_owner_id=share.unit_owner_id,
            )
            default_collector = f"{bill.beneficiary_type}:{ben_id}"
            target = ReceiptTarget(
                target_uuid=match_key, period_start=bill_date, open_balance=bal,
                currency=bill.base_currency, payment_domain="private_bill", relationship=rel,
                collector_key=collector_key or default_collector, due_date=bill.due_date,
                target_type="expense_allocation" if ea is not None else "specific_bill",
            )
            record = PaymentAllocationRecord(
                organization_id=org_id, payment_id=0, target_type="specific_bill", payment_domain="private_bill",
                expense_bill_id=bill.id, expense_allocation_id=ea.id if ea is not None else None,
                billing_year=bill.billing_year, billing_month=bill.billing_month,
                lease_payer_id=share.lease_payer_id, unit_owner_id=share.unit_owner_id, allocated_amount=_ZERO,
            )
            view_target_uuid = ea.public_uuid if ea is not None else bill.public_uuid
            candidates.append((
                target,
                PlannedAllocationLine(
                    record, view_target_uuid,
                    expense_bill_uuid=bill.public_uuid,
                    expense_allocation_uuid=ea.public_uuid if ea is not None else None,
                ),
            ))
    return candidates


def plan_payment_allocations(
    *, target_type: PaymentTargetType, target_uuid: str | None, req_year: int, req_month: int,
    amount: Decimal, apt: ApartmentRecord, building: BuildingRecord, org_id: int, scope: PaymentActorScope,
    ledger_repo: LedgerRepositoryPort, apt_leases: Sequence[LeaseRecord], credit_amount: Decimal = _ZERO,
    selected_amounts: Mapping[str, Decimal] | None = None,
    building_repo: BuildingRepositoryPort, lease_id_filter: int | None, payer_id: int | None,
    owner_id: int | None, payer_type: str | None,
    allow_overpayment: bool = False, collector_key: str | None = None,
) -> AllocationPlan:
    """Plan common-charge or standalone-bill allocations; automatic FIFO stays in one relationship."""
    assert apt.id is not None and building.id is not None
    if target_type not in {"common_charge_assessment", "mixed", "specific_bill"}:
        raise PaymentValidationError("Invalid payment domain.")
    if target_uuid is not None and selected_amounts is not None:
        raise PaymentValidationError("Choose either a single target or an allocation list.")
    requested = normalize_uuid_or_404(target_uuid) if target_uuid is not None else None
    automatic = requested is None and selected_amounts is None
    cutoff = (req_year, req_month) if automatic else None

    def matches_payer(responsibility: str, lease: int | None, payer: int | None, owner: int | None) -> bool:
        if target_type != "specific_bill":
            if responsibility == "tenant" and lease is None and payer is None:
                return owner_id is None and payer_type != "owner"
            if responsibility == "owner" and owner is None:
                return (
                    not scope.is_tenant
                    and lease_id_filter is None
                    and payer_id is None
                    and payer_type in (None, "owner")
                )
        return (
            (lease_id_filter is None or lease == lease_id_filter)
            and (payer_id is None or payer == payer_id)
            and (owner_id is None or owner == owner_id)
            and (payer_type is None or (payer_type == "owner") == (responsibility == "owner"))
            and (not scope.is_tenant or (lease in scope.accessible_lease_ids and payer in scope.accessible_payer_ids))
        )

    if target_type != "specific_bill":
        if automatic and scope.is_building_admin and payer_type is None and owner_id is None:
            payer_type = "tenant"
        candidates = _collect_assessment_candidates(
            ledger_repo=ledger_repo, building=building, apt=apt, org_id=org_id, scope=scope,
            requested=requested, cutoff=cutoff, automatic=automatic, matches_payer=matches_payer,
            collector_key=collector_key,
        )
    else:
        candidates = _collect_standalone_candidates(
            ledger_repo=ledger_repo, building_repo=building_repo, building=building, apt=apt,
            apt_leases=apt_leases, org_id=org_id, scope=scope, requested=requested,
            selected_amounts=selected_amounts, cutoff=cutoff, automatic=automatic,
            matches_payer=matches_payer, collector_key=collector_key,
        )
    if not candidates and not automatic:
        raise SiloAccessDeniedError("Target not found.")
    return _finish_plan(
        candidates, amount=amount, currency=building.base_currency, credit_amount=credit_amount,
        selected_amounts=selected_amounts, allow_overpayment=allow_overpayment,
    )


def plan_combined_allocations(
    *,
    selected_amounts: Mapping[str, Decimal],
    amount: Decimal,
    apt: ApartmentRecord,
    building: BuildingRecord,
    org_id: int,
    scope: PaymentActorScope,
    ledger_repo: LedgerRepositoryPort,
    building_repo: BuildingRepositoryPort,
    rent_repo: RentRepositoryPort | None,
    apt_leases: Sequence[LeaseRecord],
    collector_key: str,
    lease_id_filter: int | None = None,
    payer_id: int | None = None,
    owner_id: int | None = None,
    payer_type: str | None = None,
    credit_amount: Decimal = _ZERO,
    allow_overpayment: bool = False,
    surplus_relationship: FinancialRelationshipKey | None = None,
) -> AllocationPlan:
    """Plan a combined multi-domain receipt across common charges, standalone bills, and rent."""
    assert apt.id is not None and building.id is not None
    if not selected_amounts:
        raise PaymentValidationError("Combined receipt requires explicit selected_amounts.")
    norm_selected = {normalize_uuid_or_404(k): v for k, v in selected_amounts.items()}
    if len(norm_selected) != len(selected_amounts):
        raise PaymentValidationError("Duplicate payment target.")

    def matches_payer(responsibility: str, lease: int | None, payer: int | None, owner: int | None) -> bool:
        return (
            (lease_id_filter is None or lease == lease_id_filter)
            and (payer_id is None or payer == payer_id)
            and (owner_id is None or owner == owner_id)
            and (payer_type is None or (payer_type == "owner") == (responsibility == "owner"))
            and (not scope.is_tenant or (lease in scope.accessible_lease_ids and payer in scope.accessible_payer_ids))
        )

    def matches_assessment_payer(responsibility: str, lease: int | None, payer: int | None, owner: int | None) -> bool:
        if responsibility == "tenant" and lease is None and payer is None:
            return owner_id is None and payer_type != "owner"
        if responsibility == "owner" and owner is None:
            return (
                not scope.is_tenant
                and lease_id_filter is None
                and payer_id is None
                and payer_type in (None, "owner")
            )
        return matches_payer(responsibility, lease, payer, owner)

    candidates: list[tuple[ReceiptTarget, PlannedAllocationLine]] = []
    candidates.extend(
        _collect_assessment_candidates(
            ledger_repo=ledger_repo, building=building, apt=apt, org_id=org_id, scope=scope,
            requested=None, cutoff=None, automatic=False, matches_payer=matches_assessment_payer,
            collector_key=collector_key,
        )
    )
    def matches_standalone_payer(responsibility: str, lease: int | None, payer: int | None, owner: int | None) -> bool:
        if responsibility == "owner" and owner is None:
            return (
                not scope.is_tenant
                and lease_id_filter is None
                and payer_id is None
                and payer_type in (None, "owner")
            )
        return matches_payer(responsibility, lease, payer, owner)

    candidates.extend(
        _collect_standalone_candidates(
            ledger_repo=ledger_repo, building_repo=building_repo, building=building, apt=apt,
            apt_leases=apt_leases, org_id=org_id, scope=scope, requested=None,
            selected_amounts=norm_selected, cutoff=None, automatic=False,
            matches_payer=matches_standalone_payer, collector_key=collector_key,
        )
    )
    if rent_repo is not None and (scope.is_org_admin or scope.is_owner or scope.is_tenant):
        eligible_leases = {
            ls.id: ls for ls in apt_leases if ls.id is not None and ls.organization_id == org_id
            and (lease_id_filter is None or ls.id == lease_id_filter)
            and (not scope.is_tenant or ls.id in scope.accessible_lease_ids)
        }
        rent_charges = [
            c for c in rent_repo.list_rent_charges_by_uuids(tuple(norm_selected), organization_id=org_id)
            if c.lease_id in eligible_leases
        ]
        if rent_charges:
            if len({c.lease_id for c in rent_charges}) != 1:
                raise PaymentValidationError("Select one lease.")
            candidates.extend(
                _build_rent_candidates(
                    rent_repo=rent_repo, ledger_repo=ledger_repo, org_id=org_id, building_id=building.id,
                    scope=scope, eligible=eligible_leases, charges=rent_charges,
                    lease_payer_id=payer_id, currency=building.base_currency, automatic=False,
                    collector_key=collector_key,
                )
            )
    return _finish_plan(
        candidates, amount=amount, currency=building.base_currency, credit_amount=credit_amount,
        selected_amounts=norm_selected, allow_overpayment=allow_overpayment,
        surplus_relationship=surplus_relationship,
    )
