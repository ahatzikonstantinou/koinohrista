"""Repository-backed PDF document data loaders for the v2 data_io router."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from fastapi import HTTPException, Response, status
from fastapi.responses import HTMLResponse
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import CommonChargeAssessmentRecord, PaymentAllocationRecord
from app.engines._common import quantize_money
from app.engines._split_ledger_payers import PayerLiabilityShare, split_tenant_liability
from app.engines.billing_cycle_engine import ApartmentMonthlyBreakdown, build_monthly_actual_statement
from app.engines.split_ledger_engine import (
    AssessmentReconciliationResult,
    PeriodBalanceResult,
    build_period_assessments,
    calculate_period_balance,
    reconcile_assessments,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.pdf_generator import (
    DoorbellsDocumentData,
    NoticeDocumentData,
    PdfRenderError,
    ReceiptDocumentData,
    UtilitiesTableDocumentData,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services.template_service import resolve_effective_document_template

_ZERO = Decimal("0.00")


def resolve_org_id_or_404(iam_repo: IAMRepositoryPort, actor: ActorContext) -> int:
    """Resolve active organization ID from actor or raise HTTP 404 Zero Enumeration."""
    org = iam_repo.get_organization_by_uuid(actor.organization_uuid)
    if org is None or org.id is None or not org.is_active:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    return org.id


def render_pdf_or_html(
    *, fmt: str, html_renderer: Any, pdf_renderer: Any, doc_data: Any, filename: str
) -> Response:
    """Render PDF bytes (or HTML preview) and map missing WeasyPrint runtime to HTTP 503."""
    if fmt == "html":
        return HTMLResponse(content=html_renderer(doc_data))
    try:
        pdf_bytes = pdf_renderer(doc_data)
    except PdfRenderError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)) from exc
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{filename}"'},
    )


def _resolve_period_for_building(
    ledger_repo: LedgerRepositoryPort,
    building_id: int,
    org_id: int,
    year: int | None,
    month: int | None,
) -> tuple[int, int]:
    if year is not None and month is not None:
        return year, month
    stmts = ledger_repo.list_statements_for_building(building_id, organization_id=org_id)
    active_stmts = [s for s in stmts if s.status != "void"]
    if active_stmts:
        latest = max(active_stmts, key=lambda s: (s.year, s.month))
        return (year if year is not None else latest.year), (month if month is not None else latest.month)
    today = date.today()
    return (year if year is not None else today.year), (month if month is not None else today.month)


def _load_building_collections(
    building_repo: BuildingRepositoryPort,
    building_id: int,
    org_id: int,
) -> tuple[list[ApartmentRecord], list[LeaseRecord], list[UnitOwnerRecord], list[LeasePayerRecord]]:
    apartments = building_repo.list_apartments_for_building(
        building_id, organization_id=org_id, active_only=False
    )
    leases: list[LeaseRecord] = []
    owners: list[UnitOwnerRecord] = []
    payers: list[LeasePayerRecord] = []
    for apt in apartments:
        assert apt.id is not None
        apt_leases = building_repo.list_leases_for_apartment(apt.id, organization_id=org_id)
        leases.extend(apt_leases)
        for ls in apt_leases:
            if ls.id is not None:
                payers.extend(building_repo.list_lease_payers(ls.id, organization_id=org_id, active_only=False))
        owners.extend(
            building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org_id, active_only=False)
        )
    return apartments, leases, owners, payers


def _compute_previous_carryovers(
    ledger_repo: LedgerRepositoryPort,
    building_id: int,
    org_id: int,
    year: int,
    month: int,
) -> dict[int, Decimal]:
    prev_by_apt: dict[int, Decimal] = {}
    for stmt in ledger_repo.list_statements_for_building(building_id, organization_id=org_id):
        if stmt.id is None or stmt.status == "void" or (stmt.year, stmt.month) >= (year, month):
            continue
        for assess in ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id):
            rem = quantize_money(assess.amount_due - assess.amount_paid, decimals=2)
            if rem > _ZERO:
                prev_by_apt[assess.apartment_id] = prev_by_apt.get(assess.apartment_id, _ZERO) + rem
    return prev_by_apt


def load_utilities_table_document(
    *,
    building_uuid: str,
    org_id: int,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    year: int | None,
    month: int | None,
    lang: str,
) -> UtilitiesTableDocumentData:
    """Load building statement, assessments, and balances to build `UtilitiesTableDocumentData`."""
    bld = building_repo.get_building_by_uuid(building_uuid, organization_id=org_id)
    if bld is None or bld.id is None:
        raise SiloAccessDeniedError("Target not found.")
    eff_year, eff_month = _resolve_period_for_building(ledger_repo, bld.id, org_id, year, month)
    apartments, leases, owners, payers = _load_building_collections(building_repo, bld.id, org_id)
    profiles = building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org_id)
    bills = ledger_repo.list_expense_bills(
        bld.id,
        billing_year=eff_year,
        billing_month=eff_month,
        include_in_monthly_sheet=True,
        organization_id=org_id,
    )
    stmt_result = build_monthly_actual_statement(
        building=bld,
        apartments=apartments,
        leases=leases,
        bills=bills,
        year=eff_year,
        month=eff_month,
        profiles=profiles,
    )

    stmt_rec = ledger_repo.get_statement_by_period(bld.id, eff_year, eff_month, organization_id=org_id)
    assessments: list[CommonChargeAssessmentRecord] = []
    reconciliation: AssessmentReconciliationResult | None = None
    if stmt_rec is not None and stmt_rec.id is not None:
        assessments = ledger_repo.list_assessments_for_statement(stmt_rec.id, organization_id=org_id)
        payments = ledger_repo.list_payments(bld.id, organization_id=org_id)
        allocs: list[PaymentAllocationRecord] = []
        for pmt in payments:
            if pmt.id is not None:
                allocs.extend(ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org_id))
        if assessments:
            reconciliation = reconcile_assessments(assessments, payments, allocs)
    elif apartments:
        assessments = list(
            build_period_assessments(stmt_result, unit_owners=owners, lease_payers=payers, statement_id=0).assessments
        )

    prev_carryovers = _compute_previous_carryovers(ledger_repo, bld.id, org_id, eff_year, eff_month)
    period_balances: dict[int, PeriodBalanceResult] = {}
    for apt_stmt in stmt_result.apartment_statements:
        apt_id = apt_stmt.apartment_id
        prev = prev_carryovers.get(apt_id, _ZERO)
        if reconciliation is not None:
            apt_lines = [ln for ln in reconciliation.lines if ln.assessment.apartment_id == apt_id]
            cur_charges = quantize_money(sum((ln.assessment.amount_due for ln in apt_lines), _ZERO), decimals=2)
            paid = quantize_money(sum((ln.verified_paid for ln in apt_lines), _ZERO), decimals=2)
        else:
            cur_charges = apt_stmt.total_owner_charge if apt_stmt.occupancy.is_closed else apt_stmt.total_tenant_charge
            paid = _ZERO
        period_balances[apt_id] = calculate_period_balance(
            previous_carryover=prev,
            current_period_charges=cur_charges,
            verified_payments=paid,
        )

    return UtilitiesTableDocumentData(
        building=bld,
        statement=stmt_result,
        assessments=assessments,
        reconciliation=reconciliation,
        period_balances=period_balances,
        unit_owners=owners,
        lang=lang,
    )


def load_doorbells_document(
    *,
    building_uuid: str,
    org_id: int,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    year: int | None,
    month: int | None,
    lang: str,
    include_closed: bool,
) -> DoorbellsDocumentData:
    """Load building apartments and leases to build `DoorbellsDocumentData`."""
    bld = building_repo.get_building_by_uuid(building_uuid, organization_id=org_id)
    if bld is None or bld.id is None:
        raise SiloAccessDeniedError("Target not found.")
    eff_year, eff_month = _resolve_period_for_building(ledger_repo, bld.id, org_id, year, month)
    apartments, leases, _, _ = _load_building_collections(building_repo, bld.id, org_id)
    return DoorbellsDocumentData(
        building=bld,
        apartments=apartments,
        leases=leases,
        year=eff_year,
        month=eff_month,
        lang=lang,
        include_closed=include_closed,
    )


def _load_lease_period_context(
    *,
    lease_uuid: str,
    org_id: int,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    year: int | None,
    month: int | None,
) -> dict[str, Any]:
    lease = building_repo.get_lease_by_uuid(lease_uuid, organization_id=org_id)
    if lease is None or lease.id is None:
        raise SiloAccessDeniedError("Target not found.")
    apt = building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org_id)
    if apt is None or apt.id is None:
        raise SiloAccessDeniedError("Target not found.")
    bld = building_repo.get_building_by_id(apt.building_id, organization_id=org_id)
    if bld is None or bld.id is None:
        raise SiloAccessDeniedError("Target not found.")

    eff_year, eff_month = _resolve_period_for_building(ledger_repo, bld.id, org_id, year, month)
    apartments, leases, owners, _ = _load_building_collections(building_repo, bld.id, org_id)
    profiles = building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org_id)
    bills = ledger_repo.list_expense_bills(
        bld.id,
        billing_year=eff_year,
        billing_month=eff_month,
        include_in_monthly_sheet=True,
        organization_id=org_id,
    )

    apt_breakdown: ApartmentMonthlyBreakdown | None = None
    if bld.billing_model == "monthly_actual" and apartments and bills:
        stmt_res = build_monthly_actual_statement(
            building=bld,
            apartments=apartments,
            leases=leases,
            bills=bills,
            year=eff_year,
            month=eff_month,
            profiles=profiles,
        )
        apt_breakdown = stmt_res.by_apartment().get(apt.id)

    payers = building_repo.list_lease_payers(lease.id, organization_id=org_id, active_only=True)
    selected_payer: LeasePayerRecord | None = None
    if actor.user_uuid:
        user = iam_repo.get_user_by_uuid(actor.user_uuid)
        if user is not None and user.id is not None:
            selected_payer = next((p for p in payers if p.user_id == user.id), None)
    if selected_payer is None and payers:
        selected_payer = payers[0]

    stmt_rec = ledger_repo.get_statement_by_period(bld.id, eff_year, eff_month, organization_id=org_id)
    matched_assessment: CommonChargeAssessmentRecord | None = None
    if stmt_rec is not None and stmt_rec.id is not None:
        for assess in ledger_repo.list_assessments_for_statement(stmt_rec.id, organization_id=org_id):
            if assess.apartment_id != apt.id:
                continue
            if selected_payer is not None and assess.lease_payer_id == selected_payer.id:
                matched_assessment = assess
                break
            if assess.lease_id == lease.id:
                matched_assessment = assess
                break

    prev_carryover = _compute_previous_carryovers(ledger_repo, bld.id, org_id, eff_year, eff_month).get(
        apt.id, _ZERO
    )
    current_charge = (
        matched_assessment.amount_due
        if matched_assessment is not None
        else (apt_breakdown.total_tenant_charge if apt_breakdown is not None else _ZERO)
    )
    verified_paid = matched_assessment.amount_paid if matched_assessment is not None else _ZERO
    period_balance = calculate_period_balance(
        previous_carryover=prev_carryover,
        current_period_charges=current_charge,
        verified_payments=verified_paid,
    )

    apt_owners = [o for o in owners if o.apartment_id == apt.id and o.is_active and o.ownership_type != "bare_ownership"]
    unit_owner = apt_owners[0] if apt_owners else None

    payer_share: PayerLiabilityShare | None = None
    if selected_payer is not None and payers and current_charge > _ZERO:
        shares = split_tenant_liability(current_charge, lease, payers, currency=bld.base_currency)
        payer_share = next((s for s in shares if s.lease_payer_id == selected_payer.id), None)

    return {
        "building": bld,
        "apartment": apt,
        "lease": lease,
        "lease_payer": selected_payer,
        "unit_owner": unit_owner,
        "payer_share": payer_share,
        "year": eff_year,
        "month": eff_month,
        "apartment_breakdown": apt_breakdown,
        "assessment": matched_assessment,
        "period_balance": period_balance,
    }


def load_lease_receipt_document(
    *,
    lease_uuid: str,
    org_id: int,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    year: int | None,
    month: int | None,
    lang: str,
    rent_paid_amount: Decimal | None,
    previous_rent_paid: Decimal,
) -> ReceiptDocumentData:
    """Build `ReceiptDocumentData` for a lease and billing period."""
    ctx = _load_lease_period_context(
        lease_uuid=lease_uuid, org_id=org_id, actor=actor,
        iam_repo=iam_repo, building_repo=building_repo, ledger_repo=ledger_repo,
        year=year, month=month,
    )
    bld: BuildingRecord = ctx["building"]
    apt: ApartmentRecord = ctx["apartment"]
    eff_year: int = ctx["year"]
    eff_month: int = ctx["month"]

    resolved_rent_paid = rent_paid_amount
    if resolved_rent_paid is None and bld.id is not None and apt.id is not None:
        rent_sum = _ZERO
        found_rent = False
        for pmt in ledger_repo.list_payments(
            bld.id, apartment_id=apt.id, verification_status="verified", organization_id=org_id
        ):
            if pmt.id is None:
                continue
            for alloc in ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org_id):
                if alloc.target_type == "rent" and alloc.billing_year == eff_year and alloc.billing_month == eff_month:
                    rent_sum += quantize_money(alloc.allocated_amount, decimals=2)
                    found_rent = True
        if found_rent:
            resolved_rent_paid = rent_sum

    unit_owner: UnitOwnerRecord | None = ctx["unit_owner"]
    tpl = resolve_effective_document_template(
        iam_repo,
        organization_id=org_id,
        template_key="receipt",
        lang=lang,
        building_id=bld.id,
        owner_user_id=unit_owner.user_id if unit_owner is not None else None,
    )
    return ReceiptDocumentData(
        building=bld, apartment=apt, year=eff_year, month=eff_month,
        lease=ctx["lease"], lease_payer=ctx["lease_payer"], unit_owner=unit_owner,
        payer_share=ctx["payer_share"], apartment_breakdown=ctx["apartment_breakdown"],
        assessment=ctx["assessment"], period_balance=ctx["period_balance"],
        rent_paid_amount=resolved_rent_paid, previous_rent_paid=previous_rent_paid, lang=lang,
        custom_title=tpl.custom_title if tpl is not None else None,
        custom_body=tpl.custom_body if tpl is not None else None,
        custom_css=tpl.custom_css if tpl is not None else None,
    )


def load_lease_notice_document(
    *,
    lease_uuid: str,
    org_id: int,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    year: int | None,
    month: int | None,
    lang: str,
) -> NoticeDocumentData:
    """Build `NoticeDocumentData` for a lease and billing period."""
    ctx = _load_lease_period_context(
        lease_uuid=lease_uuid, org_id=org_id, actor=actor,
        iam_repo=iam_repo, building_repo=building_repo, ledger_repo=ledger_repo,
        year=year, month=month,
    )
    assessment: CommonChargeAssessmentRecord | None = ctx["assessment"]
    bld: BuildingRecord = ctx["building"]
    tpl = resolve_effective_document_template(
        iam_repo,
        organization_id=org_id,
        template_key="notice",
        lang=lang,
        building_id=bld.id,
    )
    return NoticeDocumentData(
        building=bld, apartment=ctx["apartment"], year=ctx["year"], month=ctx["month"],
        lease=ctx["lease"], lease_payer=ctx["lease_payer"], unit_owner=ctx["unit_owner"],
        payer_share=ctx["payer_share"], apartment_breakdown=ctx["apartment_breakdown"],
        assessment=assessment, period_balance=ctx["period_balance"],
        due_date=assessment.due_date if assessment is not None else None, lang=lang,
        custom_title=tpl.custom_title if tpl is not None else None,
        custom_body=tpl.custom_body if tpl is not None else None,
        custom_css=tpl.custom_css if tpl is not None else None,
    )


def _can_read_silo(
    policy_engine: SiloPolicyEngine,
    actor: ActorContext,
    silo: DataSilo,
    target: PolicyTarget,
) -> bool:
    try:
        policy_engine.evaluate(actor, silo, target, AccessMode.READ)
        return True
    except SiloAccessDeniedError:
        return False


def load_payment_receipt_document(
    *,
    payment_uuid: str,
    org_id: int,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    policy_engine: SiloPolicyEngine,
    lang: str,
) -> ReceiptDocumentData:
    """Load Silo-authorized ``ReceiptDocumentData`` for a single payment (tenant or owner)."""
    pmt = ledger_repo.get_payment_by_uuid(payment_uuid.strip(), organization_id=org_id)
    if pmt is None or pmt.id is None:
        raise SiloAccessDeniedError("Target not found.")
    bld = building_repo.get_building_by_id(pmt.building_id, organization_id=org_id)
    apt = building_repo.get_apartment_by_id(pmt.apartment_id, organization_id=org_id)
    if bld is None or bld.id is None or not bld.is_active or apt is None or apt.id is None or apt.building_id != bld.id:
        raise SiloAccessDeniedError("Target not found.")

    allocs = ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org_id)
    lease = (
        next((ls for ls in building_repo.list_leases_for_apartment(apt.id, organization_id=org_id) if ls.id == pmt.lease_id), None)
        if pmt.lease_id is not None
        else None
    )

    is_ownership_silo = any(a.target_type == "rent" for a in allocs) or (
        pmt.lease_id is not None and pmt.payer_type != "owner" and not allocs
    )
    if not is_ownership_silo:
        for a in allocs:
            if a.target_type == "specific_bill" and a.expense_bill_id is not None:
                bill = ledger_repo.get_expense_bill_by_id(a.expense_bill_id, organization_id=org_id)
                if bill is None or not bill.include_in_monthly_sheet:
                    is_ownership_silo = True
                    break

    own_target = PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid)
    bld_target = PolicyTarget(building_uuid=bld.public_uuid)
    norm_role = actor.active_role.strip().lower()
    allowed = _can_read_silo(policy_engine, actor, DataSilo.OWNERSHIP_SILO, own_target)
    if not allowed and lease is not None and pmt.payer_type != "owner":
        ten_target = PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid, lease_uuid=lease.public_uuid)
        allowed = _can_read_silo(policy_engine, actor, DataSilo.TENANCY_SILO, ten_target)
    if not allowed and not is_ownership_silo and norm_role not in {"unit_owner", "co_owner", "property_manager", "tenant", "co_tenant"}:
        allowed = _can_read_silo(policy_engine, actor, DataSilo.BUILDING_SILO, bld_target)
    if not allowed:
        raise SiloAccessDeniedError("Target not found.")

    alloc_period = next((a for a in allocs if a.billing_year is not None and a.billing_month is not None), None)
    eff_year = alloc_period.billing_year if alloc_period and alloc_period.billing_year else pmt.payment_date.year
    eff_month = alloc_period.billing_month if alloc_period and alloc_period.billing_month else pmt.payment_date.month
    rent_paid = quantize_money(sum((a.allocated_amount for a in allocs if a.target_type == "rent"), _ZERO), decimals=2)

    if lease is not None:
        ctx = _load_lease_period_context(
            lease_uuid=lease.public_uuid, org_id=org_id, actor=actor,
            iam_repo=iam_repo, building_repo=building_repo, ledger_repo=ledger_repo,
            year=eff_year, month=eff_month,
        )
        unit_owner_ctx: UnitOwnerRecord | None = ctx["unit_owner"]
        tpl = resolve_effective_document_template(
            iam_repo,
            organization_id=org_id,
            template_key="receipt",
            lang=lang,
            building_id=bld.id,
            owner_user_id=unit_owner_ctx.user_id if unit_owner_ctx is not None else None,
        )
        return ReceiptDocumentData(
            building=ctx["building"], apartment=ctx["apartment"], year=eff_year, month=eff_month,
            lease=ctx["lease"], lease_payer=ctx["lease_payer"], unit_owner=unit_owner_ctx,
            payer_share=ctx["payer_share"], apartment_breakdown=ctx["apartment_breakdown"],
            assessment=ctx["assessment"], period_balance=ctx["period_balance"],
            rent_paid_amount=rent_paid, issue_date=pmt.payment_date, lang=lang,
            custom_title=tpl.custom_title if tpl is not None else None,
            custom_body=tpl.custom_body if tpl is not None else None,
            custom_css=tpl.custom_css if tpl is not None else None,
        )

    owners = [
        o for o in building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org_id, active_only=False)
        if o.ownership_type != "bare_ownership"
    ]
    unit_owner = next((o for o in owners if pmt.unit_owner_id is not None and o.id == pmt.unit_owner_id), owners[0] if owners else None)
    stmt_rec = ledger_repo.get_statement_by_period(bld.id, eff_year, eff_month, organization_id=org_id)
    matched_assess = None
    if stmt_rec is not None and stmt_rec.id is not None:
        assess_list = ledger_repo.list_assessments_for_statement(stmt_rec.id, organization_id=org_id)
        alloc_assess_ids = {a.common_charge_assessment_id for a in allocs if a.common_charge_assessment_id is not None}
        matched_assess = next(
            (a for a in assess_list if a.apartment_id == apt.id and (a.id in alloc_assess_ids or not alloc_assess_ids)),
            None,
        )
    prev_carryover = _compute_previous_carryovers(ledger_repo, bld.id, org_id, eff_year, eff_month).get(apt.id, _ZERO)
    cur_charge = matched_assess.amount_due if matched_assess is not None else quantize_money(pmt.amount_base, decimals=2)
    paid_amt = matched_assess.amount_paid if matched_assess is not None else quantize_money(pmt.amount_base, decimals=2)
    return ReceiptDocumentData(
        building=bld, apartment=apt, year=eff_year, month=eff_month,
        unit_owner=unit_owner, assessment=matched_assess,
        period_balance=calculate_period_balance(
            previous_carryover=prev_carryover, current_period_charges=cur_charge, verified_payments=paid_amt
        ),
        rent_paid_amount=_ZERO, issue_date=pmt.payment_date, lang=lang,
    )
