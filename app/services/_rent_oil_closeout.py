"""Project lease oil balances and retain the closeout audit evidence."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date
from decimal import Decimal

from app.domain.building import LeaseRecord, OilTankSettlementRecord
from app.engines._common import quantize_money
from app.repositories.interfaces import (
    BuildingRepositoryPort,
    FinanceLedgerRepositoryPort,
    LedgerRepositoryPort,
)


_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class SettlementOilExpenseBalance:
    """Open BUILDING_SILO heating-oil or Move-In expense share for a lease payer."""

    expense_bill_uuid: str
    expense_allocation_uuid: str
    lease_payer_uuid: str | None
    payer_name: str
    origin_type: str
    title: str
    billing_year: int
    billing_month: int
    due_date: date | None
    currency: str
    amount_due: Decimal
    amount_paid: Decimal
    outstanding_amount: Decimal

@dataclass(frozen=True, slots=True)
class SettlementOilMoveOutPayerSummary:
    """Per-payer breakdown of a recorded BUILDING_SILO Move-Out oil tank settlement."""

    lease_payer_uuid: str | None
    payer_name: str
    split_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal

@dataclass(frozen=True, slots=True)
class SettlementOilMoveOutSummary:
    """Recorded BUILDING_SILO Move-Out oil settlement summary (separate from owner deposit)."""

    settlement_uuid: str
    expense_bill_uuid: str | None
    settlement_date: date
    status: str
    currency: str
    remaining_liters: Decimal
    effective_unit_price: Decimal
    share_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    manual_override: bool
    payers: tuple[SettlementOilMoveOutPayerSummary, ...] = ()

def _serialize_oil_closeout(
    open_oil_expenses: Sequence[SettlementOilExpenseBalance],
    oil_move_out: SettlementOilMoveOutSummary | None,
) -> tuple[list[dict[str, object]], dict[str, object] | None]:
    exp_list = json.loads(json.dumps([asdict(row) for row in open_oil_expenses], default=str))
    move_out_dict = json.loads(json.dumps(asdict(oil_move_out), default=str)) if oil_move_out is not None else None
    return exp_list, move_out_dict

def _deserialize_oil_closeout(
    audit: dict,
) -> tuple[tuple[SettlementOilExpenseBalance, ...], SettlementOilMoveOutSummary | None]:
    raw_exps = audit.get("open_oil_expenses") or []
    exps = tuple(
        SettlementOilExpenseBalance(
            expense_bill_uuid=str(item["expense_bill_uuid"]),
            expense_allocation_uuid=str(item["expense_allocation_uuid"]),
            lease_payer_uuid=item.get("lease_payer_uuid"),
            payer_name=str(item["payer_name"]),
            origin_type=str(item["origin_type"]),
            title=str(item["title"]),
            billing_year=int(item["billing_year"]),
            billing_month=int(item["billing_month"]),
            due_date=date.fromisoformat(item["due_date"]) if item.get("due_date") else None,
            currency=str(item["currency"]),
            amount_due=Decimal(str(item["amount_due"])),
            amount_paid=Decimal(str(item["amount_paid"])),
            outstanding_amount=Decimal(str(item["outstanding_amount"])),
        )
        for item in raw_exps
    )
    raw_mo = audit.get("oil_move_out")
    if not raw_mo:
        return exps, None
    mo_payers = tuple(
        SettlementOilMoveOutPayerSummary(
            lease_payer_uuid=p.get("lease_payer_uuid"),
            payer_name=str(p["payer_name"]),
            split_pct=Decimal(str(p["split_pct"])),
            gross_amount=Decimal(str(p["gross_amount"])),
            offset_amount=Decimal(str(p["offset_amount"])),
            net_amount=Decimal(str(p["net_amount"])),
        )
        for p in (raw_mo.get("payers") or [])
    )
    return exps, SettlementOilMoveOutSummary(
        settlement_uuid=str(raw_mo["settlement_uuid"]),
        expense_bill_uuid=raw_mo.get("expense_bill_uuid"),
        settlement_date=date.fromisoformat(raw_mo["settlement_date"]),
        status=str(raw_mo["status"]),
        currency=str(raw_mo["currency"]),
        remaining_liters=Decimal(str(raw_mo["remaining_liters"])),
        effective_unit_price=Decimal(str(raw_mo["effective_unit_price"])),
        share_pct=Decimal(str(raw_mo["share_pct"])),
        gross_amount=Decimal(str(raw_mo["gross_amount"])),
        offset_amount=Decimal(str(raw_mo["offset_amount"])),
        net_amount=Decimal(str(raw_mo["net_amount"])),
        manual_override=bool(raw_mo["manual_override"]),
        payers=mo_payers,
    )


def project_oil_closeout(
    building_repo: BuildingRepositoryPort, ledger: LedgerRepositoryPort, lease: LeaseRecord,
) -> tuple[tuple[SettlementOilExpenseBalance, ...], SettlementOilMoveOutSummary | None]:
    """Project open BUILDING_SILO oil/Move-In expenses and recorded Move-Out settlement without touching deposit."""
    assert lease.id is not None
    org_id = lease.organization_id
    lease_payers = building_repo.list_lease_payers(
        lease.id, organization_id=org_id, active_only=False
    )
    payer_uuid_by_id = {p.id: p.public_uuid for p in lease_payers if p.id is not None}
    payer_name_by_id = {p.id: p.payer_name for p in lease_payers if p.id is not None}

    bill_cache: dict[int, object] = {}

    def _get_bill(bill_id: int):
        if bill_id not in bill_cache:
            bill_cache[bill_id] = ledger.get_expense_bill_by_id(bill_id, organization_id=org_id)
        return bill_cache[bill_id]

    open_oil_items: list[tuple[tuple[int, int, date, int, int], SettlementOilExpenseBalance]] = []
    for ea in ledger.list_expense_allocations(organization_id=org_id, lease_id=lease.id):
        if ea.id is None or ea.payer_responsibility != "tenant":
            continue
        bill = _get_bill(ea.expense_bill_id)
        if (
            bill is None
            or bill.entry_direction == "refund"
            or bill.status != "issued"
            or bill.collection_mode != "standalone"
            or bill.verification_status != "verified"
        ):
            continue
        is_oil_charge = bill.origin_type in {"oil_purchase", "oil_move_in"}
        if not is_oil_charge:
            continue
        verified_allocs = _ZERO
        for pa in ledger.list_allocations_for_target(expense_allocation_id=ea.id, organization_id=org_id):
            pmt = ledger.get_payment_by_id(pa.payment_id, organization_id=org_id)
            if pmt is not None and pmt.verification_status == "verified":
                verified_allocs += quantize_money(pa.allocated_amount, currency=ea.currency)
        due = quantize_money(ea.amount_due, currency=ea.currency)
        paid = max(quantize_money(ea.amount_paid, currency=ea.currency), verified_allocs)
        outstanding = max(_ZERO, due - paid)
        if outstanding <= _ZERO:
            continue
        eff_due_date = ea.due_date or bill.due_date
        sort_key = (
            bill.billing_year,
            bill.billing_month,
            eff_due_date or date.max,
            bill.id or 0,
            ea.id,
        )
        open_oil_items.append((
            sort_key,
            SettlementOilExpenseBalance(
                expense_bill_uuid=bill.public_uuid,
                expense_allocation_uuid=ea.public_uuid,
                lease_payer_uuid=payer_uuid_by_id.get(ea.lease_payer_id) if ea.lease_payer_id is not None else None,
                payer_name=ea.payer_name or (payer_name_by_id.get(ea.lease_payer_id, "") if ea.lease_payer_id is not None else ""),
                origin_type=bill.origin_type,
                title=bill.title,
                billing_year=bill.billing_year,
                billing_month=bill.billing_month,
                due_date=eff_due_date,
                currency=ea.currency,
                amount_due=due,
                amount_paid=paid,
                outstanding_amount=outstanding,
            ),
        ))
    open_oil_items.sort(key=lambda pair: pair[0])
    open_oil_expenses = tuple(item for _, item in open_oil_items)

    move_out_candidates: list[OilTankSettlementRecord] = [
        row
        for row in building_repo.list_oil_tank_settlements(
            organization_id=org_id, lease_id=lease.id, settlement_type="move_out"
        )
        if row.status != "void"
    ]
    oil_move_out: SettlementOilMoveOutSummary | None = None
    if move_out_candidates:
        latest = max(move_out_candidates, key=lambda s: (s.settlement_date, s.id or 0))
        mo_bill = _get_bill(latest.expense_bill_id) if latest.expense_bill_id is not None else None
        mo_payers = tuple(
            SettlementOilMoveOutPayerSummary(
                lease_payer_uuid=payer_uuid_by_id.get(sp.lease_payer_id),
                payer_name=sp.payer_name,
                split_pct=sp.split_pct,
                gross_amount=sp.gross_amount,
                offset_amount=sp.offset_amount,
                net_amount=sp.net_amount,
            )
            for sp in sorted(latest.payers, key=lambda p: (p.lease_payer_id, p.id or 0))
        )
        oil_move_out = SettlementOilMoveOutSummary(
            settlement_uuid=latest.public_uuid,
            expense_bill_uuid=mo_bill.public_uuid if mo_bill is not None else None,
            settlement_date=latest.settlement_date,
            status=latest.status,
            currency=latest.currency,
            remaining_liters=latest.remaining_liters,
            effective_unit_price=latest.effective_unit_price,
            share_pct=latest.share_pct,
            gross_amount=latest.gross_amount,
            offset_amount=latest.offset_amount,
            net_amount=latest.net_amount,
            manual_override=latest.manual_override,
            payers=mo_payers,
        )

    return open_oil_expenses, oil_move_out


@dataclass(frozen=True, slots=True)
class SettlementPayerCreditSummary:
    """Free credit source available strictly to one lease payer (no cross-lease transfer)."""

    credit_source_uuid: str
    source_type: str
    silo: str
    beneficiary_type: str
    currency: str
    available_amount: Decimal


@dataclass(frozen=True, slots=True)
class SettlementPayerCommitmentSummary:
    """Open earmarked advance commitment belonging strictly to one lease payer."""

    advance_request_uuid: str
    commitment_uuid: str
    purpose_type: str
    currency: str
    requested_amount: Decimal
    collected_amount: Decimal


@dataclass(frozen=True, slots=True)
class SettlementPayerSummary:
    """Per-payer closeout snapshot: credits, open balances, commitments, and oil."""

    lease_payer_uuid: str
    payer_name: str
    payer_role: str
    currency: str
    open_rent_balance: Decimal
    open_oil_balance: Decimal
    free_credits: tuple[SettlementPayerCreditSummary, ...] = ()
    total_free_credit: Decimal = _ZERO
    earmarked_commitments: tuple[SettlementPayerCommitmentSummary, ...] = ()
    total_earmarked_collected: Decimal = _ZERO


def _serialize_payer_summaries(
    summaries: Sequence[SettlementPayerSummary],
) -> list[dict[str, object]]:
    return json.loads(json.dumps([asdict(row) for row in summaries], default=str))


def _deserialize_payer_summaries(audit: dict) -> tuple[SettlementPayerSummary, ...]:
    raw_rows = audit.get("payer_summaries") or []
    result: list[SettlementPayerSummary] = []
    for item in raw_rows:
        credits = tuple(
            SettlementPayerCreditSummary(
                credit_source_uuid=str(c["credit_source_uuid"]),
                source_type=str(c["source_type"]),
                silo=str(c["silo"]),
                beneficiary_type=str(c["beneficiary_type"]),
                currency=str(c["currency"]),
                available_amount=Decimal(str(c["available_amount"])),
            )
            for c in (item.get("free_credits") or [])
        )
        commitments = tuple(
            SettlementPayerCommitmentSummary(
                advance_request_uuid=str(cm["advance_request_uuid"]),
                commitment_uuid=str(cm["commitment_uuid"]),
                purpose_type=str(cm["purpose_type"]),
                currency=str(cm["currency"]),
                requested_amount=Decimal(str(cm["requested_amount"])),
                collected_amount=Decimal(str(cm["collected_amount"])),
            )
            for cm in (item.get("earmarked_commitments") or [])
        )
        result.append(
            SettlementPayerSummary(
                lease_payer_uuid=str(item["lease_payer_uuid"]),
                payer_name=str(item["payer_name"]),
                payer_role=str(item["payer_role"]),
                currency=str(item["currency"]),
                open_rent_balance=Decimal(str(item["open_rent_balance"])),
                open_oil_balance=Decimal(str(item["open_oil_balance"])),
                free_credits=credits,
                total_free_credit=Decimal(str(item["total_free_credit"])),
                earmarked_commitments=commitments,
                total_earmarked_collected=Decimal(str(item["total_earmarked_collected"])),
            )
        )
    return tuple(result)


def project_payer_closeout_summaries(
    building_repo: BuildingRepositoryPort,
    finance_repo: FinanceLedgerRepositoryPort | None,
    lease: LeaseRecord,
    *,
    currency: str,
    rent_balances: Sequence[object],
    open_oil_expenses: Sequence[SettlementOilExpenseBalance],
) -> tuple[SettlementPayerSummary, ...]:
    """Project isolated per-payer credits, balances, commitments, and oil for one lease."""
    assert lease.id is not None
    org_id = lease.organization_id
    lease_payers = building_repo.list_lease_payers(
        lease.id, organization_id=org_id, active_only=False
    )
    if not lease_payers:
        return ()

    credits_by_payer: dict[int, list[SettlementPayerCreditSummary]] = {}
    commitments_by_payer: dict[int, list[SettlementPayerCommitmentSummary]] = {}

    if finance_repo is not None:
        # Free credits strictly scoped to this lease_id and lease_payer_id (no cross-lease leakage).
        for src in finance_repo.list_credit_sources(
            organization_id=org_id, include_restricted=False
        ):
            rel = src.relationship
            if (
                src.id is None
                or src.reverses_source_id is not None
                or rel.lease_id != lease.id
                or rel.lease_payer_id is None
            ):
                continue
            avail = finance_repo.get_credit_source_available_balance(
                src.id, organization_id=org_id
            )
            avail = quantize_money(avail, currency=src.currency)
            if avail <= _ZERO:
                continue
            credits_by_payer.setdefault(rel.lease_payer_id, []).append(
                SettlementPayerCreditSummary(
                    credit_source_uuid=src.public_uuid,
                    source_type=src.source_type,
                    silo=rel.silo,
                    beneficiary_type=rel.beneficiary_type,
                    currency=src.currency,
                    available_amount=avail,
                )
            )

        # Open earmarked advance commitments strictly scoped to this lease_id and lease_payer_id.
        apt = building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org_id)
        if apt is not None:
            for req in finance_repo.list_advance_requests(
                organization_id=org_id, building_id=apt.building_id, status="issued"
            ):
                if req.id is None:
                    continue
                for cm in finance_repo.list_advance_commitments(
                    organization_id=org_id, advance_request_id=req.id
                ):
                    rel = cm.relationship
                    if rel.lease_id != lease.id or rel.lease_payer_id is None:
                        continue
                    commitments_by_payer.setdefault(rel.lease_payer_id, []).append(
                        SettlementPayerCommitmentSummary(
                            advance_request_uuid=req.public_uuid,
                            commitment_uuid=cm.public_uuid,
                            purpose_type=req.purpose_type,
                            currency=cm.currency,
                            requested_amount=quantize_money(cm.requested_amount, currency=cm.currency),
                            collected_amount=quantize_money(cm.collected_amount, currency=cm.currency),
                        )
                    )

    summaries: list[SettlementPayerSummary] = []
    for payer in sorted(lease_payers, key=lambda p: p.id or 0):
        if payer.id is None:
            continue
        open_rent = quantize_money(
            sum(
                (
                    row.outstanding_amount
                    for row in rent_balances
                    if getattr(row, "payer_uuid", None) == payer.public_uuid
                    and getattr(row, "currency", None) == currency
                ),
                _ZERO,
            ),
            currency=currency,
        )
        open_oil = quantize_money(
            sum(
                (
                    row.outstanding_amount
                    for row in open_oil_expenses
                    if row.lease_payer_uuid == payer.public_uuid and row.currency == currency
                ),
                _ZERO,
            ),
            currency=currency,
        )
        p_credits = tuple(credits_by_payer.get(payer.id, ()))
        total_credit = quantize_money(
            sum((c.available_amount for c in p_credits if c.currency == currency), _ZERO),
            currency=currency,
        )
        p_commitments = tuple(commitments_by_payer.get(payer.id, ()))
        total_collected = quantize_money(
            sum((cm.collected_amount for cm in p_commitments if cm.currency == currency), _ZERO),
            currency=currency,
        )
        summaries.append(
            SettlementPayerSummary(
                lease_payer_uuid=payer.public_uuid,
                payer_name=payer.payer_name,
                payer_role=payer.payer_role,
                currency=currency,
                open_rent_balance=open_rent,
                open_oil_balance=open_oil,
                free_credits=p_credits,
                total_free_credit=total_credit,
                earmarked_commitments=p_commitments,
                total_earmarked_collected=total_collected,
            )
        )
    return tuple(summaries)
