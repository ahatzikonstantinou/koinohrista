"""Assessment, ExpenseAllocation, credit, and Oil Move-In ReserveFund reconciliation.

Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from app.domain.building import ReserveFundEntryRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CreditSourceRecord,
    ExpenseAllocationRecord,
    FinancialRelationshipKey,
)
from app.engines._common import quantize_money
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)
from app.services._payment_auth import PaymentValidationError, PaymentView

_ZERO = Decimal("0.00")


def derive_settlement_status(amount_due: Decimal, effective_paid: Decimal, balance: Decimal) -> str:
    """Derive ``unpaid | partially_paid | paid`` from due, verified paid, and balance."""
    zero = Decimal("0")
    if amount_due == zero or balance <= zero:
        return "paid"
    if effective_paid > zero:
        return "partially_paid"
    return "unpaid"


def _compute_assessment_verified_allocs(
    *, ledger_repo: LedgerRepositoryPort, assessment_id: int, org_id: int, currency: str
) -> Decimal:
    verified_allocs = quantize_money(_ZERO, currency=currency)
    for alloc in ledger_repo.list_allocations_for_target(
        common_charge_assessment_id=assessment_id, organization_id=org_id,
    ):
        payment = ledger_repo.get_payment_by_id(alloc.payment_id, organization_id=org_id)
        if payment is None or payment.verification_status != "verified":
            continue
        if payment.base_currency != currency:
            raise PaymentValidationError("Payment and target currencies must match.")
        verified_allocs += quantize_money(alloc.allocated_amount, currency=currency)
    return quantize_money(verified_allocs, currency=currency)


def _compute_expense_allocation_verified_allocs(
    *, ledger_repo: LedgerRepositoryPort, expense_allocation_id: int, org_id: int, currency: str
) -> Decimal:
    verified_allocs = quantize_money(_ZERO, currency=currency)
    for pa in ledger_repo.list_allocations_for_target(
        expense_allocation_id=expense_allocation_id, organization_id=org_id,
    ):
        pmt = ledger_repo.get_payment_by_id(pa.payment_id, organization_id=org_id)
        if pmt is not None and pmt.verification_status == "verified":
            if pmt.base_currency != currency:
                raise PaymentValidationError("Payment and target currencies must match.")
            verified_allocs += quantize_money(pa.allocated_amount, currency=currency)
    return quantize_money(verified_allocs, currency=currency)


def compute_target_credit_applied(
    *,
    finance_repo: FinanceLedgerRepositoryPort,
    org_id: int,
    target_type: str,
    target_id: int,
    currency: str,
    ledger_repo: LedgerRepositoryPort | None = None,
) -> Decimal:
    """Return net credit applications (applications minus reversals) for one receivable target."""
    zero = quantize_money(_ZERO, currency=currency)
    sources = finance_repo.list_credit_sources(
        organization_id=org_id, currency=currency, include_restricted=True,
    )
    eligible_source_ids: set[int] = set()
    for src in sources:
        if src.id is None or src.reverses_source_id is not None:
            continue
        if ledger_repo is not None and src.payment_id is not None:
            pmt = ledger_repo.get_payment_by_id(src.payment_id, organization_id=org_id)
            if pmt is None or pmt.verification_status != "verified":
                continue
        eligible_source_ids.add(src.id)
    if not eligible_source_ids:
        return zero

    entries = finance_repo.list_credit_entries(
        organization_id=org_id, credit_source_ids=tuple(eligible_source_ids),
    )
    reversed_by_entry_id: dict[int, Decimal] = {}
    for entry in entries:
        if entry.entry_type == "reversal" and entry.reverses_entry_id is not None and entry.currency == currency:
            reversed_by_entry_id[entry.reverses_entry_id] = (
                reversed_by_entry_id.get(entry.reverses_entry_id, zero)
                + quantize_money(entry.amount, currency=currency)
            )
    total = zero
    for entry in entries:
        if (
            entry.entry_type != "application"
            or entry.currency != currency
            or entry.target is None
            or entry.target.target_type != target_type
            or entry.target.target_id != target_id
        ):
            continue
        rev = reversed_by_entry_id.get(entry.id, zero) if entry.id is not None else zero
        net = quantize_money(entry.amount, currency=currency) - rev
        if net > zero:
            total += net
    return quantize_money(total, currency=currency)


def compute_assessment_verified_paid(
    *,
    ledger_repo: LedgerRepositoryPort,
    assessment_id: int,
    base_amount_paid: Decimal,
    org_id: int,
    currency: str,
    finance_repo: FinanceLedgerRepositoryPort | None = None,
) -> Decimal:
    """Return effective verified paid amount across assessment column, payments, and credits."""
    verified_allocs = _compute_assessment_verified_allocs(
        ledger_repo=ledger_repo, assessment_id=assessment_id, org_id=org_id, currency=currency,
    )
    credit_applied = (
        compute_target_credit_applied(
            finance_repo=finance_repo,
            org_id=org_id,
            target_type="common_charge_assessment",
            target_id=assessment_id,
            currency=currency,
            ledger_repo=ledger_repo,
        )
        if finance_repo is not None
        else quantize_money(_ZERO, currency=currency)
    )
    return max(quantize_money(base_amount_paid, currency=currency), verified_allocs + credit_applied)


def _refresh_statement_statuses(
    *, ledger_repo: LedgerRepositoryPort, building_id: int, org_id: int, stmt_ids: Sequence[int]
) -> None:
    touched_ids = set(stmt_ids)
    if not touched_ids:
        return
    stmt_by_id = {
        s.id: s
        for s in ledger_repo.list_statements_for_building(building_id, organization_id=org_id)
        if s.id is not None
    }
    for stmt_id in touched_ids:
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
            next_status = "draft" if stmt.status == "draft" else "issued"
        if stmt.status != next_status:
            ledger_repo.update_statement_status(stmt.public_uuid, next_status, organization_id=org_id)


def reconcile_assessments_and_statements(
    *,
    ledger_repo: LedgerRepositoryPort,
    building_id: int,
    org_id: int,
    touched_assessments: dict[int, CommonChargeAssessmentRecord],
    finance_repo: FinanceLedgerRepositoryPort | None = None,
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
            currency=assess.currency,
            finance_repo=finance_repo,
        )
        due = quantize_money(assess.amount_due, currency=assess.currency)
        zero = quantize_money(_ZERO, currency=assess.currency)
        bal = max(zero, due - new_paid)
        ledger_repo.update_assessment_settlement(
            assess.public_uuid,
            amount_paid=new_paid,
            status=derive_settlement_status(due, new_paid, bal),
            organization_id=org_id,
        )
        touched_stmt_ids.add(assess.statement_id)
    _refresh_statement_statuses(
        ledger_repo=ledger_repo, building_id=building_id, org_id=org_id, stmt_ids=tuple(touched_stmt_ids),
    )


def reconcile_assessment_credits(
    *,
    ledger_repo: LedgerRepositoryPort,
    finance_repo: FinanceLedgerRepositoryPort,
    org_id: int,
    building_id: int,
    assessment: CommonChargeAssessmentRecord,
    credit_delta: Decimal,
) -> CommonChargeAssessmentRecord:
    """Update a ``CommonChargeAssessment`` and parent statement after a credit application/reversal."""
    assert assessment.id is not None
    currency = assessment.currency
    zero = quantize_money(_ZERO, currency=currency)
    verified_allocs = _compute_assessment_verified_allocs(
        ledger_repo=ledger_repo, assessment_id=assessment.id, org_id=org_id, currency=currency,
    )
    credit_applied = compute_target_credit_applied(
        finance_repo=finance_repo,
        org_id=org_id,
        target_type="common_charge_assessment",
        target_id=assessment.id,
        currency=currency,
        ledger_repo=ledger_repo,
    )
    delta_paid = max(
        zero,
        quantize_money(assessment.amount_paid, currency=currency)
        + quantize_money(credit_delta, currency=currency),
    )
    new_paid = max(delta_paid, verified_allocs + credit_applied)
    due = quantize_money(assessment.amount_due, currency=currency)
    bal = max(zero, due - new_paid)
    updated = ledger_repo.update_assessment_settlement(
        assessment.public_uuid,
        amount_paid=new_paid,
        status=derive_settlement_status(due, new_paid, bal),
        organization_id=org_id,
    )
    _refresh_statement_statuses(
        ledger_repo=ledger_repo, building_id=building_id, org_id=org_id, stmt_ids=(assessment.statement_id,),
    )
    return updated if updated is not None else assessment


def reconcile_expense_allocations(
    *,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    before_payment: PaymentView | None,
    after_payment: PaymentView | None,
    finance_repo: FinanceLedgerRepositoryPort | None = None,
) -> None:
    """Update settled ``ExpenseAllocation`` ``amount_paid`` and ``status`` after payment transitions."""
    ea_deltas: dict[int, Decimal] = {}
    for view, sign in ((before_payment, -1), (after_payment, 1)):
        if view is None or view.payment.verification_status != "verified":
            continue
        for line in view.allocations:
            ea_id = line.allocation.expense_allocation_id
            if ea_id is not None:
                ea_deltas[ea_id] = ea_deltas.get(ea_id, _ZERO) + sign * line.allocation.allocated_amount

    for ea_id, delta in ea_deltas.items():
        ea = ledger_repo.get_expense_allocation_by_id(ea_id, organization_id=org_id)
        if ea is None:
            continue
        zero = quantize_money(_ZERO, currency=ea.currency)
        verified_allocs = _compute_expense_allocation_verified_allocs(
            ledger_repo=ledger_repo, expense_allocation_id=ea_id, org_id=org_id, currency=ea.currency,
        )
        credit_applied = (
            compute_target_credit_applied(
                finance_repo=finance_repo,
                org_id=org_id,
                target_type="expense_allocation",
                target_id=ea_id,
                currency=ea.currency,
                ledger_repo=ledger_repo,
            )
            if finance_repo is not None
            else zero
        )
        delta_paid = max(zero, quantize_money(ea.amount_paid, currency=ea.currency) + delta)
        new_paid = max(delta_paid, verified_allocs + credit_applied)
        due = quantize_money(ea.amount_due, currency=ea.currency)
        bal = max(zero, due - new_paid)
        ledger_repo.update_expense_allocation_settlement(
            ea.public_uuid,
            amount_paid=new_paid,
            status=derive_settlement_status(due, new_paid, bal),
            organization_id=org_id,
        )


def reconcile_expense_allocation_credits(
    *,
    ledger_repo: LedgerRepositoryPort,
    finance_repo: FinanceLedgerRepositoryPort,
    org_id: int,
    allocation: ExpenseAllocationRecord,
    credit_delta: Decimal,
) -> ExpenseAllocationRecord:
    """Update a standalone ``ExpenseAllocation`` after a credit application/reversal."""
    assert allocation.id is not None
    currency = allocation.currency
    zero = quantize_money(_ZERO, currency=currency)
    verified_allocs = _compute_expense_allocation_verified_allocs(
        ledger_repo=ledger_repo, expense_allocation_id=allocation.id, org_id=org_id, currency=currency,
    )
    credit_applied = compute_target_credit_applied(
        finance_repo=finance_repo,
        org_id=org_id,
        target_type="expense_allocation",
        target_id=allocation.id,
        currency=currency,
        ledger_repo=ledger_repo,
    )
    delta_paid = max(
        zero,
        quantize_money(allocation.amount_paid, currency=currency)
        + quantize_money(credit_delta, currency=currency),
    )
    new_paid = max(delta_paid, verified_allocs + credit_applied)
    due = quantize_money(allocation.amount_due, currency=currency)
    bal = max(zero, due - new_paid)
    updated = ledger_repo.update_expense_allocation_settlement(
        allocation.public_uuid,
        amount_paid=new_paid,
        status=derive_settlement_status(due, new_paid, bal),
        organization_id=org_id,
    )
    return updated if updated is not None else allocation


def sync_payment_surplus_credit_source(
    *,
    finance_repo: FinanceLedgerRepositoryPort,
    org_id: int,
    user_id: int | None,
    payment_view: PaymentView,
    relationship: FinancialRelationshipKey,
    credit_amount: Decimal,
    source_type: str = "overpayment",
    idempotency_key: str | None = None,
    notes: str | None = None,
) -> CreditSourceRecord | None:
    """Create a ``CreditSourceRecord`` for a verified payment's unallocated surplus."""
    payment = payment_view.payment
    if payment.id is None or payment.verification_status != "verified":
        return None
    currency = payment.currency_original if payment.amount_original is not None else payment.base_currency
    surplus = quantize_money(credit_amount, currency=currency)
    zero = quantize_money(_ZERO, currency=currency)
    if surplus <= zero:
        return None
    if source_type not in {"overpayment", "prepayment"}:
        raise PaymentValidationError("Payment surplus source_type must be 'overpayment' or 'prepayment'.")
    if relationship.currency != currency:
        raise PaymentValidationError("Credit relationship currency must match payment currency.")

    existing = [
        src
        for src in finance_repo.list_credit_sources(
            organization_id=org_id, relationship=relationship, currency=currency, include_restricted=True,
        )
        if src.payment_id == payment.id and src.reverses_source_id is None
    ]
    if existing:
        if idempotency_key is not None:
            for src in existing:
                if src.idempotency_key == idempotency_key:
                    return src
        raise PaymentValidationError("A credit source already exists for this payment surplus.")

    paid_amount = quantize_money(
        payment.amount_original if payment.amount_original is not None else payment.amount_base,
        currency=currency,
    )
    allocated_total = quantize_money(
        sum((line.allocation.allocated_amount for line in payment_view.allocations), zero),
        currency=currency,
    )
    if allocated_total + surplus > paid_amount:
        raise PaymentValidationError("Surplus credit plus allocations exceed the payment amount.")

    return finance_repo.create_credit_source(
        CreditSourceRecord(
            organization_id=org_id,
            relationship=relationship,
            source_type=source_type,
            original_amount=surplus,
            currency=currency,
            effective_date=payment.payment_date,
            payment_id=payment.id,
            recorded_by_user_id=user_id,
            idempotency_key=idempotency_key,
            notes=notes or f"Surplus from payment {payment.public_uuid}",
        )
    )


