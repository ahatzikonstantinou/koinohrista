"""Pure stateless split-ledger engine (consolidated period assessments, specific bills,
generalized tenant/owner splits, FX/verification guards, carryover & rent installment labels).

Zero framework, database, or repository dependencies.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Literal

from app.domain.building import LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines._common import (
    EngineValidationError,
    allocate_with_largest_remainder,
    currency_minor_units,
    money_calculation_context,
    quantize_money,
    to_decimal,
)
from app.engines._split_ledger_payers import (
    OPERATIONAL_OWNERSHIP_TYPES,
    VALID_OWNERSHIP_TYPES,
    VALID_SPLIT_TYPES,
    VALID_VERIFICATION_STATUSES,
    PayerLiabilityShare,
    PaymentCreditBreakdown,
    convert_currency_to_base,
    resolve_payment_credit,
    split_owner_liability,
    split_tenant_liability,
)
from app.engines.billing_cycle_engine import MonthlyActualStatementResult

VALID_ENTRY_DIRECTIONS: frozenset[str] = frozenset({"charge", "refund"})
_OIL_BILL_ORIGINS: frozenset[str] = frozenset({"oil_purchase", "oil_move_in", "oil_move_out"})

_RENT_INSTALLMENT_LABELS: dict[str, dict[str, str]] = {
    "el": {
        "full_settlement": "για εξόφληση ενοικίου",
        "first_installment": "ως 1η δόση έναντι ενοικίου",
        "final_settlement": "για τελική εξόφληση υπόλοιπου ενοικίου",
        "additional_installment": "ως επιπλέον δόση έναντι ενοικίου",
    },
    "en": {
        "full_settlement": "for full rent settlement",
        "first_installment": "as 1st installment towards rent",
        "final_settlement": "for final settlement of remaining rent",
        "additional_installment": "as additional installment towards rent",
    },
}


@dataclass(frozen=True, slots=True)
class PeriodAssessmentsResult:
    """Consolidated period common-charge assessments (1 per responsible payer, no per-bill FIFO)."""

    statement_id: int
    year: int
    month: int
    currency: str
    assessments: tuple[CommonChargeAssessmentRecord, ...]
    total_amount_due: Decimal
    total_tenant_due: Decimal
    total_owner_due: Decimal
    cost_breakdown_lines: tuple[ExpenseAllocationRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class ReconciledAssessmentLine:
    """Single assessment reconciled against verified payment allocations."""

    assessment: CommonChargeAssessmentRecord
    verified_paid: Decimal
    pending_review_amount: Decimal
    balance_due: Decimal


@dataclass(frozen=True, slots=True)
class AssessmentReconciliationResult:
    """Reconciled state of all assessments belonging to a statement."""

    lines: tuple[ReconciledAssessmentLine, ...]
    total_due: Decimal
    total_verified_paid: Decimal
    total_pending_review: Decimal
    total_balance_due: Decimal
    statement_status: Literal["issued", "partially_paid", "paid"]


@dataclass(frozen=True, slots=True)
class SpecificBillPayerSettlement:
    """Settlement breakdown for one responsible payer of a tracked specific_bill."""

    share: PayerLiabilityShare
    verified_paid: Decimal
    pending_review_amount: Decimal
    balance_due: Decimal
    status: Literal["unpaid", "partially_paid", "paid"]
    expense_allocation_id: int | None = None
    expense_allocation: ExpenseAllocationRecord | None = None
    entry_direction: Literal["charge", "refund"] = "charge"

    @property
    def signed_balance_due(self) -> Decimal:
        """Signed balance (+ for charge owed by payer, - for refund owed to payer)."""
        return -self.balance_due if self.entry_direction == "refund" else self.balance_due


@dataclass(frozen=True, slots=True)
class SpecificBillSettlementResult:
    """Full settlement state of a tracked specific_bill (include_in_monthly_sheet=False)."""

    bill: ExpenseBillRecord
    apartment_id: int
    total_amount_base: Decimal
    payer_settlements: tuple[SpecificBillPayerSettlement, ...]
    total_verified_paid: Decimal
    total_pending_review: Decimal
    total_balance_due: Decimal
    status: Literal["unpaid", "partially_paid", "paid"]
    provider_paid_date: date | None
    is_provider_paid: bool
    receipt_document_path: str | None
    entry_direction: Literal["charge", "refund"] = "charge"

    @property
    def signed_total_amount_base(self) -> Decimal:
        """Signed bill total (+ for charge, - for refund)."""
        return -self.total_amount_base if self.entry_direction == "refund" else self.total_amount_base

    @property
    def signed_balance_due(self) -> Decimal:
        """Signed open balance (+ owed by payer, - refund owed to payer)."""
        return -self.total_balance_due if self.entry_direction == "refund" else self.total_balance_due


@dataclass(frozen=True, slots=True)
class PeriodBalanceResult:
    """Common-charge balance and carryover with one minor unit of rounding tolerance."""

    previous_carryover: Decimal
    current_period_charges: Decimal
    total_due: Decimal
    verified_paid: Decimal
    pending_review_amount: Decimal
    raw_next_balance: Decimal
    next_carryover: Decimal
    counts_in_unpaid_kpi: bool


@dataclass(frozen=True, slots=True)
class RentInstallmentResult:
    """Rent installment classification & localized receipt wording (§2.2.3)."""

    code: Literal[
        "full_settlement",
        "first_installment",
        "final_settlement",
        "additional_installment",
    ]
    label: str
    monthly_rent: Decimal
    previous_verified_paid: Decimal
    current_payment: Decimal
    remaining_balance: Decimal
    is_fully_settled: bool


def _derive_payment_status(
    amount_due: Decimal,
    verified_paid: Decimal,
) -> tuple[Decimal, Literal["unpaid", "partially_paid", "paid"]]:
    balance = amount_due - verified_paid
    if amount_due == 0 or balance <= 0:
        return balance, "paid"
    if verified_paid > 0:
        return balance, "partially_paid"
    return balance, "unpaid"


def _validate_statement_for_assessments(
    statement_result: MonthlyActualStatementResult,
    *,
    currency: str,
    decimals: int,
    zero: Decimal,
) -> dict[tuple[int, str], list[ExpenseAllocationRecord] | None]:
    """Ensure statement bill lines exclude standalone bills & direct payments; collect frozen per-obligor rows."""
    stmt = statement_result.statement
    frozen_by_apt_resp: dict[tuple[int, str], list[ExpenseAllocationRecord] | None] = {}
    for bill_line in statement_result.bill_lines:
        bill = bill_line.bill
        if (
            bill.status == "void"
            or bill.collection_mode != "common_charges"
            or bill.track_settlement
            or bill.silo != "building"
            or bill.beneficiary_type != "building"
        ):
            raise EngineValidationError(
                f"Cannot build period assessments from non-common-charges bill '{bill.title}'"
            )
        recs = bill_line.expense_allocations
        for ea in recs:
            if ea.organization_id != stmt.organization_id:
                raise EngineValidationError(
                    f"Cost-breakdown ExpenseAllocation (id={ea.id}) belongs to another organization"
                )
            if ea.building_id is not None and ea.building_id != stmt.building_id:
                raise EngineValidationError(
                    f"Cost-breakdown ExpenseAllocation (id={ea.id}) belongs to another building"
                )
            if ea.collection_mode != "common_charges":
                raise EngineValidationError(
                    f"Cost-breakdown ExpenseAllocation (id={ea.id}) must have collection_mode='common_charges'"
                )
            if ea.beneficiary_type != "building" or ea.beneficiary_unit_owner_id is not None:
                raise EngineValidationError(
                    f"Cost-breakdown ExpenseAllocation (id={ea.id}) must target beneficiary_type='building'"
                )
            paid_q = quantize_money(to_decimal(ea.amount_paid, field_name="amount_paid"), decimals=decimals)
            if paid_q != zero or ea.status != "unpaid":
                raise EngineValidationError(
                    f"Cost-breakdown ExpenseAllocation (id={ea.id}) cannot carry direct payment allocations"
                )
            if ea.currency.strip().upper() != currency:
                raise EngineValidationError(
                    f"Cost-breakdown ExpenseAllocation (id={ea.id}) currency {ea.currency!r} does not match {currency!r}"
                )

        if not recs:
            for apt_line in bill_line.allocation.lines:
                if apt_line.tenant_charge > zero:
                    frozen_by_apt_resp[(apt_line.apartment_id, "tenant")] = None
                if apt_line.owner_charge > zero:
                    frozen_by_apt_resp[(apt_line.apartment_id, "owner")] = None
            continue

        for ea in recs:
            key = (ea.apartment_id, ea.payer_responsibility)
            has_obligor = (
                ea.lease_payer_id is not None
                if ea.payer_responsibility == "tenant"
                else ea.unit_owner_id is not None
            )
            if not has_obligor:
                frozen_by_apt_resp[key] = None
            elif key not in frozen_by_apt_resp:
                frozen_by_apt_resp[key] = [ea]
            elif frozen_by_apt_resp[key] is not None:
                frozen_by_apt_resp[key].append(ea)
    return frozen_by_apt_resp


def _build_cost_breakdown_lines(
    statement_result: MonthlyActualStatementResult,
    assessments: Sequence[CommonChargeAssessmentRecord],
    *,
    currency: str,
    decimals: int,
    zero: Decimal,
) -> tuple[ExpenseAllocationRecord, ...]:
    """Build non-receivable ``common_charges`` cost-breakdown lines linked to consolidated assessments."""
    stmt = statement_result.statement
    by_obligor: dict[tuple[int, str, int | None, int | None], CommonChargeAssessmentRecord] = {}
    by_apt_resp: dict[tuple[int, str], list[CommonChargeAssessmentRecord]] = {}
    for assess in assessments:
        key = (
            assess.apartment_id,
            assess.payer_responsibility,
            assess.lease_payer_id,
            assess.unit_owner_id,
        )
        by_obligor[key] = assess
        by_apt_resp.setdefault((assess.apartment_id, assess.payer_responsibility), []).append(assess)

    breakdown: list[ExpenseAllocationRecord] = []
    for bill_line in statement_result.bill_lines:
        bill = bill_line.bill
        if bill_line.expense_allocations:
            for ea in bill_line.expense_allocations:
                match_assess = by_obligor.get(
                    (ea.apartment_id, ea.payer_responsibility, ea.lease_payer_id, ea.unit_owner_id)
                )
                assess_id = (
                    match_assess.id
                    if match_assess is not None and match_assess.id is not None
                    else ea.common_charge_assessment_id
                )
                breakdown.append(
                    replace(
                        ea,
                        building_id=stmt.building_id,
                        collection_mode="common_charges",
                        beneficiary_type="building",
                        beneficiary_unit_owner_id=None,
                        amount_paid=zero,
                        status="unpaid",
                        common_charge_assessment_id=assess_id,
                    )
                )
            continue

        if bill.id is None:
            continue
        bill_total = quantize_money(to_decimal(bill.amount_base, field_name="amount_base"), decimals=decimals)
        for apt_line in bill_line.allocation.lines:
            t_q = quantize_money(to_decimal(apt_line.tenant_charge, field_name="tenant_charge"), decimals=decimals)
            o_q = quantize_money(to_decimal(apt_line.owner_charge, field_name="owner_charge"), decimals=decimals)
            both_sides = t_q > zero and o_q > zero
            for resp, amt in (("tenant", t_q), ("owner", o_q)):
                if amt <= zero:
                    continue
                if both_sides and bill_total > zero:
                    pct = quantize_money((amt / bill_total) * Decimal("100"), decimals=4)
                else:
                    pct = quantize_money(
                        to_decimal(apt_line.effective_share_pct, field_name="effective_share_pct"),
                        decimals=4,
                    )
                pct = max(Decimal("0.0000"), min(Decimal("100.0000"), pct))
                apt_assessments = by_apt_resp.get((apt_line.apartment_id, resp), [])
                single = apt_assessments[0] if len(apt_assessments) == 1 else None
                breakdown.append(
                    ExpenseAllocationRecord(
                        organization_id=stmt.organization_id,
                        building_id=stmt.building_id,
                        expense_bill_id=bill.id,
                        apartment_id=apt_line.apartment_id,
                        lease_id=single.lease_id if single is not None and resp == "tenant" else None,
                        lease_payer_id=single.lease_payer_id if single is not None and resp == "tenant" else None,
                        unit_owner_id=single.unit_owner_id if single is not None and resp == "owner" else None,
                        payer_responsibility=resp,
                        share_pct=pct,
                        currency=currency,
                        amount_due=amt,
                        amount_paid=zero,
                        status="unpaid",
                        due_date=stmt.due_date,
                        collection_mode="common_charges",
                        beneficiary_type="building",
                        beneficiary_unit_owner_id=None,
                        common_charge_assessment_id=single.id if single is not None else None,
                    )
                )
    return tuple(breakdown)


def build_period_assessments(
    statement_result: MonthlyActualStatementResult,
    unit_owners: Sequence[UnitOwnerRecord],
    lease_payers: Sequence[LeasePayerRecord],
    *,
    statement_id: int | None = None,
    on_date: date | None = None,
) -> PeriodAssessmentsResult:
    """Create consolidated period ``CommonChargeAssessmentRecord`` rows (no per-bill FIFO).

    Produces at most one assessment per responsible payer per apartment for the period:
    - Rejects standalone/ownership/void bills and any cost-breakdown rows carrying direct payments.
    - When all contributing bills for an apartment's responsibility carry frozen per-obligor
      ``expense_allocations``, aggregates those exact obligor shares into one assessment.
    - Otherwise splits ``total_tenant_charge`` across active ``LeasePayerRecord`` rows and
      ``total_owner_charge`` across active operational ``UnitOwnerRecord`` rows
      (``full_ownership`` + ``usufruct``, excluding ``bare_ownership``).
    - Emits non-receivable ``cost_breakdown_lines`` (``collection_mode='common_charges'``,
      ``amount_paid=0``, ``status='unpaid'``) for bills that have an ``id``.
    """
    stmt = statement_result.statement
    resolved_statement_id = statement_id if statement_id is not None else stmt.id
    if resolved_statement_id is None:
        raise EngineValidationError(
            "statement_id must be provided (either on statement or as argument)"
        )

    currency = stmt.currency.strip().upper()
    decimals = currency_minor_units(currency)
    zero = quantize_money(0, decimals=decimals)
    frozen_by_apt_resp = _validate_statement_for_assessments(
        statement_result, currency=currency, decimals=decimals, zero=zero
    )

    effective_on_date = on_date if on_date is not None else date(stmt.year, stmt.month, 1)
    assessments: list[CommonChargeAssessmentRecord] = []
    seen_targets: set[tuple[int, str, int | None, int | None]] = set()
    total_tenant = zero
    total_owner = zero

    def _append_unique(record: CommonChargeAssessmentRecord) -> None:
        key = (
            record.apartment_id,
            record.payer_responsibility,
            record.lease_payer_id,
            record.unit_owner_id,
        )
        if key in seen_targets:
            raise EngineValidationError(
                f"Duplicate assessment target for apartment {record.apartment_id} ({record.payer_responsibility})"
            )
        seen_targets.add(key)
        assessments.append(record)

    for apt_stmt in statement_result.apartment_statements:
        tenant_due_q = quantize_money(apt_stmt.total_tenant_charge, decimals=decimals)
        if tenant_due_q > zero:
            frozen_tenant = frozen_by_apt_resp.get((apt_stmt.apartment_id, "tenant"))
            if frozen_tenant:
                frozen_sum = sum(
                    (quantize_money(ea.amount_due, decimals=decimals) for ea in frozen_tenant),
                    zero,
                )
            else:
                frozen_sum = None
            if frozen_tenant and frozen_sum == tenant_due_q:
                grouped_tenant: dict[tuple[int | None, int | None], Decimal] = {}
                for ea in frozen_tenant:
                    amt = quantize_money(ea.amount_due, decimals=decimals)
                    if amt <= zero:
                        continue
                    gkey = (ea.lease_id, ea.lease_payer_id)
                    grouped_tenant[gkey] = grouped_tenant.get(gkey, zero) + amt
                for (lease_id, lease_payer_id), amt in grouped_tenant.items():
                    _append_unique(
                        CommonChargeAssessmentRecord(
                            organization_id=stmt.organization_id,
                            statement_id=resolved_statement_id,
                            apartment_id=apt_stmt.apartment_id,
                            amount_due=amt,
                            lease_id=lease_id,
                            lease_payer_id=lease_payer_id,
                            unit_owner_id=None,
                            payer_responsibility="tenant",
                            currency=currency,
                            amount_paid=zero,
                            status="unpaid",
                            due_date=stmt.due_date,
                        )
                    )
                    total_tenant += amt
            else:
                active_lease = apt_stmt.occupancy.active_lease
                if active_lease is None:
                    raise EngineValidationError(
                        f"Apartment {apt_stmt.apartment_id} has tenant charge "
                        f"{apt_stmt.total_tenant_charge} but no active lease"
                    )
                tenant_shares = split_tenant_liability(
                    apt_stmt.total_tenant_charge,
                    active_lease,
                    lease_payers,
                    charge_category="common_charges",
                    currency=currency,
                    base_due_date=stmt.due_date,
                    on_date=effective_on_date,
                )
                for share in tenant_shares:
                    if share.amount_due <= zero:
                        continue
                    _append_unique(
                        CommonChargeAssessmentRecord(
                            organization_id=stmt.organization_id,
                            statement_id=resolved_statement_id,
                            apartment_id=apt_stmt.apartment_id,
                            amount_due=share.amount_due,
                            lease_id=share.lease_id,
                            lease_payer_id=share.lease_payer_id,
                            unit_owner_id=None,
                            payer_responsibility="tenant",
                            currency=currency,
                            amount_paid=zero,
                            status="unpaid",
                            due_date=share.due_date,
                        )
                    )
                    total_tenant += share.amount_due

        owner_due_q = quantize_money(apt_stmt.total_owner_charge, decimals=decimals)
        if owner_due_q > zero:
            frozen_owner = frozen_by_apt_resp.get((apt_stmt.apartment_id, "owner"))
            if frozen_owner:
                frozen_sum = sum(
                    (quantize_money(ea.amount_due, decimals=decimals) for ea in frozen_owner),
                    zero,
                )
            else:
                frozen_sum = None
            if frozen_owner and frozen_sum == owner_due_q:
                grouped_owner: dict[int | None, Decimal] = {}
                for ea in frozen_owner:
                    amt = quantize_money(ea.amount_due, decimals=decimals)
                    if amt <= zero:
                        continue
                    grouped_owner[ea.unit_owner_id] = grouped_owner.get(ea.unit_owner_id, zero) + amt
                for unit_owner_id, amt in grouped_owner.items():
                    _append_unique(
                        CommonChargeAssessmentRecord(
                            organization_id=stmt.organization_id,
                            statement_id=resolved_statement_id,
                            apartment_id=apt_stmt.apartment_id,
                            amount_due=amt,
                            lease_id=None,
                            lease_payer_id=None,
                            unit_owner_id=unit_owner_id,
                            payer_responsibility="owner",
                            currency=currency,
                            amount_paid=zero,
                            status="unpaid",
                            due_date=stmt.due_date,
                        )
                    )
                    total_owner += amt
            else:
                owner_shares = split_owner_liability(
                    apt_stmt.total_owner_charge,
                    unit_owners,
                    apt_stmt.apartment_id,
                    effective_on_date,
                    currency=currency,
                    base_due_date=stmt.due_date,
                )
                for share in owner_shares:
                    if share.amount_due <= zero:
                        continue
                    _append_unique(
                        CommonChargeAssessmentRecord(
                            organization_id=stmt.organization_id,
                            statement_id=resolved_statement_id,
                            apartment_id=apt_stmt.apartment_id,
                            amount_due=share.amount_due,
                            lease_id=None,
                            lease_payer_id=None,
                            unit_owner_id=share.unit_owner_id,
                            payer_responsibility="owner",
                            currency=currency,
                            amount_paid=zero,
                            status="unpaid",
                            due_date=share.due_date,
                        )
                    )
                    total_owner += share.amount_due

    cost_breakdown_lines = _build_cost_breakdown_lines(
        statement_result, assessments, currency=currency, decimals=decimals, zero=zero
    )
    return PeriodAssessmentsResult(
        statement_id=resolved_statement_id,
        year=stmt.year,
        month=stmt.month,
        currency=currency,
        assessments=tuple(assessments),
        total_amount_due=total_tenant + total_owner,
        total_tenant_due=total_tenant,
        total_owner_due=total_owner,
        cost_breakdown_lines=cost_breakdown_lines,
    )


def reconcile_assessments(
    assessments: Sequence[CommonChargeAssessmentRecord],
    payments: Sequence[PaymentRecord],
    allocations: Sequence[PaymentAllocationRecord],
) -> AssessmentReconciliationResult:
    """Reconcile single-currency assessments against payment allocations.

    Only allocations linked to ``PaymentRecord`` rows with ``verification_status == "verified"``
    reduce ``amount_due``. ``pending_review`` allocations are reported separately; ``rejected``
    payments are ignored.
    """
    currency = assessments[0].currency.strip().upper() if assessments else "EUR"
    if any(assessment.currency.strip().upper() != currency for assessment in assessments):
        raise EngineValidationError("Cannot reconcile assessments across currencies")
    decimals = currency_minor_units(currency)
    zero = quantize_money(0, decimals=decimals)
    assessment_ids = {assessment.id for assessment in assessments if assessment.id is not None}
    credits_by_payment_id: dict[int, PaymentCreditBreakdown] = {}
    for payment in payments:
        credit = resolve_payment_credit(payment)
        if payment.id is not None:
            credits_by_payment_id[payment.id] = credit

    verified_by_assessment: dict[int, Decimal] = {}
    pending_by_assessment: dict[int, Decimal] = {}

    for alloc in allocations:
        if alloc.target_type != "common_charge_assessment":
            continue
        if alloc.expense_allocation_id is not None or alloc.expense_bill_id is not None:
            raise EngineValidationError(
                "common_charge_assessment payment allocation cannot also target an expense_bill or expense_allocation"
            )
        aid = alloc.common_charge_assessment_id
        if aid is None or aid not in assessment_ids:
            continue
        credit = credits_by_payment_id.get(alloc.payment_id)
        if credit is None or credit.verification_status == "rejected":
            continue
        if credit.base_currency.strip().upper() != currency:
            raise EngineValidationError("Payment base currency must match assessment currency")
        alloc_amt = quantize_money(alloc.allocated_amount, decimals=decimals)
        if alloc_amt < zero:
            raise EngineValidationError("Allocation allocated_amount must not be negative")
        if credit.is_verified:
            verified_by_assessment[aid] = verified_by_assessment.get(aid, zero) + alloc_amt
        elif credit.verification_status == "pending_review":
            pending_by_assessment[aid] = pending_by_assessment.get(aid, zero) + alloc_amt

    lines: list[ReconciledAssessmentLine] = []
    total_due = zero
    total_verified = zero
    total_pending = zero
    total_balance = zero

    for assessment in assessments:
        due = quantize_money(assessment.amount_due, decimals=decimals)
        paid = verified_by_assessment.get(assessment.id, zero) if assessment.id is not None else zero
        pending = pending_by_assessment.get(assessment.id, zero) if assessment.id is not None else zero
        balance, status = _derive_payment_status(due, paid)
        updated = replace(assessment, amount_due=due, amount_paid=paid, status=status)
        lines.append(
            ReconciledAssessmentLine(
                assessment=updated,
                verified_paid=paid,
                pending_review_amount=pending,
                balance_due=balance,
            )
        )
        total_due += due
        total_verified += paid
        total_pending += pending
        total_balance += max(balance, zero)

    if lines and all(line.assessment.status == "paid" for line in lines):
        stmt_status: Literal["issued", "partially_paid", "paid"] = "paid"
    elif total_verified > zero:
        stmt_status = "partially_paid"
    else:
        stmt_status = "issued"

    return AssessmentReconciliationResult(
        lines=tuple(lines),
        total_due=total_due,
        total_verified_paid=total_verified,
        total_pending_review=total_pending,
        total_balance_due=total_balance,
        statement_status=stmt_status,
    )


def _validate_specific_bill(
    bill: ExpenseBillRecord, apartment_id: int | None
) -> tuple[int, Decimal, Literal["charge", "refund"]]:
    if bill.include_in_monthly_sheet or not bill.track_settlement:
        raise EngineValidationError(
            f"Bill '{bill.title}' is not a tracked specific_bill "
            "(requires include_in_monthly_sheet=False and track_settlement=True)"
        )
    if bill.entry_direction not in VALID_ENTRY_DIRECTIONS:
        raise EngineValidationError(
            f"Unsupported entry_direction {bill.entry_direction!r} on bill '{bill.title}'; "
            f"expected one of {sorted(VALID_ENTRY_DIRECTIONS)}"
        )
    direction: Literal["charge", "refund"] = "refund" if bill.entry_direction == "refund" else "charge"
    resolved_apt_id = bill.apartment_id if bill.apartment_id is not None else apartment_id
    if resolved_apt_id is None:
        raise EngineValidationError(
            f"Specific bill '{bill.title}' requires an apartment_id"
        )
    raw_base = to_decimal(bill.amount_base, field_name="amount_base")
    if raw_base < 0:
        raise EngineValidationError(f"Specific bill '{bill.title}' has negative amount_base")
    if raw_base == 0 and bill.amount_original is not None:
        total_base = convert_currency_to_base(
            bill.amount_original, bill.exchange_rate_to_base, base_currency=bill.base_currency,
        )
    else:
        total_base = quantize_money(raw_base, currency=bill.base_currency)
    return resolved_apt_id, total_base, direction


def build_specific_bill_liabilities(
    bill: ExpenseBillRecord,
    *,
    unit_owners: Sequence[UnitOwnerRecord] = (),
    lease: LeaseRecord | None = None,
    lease_payers: Sequence[LeasePayerRecord] = (),
    apartment_id: int | None = None,
    on_date: date | None = None,
    owner_share_pct: Decimal | int | str = Decimal("50"),
    fallback_closed_to_owner: bool = False,
    charge_category: str | None = None,
) -> tuple[PayerLiabilityShare, ...]:
    """Compute per-payer liability shares for a tracked ``specific_bill`` (charge or refund).

    Supports owner-only bills (no ``lease_id``, split across active ``full_ownership`` +
    ``usufruct`` excluding ``bare_ownership``), tenant bills, and shared bills.
    Oil-originated bills default to ``charge_category="oil"`` so oil roommates match consistently.
    """
    resolved_apt_id, total_base, _ = _validate_specific_bill(bill, apartment_id)
    if bill.lease_id is not None and lease is not None and lease.id != bill.lease_id:
        raise EngineValidationError(
            f"Specific bill '{bill.title}' is pinned to lease {bill.lease_id}, got lease {lease.id}"
        )
    effective_on_date = (
        on_date
        if on_date is not None
        else (bill.bill_date or date(bill.billing_year, bill.billing_month, 1))
    )
    resolved_category = (
        charge_category
        if charge_category is not None
        else ("oil" if bill.origin_type in _OIL_BILL_ORIGINS else "specific_bill")
    )

    resp = bill.payer_responsibility
    if resp == "owner":
        return split_owner_liability(
            total_base,
            unit_owners,
            resolved_apt_id,
            effective_on_date,
            currency=bill.base_currency,
            base_due_date=bill.due_date,
        )

    if resp == "tenant":
        if lease is None:
            if fallback_closed_to_owner:
                return split_owner_liability(
                    total_base,
                    unit_owners,
                    resolved_apt_id,
                    effective_on_date,
                    currency=bill.base_currency,
                    base_due_date=bill.due_date,
                )
            raise EngineValidationError(
                f"Tenant specific_bill '{bill.title}' for apartment {resolved_apt_id} requires an active lease"
            )
        return split_tenant_liability(
            total_base,
            lease,
            lease_payers,
            charge_category=resolved_category,
            currency=bill.base_currency,
            base_due_date=bill.due_date,
            on_date=effective_on_date,
        )

    if resp == "shared":
        owner_pct = to_decimal(owner_share_pct, field_name="owner_share_pct")
        if owner_pct < 0 or owner_pct > Decimal("100"):
            raise EngineValidationError("owner_share_pct must be between 0 and 100")
        if lease is None:
            return split_owner_liability(
                total_base,
                unit_owners,
                resolved_apt_id,
                effective_on_date,
                currency=bill.base_currency,
                base_due_date=bill.due_date,
            )
        with money_calculation_context():
            owner_amt, tenant_amt = allocate_with_largest_remainder(
                total_base, [owner_pct, Decimal(100) - owner_pct],
                decimals=currency_minor_units(bill.base_currency),
            )
        shares: list[PayerLiabilityShare] = []
        if owner_amt > 0:
            shares.extend(
                split_owner_liability(
                    owner_amt,
                    unit_owners,
                    resolved_apt_id,
                    effective_on_date,
                    currency=bill.base_currency,
                    base_due_date=bill.due_date,
                )
            )
        if tenant_amt > 0:
            shares.extend(
                split_tenant_liability(
                    tenant_amt,
                    lease,
                    lease_payers,
                    charge_category=resolved_category,
                    currency=bill.base_currency,
                    base_due_date=bill.due_date,
                    on_date=effective_on_date,
                )
            )
        return tuple(shares)

    raise EngineValidationError(f"Unsupported payer_responsibility {resp!r} on bill '{bill.title}'")


def build_expense_allocations(
    bill: ExpenseBillRecord,
    *,
    expense_bill_id: int | None = None,
    unit_owners: Sequence[UnitOwnerRecord] = (),
    lease: LeaseRecord | None = None,
    lease_payers: Sequence[LeasePayerRecord] = (),
    apartment_id: int | None = None,
    on_date: date | None = None,
    owner_share_pct: Decimal | int | str = Decimal("50"),
    fallback_closed_to_owner: bool = False,
    charge_category: str | None = None,
) -> tuple[ExpenseAllocationRecord, ...]:
    """Build persisted ``ExpenseAllocationRecord`` splits for a tracked ``specific_bill``."""
    resolved_bill_id = expense_bill_id if expense_bill_id is not None else bill.id
    if resolved_bill_id is None:
        raise EngineValidationError(
            "expense_bill_id must be provided (either on bill or as argument)"
        )
    resolved_apt_id, _, _ = _validate_specific_bill(bill, apartment_id)
    currency = bill.base_currency.strip().upper()
    decimals = currency_minor_units(currency)
    zero = quantize_money(0, decimals=decimals)
    shares = build_specific_bill_liabilities(
        bill,
        unit_owners=unit_owners,
        lease=lease,
        lease_payers=lease_payers,
        apartment_id=resolved_apt_id,
        on_date=on_date,
        owner_share_pct=owner_share_pct,
        fallback_closed_to_owner=fallback_closed_to_owner,
        charge_category=charge_category,
    )
    return tuple(
        ExpenseAllocationRecord(
            organization_id=bill.organization_id,
            building_id=bill.building_id,
            expense_bill_id=resolved_bill_id,
            apartment_id=resolved_apt_id,
            lease_id=share.lease_id,
            lease_payer_id=share.lease_payer_id,
            unit_owner_id=share.unit_owner_id,
            payer_responsibility=share.payer_responsibility,
            payer_name=share.payer_name,
            share_pct=quantize_money(share.share_pct, decimals=4),
            currency=currency,
            amount_due=share.amount_due,
            amount_paid=zero,
            status="paid" if share.amount_due == zero else "unpaid",
            due_date=share.due_date,
        )
        for share in shares
    )


def _share_from_expense_allocation(
    alloc: ExpenseAllocationRecord,
    *,
    bill: ExpenseBillRecord,
    apartment_id: int,
    currency: str,
    decimals: int,
) -> PayerLiabilityShare:
    if alloc.collection_mode != "standalone":
        raise EngineValidationError(
            f"ExpenseAllocation (id={alloc.id}) has collection_mode={alloc.collection_mode!r}; "
            "common_charges cost-breakdown lines cannot be settled directly"
        )
    if bill.id is not None and alloc.expense_bill_id != bill.id:
        raise EngineValidationError(
            f"ExpenseAllocation (id={alloc.id}) belongs to bill {alloc.expense_bill_id}, expected {bill.id}"
        )
    if alloc.apartment_id != apartment_id:
        raise EngineValidationError(
            f"ExpenseAllocation (id={alloc.id}) belongs to apartment {alloc.apartment_id}, expected {apartment_id}"
        )
    if bill.lease_id is not None and alloc.lease_id is not None and alloc.lease_id != bill.lease_id:
        raise EngineValidationError(
            f"ExpenseAllocation (id={alloc.id}) belongs to lease {alloc.lease_id}, expected {bill.lease_id}"
        )
    if alloc.currency.strip().upper() != currency:
        raise EngineValidationError(
            f"ExpenseAllocation currency {alloc.currency!r} must match bill currency {currency!r}"
        )
    if alloc.payer_responsibility not in ("tenant", "owner"):
        raise EngineValidationError(
            f"Unsupported payer_responsibility {alloc.payer_responsibility!r} on ExpenseAllocation"
        )
    if alloc.lease_payer_id is not None and alloc.unit_owner_id is not None:
        raise EngineValidationError("ExpenseAllocation cannot target both lease_payer_id and unit_owner_id")
    due_raw = to_decimal(alloc.amount_due, field_name="amount_due")
    if due_raw < 0:
        raise EngineValidationError(f"ExpenseAllocation amount_due must not be negative, got {due_raw}")
    due_q = quantize_money(due_raw, decimals=decimals)
    pct_q = quantize_money(to_decimal(alloc.share_pct, field_name="share_pct"), decimals=2)
    resp: Literal["tenant", "owner"] = "owner" if alloc.payer_responsibility == "owner" else "tenant"
    return PayerLiabilityShare(
        payer_responsibility=resp,
        apartment_id=alloc.apartment_id,
        payer_name=alloc.payer_name,
        amount_due=due_q,
        share_pct=pct_q,
        currency=currency,
        lease_id=alloc.lease_id,
        lease_payer_id=alloc.lease_payer_id,
        unit_owner_id=alloc.unit_owner_id,
        ownership_type=None,
        due_date=alloc.due_date,
        grace_days=0,
    )


def _allocation_matches_share(
    alloc: PaymentAllocationRecord,
    share: PayerLiabilityShare,
    total_shares: int,
    *,
    expense_allocation_id: int | None = None,
) -> bool:
    if alloc.expense_allocation_id is not None:
        return expense_allocation_id is not None and alloc.expense_allocation_id == expense_allocation_id
    if share.payer_responsibility == "owner":
        if alloc.unit_owner_id is not None:
            return alloc.unit_owner_id == share.unit_owner_id
        return total_shares == 1 and alloc.lease_payer_id is None
    if alloc.lease_payer_id is not None:
        return alloc.lease_payer_id == share.lease_payer_id
    if share.lease_payer_id is None and alloc.unit_owner_id is None:
        return True
    return total_shares == 1 and alloc.unit_owner_id is None


def settle_specific_bill(
    bill: ExpenseBillRecord,
    *,
    unit_owners: Sequence[UnitOwnerRecord] = (),
    lease: LeaseRecord | None = None,
    lease_payers: Sequence[LeasePayerRecord] = (),
    expense_allocations: Sequence[ExpenseAllocationRecord] | None = None,
    payments: Sequence[PaymentRecord] = (),
    allocations: Sequence[PaymentAllocationRecord] = (),
    apartment_id: int | None = None,
    on_date: date | None = None,
    owner_share_pct: Decimal | int | str = Decimal("50"),
    fallback_closed_to_owner: bool = False,
    charge_category: str | None = None,
) -> SpecificBillSettlementResult:
    """Reconcile a tracked ``specific_bill`` per responsible payer, preserving provider metadata.

    When stored ``expense_allocations`` are supplied, reconciliation uses those persisted
    per-payer shares (matching ``PaymentAllocationRecord.expense_allocation_id`` first) instead
    of recomputing shares from current lease/owner rosters. Supports both ``charge`` and
    ``refund`` ``entry_direction`` values.
    """
    resolved_apt_id, total_base, direction = _validate_specific_bill(bill, apartment_id)
    currency = bill.base_currency.strip().upper()
    decimals = currency_minor_units(currency)
    zero = quantize_money(0, decimals=decimals)

    share_pairs: list[tuple[PayerLiabilityShare, ExpenseAllocationRecord | None]]
    if expense_allocations:
        share_pairs = [
            (
                _share_from_expense_allocation(
                    ea,
                    bill=bill,
                    apartment_id=resolved_apt_id,
                    currency=currency,
                    decimals=decimals,
                ),
                ea,
            )
            for ea in expense_allocations
        ]
    else:
        computed_shares = build_specific_bill_liabilities(
            bill,
            unit_owners=unit_owners,
            lease=lease,
            lease_payers=lease_payers,
            apartment_id=resolved_apt_id,
            on_date=on_date,
            owner_share_pct=owner_share_pct,
            fallback_closed_to_owner=fallback_closed_to_owner,
            charge_category=charge_category,
        )
        share_pairs = [(share, None) for share in computed_shares]

    credits_by_payment_id: dict[int, PaymentCreditBreakdown] = {}
    for payment in payments:
        credit = resolve_payment_credit(payment)
        if payment.id is not None:
            credits_by_payment_id[payment.id] = credit

    relevant_allocs = [
        a
        for a in allocations
        if a.target_type == "specific_bill"
        and (bill.id is None or a.expense_bill_id == bill.id)
    ]

    payer_settlements: list[SpecificBillPayerSettlement] = []
    total_verified = zero
    total_pending = zero
    total_balance = zero

    for share, stored_ea in share_pairs:
        verified = zero
        pending = zero
        ea_id = stored_ea.id if stored_ea is not None else None
        for alloc in relevant_allocs:
            if not _allocation_matches_share(
                alloc, share, len(share_pairs), expense_allocation_id=ea_id
            ):
                continue
            credit = credits_by_payment_id.get(alloc.payment_id)
            if credit is None or credit.verification_status == "rejected":
                continue
            if credit.base_currency.strip().upper() != currency:
                raise EngineValidationError("Payment base currency must match specific bill currency")
            amt = quantize_money(alloc.allocated_amount, decimals=decimals)
            if credit.is_verified:
                verified += amt
            elif credit.verification_status == "pending_review":
                pending += amt

        # Refund bills are settled via reserve-fund payout / offset rather than incoming
        # tenant Payment rows; when no PaymentAllocation rows target the refund, preserve
        # the settled amount stored on the ExpenseAllocationRecord.
        if direction == "refund" and stored_ea is not None and not relevant_allocs:
            stored_paid = quantize_money(
                to_decimal(stored_ea.amount_paid, field_name="amount_paid"), decimals=decimals
            )
            if stored_paid < zero:
                raise EngineValidationError("ExpenseAllocation amount_paid must not be negative")
            verified = stored_paid

        balance, status = _derive_payment_status(share.amount_due, verified)
        updated_ea = (
            replace(stored_ea, amount_due=share.amount_due, amount_paid=verified, status=status)
            if stored_ea is not None
            else None
        )
        payer_settlements.append(
            SpecificBillPayerSettlement(
                share=share,
                verified_paid=verified,
                pending_review_amount=pending,
                balance_due=balance,
                status=status,
                expense_allocation_id=ea_id,
                expense_allocation=updated_ea,
                entry_direction=direction,
            )
        )
        total_verified += verified
        total_pending += pending
        total_balance += max(balance, zero)

    if total_balance == zero:
        overall_status: Literal["unpaid", "partially_paid", "paid"] = "paid"
    elif total_verified > zero:
        overall_status = "partially_paid"
    else:
        overall_status = "unpaid"

    return SpecificBillSettlementResult(
        bill=bill,
        apartment_id=resolved_apt_id,
        total_amount_base=total_base,
        payer_settlements=tuple(payer_settlements),
        total_verified_paid=total_verified,
        total_pending_review=total_pending,
        total_balance_due=total_balance,
        status=overall_status,
        provider_paid_date=bill.provider_paid_date,
        is_provider_paid=bill.provider_paid_date is not None,
        receipt_document_path=bill.receipt_document_path,
        entry_direction=direction,
    )


def reconcile_expense_allocations(
    bill: ExpenseBillRecord,
    expense_allocations: Sequence[ExpenseAllocationRecord],
    payments: Sequence[PaymentRecord] = (),
    allocations: Sequence[PaymentAllocationRecord] = (),
    *,
    apartment_id: int | None = None,
) -> SpecificBillSettlementResult:
    """Reconcile stored ``ExpenseAllocationRecord`` rows for a tracked bill against payments."""
    if not expense_allocations:
        raise EngineValidationError("reconcile_expense_allocations requires at least one ExpenseAllocationRecord")
    return settle_specific_bill(
        bill,
        expense_allocations=expense_allocations,
        payments=payments,
        allocations=allocations,
        apartment_id=apartment_id,
    )


def calculate_period_balance(
    *,
    previous_carryover: Decimal | int | str | float,
    current_period_charges: Decimal | int | str | float,
    verified_payments: Decimal | int | str | float = 0,
    payments: Sequence[PaymentRecord] | None = None,
    currency: str | None = None,
    occupancy_status: str = "Α",
    is_owner_occupied: bool = False,
) -> PeriodBalanceResult:
    """Compute period total due, carryover ``B_next`` (§2.5.1–§2.5.2), and unpaid KPI eligibility.

    - Sets carryover within one currency minor unit of zero to zero.
    - If ``payments`` is provided, enforces ``verification_status == "verified"`` via
      ``resolve_payment_credit`` (ignoring ``pending_review`` / ``rejected`` for debt reduction).
    - Defaults to the payments' base currency, or EUR when there are no payments.
    """
    if currency is None:
        currency = payments[0].base_currency if payments else "EUR"
    decimals = currency_minor_units(currency)
    currency = currency.strip().upper()
    zero = quantize_money(0, decimals=decimals)
    prev_q = quantize_money(previous_carryover, decimals=decimals)
    curr_q = quantize_money(current_period_charges, decimals=decimals)
    if curr_q < zero:
        raise EngineValidationError("current_period_charges must not be negative")

    if payments is not None:
        verified_q = zero
        pending_q = zero
        for payment in payments:
            if payment.base_currency.strip().upper() != currency:
                raise EngineValidationError("Payment base currency must match period balance currency")
            credit = resolve_payment_credit(payment)
            verified_q += credit.total_credit_base
            pending_q += credit.pending_review_base
    else:
        verified_q = quantize_money(verified_payments, decimals=decimals)
        if verified_q < zero:
            raise EngineValidationError("verified_payments must not be negative")
        pending_q = zero

    with money_calculation_context():
        total_due = curr_q + prev_q
        raw_next = total_due - verified_q
        minor_unit = Decimal(1).scaleb(-decimals)
        next_carryover = zero if abs(raw_next) <= minor_unit else raw_next
    counts_in_kpi = (
        occupancy_status == "Α"
        and not is_owner_occupied
        and next_carryover > zero
    )

    return PeriodBalanceResult(
        previous_carryover=prev_q,
        current_period_charges=curr_q,
        total_due=total_due,
        verified_paid=verified_q,
        pending_review_amount=pending_q,
        raw_next_balance=raw_next,
        next_carryover=next_carryover,
        counts_in_unpaid_kpi=counts_in_kpi,
    )


@dataclass(frozen=True, slots=True)
class PaymentTargetBalance:
    """One authorized liability, net of settlements and verified receipts."""

    target_uuid: str
    period_start: date
    balance: Decimal
    currency: str
    domain: str
    lease_id: int | None
    lease_payer_id: int | None
    unit_owner_id: int | None = None


def allocate_payment(
    amount: Decimal,
    targets: Sequence[PaymentTargetBalance],
    *,
    currency: str,
    credit_amount: Decimal = Decimal(0),
    selected_amounts: Mapping[str, Decimal] | None = None,
) -> dict[str, Decimal]:
    """Allocate oldest first or honor exact selections. Credit must be reserved explicitly."""
    decimals = currency_minor_units(currency)

    def exact(value: Decimal) -> Decimal:
        rounded = quantize_money(value, decimals=decimals)
        if rounded != value:
            raise EngineValidationError(f"Amount exceeds the precision of {currency}.")
        return rounded

    with money_calculation_context():
        remaining = exact(amount) - exact(credit_amount)
        if credit_amount < 0 or remaining <= 0:
            raise EngineValidationError("Credit must be nonnegative and smaller than the payment.")
        by_uuid = {target.target_uuid: target for target in targets}
        if len(by_uuid) != len(targets):
            raise EngineValidationError("Select a single payer per target.")
        if selected_amounts is not None:
            if not selected_amounts or not selected_amounts.keys() <= by_uuid.keys():
                raise EngineValidationError("Invalid payment selection.")
            targets = [by_uuid[key] for key in selected_amounts]
        scopes = {(t.domain, t.lease_id, t.lease_payer_id, t.unit_owner_id) for t in targets}
        if len(scopes) != 1:
            raise EngineValidationError("Select one payment domain, lease and payer.")
        if any(t.currency != currency for t in targets):
            raise EngineValidationError("Payment and target currencies must match.")

        result: dict[str, Decimal] = {}
        for target in sorted(targets, key=lambda t: (t.period_start, t.target_uuid)):
            balance = exact(target.balance)
            if selected_amounts is None:
                if balance <= 0 or not remaining:
                    continue
                allocated = min(remaining, balance)
            else:
                allocated = exact(selected_amounts[target.target_uuid])
                if allocated <= 0 or allocated > balance:
                    raise EngineValidationError("Allocation must be positive and within the open balance.")
            result[target.target_uuid] = allocated
            remaining -= allocated
        if remaining:
            raise EngineValidationError("Allocations plus explicit credit must equal the payment.")
        return result


def resolve_rent_installment_label(
    monthly_rent: Decimal | int | str | float,
    previous_verified_paid: Decimal | int | str | float,
    current_payment: Decimal | int | str | float,
    *,
    lang: str = "el",
    currency: str = "EUR",
) -> RentInstallmentResult:
    """Determine rent installment classification and receipt wording per §2.2.3.

    - ``P_prev == 0`` and ``R - P_curr <= 0`` -> ``"για εξόφληση ενοικίου"``
    - ``P_prev == 0`` and ``P_curr < R`` -> ``"ως 1η δόση έναντι ενοικίου"``
    - ``P_prev > 0`` and ``R - P_prev - P_curr <= 0`` -> ``"για τελική εξόφληση υπόλοιπου ενοικίου"``
    - ``P_prev > 0`` and remaining > 0 -> ``"ως επιπλέον δόση έναντι ενοικίου"``
    """
    decimals = currency_minor_units(currency)
    rent_q = quantize_money(monthly_rent, decimals=decimals)
    prev_q = quantize_money(previous_verified_paid, decimals=decimals)
    curr_q = quantize_money(current_payment, decimals=decimals)
    zero = quantize_money(0, decimals=decimals)

    if rent_q < zero:
        raise EngineValidationError("monthly_rent must not be negative")
    if prev_q < zero:
        raise EngineValidationError("previous_verified_paid must not be negative")
    if curr_q <= zero:
        raise EngineValidationError("current_payment must be positive")

    with money_calculation_context():
        remaining = rent_q - prev_q - curr_q
    is_settled = remaining <= zero

    code: Literal[
        "full_settlement",
        "first_installment",
        "final_settlement",
        "additional_installment",
    ]
    if prev_q == zero:
        code = "full_settlement" if is_settled else "first_installment"
    else:
        code = "final_settlement" if is_settled else "additional_installment"

    base_lang = (lang or "el").strip().lower().split("-", 1)[0].split("_", 1)[0]
    labels = _RENT_INSTALLMENT_LABELS.get(base_lang, _RENT_INSTALLMENT_LABELS["en"])

    return RentInstallmentResult(
        code=code,
        label=labels[code],
        monthly_rent=rent_q,
        previous_verified_paid=prev_q,
        current_payment=curr_q,
        remaining_balance=max(remaining, zero),
        is_fully_settled=is_settled,
    )


__all__ = [
    "OPERATIONAL_OWNERSHIP_TYPES",
    "VALID_ENTRY_DIRECTIONS",
    "VALID_OWNERSHIP_TYPES",
    "VALID_SPLIT_TYPES",
    "VALID_VERIFICATION_STATUSES",
    "AssessmentReconciliationResult",
    "PayerLiabilityShare",
    "PaymentCreditBreakdown",
    "PaymentTargetBalance",
    "PeriodAssessmentsResult",
    "PeriodBalanceResult",
    "ReconciledAssessmentLine",
    "RentInstallmentResult",
    "SpecificBillPayerSettlement",
    "SpecificBillSettlementResult",
    "allocate_payment",
    "build_expense_allocations",
    "build_period_assessments",
    "build_specific_bill_liabilities",
    "calculate_period_balance",
    "convert_currency_to_base",
    "reconcile_assessments",
    "reconcile_expense_allocations",
    "resolve_payment_credit",
    "resolve_rent_installment_label",
    "settle_specific_bill",
    "split_owner_liability",
    "split_tenant_liability",
]
