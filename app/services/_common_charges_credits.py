"""FIFO common-charge credit application and reissue overpayment reconciliation helpers.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

from app.domain.building import BuildingRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    CreditEntryRecord,
    CreditSourceRecord,
    FinancialRelationshipKey,
    ReceivableTargetRef,
)
from app.engines._common import currency_minor_units, quantize_money
from app.repositories.interfaces import FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.services import _payment_reconcile as _reconcile

_ZERO_MONEY = Decimal("0.00")


def derive_assessment_status(amount_due: Decimal, amount_paid: Decimal, *, currency: str = "EUR") -> str:
    """Derive ``unpaid | partially_paid | paid`` status from due and paid amounts."""
    decimals = currency_minor_units(currency)
    zero = quantize_money(_ZERO_MONEY, decimals=decimals)
    due_q = quantize_money(amount_due, decimals=decimals)
    paid_q = quantize_money(amount_paid, decimals=decimals)
    if due_q == zero or paid_q >= due_q:
        return "paid"
    return "partially_paid" if paid_q > zero else "unpaid"


def is_eligible_common_charge_credit(
    *, ledger_repo: LedgerRepositoryPort, org_id: int, building_id: int, src: CreditSourceRecord
) -> bool:
    """Return True when ``src`` is an eligible free common-charges credit for automatic FIFO."""
    rel = src.relationship
    if (
        src.id is None or src.is_restricted or src.reverses_source_id is not None
        or rel.organization_id != org_id or rel.building_id != building_id
        or rel.silo != "building" or rel.beneficiary_type != "building" or rel.beneficiary_id != building_id
        or src.source_type in {"third_party_expense", "advance_settlement"} or src.advance_settlement_id is not None
    ):
        return False
    if src.expense_bill_id is not None:
        bill = ledger_repo.get_expense_bill_by_id(src.expense_bill_id, organization_id=org_id)
        if bill is None or bill.collection_mode != "common_charges" or bill.silo != "building":
            return False
    if src.payment_id is not None:
        pmt = ledger_repo.get_payment_by_id(src.payment_id, organization_id=org_id)
        if pmt is None or pmt.id is None or pmt.verification_status != "verified":
            return False
        if pmt.payment_domain == "combined":
            allocs = ledger_repo.list_allocations_for_payment(pmt.id, organization_id=org_id)
            return any(a.payment_domain == "common_charges" for a in allocs) and not any(
                a.payment_domain == "private_bill" for a in allocs
            )
        return pmt.payment_domain == "common_charges"
    return True


def apply_fifo_common_charge_credits(
    *,
    ledger_repo: LedgerRepositoryPort,
    finance_repo: FinanceLedgerRepositoryPort,
    audit_fn: Callable[..., None],
    org_id: int,
    building_id: int,
    user_id: int | None,
    effective_date: date,
    ip_address: str | None,
) -> None:
    """Apply eligible free common-charge credits in chronological FIFO order to issued statements."""
    eligible = [
        s for s in finance_repo.list_credit_sources(organization_id=org_id, include_restricted=False)
        if is_eligible_common_charge_credit(ledger_repo=ledger_repo, org_id=org_id, building_id=building_id, src=s)
    ]
    if not eligible:
        return
    by_party: dict[tuple[int, str, int | None, int | None, int | None, str], list[CreditSourceRecord]] = {}
    for s in sorted(eligible, key=lambda r: (r.effective_date, r.id or 0)):
        rel = s.relationship
        party = (rel.apartment_id, rel.payer_responsibility, rel.lease_id, rel.lease_payer_id, rel.unit_owner_id, s.currency)
        by_party.setdefault(party, []).append(s)

    issued_stmts = sorted(
        (st for st in ledger_repo.list_statements_for_building(building_id, organization_id=org_id)
         if st.id is not None and st.status not in {"draft", "void"}),
        key=lambda st: (st.year, st.month, st.due_date or date.max, st.id or 0),
    )
    for st in issued_stmts:
        assert st.id is not None
        for assess in sorted(
            ledger_repo.list_assessments_for_statement(st.id, organization_id=org_id),
            key=lambda a: (a.due_date or st.due_date or date.max, a.id or 0),
        ):
            if assess.id is None:
                continue
            sources = by_party.get((
                assess.apartment_id, assess.payer_responsibility,
                assess.lease_id, assess.lease_payer_id, assess.unit_owner_id, assess.currency,
            ))
            if not sources:
                continue
            currency = assess.currency
            zero = quantize_money(_ZERO_MONEY, currency=currency)
            due = quantize_money(assess.amount_due, currency=currency)
            cash = _reconcile._compute_assessment_verified_allocs(
                ledger_repo=ledger_repo, assessment_id=assess.id, org_id=org_id, currency=currency,
            )
            cred = _reconcile.compute_target_credit_applied(
                finance_repo=finance_repo, org_id=org_id, target_type="common_charge_assessment",
                target_id=assess.id, currency=currency, ledger_repo=ledger_repo,
            )
            open_bal = min(max(zero, due - quantize_money(assess.amount_paid, currency=currency)), max(zero, due - cash - cred))
            cur_assess: CommonChargeAssessmentRecord = assess
            for src in sources:
                if open_bal <= zero or src.id is None:
                    break
                locked = finance_repo.lock_credit_source(src.id, organization_id=org_id)
                if locked is None or locked.id is None or not is_eligible_common_charge_credit(
                    ledger_repo=ledger_repo, org_id=org_id, building_id=building_id, src=locked
                ):
                    continue
                avail = quantize_money(
                    finance_repo.get_credit_source_available_balance(locked.id, organization_id=org_id), currency=currency
                )
                apply_amt = quantize_money(min(avail, open_bal), currency=currency)
                if apply_amt <= zero:
                    continue
                prior = finance_repo.list_credit_entries(organization_id=org_id, credit_source_id=locked.id)
                seq = sum(
                    1 for e in prior if e.entry_type == "application" and e.target is not None
                    and e.target.target_type == "common_charge_assessment" and e.target.target_id == cur_assess.id
                ) + 1
                entry = finance_repo.create_credit_entry(
                    CreditEntryRecord(
                        organization_id=org_id, credit_source_id=locked.id, entry_type="application",
                        amount=apply_amt, currency=currency, effective_date=effective_date,
                        target=ReceivableTargetRef(
                            target_type="common_charge_assessment", target_id=cur_assess.id,  # type: ignore[arg-type]
                            target_uuid=cur_assess.public_uuid, currency=currency, due_date=cur_assess.due_date or st.due_date,
                        ),
                        recorded_by_user_id=user_id,
                        idempotency_key=f"auto_cc:{locked.public_uuid}:{cur_assess.public_uuid}:{seq}",
                        notes=f"Automatic FIFO common-charge offset ({st.year:04d}-{st.month:02d})",
                    ),
                    allow_inter_silo=False, allow_restricted=False,
                )
                cur_assess = _reconcile.reconcile_assessment_credits(
                    ledger_repo=ledger_repo, finance_repo=finance_repo,
                    org_id=org_id, building_id=building_id, assessment=cur_assess, credit_delta=apply_amt,
                )
                audit_fn(
                    org_id=org_id, user_id=user_id, action="credit_auto_applied",
                    entity_type="credit_entry", entity_uuid=entry.public_uuid, ip=ip_address,
                    new_val={
                        "credit_source_uuid": locked.public_uuid, "target_type": "common_charge_assessment",
                        "target_uuid": cur_assess.public_uuid, "statement_uuid": st.public_uuid,
                        "amount": str(apply_amt), "currency": currency,
                    },
                )
                open_bal = quantize_money(open_bal - apply_amt, currency=currency)


def _resolve_reissue_credit_relationship(
    *,
    org_id: int,
    building_id: int,
    assess: CommonChargeAssessmentRecord,
) -> FinancialRelationshipKey | None:
    """Resolve a DB-valid ``FinancialRelationshipKey`` for an assessment overpayment credit."""
    if assess.payer_responsibility == "owner":
        if assess.unit_owner_id is None:
            return None
        return FinancialRelationshipKey(
            organization_id=org_id, building_id=building_id, apartment_id=assess.apartment_id,
            payer_responsibility="owner", payer_role="owner", unit_owner_id=assess.unit_owner_id,
            beneficiary_type="building", beneficiary_id=building_id, silo="building", currency=assess.currency,
        )
    return FinancialRelationshipKey(
        organization_id=org_id, building_id=building_id, apartment_id=assess.apartment_id,
        payer_responsibility="tenant", payer_role="tenant",
        beneficiary_type="building", beneficiary_id=building_id, silo="building", currency=assess.currency,
    )


def reconcile_reissued_assessments(
    *,
    org_id: int,
    building: BuildingRecord,
    user_id: int | None,
    statement: CommonChargeStatementRecord,
    next_revision: int,
    effective_date: date,
    assessments: list[CommonChargeAssessmentRecord],
    ledger_repo: LedgerRepositoryPort,
    finance_repo: FinanceLedgerRepositoryPort | None,
) -> tuple[list[CommonChargeAssessmentRecord], list[dict[str, Any]], str]:
    """Reconcile existing payments/credits on reissued assessments and emit overpayment credits on surplus."""
    assert building.id is not None
    reconciled: list[CommonChargeAssessmentRecord] = []
    overpayment_credits: list[dict[str, Any]] = []
    for assess in assessments:
        if assess.id is None:
            reconciled.append(assess)
            continue
        currency = assess.currency
        decimals = currency_minor_units(currency)
        zero = quantize_money(_ZERO_MONEY, decimals=decimals)
        due = quantize_money(assess.amount_due, decimals=decimals)
        cash_paid = _reconcile._compute_assessment_verified_allocs(
            ledger_repo=ledger_repo, assessment_id=assess.id, org_id=org_id, currency=currency,
        )
        credit_paid = (
            _reconcile.compute_target_credit_applied(
                finance_repo=finance_repo, org_id=org_id, target_type="common_charge_assessment",
                target_id=assess.id, currency=currency, ledger_repo=ledger_repo,
            )
            if finance_repo is not None else zero
        )
        total_settled = quantize_money(cash_paid + credit_paid, decimals=decimals)
        already_credited = zero
        if finance_repo is not None:
            prefix, suffix = f"reissue_overpayment:{statement.public_uuid}:", f":{assess.public_uuid}"
            for src in finance_repo.list_credit_sources(organization_id=org_id, currency=currency, include_restricted=True):
                if (
                    src.reverses_source_id is None and src.idempotency_key is not None
                    and src.idempotency_key.startswith(prefix) and src.idempotency_key.endswith(suffix)
                ):
                    already_credited = quantize_money(already_credited + src.original_amount, decimals=decimals)
        net_settled = max(zero, quantize_money(total_settled - already_credited, decimals=decimals))
        if total_settled == zero and quantize_money(assess.amount_paid, decimals=decimals) > zero:
            net_settled = quantize_money(assess.amount_paid, decimals=decimals)
        surplus = max(zero, quantize_money(net_settled - due, decimals=decimals))
        effective_paid = net_settled
        if surplus > zero and finance_repo is not None:
            rel = _resolve_reissue_credit_relationship(
                org_id=org_id, building_id=building.id, assess=assess,
            )
            if rel is not None:
                credit_src = finance_repo.create_credit_source(
                    CreditSourceRecord(
                        organization_id=org_id, relationship=rel, source_type="overpayment",
                        original_amount=surplus, currency=currency, effective_date=effective_date,
                        recorded_by_user_id=user_id,
                        idempotency_key=f"reissue_overpayment:{statement.public_uuid}:v{next_revision}:{assess.public_uuid}",
                        notes=f"Reissue v{next_revision} overpayment credit ({statement.year:04d}-{statement.month:02d})",
                    )
                )
                overpayment_credits.append({
                    "credit_source_uuid": credit_src.public_uuid, "assessment_uuid": assess.public_uuid,
                    "amount": str(surplus), "currency": currency,
                })
                effective_paid = due
        new_status = derive_assessment_status(due, effective_paid, currency=currency)
        updated_a = ledger_repo.update_assessment_settlement(
            assess.public_uuid, amount_paid=effective_paid, status=new_status, organization_id=org_id,
        )
        reconciled.append(updated_a or replace(assess, amount_paid=effective_paid, status=new_status))

    if reconciled and all(a.status == "paid" for a in reconciled):
        next_stmt_status = "paid"
    elif any(a.amount_paid > _ZERO_MONEY for a in reconciled):
        next_stmt_status = "partially_paid"
    else:
        next_stmt_status = "issued"
    return reconciled, overpayment_credits, next_stmt_status
