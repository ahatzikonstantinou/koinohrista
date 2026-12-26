"""Internal Silo-filtered pending-action evaluators for ``DashboardPresenter``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from app.domain.building import (
    ApartmentRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines import EngineValidationError, quantize_money, settle_specific_bill, zero_if_dust
from app.presenters._dashboard_models import PendingActionItem
from app.presenters._helpers import BuildingSiloScope
from app.presenters.context import SiloName
from app.repositories.interfaces import LedgerRepositoryPort

_ZERO = Decimal("0.00")
_BUILDING_TREASURY_TARGETS = frozenset(
    {"common_charge_assessment", "oil", "oil_buy_in", "reserve_fund", "opening_balance"}
)


def filter_visible_assessments(
    *,
    assessments: list[CommonChargeAssessmentRecord],
    scope: BuildingSiloScope,
    my_payer_ids: frozenset[int],
) -> list[CommonChargeAssessmentRecord]:
    """Filter assessments strictly by role Silo and tenant payer split."""
    if scope.effective_role == "tenant":
        filtered: list[CommonChargeAssessmentRecord] = []
        for assess in assessments:
            if assess.payer_responsibility != "tenant" or assess.lease_id not in scope.accessible_lease_ids:
                continue
            if my_payer_ids and assess.lease_payer_id is not None and assess.lease_payer_id not in my_payer_ids:
                continue
            filtered.append(assess)
        return filtered
    return [a for a in assessments if a.apartment_id in scope.visible_apartment_ids]


def evaluate_assessments(
    *,
    assessments: list[CommonChargeAssessmentRecord],
    stmt_by_id: dict[int, CommonChargeStatementRecord],
    verified_allocs_by_assessment: dict[int, Decimal],
    apt_by_id: dict[int, ApartmentRecord],
    leases_by_id: dict[int, LeaseRecord],
    payers_by_id: dict[int, LeasePayerRecord],
    owners_by_id: dict[int, UnitOwnerRecord],
    scope: BuildingSiloScope,
    currency: str,
    ref_date: date,
) -> tuple[Decimal, int, list[PendingActionItem]]:
    """Compute unpaid common-charge totals and overdue assessment pending items."""
    unpaid_total = _ZERO
    unpaid_count = 0
    overdue_actions: list[PendingActionItem] = []

    for assess in assessments:
        stmt = stmt_by_id.get(assess.statement_id)
        if stmt is None:
            continue
        a_cur = assess.currency or currency
        zero_c = quantize_money(Decimal("0"), currency=a_cur)
        alloc_paid = verified_allocs_by_assessment.get(assess.id, zero_c) if assess.id is not None else zero_c
        effective_paid = max(quantize_money(assess.amount_paid, currency=a_cur), alloc_paid)
        balance = zero_if_dust(quantize_money(assess.amount_due, currency=a_cur) - effective_paid)
        if balance <= zero_c:
            continue

        if a_cur == currency:
            unpaid_total = quantize_money(unpaid_total + balance, currency=currency)
        unpaid_count += 1

        due = assess.due_date or stmt.due_date
        if due is not None:
            is_overdue = due < ref_date
            days_overdue = (ref_date - due).days
        else:
            is_overdue = (stmt.year, stmt.month) < (ref_date.year, ref_date.month)
            days_overdue = max(1, (ref_date - date(stmt.year, stmt.month, 1)).days)

        if not is_overdue:
            continue

        apt = apt_by_id.get(assess.apartment_id)
        payer_name = _resolve_assessment_payer_name(
            assess=assess, leases_by_id=leases_by_id, payers_by_id=payers_by_id, owners_by_id=owners_by_id
        )
        can_expose_lease = "TENANCY_SILO" in scope.allowed_silos or "OWNERSHIP_SILO" in scope.allowed_silos
        lease_uuid = leases_by_id[assess.lease_id].public_uuid if can_expose_lease and assess.lease_id in leases_by_id else None

        if scope.effective_role == "tenant":
            is_ro, silo, route = scope.is_read_only, "TENANCY_SILO", "/portal/tenant"
        elif scope.effective_role in ("unit_owner", "co_owner", "property_manager"):
            is_ro = True if assess.payer_responsibility == "tenant" else (assess.apartment_id not in scope.writable_apartment_ids)
            silo, route = "BUILDING_SILO", "#common-charges"
        else:
            is_ro, silo, route = not scope.building_silo_write, "BUILDING_SILO", "#common-charges"

        overdue_actions.append(
            PendingActionItem(
                id=f"overdue_assessment:{assess.public_uuid}",
                action_type="overdue_assessment",
                silo=silo,
                severity="danger",
                title_key="dashboard.pending.overdue_assessment",
                title=apt.name if apt is not None else None,
                subtitle_key="dashboard.pending.overdue_assessment_subtitle",
                entity_type="assessment",
                entity_uuid=assess.public_uuid,
                apartment_uuid=apt.public_uuid if apt is not None else None,
                apartment_name=apt.name if apt is not None else None,
                lease_uuid=lease_uuid,
                payer_name=payer_name,
                payer_responsibility=assess.payer_responsibility,  # type: ignore[arg-type]
                billing_year=stmt.year,
                billing_month=stmt.month,
                amount=balance,
                currency=assess.currency or currency,
                due_date=due,
                days_overdue=days_overdue,
                is_read_only=is_ro,
                action_label_key="actions.view_statement" if is_ro else "actions.record_payment",
                route=route,
                guide_id="pending-overdue-assessment",
            )
        )
    return unpaid_total, unpaid_count, overdue_actions


def _resolve_assessment_payer_name(
    *,
    assess: CommonChargeAssessmentRecord,
    leases_by_id: dict[int, LeaseRecord],
    payers_by_id: dict[int, LeasePayerRecord],
    owners_by_id: dict[int, UnitOwnerRecord],
) -> str | None:
    if assess.lease_payer_id is not None and assess.lease_payer_id in payers_by_id:
        return payers_by_id[assess.lease_payer_id].payer_name
    if assess.unit_owner_id is not None and assess.unit_owner_id in owners_by_id:
        return owners_by_id[assess.unit_owner_id].owner_name
    if assess.lease_id is not None and assess.lease_id in leases_by_id:
        return leases_by_id[assess.lease_id].tenant_name
    return None


def filter_visible_specific_bills(
    *, all_bills: list[ExpenseBillRecord], scope: BuildingSiloScope, year: int, month: int
) -> list[ExpenseBillRecord]:
    """Filter issued ``standalone`` bills up to ``(year, month)`` by actor Silo."""
    candidates = [
        b
        for b in all_bills
        if b.collection_mode == "standalone"
        and b.status == "issued"
        and (b.billing_year, b.billing_month) <= (year, month)
    ]
    if scope.effective_role == "tenant":
        return [
            b
            for b in candidates
            if b.apartment_id in scope.visible_apartment_ids and b.payer_responsibility in ("tenant", "shared")
        ]
    if "OWNERSHIP_SILO" in scope.allowed_silos:
        return [b for b in candidates if b.apartment_id in scope.visible_apartment_ids]
    return [
        b
        for b in candidates
        if b.silo == "building"
        and b.payer_responsibility != "owner"
        and (b.apartment_id is None or b.apartment_id in scope.visible_apartment_ids)
    ]


def evaluate_specific_bills(
    *,
    bills: list[ExpenseBillRecord],
    apt_by_id: dict[int, ApartmentRecord],
    leases_by_id: dict[int, LeaseRecord],
    owners_by_apt: dict[int, list[UnitOwnerRecord]],
    payers_by_lease: dict[int, list[LeasePayerRecord]],
    all_payments: list[PaymentRecord],
    all_allocations: list[PaymentAllocationRecord],
    my_payer_ids: frozenset[int],
    scope: BuildingSiloScope,
    ledger_repo: LedgerRepositoryPort,
    currency: str,
    ref_date: date,
) -> tuple[Decimal, int, list[PendingActionItem]]:
    """Compute unpaid tracked ``specific_bill`` balances and pending items."""
    unpaid_total = _ZERO
    unpaid_count = 0
    actions: list[PendingActionItem] = []

    active_lease_by_apt: dict[int, LeaseRecord] = {}
    for ls in leases_by_id.values():
        if ls.is_active and ls.apartment_id not in active_lease_by_apt:
            active_lease_by_apt[ls.apartment_id] = ls

    for bill in bills:
        outstanding = _compute_specific_bill_outstanding(
            bill=bill,
            active_lease_by_apt=active_lease_by_apt,
            owners_by_apt=owners_by_apt,
            payers_by_lease=payers_by_lease,
            all_payments=all_payments,
            all_allocations=all_allocations,
            my_payer_ids=my_payer_ids,
            scope=scope,
            ledger_repo=ledger_repo,
        )
        b_cur = bill.base_currency or currency
        zero_c = quantize_money(Decimal("0"), currency=b_cur)
        if outstanding <= zero_c:
            continue

        if b_cur == currency:
            unpaid_total = quantize_money(unpaid_total + outstanding, currency=currency)
        unpaid_count += 1
        apt = apt_by_id.get(bill.apartment_id) if bill.apartment_id is not None else None
        is_overdue = bill.due_date is not None and bill.due_date < ref_date
        days_overdue = (ref_date - bill.due_date).days if is_overdue and bill.due_date else None

        if scope.effective_role == "tenant":
            silo: SiloName = "TENANCY_SILO"
            is_ro, route = scope.is_read_only, "/portal/tenant"
        elif bill.silo == "ownership" or bill.payer_responsibility == "owner" or "OWNERSHIP_SILO" in scope.allowed_silos:
            silo = "OWNERSHIP_SILO"
            is_ro = scope.is_read_only or (
                bill.apartment_id is not None and bill.apartment_id not in scope.writable_apartment_ids
            )
            route = "#expenses"
        else:
            silo = "BUILDING_SILO"
            is_ro, route = not scope.building_silo_write, "#expenses"

        actions.append(
            PendingActionItem(
                id=f"unpaid_specific_bill:{bill.public_uuid}",
                action_type="unpaid_specific_bill",
                silo=silo,
                severity="danger" if is_overdue else "warning",
                title_key="dashboard.pending.unpaid_specific_bill",
                title=bill.title,
                subtitle_key="dashboard.pending.unpaid_specific_bill_subtitle",
                entity_type="expense_bill",
                entity_uuid=bill.public_uuid,
                apartment_uuid=apt.public_uuid if apt is not None else None,
                apartment_name=apt.name if apt is not None else None,
                payer_responsibility=bill.payer_responsibility,  # type: ignore[arg-type]
                billing_year=bill.billing_year,
                billing_month=bill.billing_month,
                amount=outstanding,
                currency=bill.base_currency or currency,
                due_date=bill.due_date,
                days_overdue=days_overdue,
                is_read_only=is_ro,
                action_label_key="actions.view_bill" if is_ro else "actions.record_payment",
                route=route,
                guide_id="pending-specific-bill",
            )
        )
    return unpaid_total, unpaid_count, actions


def _compute_specific_bill_outstanding(
    *,
    bill: ExpenseBillRecord,
    active_lease_by_apt: dict[int, LeaseRecord],
    owners_by_apt: dict[int, list[UnitOwnerRecord]],
    payers_by_lease: dict[int, list[LeasePayerRecord]],
    all_payments: list[PaymentRecord],
    all_allocations: list[PaymentAllocationRecord],
    my_payer_ids: frozenset[int],
    scope: BuildingSiloScope,
    ledger_repo: LedgerRepositoryPort,
) -> Decimal:
    if bill.id is None:
        return zero_if_dust(bill.amount_base)
    if bill.apartment_id is not None:
        lease = active_lease_by_apt.get(bill.apartment_id)
        payers = payers_by_lease.get(lease.id, []) if lease and lease.id else []
        try:
            settlement = settle_specific_bill(
                bill,
                unit_owners=owners_by_apt.get(bill.apartment_id, []),
                lease=lease,
                lease_payers=payers,
                payments=all_payments,
                allocations=all_allocations,
                apartment_id=bill.apartment_id,
                fallback_closed_to_owner=True,
            )
            lease_payer_ids = {p.id for p in payers if p.id is not None}
            if scope.effective_role == "tenant" and my_payer_ids and (my_payer_ids & lease_payer_ids):
                if any(ps.share.lease_payer_id is not None for ps in settlement.payer_settlements):
                    return zero_if_dust(
                        sum(
                            (ps.balance_due for ps in settlement.payer_settlements if ps.share.lease_payer_id in my_payer_ids),
                            _ZERO,
                        )
                    )
            return zero_if_dust(settlement.total_balance_due)
        except EngineValidationError:
            pass
    return zero_if_dust(ledger_repo.get_specific_bill_outstanding(bill.id, organization_id=bill.organization_id))


def build_upcoming_reminders(
    *,
    all_bills: list[ExpenseBillRecord],
    apt_by_id: dict[int, ApartmentRecord],
    scope: BuildingSiloScope,
    currency: str,
    year: int,
    month: int,
    ref_date: date,
) -> list[PendingActionItem]:
    """Collect active ``reminder_start_date`` alerts filtered by role Silo."""
    if scope.effective_role == "tenant":
        return []
    actions: list[PendingActionItem] = []
    for bill in all_bills:
        if bill.status == "void" or bill.reminder_start_date is None or bill.provider_paid_date is not None:
            continue
        if bill.reminder_start_date > ref_date or (bill.billing_year, bill.billing_month) < (year, month):
            continue
        if (
            bill.collection_mode == "standalone"
            and bill.status == "issued"
            and (bill.billing_year, bill.billing_month) <= (year, month)
        ):
            continue

        if "OWNERSHIP_SILO" in scope.allowed_silos:
            if bill.apartment_id not in scope.visible_apartment_ids:
                continue
            silo: SiloName = "OWNERSHIP_SILO"
            is_ro = scope.is_read_only or (
                bill.apartment_id is not None and bill.apartment_id not in scope.writable_apartment_ids
            )
        else:
            if bill.silo != "building" or (bill.collection_mode == "standalone" and bill.payer_responsibility == "owner"):
                continue
            silo, is_ro = "BUILDING_SILO", not scope.building_silo_write

        apt = apt_by_id.get(bill.apartment_id) if bill.apartment_id is not None else None
        soon = bill.due_date is not None and (bill.due_date - ref_date).days <= 7
        actions.append(
            PendingActionItem(
                id=f"upcoming_reminder:{bill.public_uuid}",
                action_type="upcoming_reminder",
                silo=silo,
                severity="warning" if soon else "info",
                title_key="dashboard.pending.upcoming_reminder",
                title=bill.title,
                subtitle_key="dashboard.pending.upcoming_reminder_subtitle",
                entity_type="expense_bill",
                entity_uuid=bill.public_uuid,
                apartment_uuid=apt.public_uuid if apt is not None else None,
                apartment_name=apt.name if apt is not None else None,
                payer_responsibility=bill.payer_responsibility,  # type: ignore[arg-type]
                billing_year=bill.billing_year,
                billing_month=bill.billing_month,
                amount=quantize_money(bill.amount_base, decimals=2),
                currency=bill.base_currency or currency,
                due_date=bill.due_date,
                reminder_start_date=bill.reminder_start_date,
                is_read_only=is_ro,
                action_label_key="actions.view_bill",
                route="#expenses",
                guide_id="pending-upcoming-reminder",
            )
        )
    return actions


def evaluate_pending_review_payments(
    *,
    all_payments: list[PaymentRecord],
    allocs_by_payment: dict[int, list[PaymentAllocationRecord]],
    bill_by_id: dict[int, ExpenseBillRecord],
    apt_by_id: dict[int, ApartmentRecord],
    leases_by_id: dict[int, LeaseRecord],
    payers_by_id: dict[int, LeasePayerRecord],
    owners_by_id: dict[int, UnitOwnerRecord],
    scope: BuildingSiloScope,
    currency: str,
) -> tuple[Decimal, int, list[PendingActionItem]]:
    """Collect ``pending_review`` payments strictly for authorized review roles."""
    if scope.is_read_only or scope.effective_role == "tenant":
        return _ZERO, 0, []

    total = _ZERO
    count = 0
    actions: list[PendingActionItem] = []
    is_building_reviewer = scope.effective_role in ("building_admin", "org_admin") and scope.building_silo_write
    is_owner_reviewer = scope.effective_role in ("unit_owner", "co_owner", "property_manager")

    for pmt in all_payments:
        if pmt.verification_status != "pending_review":
            continue
        p_allocs = allocs_by_payment.get(pmt.id, []) if pmt.id is not None else []
        has_combined = pmt.payment_domain == "combined"
        has_rent = pmt.payment_domain == "rent" or any(
            a.target_type == "rent" or a.payment_domain == "rent" for a in p_allocs
        )
        spec_bills = [
            bill_by_id[a.expense_bill_id]
            for a in p_allocs
            if a.target_type == "specific_bill" and a.expense_bill_id in bill_by_id
        ]
        has_owner_spec = any(
            sb.silo == "ownership" or (sb.collection_mode == "standalone" and sb.payer_responsibility == "owner")
            for sb in spec_bills
        ) or (pmt.payment_domain == "private_bill" and not spec_bills and pmt.beneficiary_type == "unit_owner")
        has_non_owner_spec = any(sb.silo == "building" and sb.payer_responsibility != "owner" for sb in spec_bills)
        has_building_target = (
            (not p_allocs and pmt.payment_domain == "common_charges")
            or any(a.target_type in _BUILDING_TREASURY_TARGETS for a in p_allocs)
        )

        included = False
        silo: SiloName = "BUILDING_SILO"
        if (
            is_building_reviewer
            and not has_combined
            and (has_building_target or has_non_owner_spec)
            and not has_rent
            and not has_owner_spec
        ):
            included, silo = True, "BUILDING_SILO"
        elif (
            is_owner_reviewer
            and not has_combined
            and pmt.apartment_id in scope.writable_apartment_ids
            and (has_rent or has_owner_spec or bool(spec_bills))
        ):
            included, silo = True, "OWNERSHIP_SILO"
        if not included:
            continue

        p_cur = pmt.base_currency or currency
        amt = quantize_money(pmt.amount_base, currency=p_cur)
        if p_cur == currency:
            total = quantize_money(total + amt, currency=currency)
        count += 1
        apt = apt_by_id.get(pmt.apartment_id)
        payer_name = (
            payers_by_id[pmt.lease_payer_id].payer_name
            if pmt.lease_payer_id in payers_by_id
            else (
                owners_by_id[pmt.unit_owner_id].owner_name
                if pmt.unit_owner_id in owners_by_id
                else (leases_by_id[pmt.lease_id].tenant_name if pmt.lease_id in leases_by_id else None)
            )
        )
        can_expose_lease = "TENANCY_SILO" in scope.allowed_silos or "OWNERSHIP_SILO" in scope.allowed_silos
        actions.append(
            PendingActionItem(
                id=f"pending_review_payment:{pmt.public_uuid}",
                action_type="pending_review_payment",
                silo=silo,
                severity="warning",
                title_key="dashboard.pending.pending_review_payment",
                title=pmt.reference_code or (apt.name if apt is not None else None),
                subtitle_key="dashboard.pending.pending_review_payment_subtitle",
                entity_type="payment",
                entity_uuid=pmt.public_uuid,
                apartment_uuid=apt.public_uuid if apt is not None else None,
                apartment_name=apt.name if apt is not None else None,
                lease_uuid=leases_by_id[pmt.lease_id].public_uuid if can_expose_lease and pmt.lease_id in leases_by_id else None,
                payer_name=payer_name,
                billing_year=pmt.payment_date.year,
                billing_month=pmt.payment_date.month,
                amount=amt,
                currency=pmt.base_currency or currency,
                due_date=pmt.payment_date,
                is_read_only=False,
                action_label_key="actions.verify_payment",
                route="#payments",
                guide_id="pending-review-payment",
            )
        )
    return total, count, actions
