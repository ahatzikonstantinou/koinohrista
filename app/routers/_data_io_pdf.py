"""Repository-backed PDF document data loaders for the v2 data_io router."""

from __future__ import annotations

from datetime import date
from dataclasses import replace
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
from app.domain.ledger import CommonChargeAssessmentRecord, PaymentAllocationRecord, PaymentRecord
from app.engines._common import quantize_money
from app.engines.allocation_engine import resolve_apartment_occupancy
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
from app._pdf_blocks import OilTankChargeItem, OilTankChargeLayer, PaymentTargetItem
from app._pdf_i18n import format_period_text
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.presenters._portal_payments import resolve_tenant_payer_ids
from app.routers._data_io_rent_receipts import load_rent_receipt_document
from app.services.template_service import resolve_effective_document_template

_ZERO = Decimal("0.00")


def _decimal_snapshot(value: Any, default: Decimal = _ZERO) -> Decimal:
    """Parse a settlement snapshot number without leaking malformed data into HTML."""
    try:
        return Decimal(str(value)) if value is not None else default
    except Exception:
        return default


def _date_snapshot(value: Any, fallback: date | None = None) -> date | None:
    if not value:
        return fallback
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return fallback


def _load_lease_oil_tank_charge(
    *,
    lease: LeaseRecord,
    building: BuildingRecord,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    selected_payer_id: int | None,
) -> OilTankChargeItem | None:
    """Project the latest confirmed Move-In/Move-Out settlement into PDF data.

    The valuation snapshot is the immutable source for N, N-1 layers. Payment
    status is read from the settlement bill allocation for the selected payer,
    so a receipt never inherits another roommate's payment state.
    """
    if lease.id is None or building.id is None:
        return None
    settlements = building_repo.list_oil_tank_settlements(
        organization_id=org_id, lease_id=lease.id, status="confirmed"
    )
    if not settlements:
        return None
    settlement = max(settlements, key=lambda row: (row.settlement_date, row.id or 0))
    snapshot = settlement.valuation_snapshot or {}
    raw_layers = snapshot.get("layers") or []
    layers: list[OilTankChargeLayer] = []
    for index, raw in enumerate(raw_layers):
        if not isinstance(raw, dict):
            continue
        layers.append(
            OilTankChargeLayer(
                label=f"N-{index}" if index else "N",
                measurement_date=_date_snapshot(raw.get("purchase_date"), settlement.settlement_date),
                liters=_decimal_snapshot(raw.get("tenant_liters"), _decimal_snapshot(raw.get("liters_used"))),
                unit_price=_decimal_snapshot(raw.get("unit_price")),
                share_pct=_decimal_snapshot(raw.get("share_pct"), settlement.share_pct),
                amount=_decimal_snapshot(raw.get("tenant_amount")),
            )
        )
    payer = next(
        (row for row in settlement.payers if selected_payer_id is not None and row.lease_payer_id == selected_payer_id),
        None,
    )
    gross = payer.gross_amount if payer is not None else settlement.gross_amount
    offset = payer.offset_amount if payer is not None else settlement.offset_amount
    amount = settlement.net_amount if settlement.settlement_type == "move_out" else gross
    paid = _ZERO
    if settlement.expense_bill_id is not None:
        allocations = ledger_repo.list_expense_allocations(
            organization_id=org_id,
            expense_bill_id=settlement.expense_bill_id,
            lease_id=lease.id,
            lease_payer_id=selected_payer_id,
        )
        paid = quantize_money(sum((row.amount_paid for row in allocations), _ZERO), decimals=2)
    balance = quantize_money(max(amount - paid, _ZERO), decimals=2)
    status_key = "status_paid" if balance <= _ZERO else ("status_partially_paid" if paid > _ZERO else "status_unpaid")
    measurement_date = _date_snapshot(snapshot.get("settlement_date"), settlement.settlement_date)
    return OilTankChargeItem(
        measurement_date=measurement_date or settlement.settlement_date,
        level_cm=_decimal_snapshot(snapshot.get("level_cm")) if snapshot.get("level_cm") is not None else None,
        liters=settlement.remaining_liters,
        unit_price=settlement.effective_unit_price,
        share_pct=settlement.share_pct,
        charge_amount=amount,
        reference_label=settlement.settlement_type,
        settlement_type=settlement.settlement_type,
        gross_amount=gross,
        offset_amount=offset,
        paid_amount=paid,
        balance_amount=balance,
        payment_status=status_key,
        layers=tuple(layers),
    )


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
    apartments = building_repo.list_apartments_for_building(bld.id, organization_id=org_id, active_only=True)
    owners = [
        owner for apartment in apartments if apartment.id is not None
        for owner in building_repo.list_unit_owners_for_apartment(
            apartment.id, organization_id=org_id, on_date=date(eff_year, eff_month, 1)
        )
    ]
    profiles = building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org_id)
    bills = ledger_repo.list_expense_bills(
        bld.id,
        billing_year=eff_year,
        billing_month=eff_month,
        collection_mode="common_charges",
        status="issued",
        silo="building",
        organization_id=org_id,
    )
    stmt_result = build_monthly_actual_statement(
        building=bld,
        apartments=apartments,
        occupancy_periods=building_repo.list_occupancy_periods_for_building(bld.id, organization_id=org_id),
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
            build_period_assessments(stmt_result, unit_owners=owners, statement_id=0).assessments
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
    """Load apartments and building-silo occupancy for the doorbell labels."""
    bld = building_repo.get_building_by_uuid(building_uuid, organization_id=org_id)
    if bld is None or bld.id is None:
        raise SiloAccessDeniedError("Target not found.")
    eff_year, eff_month = _resolve_period_for_building(ledger_repo, bld.id, org_id, year, month)
    return DoorbellsDocumentData(
        building=bld,
        apartments=building_repo.list_apartments_for_building(bld.id, organization_id=org_id),
        occupancy_periods=building_repo.list_occupancy_periods_for_building(bld.id, organization_id=org_id),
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
    apartments, _, owners, _ = _load_building_collections(building_repo, bld.id, org_id)
    profiles = building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org_id)
    bills = ledger_repo.list_expense_bills(
        bld.id,
        billing_year=eff_year,
        billing_month=eff_month,
        collection_mode="common_charges",
        status="issued",
        silo="building",
        organization_id=org_id,
    )

    apt_breakdown: ApartmentMonthlyBreakdown | None = None
    if bld.billing_model == "monthly_actual" and apartments and bills:
        stmt_res = build_monthly_actual_statement(
            building=bld,
            apartments=apartments,
            occupancy_periods=building_repo.list_occupancy_periods_for_building(bld.id, organization_id=org_id),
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
    rent_repo: RentRepositoryPort,
    policy_engine: SiloPolicyEngine,
    year: int | None,
    month: int | None,
    lang: str,
) -> ReceiptDocumentData:
    """Load a lease-period receipt from its own issued rent charges."""
    lease = building_repo.get_lease_by_uuid(lease_uuid, organization_id=org_id)
    if lease is None or lease.id is None:
        raise SiloAccessDeniedError("Target not found.")
    apt = building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org_id)
    bld = building_repo.get_building_by_id(apt.building_id, organization_id=org_id) if apt is not None else None
    if bld is None or bld.id is None or not bld.is_active or apt is None or apt.id is None:
        raise SiloAccessDeniedError("Target not found.")
    period = _resolve_period_for_building(ledger_repo, bld.id, org_id, year, month)
    document = load_rent_receipt_document(
        lease=lease, apartment=apt, building=bld, actor=actor, iam_repo=iam_repo,
        building_repo=building_repo, ledger_repo=ledger_repo, rent_repo=rent_repo,
        policy_engine=policy_engine, period=period, lang=lang,
    )
    oil_charge = _load_lease_oil_tank_charge(
        lease=lease, building=bld, building_repo=building_repo, ledger_repo=ledger_repo,
        org_id=org_id, selected_payer_id=document.lease_payer.id if document.lease_payer else None,
    )
    return replace(document, oil_tank_charge=oil_charge) if oil_charge is not None else document


