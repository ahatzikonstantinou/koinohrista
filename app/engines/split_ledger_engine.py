"""Pure stateless split-ledger engine (consolidated period assessments, specific bills,
generalized tenant/owner splits, FX/verification guards, carryover & rent installment labels).

Zero framework, database, or repository dependencies.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Literal

from app.domain.building import LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines._common import (
    EngineValidationError,
    quantize_money,
    to_decimal,
    zero_if_dust,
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

_ZERO_MONEY = Decimal("0.00")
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


@dataclass(frozen=True, slots=True)
class PeriodBalanceResult:
    """Period balance & carryover calculation (§2.5.1–§2.5.2) with ±0.01 dust zeroing."""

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
    balance = zero_if_dust(amount_due - verified_paid)
    if amount_due == _ZERO_MONEY or balance <= _ZERO_MONEY:
        return max(balance, _ZERO_MONEY) if balance > _ZERO_MONEY else balance, "paid"
    if verified_paid > _ZERO_MONEY:
        return balance, "partially_paid"
    return balance, "unpaid"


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
    - ``total_tenant_charge > 0`` -> split across active ``LeasePayerRecord`` rows.
    - ``total_owner_charge > 0`` -> split across active operational ``UnitOwnerRecord`` rows
      (``full_ownership`` + ``usufruct``, excluding ``bare_ownership``).
    """
    stmt = statement_result.statement
    resolved_statement_id = statement_id if statement_id is not None else stmt.id
    if resolved_statement_id is None:
        raise EngineValidationError(
            "statement_id must be provided (either on statement or as argument)"
        )

    effective_on_date = on_date if on_date is not None else date(stmt.year, stmt.month, 1)
    assessments: list[CommonChargeAssessmentRecord] = []
    total_tenant = _ZERO_MONEY
    total_owner = _ZERO_MONEY

    for apt_stmt in statement_result.apartment_statements:
        if apt_stmt.total_tenant_charge > _ZERO_MONEY:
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
                currency=stmt.currency,
                base_due_date=stmt.due_date,
            )
            for share in tenant_shares:
                if share.amount_due <= _ZERO_MONEY:
                    continue
                assessments.append(
                    CommonChargeAssessmentRecord(
                        organization_id=stmt.organization_id,
                        statement_id=resolved_statement_id,
                        apartment_id=apt_stmt.apartment_id,
                        amount_due=share.amount_due,
                        lease_id=share.lease_id,
                        lease_payer_id=share.lease_payer_id,
                        unit_owner_id=None,
                        payer_responsibility="tenant",
                        currency=stmt.currency,
                        amount_paid=_ZERO_MONEY,
                        status="unpaid",
                        due_date=share.due_date,
                    )
                )
                total_tenant += share.amount_due

        if apt_stmt.total_owner_charge > _ZERO_MONEY:
            owner_shares = split_owner_liability(
                apt_stmt.total_owner_charge,
                unit_owners,
                apt_stmt.apartment_id,
                effective_on_date,
                currency=stmt.currency,
                base_due_date=stmt.due_date,
            )
            for share in owner_shares:
                if share.amount_due <= _ZERO_MONEY:
                    continue
                assessments.append(
                    CommonChargeAssessmentRecord(
                        organization_id=stmt.organization_id,
                        statement_id=resolved_statement_id,
                        apartment_id=apt_stmt.apartment_id,
                        amount_due=share.amount_due,
                        lease_id=None,
                        lease_payer_id=None,
                        unit_owner_id=share.unit_owner_id,
                        payer_responsibility="owner",
                        currency=stmt.currency,
                        amount_paid=_ZERO_MONEY,
                        status="unpaid",
                        due_date=share.due_date,
                    )
                )
                total_owner += share.amount_due

    total_tenant_q = quantize_money(total_tenant, decimals=2)
    total_owner_q = quantize_money(total_owner, decimals=2)
    total_due_q = quantize_money(total_tenant_q + total_owner_q, decimals=2)

    return PeriodAssessmentsResult(
        statement_id=resolved_statement_id,
        year=stmt.year,
        month=stmt.month,
        currency=stmt.currency,
        assessments=tuple(assessments),
        total_amount_due=total_due_q,
        total_tenant_due=total_tenant_q,
        total_owner_due=total_owner_q,
    )


