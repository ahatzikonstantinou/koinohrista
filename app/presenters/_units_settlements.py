"""Internal specific-bill, rent-summary, and quick-action evaluators for ``UnitsPresenter``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from app.domain.building import ApartmentRecord, LeaseRecord
from app.domain.ledger import ExpenseBillRecord
from app.engines import (
    EngineValidationError,
    quantize_money,
    resolve_payment_credit,
    settle_specific_bill,
    split_tenant_liability,
    zero_if_dust,
)
from app.presenters._units_assessments import derive_settlement_status, evaluate_unit_assessments
from app.presenters._units_loader import BuildingLedgerBundle
from app.presenters._units_models import (
    QuickActionTargetType,
    RentStatus,
    SpecificBillDueItem,
    SpecificBillPayerSettlementItem,
    UnitQuickActionViewModel,
    UnitRentSummaryViewModel,
    UnpaidPeriodAssessmentItem,
)
from app.presenters.context import SiloName
from app.repositories.interfaces import LedgerRepositoryPort

_ZERO = Decimal("0.00")


@dataclass(frozen=True, slots=True)
class UnitFinancialSnapshot:
    """Complete Silo-filtered financial view for a single apartment."""

    unpaid_assessments: tuple[UnpaidPeriodAssessmentItem, ...]
    settled_assessments: tuple[UnpaidPeriodAssessmentItem, ...]
    specific_bills: tuple[SpecificBillDueItem, ...]
    rent_summary: UnitRentSummaryViewModel | None
    common_charges_due: Decimal
    specific_bills_due: Decimal
    rent_due: Decimal | None
    total_balance_due: Decimal
    pending_review_amount: Decimal
    overdue_amount: Decimal
    has_overdue: bool
    max_days_overdue: int | None
    any_paid_on_unpaid: bool
    quick_action: UnitQuickActionViewModel | None


def _pick_lease_for_bill(apt_leases: Sequence[LeaseRecord], bill_ref_date: date) -> LeaseRecord | None:
    for ls in apt_leases:
        if ls.is_active and ls.start_date <= bill_ref_date and (ls.end_date is None or ls.end_date >= bill_ref_date):
            return ls
    for ls in apt_leases:
        if ls.start_date <= bill_ref_date and (ls.end_date is None or ls.end_date >= bill_ref_date):
            return ls
    return next((ls for ls in apt_leases if ls.is_active), None)


def _evaluate_unit_specific_bills(
    *,
    apt: ApartmentRecord,
    apt_leases: Sequence[LeaseRecord],
    ctx: BuildingLedgerBundle,
    has_unit_ownership: bool,
    ledger_repo: LedgerRepositoryPort,
) -> tuple[SpecificBillDueItem, ...]:
    assert apt.id is not None
    candidates = [
        b
        for b in ctx.all_bills
        if not b.include_in_monthly_sheet
        and b.track_settlement
        and b.apartment_id == apt.id
        and (b.billing_year, b.billing_month) <= (ctx.year, ctx.month)
        and (b.payer_responsibility in ("tenant", "shared") if ctx.scope.effective_role == "tenant" else (has_unit_ownership or b.payer_responsibility != "owner"))
    ]

    apt_owners_all = ctx.owners_by_apt.get(apt.id, ())
    items: list[SpecificBillDueItem] = []

    for bill in candidates:
        bill_ref = bill.bill_date or date(bill.billing_year, bill.billing_month, 1)
        lease = _pick_lease_for_bill(apt_leases, bill_ref)
        payers = ctx.payers_by_lease.get(lease.id, []) if lease is not None and lease.id is not None else []
        lease_payer_ids = {p.id for p in payers if p.id is not None}

        payer_items: list[SpecificBillPayerSettlementItem] = []
        total_bill_amt = quantize_money(bill.amount_base, decimals=2)

        try:
            settlement = settle_specific_bill(
                bill,
                unit_owners=apt_owners_all,
                lease=lease,
                lease_payers=payers,
                payments=ctx.all_payments,
                allocations=ctx.all_allocations,
                apartment_id=apt.id,
                fallback_closed_to_owner=True,
            )
            total_bill_amt = settlement.total_amount_base
            filtered_ps = list(settlement.payer_settlements)
            if ctx.scope.effective_role == "tenant":
                filtered_ps = [ps for ps in filtered_ps if ps.share.payer_responsibility == "tenant"]
                if ctx.my_payer_ids and (ctx.my_payer_ids & lease_payer_ids):
                    matched = [ps for ps in filtered_ps if ps.share.lease_payer_id in ctx.my_payer_ids]
                    if matched or any(ps.share.lease_payer_id is not None for ps in filtered_ps):
                        filtered_ps = matched

            amt_due = quantize_money(sum((ps.share.amount_due for ps in filtered_ps), _ZERO), decimals=2)
            amt_paid = quantize_money(sum((ps.verified_paid for ps in filtered_ps), _ZERO), decimals=2)
            pend_amt = quantize_money(sum((ps.pending_review_amount for ps in filtered_ps), _ZERO), decimals=2)
            bal_due = max(_ZERO, zero_if_dust(sum((ps.balance_due for ps in filtered_ps), _ZERO)))
            status = derive_settlement_status(amt_due, amt_paid, bal_due)

            for ps in filtered_ps:
                lp_uuid = (
                    ctx.payers_by_id[ps.share.lease_payer_id].public_uuid
                    if ps.share.lease_payer_id in ctx.payers_by_id and (ctx.scope.effective_role == "tenant" or has_unit_ownership)
                    else None
                )
                own_uuid = (
                    ctx.owners_by_id[ps.share.unit_owner_id].public_uuid
                    if has_unit_ownership and ps.share.unit_owner_id in ctx.owners_by_id
                    else None
                )
                payer_items.append(
                    SpecificBillPayerSettlementItem(
                        payer_responsibility=ps.share.payer_responsibility,
                        payer_name=ps.share.payer_name,
                        lease_payer_uuid=lp_uuid,
                        unit_owner_uuid=own_uuid,
                        ownership_type=ps.share.ownership_type,
                        share_pct=ps.share.share_pct,
                        amount_due=ps.share.amount_due,
                        amount_paid=ps.verified_paid,
                        pending_review_amount=ps.pending_review_amount,
                        balance_due=max(_ZERO, ps.balance_due),
                        currency=ps.share.currency or bill.base_currency or ctx.currency,
                        due_date=ps.share.due_date,
                        status=ps.status,
                    )
                )
        except EngineValidationError:
            bal_due = (
                max(_ZERO, zero_if_dust(ledger_repo.get_specific_bill_outstanding(bill.id, organization_id=bill.organization_id)))
                if bill.id is not None
                else max(_ZERO, zero_if_dust(total_bill_amt))
            )
            amt_due = total_bill_amt
            amt_paid = max(_ZERO, quantize_money(amt_due - bal_due, decimals=2))
            pend_amt = _ZERO
            status = derive_settlement_status(amt_due, amt_paid, bal_due)

        is_overdue = bal_due > _ZERO and bill.due_date is not None and bill.due_date < ctx.ref_date
        days_overdue = (ctx.ref_date - bill.due_date).days if is_overdue and bill.due_date is not None else None

        if ctx.scope.effective_role == "tenant":
            silo: SiloName = "TENANCY_SILO"
            is_ro = ctx.scope.is_read_only
        elif has_unit_ownership:
            silo = "OWNERSHIP_SILO"
            is_ro = ctx.scope.is_read_only or (apt.id not in ctx.scope.writable_apartment_ids)
        else:
            silo = "BUILDING_SILO"
            is_ro = not ctx.scope.building_silo_write

        resp: Literal["tenant", "owner", "shared"] = (
            bill.payer_responsibility  # type: ignore[assignment]
            if bill.payer_responsibility in ("tenant", "owner", "shared")
            else "tenant"
        )
        items.append(
            SpecificBillDueItem(
                bill_uuid=bill.public_uuid,
                title=bill.title,
                category=bill.category,
                payer_responsibility=resp,
                billing_year=bill.billing_year,
                billing_month=bill.billing_month,
                bill_date=bill.bill_date,
                due_date=bill.due_date,
                is_overdue=is_overdue,
                days_overdue=days_overdue,
                total_bill_amount=total_bill_amt,
                amount_due=amt_due,
                amount_paid=amt_paid,
                pending_review_amount=pend_amt,
                balance_due=bal_due,
                currency=bill.base_currency or ctx.currency,
                status=status,
                provider_name=bill.provider_name,
                provider_paid_date=bill.provider_paid_date,
                is_provider_paid=bill.provider_paid_date is not None,
                has_receipt_document=bool(bill.receipt_document_path and bill.receipt_document_path.strip()),
                silo=silo,
                is_read_only=is_ro,
                can_record_payment=(not is_ro and bal_due > _ZERO),
                payer_settlements=tuple(payer_items),
            )
        )

    items.sort(
        key=lambda x: (
            0 if x.balance_due > _ZERO else 1,
            0 if x.is_overdue else 1,
            x.billing_year if x.balance_due > _ZERO else -x.billing_year,
            x.billing_month if x.balance_due > _ZERO else -x.billing_month,
            x.title.casefold(),
            x.bill_uuid,
        )
    )
    return tuple(items)


def _build_unit_rent_summary(
    *,
    apt: ApartmentRecord,
    apt_leases: Sequence[LeaseRecord],
    ctx: BuildingLedgerBundle,
    has_unit_ownership: bool,
) -> UnitRentSummaryViewModel | None:
    if apt.id is None or not (ctx.scope.effective_role == "tenant" or has_unit_ownership):
        return None

    active_lease = next(
        (
            ls
            for ls in apt_leases
            if ls.id is not None
            and ls.is_active
            and not ls.is_owner_occupied
            and ls.start_date <= ctx.period_end
            and (ls.end_date is None or ls.end_date >= ctx.period_start)
            and (ctx.scope.effective_role != "tenant" or ls.id in ctx.scope.accessible_lease_ids)
        ),
        None,
    )
    if active_lease is None or active_lease.id is None:
        return None

    monthly_rent = quantize_money(active_lease.monthly_rent, decimals=2)
    expected = monthly_rent
    active_payers = [p for p in ctx.payers_by_lease.get(active_lease.id, []) if p.is_active]
    lease_payer_ids = {p.id for p in active_payers if p.id is not None}

    if ctx.scope.effective_role == "tenant" and ctx.my_payer_ids and (ctx.my_payer_ids & lease_payer_ids) and expected > _ZERO:
        try:
            shares = split_tenant_liability(expected, active_lease, active_payers, charge_category="rent")
            if any(s.lease_payer_id is not None for s in shares):
                expected = quantize_money(
                    sum((s.amount_due for s in shares if s.lease_payer_id in ctx.my_payer_ids), _ZERO), decimals=2
                )
        except EngineValidationError:
            pass

    verified_paid = _ZERO
    pending_amt = _ZERO
    for alloc in ctx.all_allocations:
        if alloc.target_type != "rent" or alloc.billing_year != ctx.year or alloc.billing_month != ctx.month:
            continue
        pmt = ctx.payment_by_id.get(alloc.payment_id)
        if pmt is None or pmt.lease_id != active_lease.id:
            continue
        if ctx.scope.effective_role == "tenant" and ctx.my_payer_ids and (ctx.my_payer_ids & lease_payer_ids):
            eff_payer_id = alloc.lease_payer_id if alloc.lease_payer_id is not None else pmt.lease_payer_id
            if eff_payer_id is not None and eff_payer_id not in ctx.my_payer_ids:
                continue
        credit = resolve_payment_credit(pmt)
        amt = quantize_money(alloc.allocated_amount, decimals=2)
        if credit.is_verified:
            verified_paid = quantize_money(verified_paid + amt, decimals=2)
        elif credit.verification_status == "pending_review":
            pending_amt = quantize_money(pending_amt + amt, decimals=2)

    if ctx.scope.effective_role == "tenant" and expected < monthly_rent:
        verified_paid = min(expected, verified_paid)

    balance = max(_ZERO, zero_if_dust(expected - verified_paid))
    if expected == _ZERO:
        rent_status: RentStatus = "not_applicable"
        is_ro = True
    else:
        rent_status = "paid" if balance <= _ZERO else ("partially_paid" if verified_paid > _ZERO else "unpaid")
        is_ro = (
            ctx.scope.is_read_only
            if ctx.scope.effective_role == "tenant"
            else (ctx.scope.is_read_only or apt.id not in ctx.scope.writable_apartment_ids)
        )

    return UnitRentSummaryViewModel(
        lease_uuid=active_lease.public_uuid,
        tenant_name=active_lease.tenant_name,
        start_date=active_lease.start_date,
        end_date=active_lease.end_date,
        is_owner_occupied=active_lease.is_owner_occupied,
        currency=active_lease.currency or ctx.currency,
        monthly_rent=monthly_rent,
        amount_due=expected,
        amount_paid=verified_paid,
        pending_review_amount=pending_amt,
        balance_due=balance,
        status=rent_status,
        is_read_only=is_ro,
        can_record_payment=(not is_ro and balance > _ZERO),
    )


def _build_unit_quick_action(
    *,
    apt: ApartmentRecord,
    unpaid_assessments: tuple[UnpaidPeriodAssessmentItem, ...],
    specific_bills: tuple[SpecificBillDueItem, ...],
    rent_summary: UnitRentSummaryViewModel | None,
    ctx: BuildingLedgerBundle,
    has_unit_ownership: bool,
) -> UnitQuickActionViewModel | None:
    assert apt.id is not None
    writable_cc = [a for a in unpaid_assessments if a.can_record_payment and a.balance_due > _ZERO]
    writable_sb = [b for b in specific_bills if b.can_record_payment and b.balance_due > _ZERO]
    writable_rent = (
        rent_summary.balance_due
        if (rent_summary is not None and rent_summary.can_record_payment and rent_summary.balance_due > _ZERO)
        else _ZERO
    )
    cc_amt = quantize_money(sum((a.balance_due for a in writable_cc), _ZERO), decimals=2)
    sb_amt = quantize_money(sum((b.balance_due for b in writable_sb), _ZERO), decimals=2)
    writable_total = quantize_money(cc_amt + sb_amt + writable_rent, decimals=2)
    if writable_total <= _ZERO:
        return None

    active_buckets = (1 if cc_amt > _ZERO else 0) + (1 if sb_amt > _ZERO else 0) + (1 if writable_rent > _ZERO else 0)
    target_type: QuickActionTargetType = "mixed"
    target_uuid: str | None = None
    if active_buckets == 1:
        if cc_amt > _ZERO:
            target_type = "common_charge_assessment"
            target_uuid = writable_cc[0].assessment_uuid if len(writable_cc) == 1 else None
        elif sb_amt > _ZERO:
            target_type = "specific_bill"
            target_uuid = writable_sb[0].bill_uuid if len(writable_sb) == 1 else None
        elif rent_summary is not None:
            target_type = "rent"
            target_uuid = rent_summary.lease_uuid

    if ctx.scope.effective_role == "tenant":
        silo: SiloName = "TENANCY_SILO"
    elif writable_rent > _ZERO or (has_unit_ownership and sb_amt > _ZERO):
        silo = "OWNERSHIP_SILO"
    else:
        silo = "BUILDING_SILO"

    apt_pmts = [p for p in ctx.all_payments if p.apartment_id == apt.id and p.verification_status == "verified"]
    if ctx.scope.effective_role == "tenant":
        apt_pmts = [p for p in apt_pmts if p.lease_id in ctx.scope.accessible_lease_ids]
    elif not has_unit_ownership:
        apt_pmts = [p for p in apt_pmts if p.payer_type != "owner"]
    method = max(apt_pmts, key=lambda p: (p.payment_date, p.id or 0)).payment_method or "bank_transfer" if apt_pmts else "bank_transfer"

    return UnitQuickActionViewModel(
        action_type="record_payment",
        label_key="actions.record_payment",
        silo=silo,
        smart_prefill_amount=writable_total,
        smart_prefill_currency=ctx.currency,
        smart_prefill_date=ctx.ref_date,
        smart_prefill_method=method,
        smart_prefill_target_type=target_type,
        smart_prefill_target_uuid=target_uuid,
        is_read_only=False,
        route="/portal/tenant" if ctx.scope.effective_role == "tenant" else f"#units/{apt.public_uuid}",
    )


def evaluate_unit_financials(
    *,
    apt: ApartmentRecord,
    apt_leases: Sequence[LeaseRecord],
    ctx: BuildingLedgerBundle,
    has_unit_ownership: bool,
    ledger_repo: LedgerRepositoryPort,
    include_breakdown: bool,
) -> UnitFinancialSnapshot:
    """Compute Silo-isolated financial summary, assessments, specific bills, and quick action."""
    leases_by_id = {ls.id: ls for ls in apt_leases if ls.id is not None}
    unpaid_cc, settled_cc = evaluate_unit_assessments(
        apt=apt, leases_by_id=leases_by_id, ctx=ctx, has_unit_ownership=has_unit_ownership, include_breakdown=include_breakdown
    )
    spec_bills = _evaluate_unit_specific_bills(
        apt=apt, apt_leases=apt_leases, ctx=ctx, has_unit_ownership=has_unit_ownership, ledger_repo=ledger_repo
    )
    rent_summary = _build_unit_rent_summary(
        apt=apt, apt_leases=apt_leases, ctx=ctx, has_unit_ownership=has_unit_ownership
    )

    cc_due = quantize_money(sum((a.balance_due for a in unpaid_cc), _ZERO), decimals=2)
    sb_due = quantize_money(sum((b.balance_due for b in spec_bills if b.balance_due > _ZERO), _ZERO), decimals=2)
    rent_due = (
        rent_summary.balance_due
        if rent_summary is not None
        else (_ZERO if (ctx.scope.effective_role == "tenant" or has_unit_ownership) else None)
    )
    total_due = quantize_money(cc_due + sb_due + (rent_due or _ZERO), decimals=2)

    pending_total = quantize_money(
        sum((a.pending_review_amount for a in (*unpaid_cc, *settled_cc)), _ZERO)
        + sum((b.pending_review_amount for b in spec_bills), _ZERO)
        + (rent_summary.pending_review_amount if rent_summary is not None else _ZERO),
        decimals=2,
    )

    overdue_rent = (
        rent_summary.balance_due
        if (rent_summary is not None and rent_summary.balance_due > _ZERO and (ctx.year, ctx.month) < (ctx.ref_date.year, ctx.ref_date.month))
        else _ZERO
    )
    overdue_total = quantize_money(
        sum((a.balance_due for a in unpaid_cc if a.is_overdue), _ZERO)
        + sum((b.balance_due for b in spec_bills if b.is_overdue), _ZERO)
        + overdue_rent,
        decimals=2,
    )
    overdue_days = [
        *[a.days_overdue for a in unpaid_cc if a.is_overdue and a.days_overdue is not None],
        *[b.days_overdue for b in spec_bills if b.is_overdue and b.days_overdue is not None],
        *([max(1, (ctx.ref_date - ctx.period_end).days)] if overdue_rent > _ZERO else []),
    ]
    any_paid_on_unpaid = (
        any(a.amount_paid > _ZERO for a in unpaid_cc)
        or any(b.balance_due > _ZERO and b.amount_paid > _ZERO for b in spec_bills)
        or (rent_summary is not None and rent_summary.status == "partially_paid")
    )

    return UnitFinancialSnapshot(
        unpaid_assessments=unpaid_cc,
        settled_assessments=settled_cc,
        specific_bills=spec_bills,
        rent_summary=rent_summary,
        common_charges_due=cc_due,
        specific_bills_due=sb_due,
        rent_due=rent_due,
        total_balance_due=total_due,
        pending_review_amount=pending_total,
        overdue_amount=overdue_total,
        has_overdue=overdue_total > _ZERO,
        max_days_overdue=max(overdue_days) if overdue_days else None,
        any_paid_on_unpaid=any_paid_on_unpaid,
        quick_action=_build_unit_quick_action(
            apt=apt,
            unpaid_assessments=unpaid_cc,
            specific_bills=spec_bills,
            rent_summary=rent_summary,
            ctx=ctx,
            has_unit_ownership=has_unit_ownership,
        ),
    )
