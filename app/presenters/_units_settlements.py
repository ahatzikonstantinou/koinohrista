"""Internal specific-bill, rent-summary, and quick-action evaluators for ``UnitsPresenter``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from app.domain.building import ApartmentRecord, LeaseRecord
from app.engines import (
    EngineValidationError,
    quantize_money,
    settle_specific_bill,
    zero_if_dust,
)
from app.presenters._units_assessments import derive_settlement_status, evaluate_unit_assessments
from app.presenters._units_loader import BuildingLedgerBundle, UnitRentShare
from app.presenters._units_models import (
    QuickActionTargetType,
    QuickRentTarget,
    SpecificBillDueItem,
    SpecificBillPayerSettlementItem,
    UnitPayerBalanceSummary,
    UnitRentCycleViewModel,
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
    period_rent_summary: UnitRentSummaryViewModel | None
    quick_rent_targets: tuple[QuickRentTarget, ...]
    payer_balances: tuple[UnitPayerBalanceSummary, ...]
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


def _pick_lease_for_bill_strict(apt_leases: Sequence[LeaseRecord], bill_ref_date: date) -> LeaseRecord | None:
    for ls in apt_leases:
        if ls.is_active and ls.start_date <= bill_ref_date and (ls.end_date is None or ls.end_date >= bill_ref_date):
            return ls
    for ls in apt_leases:
        if ls.start_date <= bill_ref_date and (ls.end_date is None or ls.end_date >= bill_ref_date):
            return ls
    return None


def _pick_lease_for_bill(apt_leases: Sequence[LeaseRecord], bill_ref_date: date) -> LeaseRecord | None:
    strict = _pick_lease_for_bill_strict(apt_leases, bill_ref_date)
    if strict is not None:
        return strict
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
        if b.collection_mode == "standalone"
        and b.status == "issued"
        and (
            b.apartment_id == apt.id
            or (
                b.apartment_id is None
                and any(ea.apartment_id == apt.id for ea in ctx.expense_allocations_by_bill.get(b.id, ()))
            )
        )
        and (b.billing_year, b.billing_month) <= (ctx.year, ctx.month)
        and (b.payer_responsibility in ("tenant", "shared") if ctx.scope.effective_role == "tenant" else (has_unit_ownership or b.payer_responsibility != "owner"))
    ]

    apt_owners_all = ctx.owners_by_apt.get(apt.id, ())
    apt_leases_by_id = {ls.id: ls for ls in apt_leases if ls.id is not None}
    is_tenant = ctx.scope.effective_role == "tenant"
    items: list[SpecificBillDueItem] = []

    for bill in candidates:
        bill_ref = bill.bill_date or date(bill.billing_year, bill.billing_month, 1)
        stored_allocs = (
            tuple(ea for ea in ctx.expense_allocations_by_bill.get(bill.id, ()) if ea.apartment_id == apt.id)
            if bill.id is not None
            else ()
        )
        if is_tenant:
            if bill.lease_id is not None and bill.lease_id not in ctx.scope.accessible_lease_ids:
                continue
            if stored_allocs:
                tenant_eas = [
                    ea for ea in stored_allocs
                    if ea.payer_responsibility == "tenant"
                    and (ea.lease_id is None or ea.lease_id in ctx.scope.accessible_lease_ids)
                ]
                if not tenant_eas:
                    continue
                if ctx.my_payer_ids:
                    matched_eas = [ea for ea in tenant_eas if ea.lease_payer_id in ctx.my_payer_ids]
                    if matched_eas or any(ea.lease_payer_id is not None for ea in tenant_eas):
                        if not matched_eas:
                            continue
            elif bill.lease_id is None:
                if _pick_lease_for_bill_strict(apt_leases, bill_ref) is None:
                    continue

        if bill.lease_id is not None:
            lease = apt_leases_by_id.get(bill.lease_id)
        else:
            lease = _pick_lease_for_bill_strict(apt_leases, bill_ref) if is_tenant else _pick_lease_for_bill(apt_leases, bill_ref)
        payers = ctx.payers_by_lease.get(lease.id, []) if lease is not None and lease.id is not None else []
        lease_payer_ids = {p.id for p in payers if p.id is not None}

        payer_items: list[SpecificBillPayerSettlementItem] = []
        total_bill_amt = quantize_money(bill.amount_base, decimals=2)
        entry_dir: Literal["charge", "refund"] = "refund" if bill.entry_direction == "refund" else "charge"

        try:
            settlement = settle_specific_bill(
                bill,
                unit_owners=apt_owners_all,
                lease=lease,
                lease_payers=payers,
                expense_allocations=stored_allocs or None,
                payments=ctx.all_payments,
                allocations=ctx.all_allocations,
                apartment_id=apt.id,
                fallback_closed_to_owner=True,
            )
            total_bill_amt = settlement.total_amount_base
            filtered_ps = list(settlement.payer_settlements)
            if is_tenant:
                filtered_ps = [
                    ps for ps in filtered_ps
                    if ps.share.payer_responsibility == "tenant"
                    and (ps.share.lease_id is None or ps.share.lease_id in ctx.scope.accessible_lease_ids)
                ]
                if ctx.my_payer_ids:
                    has_payer_ref = any(ps.share.lease_payer_id is not None for ps in filtered_ps)
                    if has_payer_ref or (ctx.my_payer_ids & lease_payer_ids):
                        matched = [ps for ps in filtered_ps if ps.share.lease_payer_id in ctx.my_payer_ids]
                        if matched or has_payer_ref:
                            filtered_ps = matched
                if not filtered_ps:
                    continue

            amt_due = quantize_money(sum((ps.share.amount_due for ps in filtered_ps), _ZERO), decimals=2)
            amt_paid = quantize_money(sum((ps.verified_paid for ps in filtered_ps), _ZERO), decimals=2)
            pend_amt = quantize_money(sum((ps.pending_review_amount for ps in filtered_ps), _ZERO), decimals=2)
            bal_due = max(_ZERO, zero_if_dust(sum((ps.balance_due for ps in filtered_ps), _ZERO)))
            status = derive_settlement_status(amt_due, amt_paid, bal_due)

            for ps in filtered_ps:
                lp_uuid = (
                    ctx.payers_by_id[ps.share.lease_payer_id].public_uuid
                    if ps.share.lease_payer_id in ctx.payers_by_id and (is_tenant or has_unit_ownership)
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

        is_overdue = entry_dir != "refund" and bal_due > _ZERO and bill.due_date is not None and bill.due_date < ctx.ref_date
        days_overdue = (ctx.ref_date - bill.due_date).days if is_overdue and bill.due_date is not None else None

        if is_tenant:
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
        bill_lease_uuid = (
            lease.public_uuid
            if lease is not None and (is_tenant or has_unit_ownership)
            else None
        )
        items.append(
            SpecificBillDueItem(
                bill_uuid=bill.public_uuid,
                title=bill.title,
                payer_responsibility=resp,
                lease_uuid=bill_lease_uuid,
                entry_direction=entry_dir,
                origin_type=bill.origin_type,
                manual_override=bill.manual_override,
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
                can_record_payment=(not is_ro and bal_due > _ZERO and entry_dir != "refund"),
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
    shares: Sequence[UnitRentShare], *, can_pay: bool, has_targets: bool,
) -> UnitRentSummaryViewModel | None:
    if not shares:
        return None

    latest = max(shares, key=lambda row: (row.charge.period_start, row.charge.id or 0))
    amount_due = sum((row.amount_due for row in shares), _ZERO)
    paid = sum((row.verified_paid for row in shares), _ZERO)
    balance = sum((row.balance for row in shares), _ZERO)
    return UnitRentSummaryViewModel(
        lease_uuid=latest.lease.public_uuid,
        tenant_name=latest.lease.tenant_name,
        start_date=latest.lease.start_date,
        end_date=latest.lease.end_date,
        is_owner_occupied=latest.lease.is_owner_occupied,
        currency=latest.charge.currency,
        monthly_rent=latest.charge.contractual_amount,
        amount_due=amount_due,
        amount_paid=paid,
        pending_review_amount=sum((row.pending for row in shares), _ZERO),
        balance_due=balance,
        status=derive_settlement_status(
            amount_due or balance, sum((max(_ZERO, row.verified_paid + row.settled) for row in shares), _ZERO), balance,
        ),
        is_read_only=not can_pay,
        can_record_payment=has_targets,
        cycles=tuple(_build_unit_rent_cycle(row, can_pay=can_pay) for row in shares),
    )


def _build_unit_rent_cycle(row: UnitRentShare, *, can_pay: bool) -> UnitRentCycleViewModel:
    """Project a loaded rent share without querying the repository again."""
    return UnitRentCycleViewModel(
        charge_uuid=row.charge.public_uuid,
        lease_uuid=row.lease.public_uuid,
        lease_payer_uuid=row.payer.public_uuid,
        payer_name=row.payer.payer_name,
        period_start=row.charge.period_start,
        period_end=row.charge.period_end,
        due_date=row.due_date,
        amount_due=row.amount_due,
        amount_paid=row.verified_paid,
        pending_review_amount=row.pending,
        settled_amount=row.settled,
        balance_due=row.balance,
        currency=row.charge.currency,
        is_overdue=row.days_overdue > 0 and row.balance > _ZERO,
        days_overdue=row.days_overdue or None,
        can_record_payment=can_pay and row.balance > _ZERO,
    )


def _build_quick_rent_targets(
    shares: Sequence[UnitRentShare], *, period_start: date,
) -> tuple[QuickRentTarget, ...]:
    return tuple(
        QuickRentTarget(
            charge_uuid=row.charge.public_uuid,
            lease_uuid=row.lease.public_uuid,
            lease_payer_uuid=row.payer.public_uuid,
            payer_name=row.payer.payer_name,
            period_start=row.charge.period_start,
            balance_due=row.balance,
            currency=row.charge.currency,
        )
        for row in shares
        if row.balance > _ZERO and (row.charge.coverage_to or row.charge.period_end) > period_start
    )


def _build_unit_quick_action(
    *,
    apt: ApartmentRecord,
    unpaid_assessments: tuple[UnpaidPeriodAssessmentItem, ...],
    specific_bills: tuple[SpecificBillDueItem, ...],
    ctx: BuildingLedgerBundle,
    has_unit_ownership: bool,
) -> UnitQuickActionViewModel | None:
    assert apt.id is not None
    writable_cc = [a for a in unpaid_assessments if a.can_record_payment and a.balance_due > _ZERO]
    writable_sb = [
        b for b in specific_bills
        if b.entry_direction != "refund" and b.can_record_payment and b.balance_due > _ZERO
    ]
    cc_amt = quantize_money(sum((a.balance_due for a in writable_cc), _ZERO), decimals=2)
    sb_amt = quantize_money(sum((b.balance_due for b in writable_sb), _ZERO), decimals=2)
    writable_total = quantize_money(cc_amt + sb_amt, decimals=2)
    if writable_total <= _ZERO:
        return None

    active_buckets = (1 if cc_amt > _ZERO else 0) + (1 if sb_amt > _ZERO else 0)
    target_type: QuickActionTargetType = "mixed"
    target_uuid: str | None = None
    if active_buckets == 1:
        if cc_amt > _ZERO:
            target_type = "common_charge_assessment"
            target_uuid = writable_cc[0].assessment_uuid if len(writable_cc) == 1 else None
        elif sb_amt > _ZERO:
            target_type = "specific_bill"
            target_uuid = writable_sb[0].bill_uuid if len(writable_sb) == 1 else None

    if ctx.scope.effective_role == "tenant":
        silo: SiloName = "TENANCY_SILO"
    elif has_unit_ownership and sb_amt > _ZERO:
        silo = "OWNERSHIP_SILO"
    else:
        silo = "BUILDING_SILO"

    apt_pmts = [p for p in ctx.all_payments if p.apartment_id == apt.id and p.verification_status == "verified" and p.payment_domain != "rent"]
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


def _build_unit_payer_balances(
    *,
    apt: ApartmentRecord,
    leases_by_id: dict[int, LeaseRecord],
    unpaid_cc: Sequence[UnpaidPeriodAssessmentItem],
    spec_bills: Sequence[SpecificBillDueItem],
    rent_shares: Sequence[UnitRentShare],
    ctx: BuildingLedgerBundle,
    has_unit_ownership: bool,
) -> tuple[UnitPayerBalanceSummary, ...]:
    """Aggregate debts and credits strictly per obligor & currency (never net across people)."""
    assert apt.id is not None
    is_tenant = ctx.scope.effective_role == "tenant"
    KeyT = tuple[Literal["tenant", "owner"], str | None, str | None, str]
    names: dict[KeyT, str] = {}
    lease_uuids: dict[KeyT, str | None] = {}
    cc_due: dict[KeyT, Decimal] = defaultdict(Decimal)
    sb_due: dict[KeyT, Decimal] = defaultdict(Decimal)
    rt_due: dict[KeyT, Decimal] = defaultdict(Decimal)
    free_cr: dict[KeyT, Decimal] = defaultdict(Decimal)
    restr_cr: dict[KeyT, Decimal] = defaultdict(Decimal)

    for a in unpaid_cc:
        if a.balance_due <= _ZERO:
            continue
        key: KeyT = (a.payer_responsibility, a.lease_payer_uuid, a.unit_owner_uuid, a.currency)
        cc_due[key] += a.balance_due
        if a.payer_name:
            names[key] = a.payer_name
        if a.lease_uuid:
            lease_uuids[key] = a.lease_uuid

    for b in spec_bills:
        if b.entry_direction == "refund" or b.balance_due <= _ZERO:
            continue
        for ps in b.payer_settlements:
            if ps.balance_due <= _ZERO:
                continue
            key = (ps.payer_responsibility, ps.lease_payer_uuid, ps.unit_owner_uuid, ps.currency or b.currency)
            sb_due[key] += ps.balance_due
            if ps.payer_name:
                names[key] = ps.payer_name
            if b.lease_uuid:
                lease_uuids[key] = b.lease_uuid

    for row in rent_shares:
        if row.balance <= _ZERO:
            continue
        key = ("tenant", row.payer.public_uuid, None, row.charge.currency)
        rt_due[key] += row.balance
        names[key] = row.payer.payer_name
        lease_uuids[key] = row.lease.public_uuid

    apt_sources = ctx.credit_sources_by_apt.get(apt.id, ())
    reversed_source_ids = {s.reverses_source_id for s in apt_sources if s.reverses_source_id is not None}
    for src in apt_sources:
        rel = src.relationship
        if src.reverses_source_id is not None or (src.id is not None and src.id in reversed_source_ids):
            continue
        if rel.silo == "ownership" and not has_unit_ownership:
            continue
        if is_tenant:
            if rel.payer_responsibility != "tenant" or rel.lease_id not in ctx.scope.accessible_lease_ids:
                continue
            if ctx.my_payer_ids and rel.lease_payer_id not in ctx.my_payer_ids:
                continue
        if rel.payer_responsibility == "owner" and not has_unit_ownership:
            continue

        entries = ctx.credit_entries_by_source.get(src.id, ()) if src.id is not None else ()
        used = sum((e.amount for e in entries if e.entry_type in ("application", "refund")), _ZERO)
        rev = sum((e.amount for e in entries if e.entry_type == "reversal"), _ZERO)
        avail = max(_ZERO, quantize_money(src.original_amount - used + rev, currency=src.currency))
        if avail <= _ZERO:
            continue

        resp: Literal["tenant", "owner"] = "owner" if rel.payer_responsibility == "owner" else "tenant"
        lp_rec = ctx.payers_by_id.get(rel.lease_payer_id) if rel.lease_payer_id is not None else None
        own_rec = ctx.owners_by_id.get(rel.unit_owner_id) if rel.unit_owner_id is not None else None
        ls_rec = leases_by_id.get(rel.lease_id) if rel.lease_id is not None else None
        lp_uuid = lp_rec.public_uuid if lp_rec is not None else None
        own_uuid = own_rec.public_uuid if own_rec is not None else None
        p_name = lp_rec.payer_name if lp_rec is not None else (own_rec.owner_name if own_rec is not None else (ls_rec.tenant_name if ls_rec is not None else ""))

        key = (resp, lp_uuid, own_uuid, src.currency)
        if src.is_restricted:
            restr_cr[key] += avail
        else:
            free_cr[key] += avail
        if p_name:
            names[key] = p_name
        if ls_rec is not None:
            lease_uuids[key] = ls_rec.public_uuid

    all_keys = set(cc_due) | set(sb_due) | set(rt_due) | set(free_cr) | set(restr_cr)
    rows_out: list[UnitPayerBalanceSummary] = []
    for key in all_keys:
        resp, lp_uuid, own_uuid, cur = key
        c_amt = quantize_money(cc_due.get(key, _ZERO), currency=cur)
        s_amt = quantize_money(sb_due.get(key, _ZERO), currency=cur)
        r_amt = quantize_money(rt_due.get(key, _ZERO), currency=cur)
        f_amt = quantize_money(free_cr.get(key, _ZERO), currency=cur)
        x_amt = quantize_money(restr_cr.get(key, _ZERO), currency=cur)
        rows_out.append(
            UnitPayerBalanceSummary(
                payer_responsibility=resp,
                payer_name=names.get(key) or "—",
                lease_uuid=lease_uuids.get(key),
                lease_payer_uuid=lp_uuid,
                unit_owner_uuid=own_uuid,
                common_charges_due=c_amt,
                specific_bills_due=s_amt,
                rent_due=r_amt,
                total_due=quantize_money(c_amt + s_amt + r_amt, currency=cur),
                free_credit_available=f_amt,
                restricted_credit_amount=x_amt,
                currency=cur,
            )
        )
    rows_out.sort(key=lambda r: (0 if r.payer_responsibility == "tenant" else 1, r.payer_name.casefold(), r.currency, r.lease_payer_uuid or r.unit_owner_uuid or ""))
    return tuple(rows_out)


def evaluate_unit_financials(
    *,
    apt: ApartmentRecord,
    apt_leases: Sequence[LeaseRecord],
    ctx: BuildingLedgerBundle,
    has_unit_ownership: bool,
    ledger_repo: LedgerRepositoryPort,
    include_breakdown: bool,
    can_pay_rent: bool = False,
    can_pay_common_charges: bool | None = None,
) -> UnitFinancialSnapshot:
    """Compute Silo-isolated financial summary, assessments, specific bills, and quick action."""
    leases_by_id = {ls.id: ls for ls in apt_leases if ls.id is not None}
    unpaid_cc, settled_cc = evaluate_unit_assessments(
        apt=apt, leases_by_id=leases_by_id, ctx=ctx, has_unit_ownership=has_unit_ownership, include_breakdown=include_breakdown
    )
    if can_pay_common_charges is not None:
        unpaid_cc = tuple(item.model_copy(update={
            "can_record_payment": can_pay_common_charges,
            "is_read_only": not can_pay_common_charges,
        }) for item in unpaid_cc)
    spec_bills = _evaluate_unit_specific_bills(
        apt=apt, apt_leases=apt_leases, ctx=ctx, has_unit_ownership=has_unit_ownership, ledger_repo=ledger_repo
    )
    rent_shares = ctx.rent_shares_by_apt.get(apt.id, ())
    quick_rent_targets = _build_quick_rent_targets(rent_shares, period_start=ctx.period_start) if can_pay_rent else ()
    rent_summary = _build_unit_rent_summary(
        rent_shares, can_pay=can_pay_rent, has_targets=bool(quick_rent_targets),
    )
    period_rent_summary = None
    if include_breakdown:
        period_shares = [
            row for row in rent_shares
            if (row.charge.coverage_to or row.charge.period_end) > ctx.period_start
            and (row.charge.coverage_from or row.charge.period_start) <= ctx.period_end
        ]
        period_rent_summary = _build_unit_rent_summary(
            period_shares, can_pay=can_pay_rent, has_targets=bool(quick_rent_targets),
        )
    payer_balances = _build_unit_payer_balances(
        apt=apt,
        leases_by_id=leases_by_id,
        unpaid_cc=unpaid_cc,
        spec_bills=spec_bills,
        rent_shares=rent_shares,
        ctx=ctx,
        has_unit_ownership=has_unit_ownership,
    )

    cc_due = quantize_money(sum((a.balance_due for a in unpaid_cc), _ZERO), decimals=2)
    sb_due = quantize_money(
        sum((b.balance_due for b in spec_bills if b.entry_direction != "refund" and b.balance_due > _ZERO), _ZERO),
        decimals=2,
    )
    rent_due = (
        rent_summary.balance_due
        if rent_summary is not None
        else (_ZERO if (ctx.scope.effective_role == "tenant" or has_unit_ownership) else None)
    )
    total_due = quantize_money(cc_due + sb_due + (rent_due or _ZERO), currency=ctx.currency)

    pending_total = quantize_money(
        sum((a.pending_review_amount for a in (*unpaid_cc, *settled_cc)), _ZERO)
        + sum((b.pending_review_amount for b in spec_bills if b.entry_direction != "refund"), _ZERO)
        + (rent_summary.pending_review_amount if rent_summary is not None else _ZERO),
        currency=ctx.currency,
    )

    overdue_rent = [row for row in rent_shares if row.balance > _ZERO and row.days_overdue > 0]
    overdue_total = quantize_money(
        sum((a.balance_due for a in unpaid_cc if a.is_overdue), _ZERO)
        + sum((b.balance_due for b in spec_bills if b.entry_direction != "refund" and b.is_overdue), _ZERO)
        + sum((row.balance for row in overdue_rent), _ZERO),
        currency=ctx.currency,
    )
    overdue_days = [
        *[a.days_overdue for a in unpaid_cc if a.is_overdue and a.days_overdue is not None],
        *[b.days_overdue for b in spec_bills if b.entry_direction != "refund" and b.is_overdue and b.days_overdue is not None],
        *[row.days_overdue for row in overdue_rent],
    ]
    any_paid_on_unpaid = (
        any(a.amount_paid > _ZERO for a in unpaid_cc)
        or any(b.entry_direction != "refund" and b.balance_due > _ZERO and b.amount_paid > _ZERO for b in spec_bills)
        or any(row.balance > _ZERO and row.verified_paid + row.settled > _ZERO for row in rent_shares)
    )

    return UnitFinancialSnapshot(
        unpaid_assessments=unpaid_cc,
        settled_assessments=settled_cc,
        specific_bills=spec_bills,
        rent_summary=rent_summary,
        period_rent_summary=period_rent_summary,
        quick_rent_targets=quick_rent_targets,
        payer_balances=payer_balances,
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
            ctx=ctx,
            has_unit_ownership=has_unit_ownership,
        ),
    )