def load_common_charge_notice_document(
    *,
    building_uuid: str,
    assessment_uuid: str,
    year: int,
    month: int,
    org_id: int,
    actor: ActorContext,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    policy_engine: SiloPolicyEngine,
    lang: str,
) -> NoticeDocumentData:
    """Load an issued notice for the manager responsible for this apartment."""
    building = building_repo.get_building_by_uuid(building_uuid, organization_id=org_id)
    if building is None or building.id is None or not building.is_active:
        raise SiloAccessDeniedError("Target not found.")
    statement = ledger_repo.get_statement_by_period(building.id, year, month, organization_id=org_id)
    if statement is None or statement.status not in {"issued", "partially_paid", "paid"}:
        raise SiloAccessDeniedError("Target not found.")
    assessment = ledger_repo.get_assessment_by_uuid(assessment_uuid, organization_id=org_id)
    if assessment is None or assessment.statement_id != statement.id:
        raise SiloAccessDeniedError("Target not found.")
    apartment = building_repo.get_apartment_by_id(assessment.apartment_id, organization_id=org_id)
    if apartment is None or apartment.id is None or apartment.building_id != building.id:
        raise SiloAccessDeniedError("Target not found.")
    policy_engine.evaluate(
        actor, DataSilo.BUILDING_SILO,
        PolicyTarget(building_uuid=building.public_uuid, apartment_uuid=apartment.public_uuid),
        AccessMode.WRITE,
    )
    periods = building_repo.list_occupancy_periods_for_apartment(apartment.id, organization_id=org_id)
    occupancy = resolve_apartment_occupancy([apartment], periods, year, month)[apartment.id]
    owner = None
    if assessment.unit_owner_id is not None:
        owners = building_repo.list_unit_owners_for_apartment(
            apartment.id, organization_id=org_id, active_only=False
        )
        owner = next((candidate for candidate in owners if candidate.id == assessment.unit_owner_id), None)
    tpl = resolve_effective_document_template(
        iam_repo, organization_id=org_id, template_key="notice", lang=lang, building_id=building.id,
    )
    return NoticeDocumentData(
        building=building, apartment=apartment, year=year, month=month,
        unit_owner=owner, assessment=assessment,
        occupant_name=occupancy.occupant_display_name,
        is_closed=occupancy.is_closed,
        issue_date=statement.issued_at.date() if statement.issued_at else None,
        due_date=assessment.due_date or statement.due_date, lang=lang,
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
        oil_tank_charge=_load_lease_oil_tank_charge(
            lease=ctx["lease"], building=bld, building_repo=building_repo,
            ledger_repo=ledger_repo, org_id=org_id,
            selected_payer_id=ctx["lease_payer"].id if ctx["lease_payer"] is not None else None,
        ),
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
    rent_repo: RentRepositoryPort,
    policy_engine: SiloPolicyEngine,
    lang: str,
) -> ReceiptDocumentData:
    """Load Silo-authorized ``ReceiptDocumentData`` for a single payment (tenant or owner)."""
    pmt = ledger_repo.get_payment_by_uuid(payment_uuid.strip(), organization_id=org_id)
    if pmt is None or pmt.id is None or pmt.verification_status != "verified":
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
    if pmt.lease_id is not None and lease is None:
        raise SiloAccessDeniedError("Target not found.")
    if pmt.payment_domain == "rent":
        if lease is None:
            raise SiloAccessDeniedError("Target not found.")
        return load_rent_receipt_document(
            lease=lease, apartment=apt, building=bld, actor=actor, iam_repo=iam_repo,
            building_repo=building_repo, ledger_repo=ledger_repo, rent_repo=rent_repo, policy_engine=policy_engine,
            payment=pmt, allocations=allocs, lang=lang,
        )

    payer_history = (
        building_repo.list_lease_payers(lease.id, organization_id=org_id, active_only=False)
        if lease is not None and lease.id is not None else []
    )
    payer = next((p for p in payer_history if p.id == pmt.lease_payer_id), None)
    if pmt.lease_payer_id is not None and payer is None:
        raise SiloAccessDeniedError("Target not found.")

    own_target = PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid)
    bld_target = PolicyTarget(building_uuid=bld.public_uuid)
    norm_role = actor.active_role.strip().lower()
    if pmt.payment_domain == "combined":
        try:
            policy_engine.evaluate_dual_silo(actor, own_target, AccessMode.READ)
            allowed = True
        except SiloAccessDeniedError:
            allowed = False
        if not allowed and lease is not None and pmt.payer_type != "owner":
            ten_target = PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid, lease_uuid=lease.public_uuid)
            if _can_read_silo(policy_engine, actor, DataSilo.TENANCY_SILO, ten_target):
                user = iam_repo.get_user_by_uuid(actor.user_uuid) if actor.user_uuid is not None else None
                payer_ids = resolve_tenant_payer_ids(actor, payer_history, user_id=user.id if user else None)
                allowed = pmt.lease_payer_id in payer_ids
    else:
        allowed = _can_read_silo(policy_engine, actor, DataSilo.OWNERSHIP_SILO, own_target)
        if not allowed and lease is not None and pmt.payer_type != "owner":
            ten_target = PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid, lease_uuid=lease.public_uuid)
            if _can_read_silo(policy_engine, actor, DataSilo.TENANCY_SILO, ten_target):
                user = iam_repo.get_user_by_uuid(actor.user_uuid) if actor.user_uuid is not None else None
                payer_ids = resolve_tenant_payer_ids(actor, payer_history, user_id=user.id if user else None)
                allowed = pmt.lease_payer_id in payer_ids
        if not allowed and pmt.payment_domain == "common_charges" and norm_role not in {"unit_owner", "co_owner", "property_manager", "tenant", "co_tenant"}:
            allowed = _can_read_silo(policy_engine, actor, DataSilo.BUILDING_SILO, bld_target)
    if not allowed:
        raise SiloAccessDeniedError("Target not found.")
    _check_non_rent_receipt_allocations(ledger_repo, pmt, allocs)

    alloc_period = next((a for a in allocs if a.billing_year is not None and a.billing_month is not None), None)
    eff_year = alloc_period.billing_year if alloc_period and alloc_period.billing_year else pmt.payment_date.year
    eff_month = alloc_period.billing_month if alloc_period and alloc_period.billing_month else pmt.payment_date.month
    owners = [
        o for o in building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org_id, active_only=False)
        if o.ownership_type != "bare_ownership"
    ]
    unit_owner = next((o for o in owners if o.id == pmt.unit_owner_id), None)
    if pmt.unit_owner_id is not None and unit_owner is None:
        raise SiloAccessDeniedError("Target not found.")
    if unit_owner is None:
        unit_owner = next((o for o in owners if o.is_active), None)
    tpl = resolve_effective_document_template(
        iam_repo, organization_id=org_id, template_key="receipt", lang=lang, building_id=bld.id,
        owner_user_id=unit_owner.user_id if unit_owner is not None else None,
    )
    payment_targets = _build_payment_target_items(ledger_repo, bld, pmt, allocs, org_id, lang)
    total_allocated = sum((a.allocated_amount for a in allocs), _ZERO)
    surplus_credit = max(pmt.amount_base - total_allocated, _ZERO)
    return ReceiptDocumentData(
        building=bld, apartment=apt, year=eff_year, month=eff_month,
        lease=lease, lease_payer=payer, unit_owner=unit_owner,
        period_balance=calculate_period_balance(
            previous_carryover=_ZERO, current_period_charges=pmt.amount_base,
            verified_payments=pmt.amount_base, currency=pmt.base_currency,
        ),
        rent_paid_amount=_ZERO, issue_date=pmt.payment_date, currency=pmt.base_currency, lang=lang,
        custom_title=tpl.custom_title if tpl is not None else None,
        custom_body=tpl.custom_body if tpl is not None else None,
        custom_css=tpl.custom_css if tpl is not None else None,
        surplus_credit_amount=surplus_credit,
        payment_targets=payment_targets,
    )


