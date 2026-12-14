"""Allocation planning and assessment/statement reconciliation for Quick Payments."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from fastapi import HTTPException, status

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
)
from app.engines import quantize_money, zero_if_dust
from app.iam.interfaces import SiloAccessDeniedError
from app.presenters._helpers import BuildingSiloScope
from app.presenters._units_assessments import derive_settlement_status
from app.presenters._units_models import QuickActionTargetType
from app.repositories.interfaces import LedgerRepositoryPort

_ZERO = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class PlannedAllocationLine:
    """Single planned allocation line plus optional target UUID and assessment record."""

    record: PaymentAllocationRecord
    target_uuid: str | None = None
    assessment: CommonChargeAssessmentRecord | None = None


@dataclass(frozen=True, slots=True)
class AllocationPlan:
    """Result of Silo-authorized allocation planning for a Quick Payment."""

    lines: tuple[PlannedAllocationLine, ...]
    inferred_payer_type: str | None = None
    inferred_lease_id: int | None = None
    inferred_owner_id: int | None = None


def normalize_uuid_or_404(raw_uuid: str) -> str:
    """Normalize a UUID string or raise ``SiloAccessDeniedError`` (HTTP 404)."""
    try:
        return str(uuid.UUID(raw_uuid.strip()))
    except (ValueError, AttributeError, TypeError) as exc:
        raise SiloAccessDeniedError("Target not found.") from exc


def compute_assessment_verified_paid(
    *,
    ledger_repo: LedgerRepositoryPort,
    assessment_id: int,
    base_amount_paid: Decimal,
    org_id: int,
) -> Decimal:
    """Return effective verified paid amount across assessment column and verified allocations."""
    verified_allocs = sum(
        (
            quantize_money(alloc.allocated_amount, decimals=2)
            for alloc in ledger_repo.list_allocations_for_target(
                common_charge_assessment_id=assessment_id, organization_id=org_id
            )
            if (pmt := ledger_repo.get_payment_by_id(alloc.payment_id, organization_id=org_id)) is not None
            and pmt.verification_status == "verified"
        ),
        _ZERO,
    )
    return max(quantize_money(base_amount_paid, decimals=2), verified_allocs)


def pick_lease_for_period(
    leases: list[LeaseRecord], *, period_start: date, period_end: date
) -> LeaseRecord | None:
    """Select the active lease overlapping the target period, or any active lease."""
    for ls in leases:
        if ls.is_active and ls.start_date <= period_end and (ls.end_date is None or ls.end_date >= period_start):
            return ls
    return next((ls for ls in leases if ls.is_active), None)


def _is_bill_allowed_for_actor(
    bill: ExpenseBillRecord, *, is_building_admin: bool, is_owner: bool, is_tenant: bool
) -> bool:
    if is_building_admin:
        return bill.payer_responsibility != "owner"
    if is_owner:
        return True
    if is_tenant:
        return bill.payer_responsibility in ("tenant", "shared")
    return False


def _load_assessment_balances(
    *,
    ledger_repo: LedgerRepositoryPort,
    building_id: int,
    apt_id: int,
    org_id: int,
    scope: BuildingSiloScope,
    is_tenant: bool,
    is_owner: bool,
) -> list[tuple[CommonChargeStatementRecord, CommonChargeAssessmentRecord, Decimal]]:
    stmts = ledger_repo.list_statements_for_building(building_id, organization_id=org_id)
    results: list[tuple[CommonChargeStatementRecord, CommonChargeAssessmentRecord, Decimal]] = []
    for stmt in sorted(stmts, key=lambda s: (s.year, s.month, s.id or 0)):
        if stmt.id is None or stmt.status == "void":
            continue
        for assess in ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id):
            if assess.id is None or assess.apartment_id != apt_id:
                continue
            if is_tenant and (
                assess.payer_responsibility != "tenant"
                or assess.lease_id not in scope.accessible_lease_ids
            ):
                continue
            if is_owner and assess.payer_responsibility != "owner":
                continue
            eff_paid = compute_assessment_verified_paid(
                ledger_repo=ledger_repo,
                assessment_id=assess.id,
                base_amount_paid=assess.amount_paid,
                org_id=org_id,
            )
            bal = max(_ZERO, zero_if_dust(quantize_money(assess.amount_due, decimals=2) - eff_paid))
            results.append((stmt, assess, bal))
    return results


def _load_eligible_specific_bills(
    *,
    ledger_repo: LedgerRepositoryPort,
    building_id: int,
    apt_id: int,
    org_id: int,
    is_building_admin: bool,
    is_owner: bool,
    is_tenant: bool,
) -> list[ExpenseBillRecord]:
    return [
        b
        for b in ledger_repo.list_expense_bills(
            building_id,
            include_in_monthly_sheet=False,
            track_settlement=True,
            apartment_id=apt_id,
            organization_id=org_id,
        )
        if b.id is not None
        and _is_bill_allowed_for_actor(
            b, is_building_admin=is_building_admin, is_owner=is_owner, is_tenant=is_tenant
        )
    ]


def _make_assessment_line(
    *, org_id: int, stmt: CommonChargeStatementRecord, assess: CommonChargeAssessmentRecord, amount: Decimal
) -> PlannedAllocationLine:
    return PlannedAllocationLine(
        record=PaymentAllocationRecord(
            organization_id=org_id,
            payment_id=0,
            target_type="common_charge_assessment",
            common_charge_assessment_id=assess.id,
            lease_payer_id=assess.lease_payer_id,
            unit_owner_id=assess.unit_owner_id,
            billing_year=stmt.year,
            billing_month=stmt.month,
            allocated_amount=amount,
        ),
        target_uuid=assess.public_uuid,
        assessment=assess,
    )


def _append_remainder_to_last(
    planned: list[PlannedAllocationLine],
    *,
    org_id: int,
    remaining: Decimal,
    target_year: int,
    target_month: int,
) -> None:
    if remaining <= _ZERO:
        return
    if planned:
        last = planned[-1]
        rec = last.record
        planned[-1] = PlannedAllocationLine(
            record=PaymentAllocationRecord(
                organization_id=org_id,
                payment_id=0,
                target_type=rec.target_type,
                common_charge_assessment_id=rec.common_charge_assessment_id,
                expense_bill_id=rec.expense_bill_id,
                lease_payer_id=rec.lease_payer_id,
                unit_owner_id=rec.unit_owner_id,
                billing_year=rec.billing_year,
                billing_month=rec.billing_month,
                allocated_amount=quantize_money(rec.allocated_amount + remaining, decimals=2),
            ),
            target_uuid=last.target_uuid,
            assessment=last.assessment,
        )
        return
    planned.append(
        PlannedAllocationLine(
            record=PaymentAllocationRecord(
                organization_id=org_id,
                payment_id=0,
                target_type="common_charge_assessment",
                billing_year=target_year,
                billing_month=target_month,
                allocated_amount=remaining,
            ),
        )
    )


def _plan_assessment_allocations(
    *,
    target_uuid: str | None,
    req_year: int | None,
    req_month: int | None,
    amount: Decimal,
    building_id: int,
    apt_id: int,
    org_id: int,
    scope: BuildingSiloScope,
    ledger_repo: LedgerRepositoryPort,
    target_year: int,
    target_month: int,
    is_owner: bool,
    is_tenant: bool,
) -> AllocationPlan:
    all_assess = _load_assessment_balances(
        ledger_repo=ledger_repo,
        building_id=building_id,
        apt_id=apt_id,
        org_id=org_id,
        scope=scope,
        is_tenant=is_tenant,
        is_owner=is_owner,
    )
    if target_uuid is not None:
        norm_uuid = normalize_uuid_or_404(target_uuid)
        match = next(((st, a, bal) for st, a, bal in all_assess if a.public_uuid == norm_uuid), None)
        if match is None:
            raise SiloAccessDeniedError("Target not found.")
        st, assess, _ = match
        return AllocationPlan(
            lines=(_make_assessment_line(org_id=org_id, stmt=st, assess=assess, amount=amount),),
            inferred_payer_type="owner" if assess.payer_responsibility == "owner" else "tenant",
            inferred_lease_id=assess.lease_id,
            inferred_owner_id=assess.unit_owner_id,
        )

    unpaid = [(st, a, bal) for st, a, bal in all_assess if bal > _ZERO]
    if req_year is not None and req_month is not None:
        unpaid.sort(
            key=lambda item: (
                0 if (item[0].year == req_year and item[0].month == req_month) else 1,
                item[0].year,
                item[0].month,
                item[1].id or 0,
            )
        )

    planned: list[PlannedAllocationLine] = []
    remaining = amount
    payer_type: str | None = None
    lease_id: int | None = None
    owner_id: int | None = None

    for st, assess, bal in unpaid:
        if remaining <= _ZERO:
            break
        alloc_amt = min(remaining, bal) if len(unpaid) > 1 else remaining
        planned.append(_make_assessment_line(org_id=org_id, stmt=st, assess=assess, amount=alloc_amt))
        if payer_type is None:
            payer_type = "owner" if assess.payer_responsibility == "owner" else "tenant"
            lease_id = assess.lease_id
            owner_id = assess.unit_owner_id
        remaining = quantize_money(remaining - alloc_amt, decimals=2)

    _append_remainder_to_last(
        planned, org_id=org_id, remaining=remaining, target_year=target_year, target_month=target_month
    )
    return AllocationPlan(
        lines=tuple(planned),
        inferred_payer_type=payer_type,
        inferred_lease_id=lease_id,
        inferred_owner_id=owner_id,
    )


def _plan_specific_bill_allocations(
    *,
    target_uuid: str | None,
    amount: Decimal,
    building_id: int,
    apt_id: int,
    org_id: int,
    ledger_repo: LedgerRepositoryPort,
    is_building_admin: bool,
    is_owner: bool,
    is_tenant: bool,
) -> AllocationPlan:
    bills = _load_eligible_specific_bills(
        ledger_repo=ledger_repo,
        building_id=building_id,
        apt_id=apt_id,
        org_id=org_id,
        is_building_admin=is_building_admin,
        is_owner=is_owner,
        is_tenant=is_tenant,
    )
    if target_uuid is not None:
        norm_uuid = normalize_uuid_or_404(target_uuid)
        bill = next((b for b in bills if b.public_uuid == norm_uuid), None)
        if bill is None:
            raise SiloAccessDeniedError("Target not found.")
        return AllocationPlan(
            lines=(
                PlannedAllocationLine(
                    record=PaymentAllocationRecord(
                        organization_id=org_id,
                        payment_id=0,
                        target_type="specific_bill",
                        expense_bill_id=bill.id,
                        billing_year=bill.billing_year,
                        billing_month=bill.billing_month,
                        allocated_amount=amount,
                    ),
                    target_uuid=bill.public_uuid,
                ),
            ),
            inferred_payer_type="owner" if bill.payer_responsibility == "owner" else "tenant",
        )

    unpaid_bills: list[tuple[ExpenseBillRecord, Decimal]] = []
    for b in bills:
        assert b.id is not None
        out = ledger_repo.get_specific_bill_outstanding(b.id, organization_id=org_id)
        if out > _ZERO:
            unpaid_bills.append((b, out))
    if not unpaid_bills:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="No eligible unpaid specific bill found for allocation.",
        )

    planned: list[PlannedAllocationLine] = []
    remaining = amount
    payer_type: str | None = None
    for idx, (bill, out) in enumerate(unpaid_bills):
        if remaining <= _ZERO:
            break
        alloc_amt = remaining if idx == len(unpaid_bills) - 1 else min(remaining, out)
        planned.append(
            PlannedAllocationLine(
                record=PaymentAllocationRecord(
                    organization_id=org_id,
                    payment_id=0,
                    target_type="specific_bill",
                    expense_bill_id=bill.id,
                    billing_year=bill.billing_year,
                    billing_month=bill.billing_month,
                    allocated_amount=alloc_amt,
                ),
                target_uuid=bill.public_uuid,
            )
        )
        if payer_type is None:
            payer_type = "owner" if bill.payer_responsibility == "owner" else "tenant"
        remaining = quantize_money(remaining - alloc_amt, decimals=2)

    return AllocationPlan(lines=tuple(planned), inferred_payer_type=payer_type)


def _plan_rent_allocation(
    *,
    target_uuid: str | None,
    amount: Decimal,
    org_id: int,
    scope: BuildingSiloScope,
    apt_leases: list[LeaseRecord],
    target_year: int,
    target_month: int,
    period_start: date,
    period_end: date,
    is_building_admin: bool,
    is_tenant: bool,
) -> AllocationPlan:
    if is_building_admin:
        raise SiloAccessDeniedError("Target not found.")
    candidate_leases = list(scope.accessible_leases) if is_tenant else apt_leases
    if target_uuid is not None:
        norm_uuid = normalize_uuid_or_404(target_uuid)
        lease = next((ls for ls in candidate_leases if ls.public_uuid == norm_uuid), None)
        if lease is None or lease.id is None:
            raise SiloAccessDeniedError("Target not found.")
    else:
        lease = pick_lease_for_period(candidate_leases, period_start=period_start, period_end=period_end)
        if lease is None or lease.id is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="No active lease found for rent payment.",
            )
    return AllocationPlan(
        lines=(
            PlannedAllocationLine(
                record=PaymentAllocationRecord(
                    organization_id=org_id,
                    payment_id=0,
                    target_type="rent",
                    billing_year=target_year,
                    billing_month=target_month,
                    allocated_amount=amount,
                ),
                target_uuid=lease.public_uuid,
            ),
        ),
        inferred_payer_type="tenant",
        inferred_lease_id=lease.id,
    )


def plan_quick_payment_allocations(
    *,
    target_type: QuickActionTargetType,
    target_uuid: str | None,
    req_year: int | None,
    req_month: int | None,
    amount: Decimal,
    apt: ApartmentRecord,
    building: BuildingRecord,
    org_id: int,
    scope: BuildingSiloScope,
    ledger_repo: LedgerRepositoryPort,
    apt_leases: list[LeaseRecord],
    target_year: int,
    target_month: int,
    period_start: date,
    period_end: date,
    is_building_admin: bool,
    is_owner: bool,
    is_tenant: bool,
) -> AllocationPlan:
    """Resolve Silo-authorized allocation lines for a Quick Payment."""
    assert apt.id is not None and building.id is not None
    if target_type == "common_charge_assessment":
        return _plan_assessment_allocations(
            target_uuid=target_uuid,
            req_year=req_year,
            req_month=req_month,
            amount=amount,
            building_id=building.id,
            apt_id=apt.id,
            org_id=org_id,
            scope=scope,
            ledger_repo=ledger_repo,
            target_year=target_year,
            target_month=target_month,
            is_owner=is_owner,
            is_tenant=is_tenant,
        )
    if target_type == "specific_bill":
        return _plan_specific_bill_allocations(
            target_uuid=target_uuid,
            amount=amount,
            building_id=building.id,
            apt_id=apt.id,
            org_id=org_id,
            ledger_repo=ledger_repo,
            is_building_admin=is_building_admin,
            is_owner=is_owner,
            is_tenant=is_tenant,
        )
    if target_type == "rent":
        return _plan_rent_allocation(
            target_uuid=target_uuid,
            amount=amount,
            org_id=org_id,
            scope=scope,
            apt_leases=apt_leases,
            target_year=target_year,
            target_month=target_month,
            period_start=period_start,
            period_end=period_end,
            is_building_admin=is_building_admin,
            is_tenant=is_tenant,
        )

    # mixed: distribute across eligible unpaid buckets FIFO
    planned: list[PlannedAllocationLine] = []
    remaining = amount
    payer_type: str | None = None
    lease_id: int | None = None
    owner_id: int | None = None

    for st, assess, bal in _load_assessment_balances(
        ledger_repo=ledger_repo,
        building_id=building.id,
        apt_id=apt.id,
        org_id=org_id,
        scope=scope,
        is_tenant=is_tenant,
        is_owner=is_owner,
    ):
        if remaining <= _ZERO:
            break
        if bal <= _ZERO:
            continue
        alloc_amt = min(remaining, bal)
        planned.append(_make_assessment_line(org_id=org_id, stmt=st, assess=assess, amount=alloc_amt))
        if payer_type is None:
            payer_type = "owner" if assess.payer_responsibility == "owner" else "tenant"
            lease_id = assess.lease_id
            owner_id = assess.unit_owner_id
        remaining = quantize_money(remaining - alloc_amt, decimals=2)

    if remaining > _ZERO:
        for bill in _load_eligible_specific_bills(
            ledger_repo=ledger_repo,
            building_id=building.id,
            apt_id=apt.id,
            org_id=org_id,
            is_building_admin=is_building_admin,
            is_owner=is_owner,
            is_tenant=is_tenant,
        ):
            if remaining <= _ZERO:
                break
            assert bill.id is not None
            out = ledger_repo.get_specific_bill_outstanding(bill.id, organization_id=org_id)
            if out <= _ZERO:
                continue
            alloc_amt = min(remaining, out)
            planned.append(
                PlannedAllocationLine(
                    record=PaymentAllocationRecord(
                        organization_id=org_id,
                        payment_id=0,
                        target_type="specific_bill",
                        expense_bill_id=bill.id,
                        billing_year=bill.billing_year,
                        billing_month=bill.billing_month,
                        allocated_amount=alloc_amt,
                    ),
                    target_uuid=bill.public_uuid,
                )
            )
            if payer_type is None:
                payer_type = "owner" if bill.payer_responsibility == "owner" else "tenant"
            remaining = quantize_money(remaining - alloc_amt, decimals=2)

    if remaining > _ZERO and not is_building_admin:
        candidate_leases = list(scope.accessible_leases) if is_tenant else apt_leases
        lease = pick_lease_for_period(candidate_leases, period_start=period_start, period_end=period_end)
        if lease is not None and lease.id is not None:
            planned.append(
                PlannedAllocationLine(
                    record=PaymentAllocationRecord(
                        organization_id=org_id,
                        payment_id=0,
                        target_type="rent",
                        billing_year=target_year,
                        billing_month=target_month,
                        allocated_amount=remaining,
                    ),
                    target_uuid=lease.public_uuid,
                )
            )
            if payer_type is None:
                payer_type = "tenant"
            if lease_id is None:
                lease_id = lease.id
            remaining = _ZERO

    _append_remainder_to_last(
        planned, org_id=org_id, remaining=remaining, target_year=target_year, target_month=target_month
    )
    return AllocationPlan(
        lines=tuple(planned),
        inferred_payer_type=payer_type,
        inferred_lease_id=lease_id,
        inferred_owner_id=owner_id,
    )


def reconcile_assessments_and_statements(
    *,
    ledger_repo: LedgerRepositoryPort,
    building_id: int,
    org_id: int,
    touched_assessments: dict[int, CommonChargeAssessmentRecord],
) -> None:
    """Update settled ``CommonChargeAssessment`` and parent ``CommonChargeStatement`` statuses."""
    if not touched_assessments:
        return
    touched_stmt_ids: set[int] = set()
    for assess in touched_assessments.values():
        assert assess.id is not None
        new_paid = compute_assessment_verified_paid(
            ledger_repo=ledger_repo,
            assessment_id=assess.id,
            base_amount_paid=assess.amount_paid,
            org_id=org_id,
        )
        due = quantize_money(assess.amount_due, decimals=2)
        bal = max(_ZERO, zero_if_dust(due - new_paid))
        ledger_repo.update_assessment_settlement(
            assess.public_uuid,
            amount_paid=new_paid,
            status=derive_settlement_status(due, new_paid, bal),
            organization_id=org_id,
        )
        touched_stmt_ids.add(assess.statement_id)

    stmt_by_id = {
        s.id: s
        for s in ledger_repo.list_statements_for_building(building_id, organization_id=org_id)
        if s.id is not None
    }
    for stmt_id in touched_stmt_ids:
        stmt = stmt_by_id.get(stmt_id)
        if stmt is None or stmt.status == "void":
            continue
        assessments = ledger_repo.list_assessments_for_statement(stmt_id, organization_id=org_id)
        if not assessments:
            continue
        if all(a.status == "paid" for a in assessments):
            next_status = "paid"
        elif any(a.amount_paid > _ZERO for a in assessments):
            next_status = "partially_paid"
        else:
            next_status = "issued"
        if stmt.status != next_status:
            ledger_repo.update_statement_status(stmt.public_uuid, next_status, organization_id=org_id)
