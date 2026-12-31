"""Chronological FIFO allocation & overpayment carry-forward for imported common-charge payments."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models.ledger import CommonChargeAssessment, PaymentAllocation
from app.domain.ledger import CommonChargeAssessmentRecord, PaymentAllocationRecord, PaymentRecord
from app.repositories.interfaces import LedgerRepositoryPort

_ZERO = Decimal("0.0000")

PayerFifoKey = tuple[int, int, str, int | None, str]


@dataclass
class SurplusEntry:
    payment_id: int
    remaining: Decimal
    fallback_assessment: CommonChargeAssessmentRecord
    fallback_year: int
    fallback_month: int
    notes: str | None
    org_id: int


def make_payer_fifo_key(
    *,
    building_id: int,
    apartment_id: int,
    payer_responsibility: str,
    unit_owner_id: int | None,
    currency: str,
) -> PayerFifoKey:
    """Identify an apartment receivable, retaining individual owner shares."""
    return (building_id, apartment_id, payer_responsibility, unit_owner_id, currency)


def _refresh_statement_status(
    ledger_repo: LedgerRepositoryPort,
    *,
    stmt_id: int,
    stmt_uuid: str,
    org_id: int,
) -> None:
    assessments = ledger_repo.list_assessments_for_statement(stmt_id, organization_id=org_id)
    if not assessments:
        return
    statuses = [a.status for a in assessments]
    if all(s == "paid" for s in statuses):
        new_status = "paid"
    elif any(s != "unpaid" for s in statuses):
        new_status = "partially_paid"
    else:
        new_status = "issued"
    ledger_repo.update_statement_status(
        stmt_uuid,
        new_status,
        total_amount=sum((a.amount_due for a in assessments), _ZERO),
        organization_id=org_id,
    )


def apply_carry_forward_surplus(
    *,
    ledger_repo: LedgerRepositoryPort,
    building_id: int,
    year: int,
    month: int,
    org_id: int,
    created_assessments: list[CommonChargeAssessmentRecord],
    current_paid_by_id: dict[int, Decimal],
    surplus_queues: dict[PayerFifoKey, deque[SurplusEntry]],
    linked_allocs: list[PaymentAllocationRecord],
) -> None:
    """Apply earlier verified common-charge overpayments (FIFO) to the current period's assessments."""
    for assessment in created_assessments:
        assert assessment.id is not None
        open_bal = assessment.amount_due - current_paid_by_id.get(assessment.id, _ZERO)
        if open_bal <= _ZERO:
            continue
        key = make_payer_fifo_key(
            building_id=building_id,
            apartment_id=assessment.apartment_id,
            payer_responsibility=assessment.payer_responsibility,
            unit_owner_id=assessment.unit_owner_id,
            currency=assessment.currency,
        )
        queue = surplus_queues.get(key)
        while queue and open_bal > _ZERO:
            entry = queue.popleft()
            if entry.remaining <= _ZERO:
                continue
            apply_amt = min(entry.remaining, open_bal)
            created_alloc = ledger_repo.create_payment_allocation(
                PaymentAllocationRecord(
                    organization_id=org_id,
                    payment_id=entry.payment_id,
                    target_type="common_charge_assessment",
                    common_charge_assessment_id=assessment.id,
                    lease_payer_id=assessment.lease_payer_id,
                    unit_owner_id=assessment.unit_owner_id,
                    billing_year=year,
                    billing_month=month,
                    allocated_amount=apply_amt,
                    notes=entry.notes,
                )
            )
            linked_allocs.append(created_alloc)
            current_paid_by_id[assessment.id] = current_paid_by_id.get(assessment.id, _ZERO) + apply_amt
            open_bal -= apply_amt
            entry.remaining -= apply_amt
            if entry.remaining > _ZERO:
                queue.appendleft(entry)


