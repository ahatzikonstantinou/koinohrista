"""Credit-reconciliation, delta-transfer, and manual-adjustment helpers for ``CommonChargesService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

from app.domain.building import ApartmentRecord, BuildingRecord
from app.domain.iam import IamUserRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines._common import EngineValidationError, quantize_money, zero_if_dust
from app.engines.allocation_engine import resolve_apartment_occupancy
from app.engines.billing_cycle_engine import build_monthly_actual_statement
from app.engines.split_ledger_engine import build_period_assessments
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services import _common_charges_helpers as _h
from app.services._common_charges_helpers import (
    AdjustmentDeltaLine,
    CommonChargesValidationError,
    ManualAdjustmentResult,
    PayerKey,
    RecalculateAdjustmentResult,
)

_ZERO_MONEY = Decimal("0.00")
_ONE_FX = Decimal("1.000000")


def payer_key_for_assessment(assess: CommonChargeAssessmentRecord) -> PayerKey:
    """Return canonical responsible-payer key for an assessment."""
    return (assess.apartment_id, assess.payer_responsibility, assess.lease_payer_id, assess.unit_owner_id)


def derive_assessment_status(amount_due: Decimal, amount_paid: Decimal) -> str:
    """Derive ``unpaid | partially_paid | paid`` status from due and paid amounts."""
    due_q = quantize_money(amount_due, decimals=2)
    paid_q = quantize_money(amount_paid, decimals=2)
    if due_q == _ZERO_MONEY or paid_q >= due_q:
        return "paid"
    if paid_q > _ZERO_MONEY:
        return "partially_paid"
    return "unpaid"


def find_matching_assessment(
    assessments: list[CommonChargeAssessmentRecord],
    *,
    apartment_id: int,
    payer_responsibility: str,
    lease_payer_id: int | None,
    unit_owner_id: int | None,
) -> CommonChargeAssessmentRecord | None:
    """Locate the matching target assessment for a credit allocation."""
    target_key: PayerKey = (apartment_id, payer_responsibility, lease_payer_id, unit_owner_id)
    for assess in assessments:
        if payer_key_for_assessment(assess) == target_key:
            return assess
    if lease_payer_id is None and unit_owner_id is None:
        for assess in assessments:
            if assess.apartment_id == apartment_id and assess.payer_responsibility == payer_responsibility:
                return assess
    return None


def apply_verified_period_credits(
    *,
    ledger_repo: LedgerRepositoryPort,
    building_id: int,
    org_id: int,
    year: int,
    month: int,
    assessments: list[CommonChargeAssessmentRecord],
) -> list[CommonChargeAssessmentRecord]:
    """Re-apply verified period payment allocations (e.g. ``adjustment_credit``) to fresh draft assessments."""
    if not assessments:
        return assessments
    verified_payments = ledger_repo.list_payments(building_id, verification_status="verified", organization_id=org_id)
    credits_by_uuid: dict[str, Decimal] = {}
    for pmt in verified_payments:
        if pmt.id is None:
            continue
        pmt_resp = "owner" if pmt.payer_type == "owner" else "tenant"
        for alloc in ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org_id):
            if alloc.target_type != "common_charge_assessment" or alloc.billing_year != year or alloc.billing_month != month:
                continue
            match = find_matching_assessment(
                assessments,
                apartment_id=pmt.apartment_id,
                payer_responsibility=pmt_resp,
                lease_payer_id=alloc.lease_payer_id,
                unit_owner_id=alloc.unit_owner_id,
            )
            if match is None:
                continue
            amt = quantize_money(alloc.allocated_amount, decimals=2)
            credits_by_uuid[match.public_uuid] = credits_by_uuid.get(match.public_uuid, _ZERO_MONEY) + amt

    if not credits_by_uuid:
        return assessments

    updated_list: list[CommonChargeAssessmentRecord] = []
    for assess in assessments:
        paid = quantize_money(credits_by_uuid.get(assess.public_uuid, _ZERO_MONEY), decimals=2)
        if paid > _ZERO_MONEY:
            new_status = derive_assessment_status(assess.amount_due, paid)
            updated = ledger_repo.update_assessment_settlement(
                assess.public_uuid, amount_paid=paid, status=new_status, organization_id=org_id
            )
            updated_list.append(updated if updated is not None else assess)
        else:
            updated_list.append(assess)
    return updated_list


def create_credit_payment(
    *,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    building: BuildingRecord,
    apartment_id: int,
    lease_id: int | None,
    lease_payer_id: int | None,
    unit_owner_id: int | None,
    payer_responsibility: str,
    credit_amount: Decimal,
    target_year: int,
    target_month: int,
    payment_date: date,
    notes: str,
    target_assessments: list[CommonChargeAssessmentRecord],
) -> PaymentRecord:
    """Create a verified ``adjustment_credit`` payment + allocation and reconcile matching target assessment."""
    assert building.id is not None
    pmt = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=building.id,
            apartment_id=apartment_id,
            lease_id=lease_id,
            lease_payer_id=lease_payer_id,
            unit_owner_id=unit_owner_id,
            payer_type="owner" if payer_responsibility == "owner" else "tenant",
            payment_date=payment_date,
            payment_method="adjustment_credit",
            currency_original=building.base_currency,
            amount_original=credit_amount,
            exchange_rate_to_base=_ONE_FX,
            base_currency=building.base_currency,
            amount_base=credit_amount,
            verification_status="verified",
            notes=notes,
        )
    )
    assert pmt.id is not None
    matching = find_matching_assessment(
        target_assessments,
        apartment_id=apartment_id,
        payer_responsibility=payer_responsibility,
        lease_payer_id=lease_payer_id,
        unit_owner_id=unit_owner_id,
    )
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id,
            payment_id=pmt.id,
            target_type="common_charge_assessment",
            common_charge_assessment_id=matching.id if matching is not None else None,
            lease_payer_id=lease_payer_id,
            unit_owner_id=unit_owner_id,
            billing_year=target_year,
            billing_month=target_month,
            allocated_amount=credit_amount,
            notes=notes,
        )
    )
    if matching is not None and matching.id is not None:
        verified_allocs = sum(
            (
                quantize_money(a.allocated_amount, decimals=2)
                for a in ledger_repo.list_allocations_for_target(
                    common_charge_assessment_id=matching.id, organization_id=org_id
                )
                if (p := ledger_repo.get_payment_by_id(a.payment_id, organization_id=org_id)) is not None
                and p.verification_status == "verified"
            ),
            _ZERO_MONEY,
        )
        new_paid = max(quantize_money(matching.amount_paid + credit_amount, decimals=2), verified_allocs)
        ledger_repo.update_assessment_settlement(
            matching.public_uuid,
            amount_paid=new_paid,
            status=derive_assessment_status(matching.amount_due, new_paid),
            organization_id=org_id,
        )
    return pmt


def execute_recalculate_adjustment(
    *,
    org_id: int,
    user: IamUserRecord,
    building: BuildingRecord,
    source_stmt: CommonChargeStatementRecord,
    target_stmt: CommonChargeStatementRecord,
    source_year: int,
    source_month: int,
    target_year: int,
    target_month: int,
    ref_date: date,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
) -> RecalculateAdjustmentResult:
    """Compute per-payer deltas vs frozen ``source_stmt`` assessments and transfer to ``target_stmt``."""
    assert building.id is not None and source_stmt.id is not None and target_stmt.id is not None
    inputs = _h.load_building_calculation_inputs(
        org_id=org_id, building=building, user=user, year=source_year, month=source_month,
        building_repo=building_repo, ledger_repo=ledger_repo,
    )
    try:
        new_stmt_res = build_monthly_actual_statement(
            building, inputs.apartments, inputs.leases, inputs.bills, source_year, source_month,
            profiles=inputs.profiles, country_config=inputs.effective_config,
            statement_status=source_stmt.status, reference_date=None,
        )
        new_assess_res = build_period_assessments(
            new_stmt_res, inputs.unit_owners, inputs.lease_payers,
            statement_id=source_stmt.id, on_date=date(source_year, source_month, 1),
        )
    except EngineValidationError as exc:
        raise CommonChargesValidationError(str(exc)) from exc

    old_assessments = ledger_repo.list_assessments_for_statement(source_stmt.id, organization_id=org_id)
    old_totals: dict[PayerKey, Decimal] = {}
    new_totals: dict[PayerKey, Decimal] = {}
    lease_id_by_key: dict[PayerKey, int | None] = {}
    ordered_keys: list[PayerKey] = []

    for assess in old_assessments:
        key = payer_key_for_assessment(assess)
        if key not in old_totals and key not in new_totals:
            ordered_keys.append(key)
        old_totals[key] = quantize_money(old_totals.get(key, _ZERO_MONEY) + assess.amount_due, decimals=2)
        if assess.lease_id is not None:
            lease_id_by_key.setdefault(key, assess.lease_id)

    for assess in new_assess_res.assessments:
        key = payer_key_for_assessment(assess)
        if key not in old_totals and key not in new_totals:
            ordered_keys.append(key)
        new_totals[key] = quantize_money(new_totals.get(key, _ZERO_MONEY) + assess.amount_due, decimals=2)
        if assess.lease_id is not None:
            lease_id_by_key.setdefault(key, assess.lease_id)

    target_assessments = ledger_repo.list_assessments_for_statement(target_stmt.id, organization_id=org_id)
    bill_date = _h.effective_bill_date_for_period(target_year, target_month, ref_date=ref_date)
    lines: list[AdjustmentDeltaLine] = []
    transferred_count = 0

    for key in ordered_keys:
        apt_id, resp, lp_id, owner_id = key
        old_amt = old_totals.get(key, _ZERO_MONEY)
        new_amt = new_totals.get(key, _ZERO_MONEY)
        delta = zero_if_dust(quantize_money(new_amt - old_amt, decimals=2))
        apt_uuid = inputs.apt_uuid_by_id.get(apt_id, "")
        lp_uuid = inputs.payer_uuid_by_id.get(lp_id) if lp_id is not None else None
        owner_uuid = inputs.owner_uuid_by_id.get(owner_id) if owner_id is not None else None

        if delta > _ZERO_MONEY:
            created_bill = ledger_repo.create_expense_bill(
                ExpenseBillRecord(
                    organization_id=org_id, building_id=building.id, apartment_id=apt_id,
                    common_charge_statement_id=target_stmt.id,
                    title=f"Adjustment debit ({source_year:04d}-{source_month:02d})",
                    category="adjustment_debit", payer_responsibility=resp,
                    include_in_monthly_sheet=True, track_settlement=False,
                    billing_year=target_year, billing_month=target_month, bill_date=bill_date,
                    currency_original=building.base_currency, amount_original=delta,
                    exchange_rate_to_base=_ONE_FX, base_currency=building.base_currency, amount_base=delta,
                    notes=f"Recalculated delta from {source_year:04d}-{source_month:02d} (old={old_amt:.2f}, new={new_amt:.2f})",
                    ingestion_source="manual", verification_status="verified",
                )
            )
            transferred_count += 1
            kind: Literal["debit_expense", "credit_payment", "unchanged"] = "debit_expense"
            created_uuid: str | None = created_bill.public_uuid
        elif delta < _ZERO_MONEY:
            created_pmt = create_credit_payment(
                ledger_repo=ledger_repo, org_id=org_id, building=building, apartment_id=apt_id,
                lease_id=lease_id_by_key.get(key), lease_payer_id=lp_id, unit_owner_id=owner_id,
                payer_responsibility=resp, credit_amount=abs(delta),
                target_year=target_year, target_month=target_month, payment_date=bill_date,
                notes=f"Adjustment credit ({source_year:04d}-{source_month:02d}: old={old_amt:.2f}, new={new_amt:.2f})",
                target_assessments=target_assessments,
            )
            transferred_count += 1
            kind = "credit_payment"
            created_uuid = created_pmt.public_uuid
        else:
            kind = "unchanged"
            created_uuid = None

        lines.append(
            AdjustmentDeltaLine(
                apartment_uuid=apt_uuid, payer_responsibility=resp,
                lease_payer_uuid=lp_uuid, unit_owner_uuid=owner_uuid,
                old_amount=old_amt, new_amount=new_amt, delta=delta,
                transfer_kind=kind, created_record_uuid=created_uuid,
            )
        )

    return RecalculateAdjustmentResult(
        building_uuid=building.public_uuid, source_year=source_year, source_month=source_month,
        target_year=target_year, target_month=target_month,
        transferred_count=transferred_count, lines=tuple(lines),
    )


def execute_manual_adjustment(
    *,
    org_id: int,
    building: BuildingRecord,
    apartment: ApartmentRecord,
    target_stmt: CommonChargeStatementRecord,
    year: int,
    month: int,
    resp: Literal["tenant", "owner"],
    parsed_amount: Decimal,
    cleaned_reason: str,
    ref_date: date,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
) -> ManualAdjustmentResult:
    """Resolve responsible payer and apply a single-apartment +/- manual adjustment."""
    assert building.id is not None and apartment.id is not None and target_stmt.id is not None
    lease_id: int | None = None
    lease_payer_id: int | None = None
    unit_owner_id: int | None = None
    period_start = date(year, month, 1)

    if resp == "tenant":
        leases = building_repo.list_leases_for_apartment(apartment.id, organization_id=org_id)
        occ = resolve_apartment_occupancy([apartment], leases, year, month)[apartment.id]
        if occ.active_lease is None or occ.active_lease.id is None:
            raise CommonChargesValidationError(
                f"Apartment {apartment.name} has no active lease for {year:04d}-{month:02d}; cannot apply tenant adjustment."
            )
        lease_id = occ.active_lease.id
        active_payers = [
            p for p in building_repo.list_lease_payers(lease_id, organization_id=org_id, active_only=True)
            if p.charge_category in ("all", "common_charges", "utilities")
        ]
        if len(active_payers) == 1:
            lease_payer_id = active_payers[0].id
    else:
        owners = [
            o for o in building_repo.list_unit_owners_for_apartment(
                apartment.id, organization_id=org_id, active_only=True, on_date=period_start
            )
            if o.ownership_type in ("full_ownership", "usufruct")
        ]
        if not owners:
            raise CommonChargesValidationError(
                f"Apartment {apartment.name} has no active operational owner on {period_start.isoformat()}."
            )
        if len(owners) == 1:
            unit_owner_id = owners[0].id

    bill_date = _h.effective_bill_date_for_period(year, month, ref_date=ref_date)
    if parsed_amount > _ZERO_MONEY:
        created_bill = ledger_repo.create_expense_bill(
            ExpenseBillRecord(
                organization_id=org_id, building_id=building.id, apartment_id=apartment.id,
                common_charge_statement_id=target_stmt.id,
                title=f"Manual adjustment: {cleaned_reason[:160]}",
                category="adjustment_debit", payer_responsibility=resp,
                include_in_monthly_sheet=True, track_settlement=False,
                billing_year=year, billing_month=month, bill_date=bill_date,
                currency_original=building.base_currency, amount_original=parsed_amount,
                exchange_rate_to_base=_ONE_FX, base_currency=building.base_currency, amount_base=parsed_amount,
                notes=cleaned_reason, ingestion_source="manual", verification_status="verified",
            )
        )
        kind: Literal["debit_expense", "credit_payment"] = "debit_expense"
        created_uuid = created_bill.public_uuid
    else:
        target_assessments = ledger_repo.list_assessments_for_statement(target_stmt.id, organization_id=org_id)
        created_pmt = create_credit_payment(
            ledger_repo=ledger_repo, org_id=org_id, building=building, apartment_id=apartment.id,
            lease_id=lease_id, lease_payer_id=lease_payer_id, unit_owner_id=unit_owner_id,
            payer_responsibility=resp, credit_amount=abs(parsed_amount),
            target_year=year, target_month=month, payment_date=bill_date,
            notes=cleaned_reason, target_assessments=target_assessments,
        )
        kind = "credit_payment"
        created_uuid = created_pmt.public_uuid

    return ManualAdjustmentResult(
        building_uuid=building.public_uuid, apartment_uuid=apartment.public_uuid,
        year=year, month=month, payer_responsibility=resp,
        amount=parsed_amount, transfer_kind=kind, created_record_uuid=created_uuid, reason=cleaned_reason,
    )
