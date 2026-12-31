"""Internal statement-breakdown & period-assessment evaluators for ``UnitsPresenter``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from app.domain.building import (
    AllocationProfileRecord,
    ApartmentRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import CommonChargeAssessmentRecord, CommonChargeStatementRecord, ExpenseBillRecord
from app.engines import (
    EngineValidationError,
    MonthlyActualStatementResult,
    build_monthly_actual_statement,
    quantize_money,
    zero_if_dust,
)
from app.engines._billing_rules import index_profiles
from app.presenters._units_loader import BuildingLedgerBundle
from app.presenters._units_models import (
    SettlementStatus,
    StatementExpenseBreakdownLine,
    UnpaidPeriodAssessmentItem,
)
from app.presenters.context import SiloName

_ZERO = Decimal("0.00")


def derive_settlement_status(
    amount_due: Decimal, effective_paid: Decimal, balance: Decimal
) -> SettlementStatus:
    """Derive ``unpaid | partially_paid | paid`` from due, verified paid, and balance."""
    if amount_due == _ZERO or balance <= _ZERO:
        return "paid"
    if effective_paid > _ZERO:
        return "partially_paid"
    return "unpaid"


def is_owner_active_on(owner: UnitOwnerRecord, on_date: date) -> bool:
    """Return True if ``owner`` is active on ``on_date``."""
    if not owner.is_active:
        return False
    if owner.valid_from is not None and owner.valid_from > on_date:
        return False
    if owner.valid_to is not None and owner.valid_to < on_date:
        return False
    return True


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


def _classify_display_group(
    bill: ExpenseBillRecord,
    profile: AllocationProfileRecord | None,
) -> tuple[int, Literal["general", "heating"]]:
    if bill.origin_type in ("oil_purchase", "oil_move_in", "oil_move_out"):
        return 2, "heating"
    prof_code = (profile.code or "").strip().lower() if profile is not None else ""
    if prof_code in ("heating", "oil"):
        return 2, "heating"
    if prof_code == "elevator":
        return 1, "general"
    return 0, "general"


def build_statement_expense_breakdown(
    *,
    stmt: CommonChargeStatementRecord,
    apt: ApartmentRecord,
    payer_responsibility: Literal["tenant", "owner"],
    ctx: BuildingLedgerBundle,
) -> tuple[StatementExpenseBreakdownLine, ...]:
    """Build strictly read-only monthly-sheet expense breakdown lines (zero per-bill FIFO)."""
    if apt.id is None:
        return ()

    stmt_bills = [
        b
        for b in ctx.all_bills
        if b.collection_mode == "common_charges"
        and b.silo == "building"
        and b.status == "issued"
        and (
            (stmt.id is not None and b.common_charge_statement_id == stmt.id)
            or (
                b.common_charge_statement_id is None
                and b.billing_year == stmt.year
                and b.billing_month == stmt.month
            )
        )
    ]
    if not stmt_bills:
        return ()

    cache_key = (stmt.year, stmt.month)
    if cache_key not in ctx.statement_cache:
        computed: MonthlyActualStatementResult | None = None
        if ctx.effective_config.billing_model == "monthly_actual" and ctx.all_apartments:
            period_bills = [
                b for b in stmt_bills if b.billing_year == stmt.year and b.billing_month == stmt.month
            ]
            if period_bills:
                valid_statuses = {"draft", "issued", "partially_paid", "paid", "void"}
                stmt_status = stmt.status if stmt.status in valid_statuses else "draft"
                try:
                    computed = build_monthly_actual_statement(
                        building=ctx.building,
                        apartments=ctx.all_apartments,
                        occupancy_periods=ctx.occupancy_periods,
                        bills=period_bills,
                        year=stmt.year,
                        month=stmt.month,
                        profiles=ctx.profiles,
                        country_config=ctx.effective_config,
                        statement_status=stmt_status,
                        reference_date=None,
                    )
                except EngineValidationError:
                    computed = None
        ctx.statement_cache[cache_key] = computed

    cached_stmt = ctx.statement_cache[cache_key]
    if cached_stmt is not None:
        apt_stmt = cached_stmt.by_apartment().get(apt.id)
        if apt_stmt is not None:
            has_matching = any(
                (ln.tenant_charge if payer_responsibility == "tenant" else ln.owner_charge) > _ZERO
                for ln in apt_stmt.visible_lines
            )
            lines: list[StatementExpenseBreakdownLine] = []
            for ln in apt_stmt.visible_lines:
                share_amt = ln.tenant_charge if payer_responsibility == "tenant" else ln.owner_charge
                if has_matching and share_amt <= _ZERO:
                    continue
                eff_amt = share_amt if has_matching else ln.total_charge
                lines.append(
                    StatementExpenseBreakdownLine(
                        bill_uuid=ln.bill.public_uuid,
                        title=ln.bill.title,
                        origin_type=ln.bill.origin_type,
                        collection_mode="common_charges",
                        display_group=ln.display_group,
                        bill_total_amount=quantize_money(ln.bill.amount_base, decimals=2),
                        apartment_share_amount=quantize_money(eff_amt, decimals=2),
                        effective_share_pct=ln.effective_share_pct,
                        currency=ln.bill.base_currency or ctx.currency,
                        bill_date=ln.bill.bill_date,
                        provider_name=ln.bill.provider_name,
                        provider_paid_date=ln.bill.provider_paid_date,
                        is_provider_paid=ln.bill.provider_paid_date is not None,
                        has_receipt_document=bool(
                            ln.bill.receipt_document_path and ln.bill.receipt_document_path.strip()
                        ),
                    )
                )
            return tuple(lines)

    # Fallback when allocation weights/profiles aren't configured: §2.3.3 ordered bills
    profiles_by_id, _ = index_profiles(ctx.profiles)
    ranked: list[tuple[int, int, Literal["general", "heating"], ExpenseBillRecord]] = []
    for idx, b in enumerate(stmt_bills):
        prof = profiles_by_id.get(b.allocation_profile_id) if b.allocation_profile_id is not None else None
        rank, grp = _classify_display_group(b, prof)
        ranked.append((rank, idx, grp, b))
    ranked.sort(key=lambda item: (item[0], item[1]))

    return tuple(
        StatementExpenseBreakdownLine(
            bill_uuid=b.public_uuid,
            title=b.title,
            origin_type=b.origin_type,
            collection_mode="common_charges",
            display_group=grp,
            bill_total_amount=quantize_money(b.amount_base, decimals=2),
            apartment_share_amount=quantize_money(b.amount_base, decimals=2)
            if b.apartment_id == apt.id
            else None,
            effective_share_pct=None,
            currency=b.base_currency or ctx.currency,
            bill_date=b.bill_date,
            provider_name=b.provider_name,
            provider_paid_date=b.provider_paid_date,
            is_provider_paid=b.provider_paid_date is not None,
            has_receipt_document=bool(b.receipt_document_path and b.receipt_document_path.strip()),
        )
        for _, _, grp, b in ranked
    )


def evaluate_unit_assessments(
    *,
    apt: ApartmentRecord,
    leases_by_id: dict[int, LeaseRecord],
    ctx: BuildingLedgerBundle,
    has_unit_ownership: bool,
    include_breakdown: bool,
) -> tuple[tuple[UnpaidPeriodAssessmentItem, ...], tuple[UnpaidPeriodAssessmentItem, ...]]:
    """Evaluate unit assessments into unpaid (FIFO) and settled period items."""
    assert apt.id is not None
    unpaid_items: list[UnpaidPeriodAssessmentItem] = []
    settled_items: list[UnpaidPeriodAssessmentItem] = []
    can_expose_lease = ctx.scope.effective_role == "tenant" or has_unit_ownership

    for assess in ctx.assessments_by_apt.get(apt.id, ()):
        stmt = ctx.stmt_by_id.get(assess.statement_id)
        if stmt is None:
            continue
        if assess.unit_owner_id is not None:
            own = ctx.owners_by_id.get(assess.unit_owner_id)
            if own is not None and own.ownership_type == "bare_ownership":
                continue

        if ctx.scope.effective_role == "tenant":
            if assess.payer_responsibility != "tenant" or assess.lease_id not in ctx.scope.accessible_lease_ids:
                continue
            if ctx.my_payer_ids and assess.lease_payer_id is not None and assess.lease_payer_id not in ctx.my_payer_ids:
                continue

        due = quantize_money(assess.amount_due, decimals=2)
        alloc_paid = ctx.verified_allocs_by_assessment.get(assess.id, _ZERO) if assess.id is not None else _ZERO
        effective_paid = max(quantize_money(assess.amount_paid, decimals=2), alloc_paid)
        pending_amt = ctx.pending_allocs_by_assessment.get(assess.id, _ZERO) if assess.id is not None else _ZERO
        balance = max(_ZERO, zero_if_dust(due - effective_paid))
        status = derive_settlement_status(due, effective_paid, balance)

        due_dt = assess.due_date or stmt.due_date
        is_overdue = False
        days_overdue: int | None = None
        if balance > _ZERO:
            if due_dt is not None:
                is_overdue = due_dt < ctx.ref_date
                days_overdue = (ctx.ref_date - due_dt).days if is_overdue else None
            else:
                is_overdue = (stmt.year, stmt.month) < (ctx.ref_date.year, ctx.ref_date.month)
                days_overdue = (
                    max(1, (ctx.ref_date - date(stmt.year, stmt.month, 1)).days) if is_overdue else None
                )

        if ctx.scope.effective_role == "tenant":
            silo: SiloName = "TENANCY_SILO"
            is_ro = ctx.scope.is_read_only
        elif ctx.scope.effective_role in ("unit_owner", "co_owner", "property_manager"):
            silo = "BUILDING_SILO"
            is_ro = (
                True
                if assess.payer_responsibility == "tenant"
                else (apt.id not in ctx.scope.writable_apartment_ids)
            )
        else:
            silo = "BUILDING_SILO"
            is_ro = not ctx.scope.building_silo_write

        payer_name = _resolve_assessment_payer_name(
            assess=assess,
            leases_by_id=leases_by_id,
            payers_by_id=ctx.payers_by_id,
            owners_by_id=ctx.owners_by_id,
        )
        lease_uuid = (
            leases_by_id[assess.lease_id].public_uuid
            if can_expose_lease and assess.lease_id in leases_by_id
            else None
        )
        lease_payer_uuid = (
            ctx.payers_by_id[assess.lease_payer_id].public_uuid
            if can_expose_lease and assess.lease_payer_id in ctx.payers_by_id
            else None
        )
        unit_owner_uuid = (
            ctx.owners_by_id[assess.unit_owner_id].public_uuid
            if has_unit_ownership and assess.unit_owner_id in ctx.owners_by_id
            else None
        )

        resp: Literal["tenant", "owner"] = "owner" if assess.payer_responsibility == "owner" else "tenant"
        breakdown = (
            build_statement_expense_breakdown(
                stmt=stmt,
                apt=apt,
                payer_responsibility=resp,
                ctx=ctx,
            )
            if include_breakdown
            else ()
        )

        item = UnpaidPeriodAssessmentItem(
            assessment_uuid=assess.public_uuid,
            statement_uuid=stmt.public_uuid,
            year=stmt.year,
            month=stmt.month,
            statement_status=stmt.status,
            payer_responsibility=resp,
            payer_name=payer_name,
            lease_uuid=lease_uuid,
            lease_payer_uuid=lease_payer_uuid,
            unit_owner_uuid=unit_owner_uuid,
            status=status,
            amount_due=due,
            amount_paid=effective_paid,
            pending_review_amount=pending_amt,
            balance_due=balance,
            currency=assess.currency or ctx.currency,
            due_date=due_dt,
            is_overdue=is_overdue,
            days_overdue=days_overdue,
            silo=silo,
            is_read_only=is_ro,
            can_record_payment=(not is_ro and balance > _ZERO),
            expense_breakdown=breakdown,
        )
        if balance > _ZERO:
            unpaid_items.append(item)
        else:
            settled_items.append(item)

    unpaid_items.sort(key=lambda x: (x.year, x.month, x.payer_responsibility, x.assessment_uuid))
    settled_items.sort(key=lambda x: (-x.year, -x.month, x.payer_responsibility, x.assessment_uuid))
    return tuple(unpaid_items), tuple(settled_items)