def _build_payment_target_items(
    ledger_repo: LedgerRepositoryPort,
    bld: BuildingRecord,
    payment: PaymentRecord,
    allocations: list[PaymentAllocationRecord],
    org_id: int,
    lang: str,
) -> tuple[PaymentTargetItem, ...]:
    items: list[PaymentTargetItem] = []
    for line in allocations:
        if line.allocated_amount <= _ZERO:
            continue
        p_text = (
            format_period_text(line.billing_year, line.billing_month, bld.rent_period_type, lang)
            if line.billing_year is not None and line.billing_month is not None
            else ""
        )
        if line.target_type in ("expense_bill", "specific_bill") and line.expense_bill_id is not None:
            bill = ledger_repo.get_expense_bill_by_id(line.expense_bill_id, organization_id=org_id)
            if bill is None or (bill.apartment_id is not None and bill.apartment_id != payment.apartment_id):
                continue
            items.append(
                PaymentTargetItem(
                    target_type="standalone",
                    description=bill.title,
                    period_text=p_text,
                    applied_amount=line.allocated_amount,
                    currency=payment.base_currency,
                )
            )
        elif line.target_type == "advance_request_payer":
            items.append(
                PaymentTargetItem(
                    target_type="advance",
                    description=p_text or ("Προκαταβολή" if lang == "el" else "Advance"),
                    period_text=p_text,
                    applied_amount=line.allocated_amount,
                    currency=payment.base_currency,
                )
            )
        else:
            t_type = "rent" if line.payment_domain == "rent" else "common_charges"
            items.append(
                PaymentTargetItem(
                    target_type=t_type,
                    description=p_text or t_type,
                    period_text=p_text,
                    applied_amount=line.allocated_amount,
                    currency=payment.base_currency,
                )
            )
    return tuple(items)