def reconcile_assessments(
    assessments: Sequence[CommonChargeAssessmentRecord],
    payments: Sequence[PaymentRecord],
    allocations: Sequence[PaymentAllocationRecord],
) -> AssessmentReconciliationResult:
    """Reconcile period assessments against payment allocations with strict verification guard.

    Only allocations linked to ``PaymentRecord`` rows with ``verification_status == "verified"``
    reduce ``amount_due``. ``pending_review`` allocations are reported separately; ``rejected``
    payments are ignored.
    """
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
        if alloc.common_charge_assessment_id is None:
            continue
        credit = credits_by_payment_id.get(alloc.payment_id)
        if credit is None:
            continue
        alloc_amt = quantize_money(alloc.allocated_amount, decimals=2)
        if alloc_amt < _ZERO_MONEY:
            raise EngineValidationError("Allocation allocated_amount must not be negative")
        aid = alloc.common_charge_assessment_id
        if credit.is_verified:
            verified_by_assessment[aid] = verified_by_assessment.get(aid, _ZERO_MONEY) + alloc_amt
        elif credit.verification_status == "pending_review":
            pending_by_assessment[aid] = pending_by_assessment.get(aid, _ZERO_MONEY) + alloc_amt

    lines: list[ReconciledAssessmentLine] = []
    total_due = _ZERO_MONEY
    total_verified = _ZERO_MONEY
    total_pending = _ZERO_MONEY
    total_balance = _ZERO_MONEY

    for assessment in assessments:
        due = quantize_money(assessment.amount_due, decimals=2)
        paid = quantize_money(
            verified_by_assessment.get(assessment.id, _ZERO_MONEY)
            if assessment.id is not None
            else _ZERO_MONEY,
            decimals=2,
        )
        pending = quantize_money(
            pending_by_assessment.get(assessment.id, _ZERO_MONEY)
            if assessment.id is not None
            else _ZERO_MONEY,
            decimals=2,
        )
        balance, status = _derive_payment_status(due, paid)
        updated = replace(assessment, amount_paid=paid, status=status)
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
        total_balance += max(balance, _ZERO_MONEY)

    total_due_q = quantize_money(total_due, decimals=2)
    total_verified_q = quantize_money(total_verified, decimals=2)
    total_pending_q = quantize_money(total_pending, decimals=2)
    total_balance_q = zero_if_dust(total_balance)

    if lines and all(line.assessment.status == "paid" for line in lines):
        stmt_status: Literal["issued", "partially_paid", "paid"] = "paid"
    elif total_verified_q > _ZERO_MONEY:
        stmt_status = "partially_paid"
    else:
        stmt_status = "issued"

    return AssessmentReconciliationResult(
        lines=tuple(lines),
        total_due=total_due_q,
        total_verified_paid=total_verified_q,
        total_pending_review=total_pending_q,
        total_balance_due=total_balance_q,
        statement_status=stmt_status,
    )