def sync_oil_move_in_reserve_entries(
    *,
    ledger_repo: LedgerRepositoryPort,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    user_id: int | None,
    payment_view: PaymentView,
) -> None:
    """Create or remove ``ReserveFundEntry(contribution)`` rows for verified ``oil_move_in`` payments."""
    payment = payment_view.payment
    if payment.id is None:
        return

    existing = building_repo.list_reserve_fund_entries(
        organization_id=org_id,
        payment_id=payment.id,
        source_type="oil_move_in",
    )
    for entry in existing:
        building_repo.delete_reserve_fund_entry(entry.public_uuid, organization_id=org_id)

    if payment.verification_status != "verified":
        return

    for line in payment_view.allocations:
        alloc = line.allocation
        if alloc.target_type != "specific_bill" or alloc.expense_bill_id is None:
            continue
        bill = ledger_repo.get_expense_bill_by_id(alloc.expense_bill_id, organization_id=org_id)
        if bill is None or bill.origin_type != "oil_move_in":
            continue
        amt = quantize_money(alloc.allocated_amount, currency=payment.base_currency)
        if amt <= _ZERO:
            continue
        settlements = building_repo.list_oil_tank_settlements(
            organization_id=org_id,
            expense_bill_ids=[bill.id] if bill.id is not None else None,
        )
        settlement = next((s for s in settlements if s.status != "void"), None)
        building_repo.create_reserve_fund_entry(
            ReserveFundEntryRecord(
                organization_id=org_id,
                building_id=payment.building_id,
                apartment_id=payment.apartment_id,
                lease_id=bill.lease_id if bill.lease_id is not None else payment.lease_id,
                lease_payer_id=alloc.lease_payer_id or payment.lease_payer_id,
                oil_tank_settlement_id=settlement.id if settlement is not None else None,
                payment_id=payment.id,
                entry_date=payment.payment_date,
                entry_type="contribution",
                party_type="tenant",
                source_type="oil_move_in",
                currency=payment.base_currency,
                amount=amt,
                manual_override=False,
                description=f"Oil Move-In contribution ({bill.title})",
                created_by_user_id=user_id,
            )
        )
