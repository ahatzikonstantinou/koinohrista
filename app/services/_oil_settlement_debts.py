"""BUILDING_SILO debt loading, offset application/reversal, and settlement bill sync helpers.

Zero SQLAlchemy, zero FastAPI, zero Starlette, and zero Pydantic imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timezone
from decimal import Decimal
from typing import Any, Literal
from uuid import uuid4

from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilTankSettlementRecord,
)
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
)
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.engines.inventory_settlement_engine import BuildingSiloDebtItem, OilSettlementPlanResult
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services._oil_helpers import OilConflictError, OilValidationError, clean_optional_text
from app.services._oil_settlement_helpers import OilSettlementEligibleDebtView

_ZERO = Decimal("0.00")
_ONE_FX = Decimal("1.000000")


def _derive_status(amount_due: Decimal, amount_paid: Decimal, currency: str) -> str:
    due = quantize_money(amount_due, currency=currency)
    paid = quantize_money(amount_paid, currency=currency)
    if due == _ZERO or paid >= due:
        return "paid"
    if paid > _ZERO:
        return "partially_paid"
    return "unpaid"


def _compute_expense_allocation_verified_paid(
    *,
    ledger_repo: LedgerRepositoryPort,
    ea: ExpenseAllocationRecord,
    org_id: int,
    currency: str,
) -> Decimal:
    assert ea.id is not None
    verified_allocs = _ZERO
    for pa in ledger_repo.list_allocations_for_target(expense_allocation_id=ea.id, organization_id=org_id):
        pmt = ledger_repo.get_payment_by_id(pa.payment_id, organization_id=org_id)
        if pmt is not None and pmt.verification_status == "verified":
            verified_allocs += quantize_money(pa.allocated_amount, currency=currency)
    return max(quantize_money(ea.amount_paid, currency=currency), verified_allocs)


def _compute_assessment_verified_paid(
    *,
    ledger_repo: LedgerRepositoryPort,
    assess: CommonChargeAssessmentRecord,
    org_id: int,
    currency: str,
) -> Decimal:
    assert assess.id is not None
    verified_allocs = _ZERO
    for pa in ledger_repo.list_allocations_for_target(common_charge_assessment_id=assess.id, organization_id=org_id):
        pmt = ledger_repo.get_payment_by_id(pa.payment_id, organization_id=org_id)
        if pmt is not None and pmt.verification_status == "verified":
            verified_allocs += quantize_money(pa.allocated_amount, currency=currency)
    return max(quantize_money(assess.amount_paid, currency=currency), verified_allocs)


def load_open_building_silo_debts(
    *,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    building: BuildingRecord,
    lease: LeaseRecord,
    lease_payers: Sequence[LeasePayerRecord],
    currency: str,
    exclude_bill_id: int | None = None,
) -> tuple[list[BuildingSiloDebtItem], list[OilSettlementEligibleDebtView], dict[str, tuple[str, int]]]:
    """Collect all open BUILDING_SILO obligations for ``lease`` in ``currency``."""
    assert building.id is not None and lease.id is not None
    payer_by_id = {p.id: p for p in lease_payers if p.id is not None}
    items: list[BuildingSiloDebtItem] = []
    views: list[OilSettlementEligibleDebtView] = []
    uuid_to_key: dict[str, tuple[str, int]] = {}

    exp_allocs = ledger_repo.list_expense_allocations(
        organization_id=org_id, lease_id=lease.id, unpaid_only=True
    )
    bill_cache: dict[int, ExpenseBillRecord | None] = {}
    for ea in exp_allocs:
        if ea.id is None or ea.payer_responsibility != "tenant" or ea.lease_payer_id is None:
            continue
        if ea.collection_mode != "standalone" or ea.common_charge_assessment_id is not None:
            continue
        if exclude_bill_id is not None and ea.expense_bill_id == exclude_bill_id:
            continue
        if ea.expense_bill_id not in bill_cache:
            bill_cache[ea.expense_bill_id] = ledger_repo.get_expense_bill_by_id(
                ea.expense_bill_id, organization_id=org_id
            )
        bill = bill_cache[ea.expense_bill_id]
        if (
            bill is None
            or bill.building_id != building.id
            or bill.silo != "building"
            or bill.collection_mode != "standalone"
            or bill.status != "issued"
            or bill.entry_direction == "refund"
            or bill.verification_status != "verified"
            or bill.base_currency.strip().upper() != currency
        ):
            continue
        paid = _compute_expense_allocation_verified_paid(
            ledger_repo=ledger_repo, ea=ea, org_id=org_id, currency=currency
        )
        outstanding = max(_ZERO, quantize_money(ea.amount_due, currency=currency) - paid)
        if outstanding <= _ZERO:
            continue
        due_dt = ea.due_date or bill.due_date or bill.bill_date or date(bill.billing_year, bill.billing_month, 1)
        payer = payer_by_id.get(ea.lease_payer_id)
        payer_uuid = payer.public_uuid if payer is not None else None
        payer_name = ea.payer_name or (payer.payer_name if payer is not None else "")
        items.append(
            BuildingSiloDebtItem(
                target_type="expense_allocation",
                target_id=ea.id,
                lease_id=lease.id,
                lease_payer_id=ea.lease_payer_id,
                due_date=due_dt,
                outstanding_amount=outstanding,
                currency=currency,
                target_uuid=ea.public_uuid,
                expense_bill_id=bill.id,
                origin_type=bill.origin_type,
                description=bill.title,
                collection_mode=ea.collection_mode,
                entry_direction=bill.entry_direction,
            )
        )
        views.append(
            OilSettlementEligibleDebtView(
                target_type="expense_allocation",
                target_uuid=ea.public_uuid,
                expense_bill_uuid=bill.public_uuid,
                lease_payer_uuid=payer_uuid,
                payer_name=payer_name,
                origin_type=bill.origin_type,
                due_date=due_dt,
                outstanding_amount=outstanding,
                currency=currency,
                description=bill.title,
            )
        )
        uuid_to_key[ea.public_uuid] = ("expense_allocation", ea.id)

    stmts = {
        s.id: s
        for s in ledger_repo.list_statements_for_building(building.id, organization_id=org_id)
        if s.id is not None and s.status != "void"
    }
    seen_assess_ids: set[int] = set()
    for payer in lease_payers:
        if payer.id is None:
            continue
        for assess in ledger_repo.list_assessments_for_payer(
            lease_payer_id=payer.id, unpaid_only=True, organization_id=org_id
        ):
            if (
                assess.id is None
                or assess.id in seen_assess_ids
                or assess.lease_id != lease.id
                or assess.payer_responsibility != "tenant"
                or assess.currency.strip().upper() != currency
            ):
                continue
            stmt = stmts.get(assess.statement_id)
            if stmt is None:
                continue
            seen_assess_ids.add(assess.id)
            paid = _compute_assessment_verified_paid(
                ledger_repo=ledger_repo, assess=assess, org_id=org_id, currency=currency
            )
            outstanding = max(_ZERO, quantize_money(assess.amount_due, currency=currency) - paid)
            if outstanding <= _ZERO:
                continue
            due_dt = assess.due_date or stmt.due_date or date(stmt.year, stmt.month, 1)
            desc = f"Common charges {stmt.year:04d}-{stmt.month:02d}"
            items.append(
                BuildingSiloDebtItem(
                    target_type="common_charge_assessment",
                    target_id=assess.id,
                    lease_id=lease.id,
                    lease_payer_id=payer.id,
                    due_date=due_dt,
                    outstanding_amount=outstanding,
                    currency=currency,
                    target_uuid=assess.public_uuid,
                    expense_bill_id=None,
                    origin_type="common_charges",
                    description=desc,
                )
            )
            views.append(
                OilSettlementEligibleDebtView(
                    target_type="common_charge_assessment",
                    target_uuid=assess.public_uuid,
                    expense_bill_uuid=None,
                    lease_payer_uuid=payer.public_uuid,
                    payer_name=payer.payer_name,
                    origin_type="common_charges",
                    due_date=due_dt,
                    outstanding_amount=outstanding,
                    currency=currency,
                    description=desc,
                )
            )
            uuid_to_key[assess.public_uuid] = ("common_charge_assessment", assess.id)

    return items, views, uuid_to_key


def normalize_selected_offsets(
    selected_offsets: Mapping[Any, Decimal | int | str | float] | None,
    *,
    uuid_to_key: Mapping[str, tuple[str, int]],
    currency: str,
) -> dict[tuple[str, int], Decimal] | None:
    """Convert caller ``target_uuid -> amount`` or ``(target_type, target_uuid) -> amount`` map."""
    if selected_offsets is None:
        return None
    resolved: dict[tuple[str, int], Decimal] = {}
    for raw_key, raw_amt in selected_offsets.items():
        if isinstance(raw_key, tuple) and len(raw_key) == 2:
            t_type, t_ref = str(raw_key[0]), raw_key[1]
            if isinstance(t_ref, int):
                key = (t_type, t_ref)
            else:
                mapped = uuid_to_key.get(str(t_ref).strip().lower())
                if mapped is None or mapped[0] != t_type:
                    raise OilValidationError(f"Unknown offset target {raw_key!r}")
                key = mapped
        else:
            mapped = uuid_to_key.get(str(raw_key).strip().lower())
            if mapped is None:
                raise OilValidationError(f"Unknown offset target {raw_key!r}")
            key = mapped
        try:
            amt = quantize_money(to_decimal(raw_amt, field_name="selected_offset"), currency=currency)
        except EngineValidationError as exc:
            raise OilValidationError(str(exc)) from exc
        if amt <= _ZERO:
            raise OilValidationError("Selected offset amount must be positive.")
        resolved[key] = amt
    return resolved


def apply_or_revert_settlement_offsets(
    *,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    building_id: int,
    currency: str,
    deltas: Sequence[tuple[str, int, str | None, Decimal]],
    sign: Literal[1, -1],
) -> None:
    """Apply (``sign=+1``) or revert (``sign=-1``) Move-Out offsets on BUILDING_SILO targets."""
    touched_statement_ids: set[int] = set()

    for target_type, target_id, target_uuid, amount in deltas:
        if amount <= _ZERO:
            continue
        if target_type == "expense_allocation":
            ea = ledger_repo.get_expense_allocation_by_id(target_id, organization_id=org_id)
            if ea is None and target_uuid:
                ea = ledger_repo.get_expense_allocation_by_uuid(target_uuid, organization_id=org_id)
            if ea is None:
                raise OilConflictError("Linked expense allocation for offset no longer exists.")
            new_paid = max(_ZERO, quantize_money(ea.amount_paid + sign * amount, currency=currency))
            new_status = _derive_status(ea.amount_due, new_paid, currency)
            ledger_repo.update_expense_allocation_settlement(
                ea.public_uuid, amount_paid=new_paid, status=new_status, organization_id=org_id
            )
        elif target_type == "common_charge_assessment":
            assess = (
                ledger_repo.get_assessment_by_uuid(target_uuid, organization_id=org_id)
                if target_uuid
                else None
            )
            if assess is None:
                for stmt in ledger_repo.list_statements_for_building(building_id, organization_id=org_id):
                    if stmt.id is None:
                        continue
                    for cand in ledger_repo.list_assessments_for_statement(stmt.id, organization_id=org_id):
                        if cand.id == target_id:
                            assess = cand
                            break
                    if assess is not None:
                        break
            if assess is None:
                raise OilConflictError("Linked assessment for offset no longer exists.")
            new_paid = max(_ZERO, quantize_money(assess.amount_paid + sign * amount, currency=currency))
            new_status = _derive_status(assess.amount_due, new_paid, currency)
            updated = ledger_repo.update_assessment_settlement(
                assess.public_uuid, amount_paid=new_paid, status=new_status, organization_id=org_id
            )
            if updated is not None:
                touched_statement_ids.add(updated.statement_id)

    if touched_statement_ids:
        stmts_by_id = {
            s.id: s
            for s in ledger_repo.list_statements_for_building(building_id, organization_id=org_id)
            if s.id is not None
        }
        for stmt_id in touched_statement_ids:
            stmt = stmts_by_id.get(stmt_id)
            if stmt is None or stmt.status == "void":
                continue
            assessments = ledger_repo.list_assessments_for_statement(stmt_id, organization_id=org_id)
            if not assessments:
                continue
            if all(a.status == "paid" for a in assessments):
                next_status = "paid"
            elif any(a.amount_paid > _ZERO for a in assessments):
                next_status = "partially_paid"
            else:
                next_status = "draft" if stmt.status == "draft" else "issued"
            if stmt.status != next_status:
                ledger_repo.update_statement_status(stmt.public_uuid, next_status, organization_id=org_id)


def revert_move_out_side_effects(
    *,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    bld: BuildingRecord,
    existing: OilTankSettlementRecord,
) -> None:
    """Undo prior Move-Out offsets and coupled reserve entries before recalculating or voiding."""
    assert bld.id is not None and existing.id is not None
    deltas: list[tuple[str, int, str | None, Decimal]] = []
    for sp in existing.payers:
        for det in sp.offset_details:
            t_type = str(det.get("target_type", ""))
            t_id = int(det["target_id"])
            t_uuid = det.get("target_uuid")
            amt = quantize_money(Decimal(str(det["applied_amount"])), currency=existing.currency)
            deltas.append((t_type, t_id, t_uuid, amt))
    if deltas:
        apply_or_revert_settlement_offsets(
            ledger_repo=ledger_repo,
            org_id=org_id,
            building_id=bld.id,
            currency=existing.currency,
            deltas=deltas,
            sign=-1,
        )
    for entry in building_repo.list_reserve_fund_entries(
        organization_id=org_id, oil_tank_settlement_id=existing.id
    ):
        building_repo.delete_reserve_fund_entry(entry.public_uuid, organization_id=org_id)


def upsert_settlement_bill_and_allocations(
    *,
    ledger_repo: LedgerRepositoryPort,
    org_id: int,
    bld: BuildingRecord,
    apt: ApartmentRecord,
    lease: LeaseRecord,
    plan: OilSettlementPlanResult,
    due_date: date | None,
    notes: str | None,
    existing_bill: ExpenseBillRecord | None = None,
) -> tuple[ExpenseBillRecord, list[ExpenseAllocationRecord]]:
    """Create or synchronize the linked ExpenseBill and per-payer ExpenseAllocations."""
    assert bld.id is not None and apt.id is not None and lease.id is not None
    is_move_in = plan.settlement_type == "move_in"
    origin_type = "oil_move_in" if is_move_in else "oil_move_out"
    direction = "charge" if is_move_in else "refund"
    label = "Move-In" if is_move_in else "Move-Out"
    issued_at = (
        existing_bill.issued_at
        if existing_bill is not None and existing_bill.issued_at is not None
        else datetime.combine(plan.settlement_date, time.min, tzinfo=timezone.utc)
    )
    bill_rec = ExpenseBillRecord(
        id=existing_bill.id if existing_bill is not None else None,
        public_uuid=existing_bill.public_uuid if existing_bill is not None else str(uuid4()),
        organization_id=org_id,
        building_id=bld.id,
        apartment_id=apt.id,
        lease_id=lease.id,
        title=f"Heating oil {label} ({plan.settlement_date.isoformat()})",
        payer_responsibility="tenant",
        collection_mode="standalone",
        status="issued",
        issued_at=issued_at,
        silo="building",
        beneficiary_type="building",
        beneficiary_unit_owner_id=None,
        billing_year=plan.settlement_date.year,
        billing_month=plan.settlement_date.month,
        bill_date=plan.settlement_date,
        due_date=due_date,
        currency_original=plan.currency,
        amount_original=plan.gross_amount,
        exchange_rate_to_base=_ONE_FX,
        base_currency=plan.currency,
        amount_base=plan.gross_amount,
        notes=clean_optional_text(notes),
        verification_status="verified",
        entry_direction=direction,
        origin_type=origin_type,
        manual_override=False,
    )
    saved_bill = (
        ledger_repo.update_expense_bill(bill_rec, organization_id=org_id)
        if existing_bill is not None
        else ledger_repo.create_expense_bill(bill_rec)
    )
    assert saved_bill is not None and saved_bill.id is not None

    alloc_records: list[ExpenseAllocationRecord] = []
    for p in plan.payers:
        paid = _ZERO if is_move_in else p.offset_amount
        st = _derive_status(p.gross_amount, paid, plan.currency)
        alloc_records.append(
            ExpenseAllocationRecord(
                organization_id=org_id,
                building_id=saved_bill.building_id,
                expense_bill_id=saved_bill.id,
                apartment_id=apt.id,
                lease_id=lease.id,
                lease_payer_id=p.lease_payer_id,
                unit_owner_id=None,
                payer_responsibility="tenant",
                payer_name=p.payer_name,
                share_pct=p.split_pct,
                currency=plan.currency,
                amount_due=p.gross_amount,
                amount_paid=paid,
                status=st,
                due_date=p.due_date,
                collection_mode="standalone",
                beneficiary_type="building",
                beneficiary_unit_owner_id=None,
                common_charge_assessment_id=None,
            )
        )
    try:
        saved_allocs = ledger_repo.replace_expense_allocations_for_bill(
            saved_bill.id, alloc_records, organization_id=org_id
        )
    except ValueError as exc:
        raise OilConflictError(str(exc)) from exc
    if not is_move_in and saved_allocs:
        paid_by_payer = {p.lease_payer_id: p.offset_amount for p in plan.payers}
        for ea in saved_allocs:
            paid_amt = paid_by_payer.get(ea.lease_payer_id, _ZERO)
            st = _derive_status(ea.amount_due, paid_amt, plan.currency)
            if ea.amount_paid != paid_amt or ea.status != st:
                ledger_repo.update_expense_allocation_settlement(
                    ea.public_uuid, amount_paid=paid_amt, status=st, organization_id=org_id
                )
    return saved_bill, saved_allocs or []