def _validate_specific_bill(bill: ExpenseBillRecord, apartment_id: int | None) -> tuple[int, Decimal]:
    if bill.include_in_monthly_sheet or not bill.track_settlement:
        raise EngineValidationError(
            f"Bill '{bill.title}' is not a tracked specific_bill "
            "(requires include_in_monthly_sheet=False and track_settlement=True)"
        )
    resolved_apt_id = bill.apartment_id if bill.apartment_id is not None else apartment_id
    if resolved_apt_id is None:
        raise EngineValidationError(
            f"Specific bill '{bill.title}' requires an apartment_id"
        )
    raw_base = to_decimal(bill.amount_base, field_name="amount_base")
    if raw_base < 0:
        raise EngineValidationError(f"Specific bill '{bill.title}' has negative amount_base")
    if raw_base == 0 and bill.amount_original is not None:
        total_base = convert_currency_to_base(bill.amount_original, bill.exchange_rate_to_base)
    else:
        total_base = quantize_money(raw_base, decimals=2)
    return resolved_apt_id, total_base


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
) -> tuple[PayerLiabilityShare, ...]:
    """Compute per-payer liability shares for a tracked ``specific_bill``.

    Supports owner-only bills (no ``lease_id``, split across active ``full_ownership`` +
    ``usufruct`` excluding ``bare_ownership``), tenant bills, and shared bills.
    """
    resolved_apt_id, total_base = _validate_specific_bill(bill, apartment_id)
    effective_on_date = (
        on_date
        if on_date is not None
        else (bill.bill_date or date(bill.billing_year, bill.billing_month, 1))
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
            charge_category="specific_bill",
            currency=bill.base_currency,
            base_due_date=bill.due_date,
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
        owner_amt = quantize_money(total_base * owner_pct / Decimal("100"), decimals=2)
        tenant_amt = quantize_money(total_base - owner_amt, decimals=2)
        shares: list[PayerLiabilityShare] = []
        if owner_amt > _ZERO_MONEY:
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
        if tenant_amt > _ZERO_MONEY:
            shares.extend(
                split_tenant_liability(
                    tenant_amt,
                    lease,
                    lease_payers,
                    charge_category="specific_bill",
                    currency=bill.base_currency,
                    base_due_date=bill.due_date,
                )
            )
        return tuple(shares)

    raise EngineValidationError(f"Unsupported payer_responsibility {resp!r} on bill '{bill.title}'")


def _allocation_matches_share(
    alloc: PaymentAllocationRecord,
    share: PayerLiabilityShare,
    total_shares: int,
) -> bool:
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
    payments: Sequence[PaymentRecord] = (),
    allocations: Sequence[PaymentAllocationRecord] = (),
    apartment_id: int | None = None,
    on_date: date | None = None,
    owner_share_pct: Decimal | int | str = Decimal("50"),
    fallback_closed_to_owner: bool = False,
) -> SpecificBillSettlementResult:
    """Reconcile a tracked ``specific_bill`` per responsible payer, preserving provider metadata."""
    resolved_apt_id, total_base = _validate_specific_bill(bill, apartment_id)
    shares = build_specific_bill_liabilities(
        bill,
        unit_owners=unit_owners,
        lease=lease,
        lease_payers=lease_payers,
        apartment_id=resolved_apt_id,
        on_date=on_date,
        owner_share_pct=owner_share_pct,
        fallback_closed_to_owner=fallback_closed_to_owner,
    )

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
    total_verified = _ZERO_MONEY
    total_pending = _ZERO_MONEY
    total_balance = _ZERO_MONEY

    for share in shares:
        verified = _ZERO_MONEY
        pending = _ZERO_MONEY
        for alloc in relevant_allocs:
            if not _allocation_matches_share(alloc, share, len(shares)):
                continue
            credit = credits_by_payment_id.get(alloc.payment_id)
            if credit is None:
                continue
            amt = quantize_money(alloc.allocated_amount, decimals=2)
            if credit.is_verified:
                verified += amt
            elif credit.verification_status == "pending_review":
                pending += amt

        verified_q = quantize_money(verified, decimals=2)
        pending_q = quantize_money(pending, decimals=2)
        balance, status = _derive_payment_status(share.amount_due, verified_q)
        payer_settlements.append(
            SpecificBillPayerSettlement(
                share=share,
                verified_paid=verified_q,
                pending_review_amount=pending_q,
                balance_due=balance,
                status=status,
            )
        )
        total_verified += verified_q
        total_pending += pending_q
        total_balance += max(balance, _ZERO_MONEY)

    total_verified_q = quantize_money(total_verified, decimals=2)
    total_pending_q = quantize_money(total_pending, decimals=2)
    total_balance_q = zero_if_dust(total_balance)
    _, overall_status = _derive_payment_status(total_base, total_verified_q)

    return SpecificBillSettlementResult(
        bill=bill,
        apartment_id=resolved_apt_id,
        total_amount_base=total_base,
        payer_settlements=tuple(payer_settlements),
        total_verified_paid=total_verified_q,
        total_pending_review=total_pending_q,
        total_balance_due=total_balance_q,
        status=overall_status,
        provider_paid_date=bill.provider_paid_date,
        is_provider_paid=bill.provider_paid_date is not None,
        receipt_document_path=bill.receipt_document_path,
    )


