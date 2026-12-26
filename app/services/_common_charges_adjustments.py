"""Credit-reconciliation, delta-transfer, and manual-adjustment helpers for ``CommonChargesService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from typing import Literal

from app.domain.building import (
    ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord, UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord, CommonChargeStatementRecord,
    ExpenseAllocationRecord, ExpenseBillRecord, PaymentAllocationRecord, PaymentRecord,
)
from app.engines._common import EngineValidationError, currency_minor_units, quantize_money, zero_if_dust
from app.engines.allocation_engine import resolve_apartment_occupancy
from app.engines.billing_cycle_engine import build_monthly_actual_statement
from app.engines.split_ledger_engine import build_period_assessments
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services import _common_charges_helpers as _h
from app.services._common_charges_helpers import (
    AdjustmentDeltaLine, BuildingCalculationInputs, CommonChargesValidationError,
    ManualAdjustmentResult, PayerKey, RecalculateAdjustmentResult,
)

_ZERO_MONEY = Decimal("0.00")
_ONE_FX = Decimal("1.000000")


def load_monthly_calculation_inputs(
    *, org_id: int, building: BuildingRecord, user: IamUserRecord,
    year: int, month: int, building_repo: BuildingRepositoryPort, ledger_repo: LedgerRepositoryPort,
) -> BuildingCalculationInputs:
    """Load building entities and issued ``common_charges`` bills (excluding drafts/void/standalone)."""
    assert building.id is not None
    effective_config = _h.resolve_effective_config(building, user)
    apartments = tuple(building_repo.list_apartments_for_building(building.id, organization_id=org_id, active_only=True))
    if not apartments:
        raise CommonChargesValidationError("Building has no active apartments.")

    leases_list: list[LeaseRecord] = []
    owners_list: list[UnitOwnerRecord] = []
    all_payers_list: list[LeasePayerRecord] = []
    seen_lease_ids: set[int] = set()
    for apt in apartments:
        if apt.id is None:
            continue
        owners_list.extend(building_repo.list_unit_owners_for_apartment(apt.id, organization_id=org_id, active_only=False))
        for lease in building_repo.list_leases_for_apartment(apt.id, organization_id=org_id):
            leases_list.append(lease)
            if lease.id is not None and lease.id not in seen_lease_ids:
                seen_lease_ids.add(lease.id)
                all_payers_list.extend(building_repo.list_lease_payers(lease.id, organization_id=org_id, active_only=False))

    profiles = tuple(building_repo.list_allocation_profiles_for_building(building.id, organization_id=org_id))
    bills = tuple(
        b for b in ledger_repo.list_expense_bills(
            building.id, billing_year=year, billing_month=month,
            collection_mode="common_charges", organization_id=org_id,
        )
        if b.status == "issued" and b.silo == "building" and b.beneficiary_type == "building" and b.verification_status != "rejected"
    )
    return BuildingCalculationInputs(
        effective_config=effective_config, apartments=apartments, leases=tuple(leases_list),
        profiles=profiles, unit_owners=tuple(owners_list), lease_payers=tuple(all_payers_list), bills=bills,
        apt_uuid_by_id={a.id: a.public_uuid for a in apartments if a.id is not None},
        lease_uuid_by_id={ls.id: ls.public_uuid for ls in leases_list if ls.id is not None},
        payer_uuid_by_id={p.id: p.public_uuid for p in all_payers_list if p.id is not None},
        owner_uuid_by_id={o.id: o.public_uuid for o in owners_list if o.id is not None},
    )


def persist_cost_breakdown_lines(
    *, org_id: int, building_id: int,
    cost_breakdown_lines: tuple[ExpenseAllocationRecord, ...],
    reconciled_assessments: list[CommonChargeAssessmentRecord],
    ledger_repo: LedgerRepositoryPort,
) -> tuple[ExpenseAllocationRecord, ...]:
    """Link ``common_charges`` cost-breakdown lines to persisted assessments and save per bill."""
    if not cost_breakdown_lines:
        return ()
    by_obligor = {payer_key_for_assessment(a): a for a in reconciled_assessments}
    by_apt_resp: dict[tuple[int, str], list[CommonChargeAssessmentRecord]] = {}
    for assess in reconciled_assessments:
        by_apt_resp.setdefault((assess.apartment_id, assess.payer_responsibility), []).append(assess)

    grouped: dict[int, list[ExpenseAllocationRecord]] = {}
    for ea in cost_breakdown_lines:
        match = by_obligor.get((ea.apartment_id, ea.payer_responsibility, ea.lease_payer_id, ea.unit_owner_id))
        if match is None:
            candidates = by_apt_resp.get((ea.apartment_id, ea.payer_responsibility), [])
            match = candidates[0] if len(candidates) == 1 else None
        zero = quantize_money(Decimal("0"), currency=ea.currency)
        linked = replace(
            ea, building_id=building_id, collection_mode="common_charges",
            beneficiary_type="building", beneficiary_unit_owner_id=None,
            amount_paid=zero, status="unpaid",
            common_charge_assessment_id=match.id if match is not None else None,
        )
        grouped.setdefault(linked.expense_bill_id, []).append(linked)

    saved_all: list[ExpenseAllocationRecord] = []
    for bill_id, lines in grouped.items():
        saved = ledger_repo.replace_expense_allocations_for_bill(bill_id, lines, organization_id=org_id)
        if saved:
            saved_all.extend(saved)
    return tuple(saved_all)


def create_correction_bill(
    *, ledger_repo: LedgerRepositoryPort, org_id: int, building: BuildingRecord,
    apartment_id: int, statement_id: int, title: str, payer_responsibility: str,
    billing_year: int, billing_month: int, bill_date: date, amount: Decimal,
    notes: str, issued_at: datetime,
) -> ExpenseBillRecord:
    """Create an issued ``common_charges`` correction bill without legacy flags or category."""
    assert building.id is not None
    return ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apartment_id,
            common_charge_statement_id=statement_id, title=title, payer_responsibility=payer_responsibility,
            collection_mode="common_charges", status="issued", issued_at=issued_at,
            silo="building", beneficiary_type="building", beneficiary_unit_owner_id=None,
            origin_type="correction", entry_direction="charge",
            billing_year=billing_year, billing_month=billing_month, bill_date=bill_date,
            currency_original=building.base_currency, amount_original=amount,
            exchange_rate_to_base=_ONE_FX, base_currency=building.base_currency, amount_base=amount,
            notes=notes, ingestion_source="manual", verification_status="verified",
        )
    )


def payer_key_for_assessment(assess: CommonChargeAssessmentRecord) -> PayerKey:
    """Return canonical responsible-payer key for an assessment."""
    return (assess.apartment_id, assess.payer_responsibility, assess.lease_payer_id, assess.unit_owner_id)


def derive_assessment_status(amount_due: Decimal, amount_paid: Decimal, *, currency: str = "EUR") -> str:
    """Derive ``unpaid | partially_paid | paid`` status from due and paid amounts."""
    decimals = currency_minor_units(currency)
    zero = quantize_money(_ZERO_MONEY, decimals=decimals)
    due_q = quantize_money(amount_due, decimals=decimals)
    paid_q = quantize_money(amount_paid, decimals=decimals)
    if due_q == zero or paid_q >= due_q:
        return "paid"
    return "partially_paid" if paid_q > zero else "unpaid"


def find_matching_assessment(
    assessments: list[CommonChargeAssessmentRecord], *,
    apartment_id: int, payer_responsibility: str,
    lease_payer_id: int | None, unit_owner_id: int | None,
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


def create_credit_payment(
    *, ledger_repo: LedgerRepositoryPort, org_id: int, building: BuildingRecord,
    apartment_id: int, lease_id: int | None, lease_payer_id: int | None, unit_owner_id: int | None,
    payer_responsibility: str, credit_amount: Decimal, target_stmt: CommonChargeStatementRecord,
    payment_date: date, notes: str, target_assessments: list[CommonChargeAssessmentRecord],
) -> PaymentRecord:
    """Create a verified ``adjustment_credit`` payment + allocation and reconcile matching target assessment."""
    assert building.id is not None
    pmt = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apartment_id,
            lease_id=lease_id, lease_payer_id=lease_payer_id, unit_owner_id=unit_owner_id,
            payer_type="owner" if payer_responsibility == "owner" else "tenant",
            payment_domain="common_charges", beneficiary_type="building", beneficiary_unit_owner_id=None,
            payment_date=payment_date, payment_method="adjustment_credit",
            currency_original=building.base_currency, amount_original=credit_amount,
            exchange_rate_to_base=_ONE_FX, base_currency=building.base_currency, amount_base=credit_amount,
            verification_status="verified", notes=notes,
        )
    )
    assert pmt.id is not None
    matching = find_matching_assessment(
        target_assessments, apartment_id=apartment_id, payer_responsibility=payer_responsibility,
        lease_payer_id=lease_payer_id, unit_owner_id=unit_owner_id,
    )
    if matching is None:
        assert target_stmt.id is not None
        matching = ledger_repo.create_assessment(
            CommonChargeAssessmentRecord(
                organization_id=org_id, statement_id=target_stmt.id, apartment_id=apartment_id,
                lease_id=lease_id, lease_payer_id=lease_payer_id, unit_owner_id=unit_owner_id,
                payer_responsibility=payer_responsibility, currency=target_stmt.currency,
                amount_due=_ZERO_MONEY, status="paid", due_date=target_stmt.due_date,
            )
        )
        target_assessments.append(matching)
    assert matching.id is not None
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id, payment_id=pmt.id, payment_domain="common_charges",
            target_type="common_charge_assessment", common_charge_assessment_id=matching.id,
            lease_payer_id=lease_payer_id, unit_owner_id=unit_owner_id,
            billing_year=target_stmt.year, billing_month=target_stmt.month,
            allocated_amount=credit_amount, notes=notes,
        )
    )
    decimals = currency_minor_units(target_stmt.currency)
    new_paid = quantize_money(matching.amount_paid + credit_amount, decimals=decimals)
    updated = ledger_repo.update_assessment_settlement(
        matching.public_uuid, amount_paid=new_paid,
        status=derive_assessment_status(matching.amount_due, new_paid, currency=target_stmt.currency),
        organization_id=org_id,
    )
    if updated is not None:
        target_assessments[target_assessments.index(matching)] = updated
    return pmt


def execute_recalculate_adjustment(
    *, org_id: int, user: IamUserRecord, building: BuildingRecord,
    source_stmt: CommonChargeStatementRecord, target_stmt: CommonChargeStatementRecord,
    source_year: int, source_month: int, target_year: int, target_month: int,
    ref_date: date, issued_at: datetime,
    building_repo: BuildingRepositoryPort, ledger_repo: LedgerRepositoryPort,
) -> RecalculateAdjustmentResult:
    """Compute per-payer deltas vs frozen ``source_stmt`` assessments and transfer to ``target_stmt``."""
    assert building.id is not None and source_stmt.id is not None and target_stmt.id is not None
    inputs = load_monthly_calculation_inputs(
        org_id=org_id, building=building, user=user, year=source_year, month=source_month,
        building_repo=building_repo, ledger_repo=ledger_repo,
    )
    decimals = currency_minor_units(source_stmt.currency)
    zero = quantize_money(_ZERO_MONEY, decimals=decimals)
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
        old_totals[key] = quantize_money(old_totals.get(key, zero) + assess.amount_due, decimals=decimals)
        if assess.lease_id is not None:
            lease_id_by_key.setdefault(key, assess.lease_id)
    for assess in new_assess_res.assessments:
        key = payer_key_for_assessment(assess)
        if key not in old_totals and key not in new_totals:
            ordered_keys.append(key)
        new_totals[key] = quantize_money(new_totals.get(key, zero) + assess.amount_due, decimals=decimals)
        if assess.lease_id is not None:
            lease_id_by_key.setdefault(key, assess.lease_id)

    target_assessments = ledger_repo.list_assessments_for_statement(target_stmt.id, organization_id=org_id)
    bill_date = _h.effective_bill_date_for_period(target_year, target_month, ref_date=ref_date)
    lines: list[AdjustmentDeltaLine] = []
    transferred_count = 0
    for key in ordered_keys:
        apt_id, resp, lp_id, owner_id = key
        old_amt, new_amt = old_totals.get(key, zero), new_totals.get(key, zero)
        delta = zero_if_dust(quantize_money(new_amt - old_amt, decimals=decimals))
        if delta > zero:
            created_bill = create_correction_bill(
                ledger_repo=ledger_repo, org_id=org_id, building=building, apartment_id=apt_id,
                statement_id=target_stmt.id, title=f"Adjustment debit ({source_year:04d}-{source_month:02d})",
                payer_responsibility=resp, billing_year=target_year, billing_month=target_month,
                bill_date=bill_date, amount=delta, issued_at=issued_at,
                notes=f"Recalculated delta from {source_year:04d}-{source_month:02d} (old={old_amt:.2f}, new={new_amt:.2f})",
            )
            transferred_count += 1
            kind: Literal["debit_expense", "credit_payment", "unchanged"] = "debit_expense"
            created_uuid: str | None = created_bill.public_uuid
        elif delta < zero:
            created_pmt = create_credit_payment(
                ledger_repo=ledger_repo, org_id=org_id, building=building, apartment_id=apt_id,
                lease_id=lease_id_by_key.get(key), lease_payer_id=lp_id, unit_owner_id=owner_id,
                payer_responsibility=resp, credit_amount=abs(delta), target_stmt=target_stmt,
                payment_date=bill_date,
                notes=f"Adjustment credit ({source_year:04d}-{source_month:02d}: old={old_amt:.2f}, new={new_amt:.2f})",
                target_assessments=target_assessments,
            )
            transferred_count += 1
            kind, created_uuid = "credit_payment", created_pmt.public_uuid
        else:
            kind, created_uuid = "unchanged", None
        lines.append(
            AdjustmentDeltaLine(
                apartment_uuid=inputs.apt_uuid_by_id.get(apt_id, ""), payer_responsibility=resp,
                lease_payer_uuid=inputs.payer_uuid_by_id.get(lp_id) if lp_id is not None else None,
                unit_owner_uuid=inputs.owner_uuid_by_id.get(owner_id) if owner_id is not None else None,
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
    *, org_id: int, building: BuildingRecord, apartment: ApartmentRecord,
    target_stmt: CommonChargeStatementRecord, year: int, month: int,
    resp: Literal["tenant", "owner"], parsed_amount: Decimal, cleaned_reason: str,
    ref_date: date, issued_at: datetime,
    building_repo: BuildingRepositoryPort, ledger_repo: LedgerRepositoryPort,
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
            p for p in building_repo.list_lease_payers(lease_id, organization_id=org_id, active_only=False)
            if (p.is_active or p.valid_to is not None) and p.is_valid_on(period_start)
            and p.charge_category in ("all", "common_charges", "utilities")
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
        created_bill = create_correction_bill(
            ledger_repo=ledger_repo, org_id=org_id, building=building, apartment_id=apartment.id,
            statement_id=target_stmt.id, title=f"Manual adjustment: {cleaned_reason[:160]}",
            payer_responsibility=resp, billing_year=year, billing_month=month,
            bill_date=bill_date, amount=parsed_amount, issued_at=issued_at, notes=cleaned_reason,
        )
        kind: Literal["debit_expense", "credit_payment"] = "debit_expense"
        created_uuid = created_bill.public_uuid
    else:
        target_assessments = ledger_repo.list_assessments_for_statement(target_stmt.id, organization_id=org_id)
        created_pmt = create_credit_payment(
            ledger_repo=ledger_repo, org_id=org_id, building=building, apartment_id=apartment.id,
            lease_id=lease_id, lease_payer_id=lease_payer_id, unit_owner_id=unit_owner_id,
            payer_responsibility=resp, credit_amount=abs(parsed_amount),
            target_stmt=target_stmt, payment_date=bill_date,
            notes=cleaned_reason, target_assessments=target_assessments,
        )
        kind, created_uuid = "credit_payment", created_pmt.public_uuid
    return ManualAdjustmentResult(
        building_uuid=building.public_uuid, apartment_uuid=apartment.public_uuid,
        year=year, month=month, payer_responsibility=resp, amount=parsed_amount,
        transfer_kind=kind, created_record_uuid=created_uuid, reason=cleaned_reason,
    )