def _check_non_rent_receipt_allocations(
    ledger_repo: LedgerRepositoryPort, payment: PaymentRecord, allocations: list[PaymentAllocationRecord],
) -> None:
    org_id = payment.organization_id
    assessment_ids = {line.common_charge_assessment_id for line in allocations} - {None}
    assessments = {}
    if assessment_ids:
        for stmt in ledger_repo.list_statements_for_building(payment.building_id, organization_id=org_id):
            if stmt.id is not None:
                assessments.update({
                    a.id: a for a in ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id)
                    if a.id in assessment_ids
                })
    allowed_domains = (
        {"common_charges", "private_bill", "rent"}
        if payment.payment_domain == "combined"
        else {payment.payment_domain}
    )
    for line in allocations:
        if (
            line.payment_domain not in allowed_domains or line.lease_payer_id != payment.lease_payer_id
            or line.unit_owner_id != payment.unit_owner_id
        ):
            raise SiloAccessDeniedError("Target not found.")
        if line.common_charge_assessment_id is not None:
            assessment = assessments.get(line.common_charge_assessment_id)
            if (
                assessment is None or assessment.apartment_id != payment.apartment_id
                or assessment.unit_owner_id != line.unit_owner_id
            ):
                raise SiloAccessDeniedError("Target not found.")
            if assessment.payer_responsibility == "tenant":
                apartment_charge = assessment.lease_id is None and assessment.lease_payer_id is None
                if payment.payer_type == "owner" or (
                    not apartment_charge and (
                        assessment.lease_payer_id != line.lease_payer_id or assessment.lease_id != payment.lease_id
                    )
                ):
                    raise SiloAccessDeniedError("Target not found.")
        if line.expense_bill_id is not None:
            bill = ledger_repo.get_expense_bill_by_id(line.expense_bill_id, organization_id=org_id)
            if bill is None or bill.building_id != payment.building_id:
                raise SiloAccessDeniedError("Target not found.")
            if bill.apartment_id is not None and bill.apartment_id != payment.apartment_id:
                raise SiloAccessDeniedError("Target not found.")
            if line.expense_allocation_id is not None:
                ea = ledger_repo.get_expense_allocation_by_id(line.expense_allocation_id, organization_id=org_id)
                if ea is None or ea.expense_bill_id != bill.id or ea.apartment_id != payment.apartment_id:
                    raise SiloAccessDeniedError("Target not found.")