def allocate_verified_payment_fifo(
    *,
    ledger_repo: LedgerRepositoryPort,
    building_id: int,
    year: int,
    month: int,
    org_id: int,
    pmt: PaymentRecord,
    alloc: PaymentAllocationRecord,
    current_assessment: CommonChargeAssessmentRecord,
    current_paid_by_id: dict[int, Decimal],
    surplus_queues: dict[PayerFifoKey, deque[SurplusEntry]],
    linked_allocs: list[PaymentAllocationRecord],
) -> None:
    """Allocate a verified common-charge payment chronologically (FIFO) across unpaid periods <= (year, month)."""
    assert pmt.id is not None and current_assessment.id is not None
    remaining = alloc.allocated_amount
    if remaining <= _ZERO:
        return

    payer_key = make_payer_fifo_key(
        building_id=building_id,
        apartment_id=current_assessment.apartment_id,
        payer_responsibility=current_assessment.payer_responsibility,
        unit_owner_id=current_assessment.unit_owner_id,
        currency=current_assessment.currency,
    )

    # 1. Settle earlier unpaid assessments (< (year, month)) in chronological order.
    earlier_stmts = sorted(
        (
            s
            for s in ledger_repo.list_statements_for_building(building_id, organization_id=org_id)
            if s.status != "void" and (s.year, s.month) < (year, month)
        ),
        key=lambda s: (s.year, s.month),
    )
    for stmt in earlier_stmts:
        if remaining <= _ZERO or stmt.id is None:
            break
        stmt_touched = False
        for earlier_a in ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id):
            if remaining <= _ZERO or earlier_a.id is None:
                break
            earlier_open = earlier_a.amount_due - earlier_a.amount_paid
            if earlier_open <= _ZERO:
                continue
            earlier_key = make_payer_fifo_key(
                building_id=building_id,
                apartment_id=earlier_a.apartment_id,
                payer_responsibility=earlier_a.payer_responsibility,
                unit_owner_id=earlier_a.unit_owner_id,
                currency=earlier_a.currency,
            )
            if earlier_key != payer_key:
                continue
            apply_amt = min(remaining, earlier_open)
            ledger_repo.create_payment_allocation(
                PaymentAllocationRecord(
                    organization_id=org_id,
                    payment_id=pmt.id,
                    target_type="common_charge_assessment",
                    common_charge_assessment_id=earlier_a.id,
                    lease_payer_id=earlier_a.lease_payer_id,
                    unit_owner_id=earlier_a.unit_owner_id,
                    billing_year=stmt.year,
                    billing_month=stmt.month,
                    allocated_amount=apply_amt,
                    notes=alloc.notes,
                )
            )
            new_paid = earlier_a.amount_paid + apply_amt
            new_status = "paid" if new_paid >= earlier_a.amount_due else "partially_paid"
            ledger_repo.update_assessment_settlement(
                earlier_a.public_uuid,
                amount_paid=new_paid,
                status=new_status,
                organization_id=org_id,
            )
            remaining -= apply_amt
            stmt_touched = True
        if stmt_touched:
            _refresh_statement_status(ledger_repo, stmt_id=stmt.id, stmt_uuid=stmt.public_uuid, org_id=org_id)

    # 2. Apply to the current period's assessment up to its remaining balance.
    if remaining > _ZERO:
        current_open = current_assessment.amount_due - current_paid_by_id.get(current_assessment.id, _ZERO)
        if current_open > _ZERO:
            apply_amt = min(remaining, current_open)
            created_alloc = ledger_repo.create_payment_allocation(
                PaymentAllocationRecord(
                    organization_id=org_id,
                    payment_id=pmt.id,
                    target_type="common_charge_assessment",
                    common_charge_assessment_id=current_assessment.id,
                    lease_payer_id=current_assessment.lease_payer_id,
                    unit_owner_id=current_assessment.unit_owner_id,
                    billing_year=year,
                    billing_month=month,
                    allocated_amount=apply_amt,
                    notes=alloc.notes,
                )
            )
            linked_allocs.append(created_alloc)
            current_paid_by_id[current_assessment.id] = (
                current_paid_by_id.get(current_assessment.id, _ZERO) + apply_amt
            )
            remaining -= apply_amt

    # 3. Queue any remaining overpayment for subsequent periods in this import.
    if remaining > _ZERO:
        surplus_queues.setdefault(payer_key, deque()).append(
            SurplusEntry(
                payment_id=pmt.id,
                remaining=remaining,
                fallback_assessment=current_assessment,
                fallback_year=year,
                fallback_month=month,
                notes=alloc.notes,
                org_id=org_id,
            )
        )


def flush_remaining_surplus(
    *,
    session: Session,
    ledger_repo: LedgerRepositoryPort,
    surplus_queues: dict[PayerFifoKey, deque[SurplusEntry]],
) -> None:
    """Attach any remaining overpayment after all periods to its origin assessment for lossless roundtrip."""
    for queue in surplus_queues.values():
        while queue:
            entry = queue.popleft()
            if entry.remaining <= _ZERO or entry.fallback_assessment.id is None:
                continue
            aid = entry.fallback_assessment.id
            existing_alloc = session.scalar(
                select(PaymentAllocation).where(
                    PaymentAllocation.organization_id == entry.org_id,
                    PaymentAllocation.payment_id == entry.payment_id,
                    PaymentAllocation.common_charge_assessment_id == aid,
                )
            )
            if existing_alloc is not None:
                session.execute(
                    update(PaymentAllocation)
                    .where(PaymentAllocation.id == existing_alloc.id)
                    .values(allocated_amount=existing_alloc.allocated_amount + entry.remaining)
                )
            else:
                ledger_repo.create_payment_allocation(
                    PaymentAllocationRecord(
                        organization_id=entry.org_id,
                        payment_id=entry.payment_id,
                        target_type="common_charge_assessment",
                        common_charge_assessment_id=aid,
                        lease_payer_id=entry.fallback_assessment.lease_payer_id,
                        unit_owner_id=entry.fallback_assessment.unit_owner_id,
                        billing_year=entry.fallback_year,
                        billing_month=entry.fallback_month,
                        allocated_amount=entry.remaining,
                        notes=entry.notes,
                    )
                )
            db_assessment = session.get(CommonChargeAssessment, aid)
            if db_assessment is not None:
                new_paid = db_assessment.amount_paid + entry.remaining
                new_status = "paid" if new_paid >= db_assessment.amount_due else "partially_paid"
                ledger_repo.update_assessment_settlement(
                    db_assessment.public_uuid,
                    amount_paid=new_paid,
                    status=new_status,
                    organization_id=entry.org_id,
                )