def calculate_period_balance(
    *,
    previous_carryover: Decimal | int | str | float,
    current_period_charges: Decimal | int | str | float,
    verified_payments: Decimal | int | str | float = _ZERO_MONEY,
    payments: Sequence[PaymentRecord] | None = None,
    occupancy_status: str = "Α",
    is_owner_occupied: bool = False,
) -> PeriodBalanceResult:
    """Compute period total due, carryover ``B_next`` (§2.5.1–§2.5.2), and unpaid KPI eligibility.

    - Applies ``zero_if_dust`` (``|B_next| <= 0.01 -> 0.00``).
    - If ``payments`` is provided, enforces ``verification_status == "verified"`` via
      ``resolve_payment_credit`` (ignoring ``pending_review`` / ``rejected`` for debt reduction).
    """
    prev_q = quantize_money(previous_carryover, decimals=2)
    curr_q = quantize_money(current_period_charges, decimals=2)
    if curr_q < _ZERO_MONEY:
        raise EngineValidationError("current_period_charges must not be negative")

    if payments is not None:
        paid_acc = _ZERO_MONEY
        pending_acc = _ZERO_MONEY
        for payment in payments:
            credit = resolve_payment_credit(payment)
            paid_acc += credit.total_credit_base
            pending_acc += credit.pending_review_base
        verified_q = quantize_money(paid_acc, decimals=2)
        pending_q = quantize_money(pending_acc, decimals=2)
    else:
        verified_q = quantize_money(verified_payments, decimals=2)
        if verified_q < _ZERO_MONEY:
            raise EngineValidationError("verified_payments must not be negative")
        pending_q = _ZERO_MONEY

    total_due = quantize_money(curr_q + prev_q, decimals=2)
    raw_next = quantize_money(total_due - verified_q, decimals=2)
    next_carryover = zero_if_dust(raw_next)
    counts_in_kpi = (
        occupancy_status == "Α"
        and not is_owner_occupied
        and next_carryover > _ZERO_MONEY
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


def resolve_rent_installment_label(
    monthly_rent: Decimal | int | str | float,
    previous_verified_paid: Decimal | int | str | float,
    current_payment: Decimal | int | str | float,
    *,
    lang: str = "el",
) -> RentInstallmentResult:
    """Determine rent installment classification and receipt wording per §2.2.3.

    - ``P_prev == 0`` and ``R - P_curr <= 0`` -> ``"για εξόφληση ενοικίου"``
    - ``P_prev == 0`` and ``P_curr < R`` -> ``"ως 1η δόση έναντι ενοικίου"``
    - ``P_prev > 0`` and ``R - P_prev - P_curr <= 0`` -> ``"για τελική εξόφληση υπόλοιπου ενοικίου"``
    - ``P_prev > 0`` and remaining > 0 -> ``"ως επιπλέον δόση έναντι ενοικίου"``
    """
    rent_q = quantize_money(monthly_rent, decimals=2)
    prev_q = quantize_money(previous_verified_paid, decimals=2)
    curr_q = quantize_money(current_payment, decimals=2)

    if rent_q < _ZERO_MONEY:
        raise EngineValidationError("monthly_rent must not be negative")
    if prev_q < _ZERO_MONEY:
        raise EngineValidationError("previous_verified_paid must not be negative")
    if curr_q <= _ZERO_MONEY:
        raise EngineValidationError("current_payment must be positive")

    remaining = zero_if_dust(rent_q - prev_q - curr_q)
    is_settled = remaining <= _ZERO_MONEY

    code: Literal[
        "full_settlement",
        "first_installment",
        "final_settlement",
        "additional_installment",
    ]
    if prev_q == _ZERO_MONEY:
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
        remaining_balance=max(remaining, _ZERO_MONEY),
        is_fully_settled=is_settled,
    )


__all__ = [
    "OPERATIONAL_OWNERSHIP_TYPES",
    "VALID_OWNERSHIP_TYPES",
    "VALID_SPLIT_TYPES",
    "VALID_VERIFICATION_STATUSES",
    "AssessmentReconciliationResult",
    "PayerLiabilityShare",
    "PaymentCreditBreakdown",
    "PeriodAssessmentsResult",
    "PeriodBalanceResult",
    "ReconciledAssessmentLine",
    "RentInstallmentResult",
    "SpecificBillPayerSettlement",
    "SpecificBillSettlementResult",
    "build_period_assessments",
    "build_specific_bill_liabilities",
    "calculate_period_balance",
    "convert_currency_to_base",
    "reconcile_assessments",
    "resolve_payment_credit",
    "resolve_rent_installment_label",
    "settle_specific_bill",
    "split_owner_liability",
    "split_tenant_liability",
]
