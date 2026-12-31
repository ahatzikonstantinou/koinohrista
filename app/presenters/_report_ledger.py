"""Framework-independent report and payer-ledger projections for authorized finance records."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.domain.building import ApartmentRecord, LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord, CommonChargeStatementRecord, CreditEntryRecord,
    CreditSourceRecord, ExpenseBillRecord, PaymentAllocationRecord, PaymentRecord,
)
from app.domain.rent import RentChargeRecord
from app.engines._common import quantize_money
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort

ZERO = Decimal(0)
ScopedPayments = Sequence[tuple[PaymentRecord, list[PaymentAllocationRecord]]]
DualSiloCheckFn = Callable[[int, str, str | None, bool], bool]
_FrozenModel = ConfigDict(frozen=True, extra="forbid")


@dataclass(frozen=True, slots=True)
class LedgerProjectionScope:
    """Authorized silo and party-filter context shared by payer-ledger projections."""

    org_id: int
    building_id: int
    building_uuid: str
    building_name: str
    apts_by_id: Mapping[int, ApartmentRecord]
    leases: Mapping[int, LeaseRecord]
    payers: Mapping[int, LeasePayerRecord]
    owners: Mapping[int, UnitOwnerRecord]
    has_bld_read: bool
    can_write_building: bool
    ownership_read_ids: frozenset[int]
    ownership_write_ids: frozenset[int]
    is_ro_role: bool
    dual_silo_check: DualSiloCheckFn
    filter_apt_id: int | None = None
    filter_lp_id: int | None = None
    filter_owner_id: int | None = None
    filter_domain: str | None = None

    def match_party(self, apt_id: int, lp_id: int | None, owner_id: int | None) -> bool:
        return (
            (self.filter_apt_id is None or apt_id == self.filter_apt_id)
            and (self.filter_lp_id is None or lp_id == self.filter_lp_id)
            and (self.filter_owner_id is None or owner_id == self.filter_owner_id)
        )

    def can_access_silo(self, silo: str, apt_id: int) -> tuple[bool, bool]:
        if silo == "building":
            return self.has_bld_read or apt_id in self.ownership_read_ids, self.can_write_building
        return apt_id in self.ownership_read_ids, not self.is_ro_role and apt_id in self.ownership_write_ids

    def party_refs(
        self, *, lease_id: int | None, lease_payer_id: int | None, unit_owner_id: int | None,
        beneficiary_type: str, beneficiary_id: int,
    ) -> tuple[str | None, str | None, str | None, str, str, str]:
        lp = self.payers.get(lease_payer_id) if lease_payer_id is not None else None
        ls = self.leases.get(lease_id) if lease_id is not None else None
        own = self.owners.get(unit_owner_id) if unit_owner_id is not None else None
        p_name = lp.payer_name if lp else (own.owner_name if own else (ls.tenant_name if ls else ""))
        if beneficiary_type == "unit_owner":
            b_own = self.owners.get(beneficiary_id)
            b_uuid, b_name = (b_own.public_uuid, b_own.owner_name) if b_own else ("", "")
        else:
            b_uuid, b_name = self.building_uuid, self.building_name
        return ls.public_uuid if ls else None, lp.public_uuid if lp else None, own.public_uuid if own else None, p_name, b_uuid, b_name


class _PayerScopedModel(BaseModel):
    model_config = _FrozenModel
    apartment_uuid: str
    apartment_name: str
    payer_responsibility: Literal["tenant", "owner"]
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    payer_name: str
    currency: str


class PaymentCurrencyTotalViewModel(BaseModel):
    model_config = _FrozenModel
    currency: str
    verified_amount: Decimal = ZERO
    pending_amount: Decimal = ZERO
    pending_review_count: int = 0


class EarmarkedCurrencyTotalViewModel(BaseModel):
    model_config = _FrozenModel
    currency: str
    requested_amount: Decimal = ZERO
    collected_amount: Decimal = ZERO
    remaining_requested: Decimal = ZERO


class PayerCreditSourceItemViewModel(_PayerScopedModel):
    public_uuid: str
    source_type: str
    payment_payer_name: str | None = None
    silo: Literal["building", "ownership", "tenancy"]
    beneficiary_type: Literal["building", "unit_owner"]
    beneficiary_uuid: str
    beneficiary_name: str
    effective_date: date
    original_amount: Decimal
    used_amount: Decimal
    reversed_amount: Decimal
    available_amount: Decimal
    is_restricted: bool = False
    notes: str | None = None
    can_apply: bool = False
    can_refund: bool = False
    can_inter_silo_settle: bool = False
    can_reverse: bool = False


class PayerCreditBeneficiarySummaryViewModel(_PayerScopedModel):
    silo: Literal["building", "ownership", "tenancy"]
    beneficiary_type: Literal["building", "unit_owner"]
    beneficiary_uuid: str
    beneficiary_name: str
    free_credit_available: Decimal = ZERO
    restricted_credit_amount: Decimal = ZERO
    open_receivables: Decimal = ZERO
    net_position: Decimal = ZERO
    has_open_receivables: bool = False
    sources: tuple[PayerCreditSourceItemViewModel, ...] = ()


class PayerEarmarkedAdvanceItemViewModel(_PayerScopedModel):
    advance_request_uuid: str
    advance_commitment_uuid: str
    title: str
    purpose_type: str
    status: Literal["draft", "issued", "settled", "cancelled"]
    requested_amount: Decimal
    collected_amount: Decimal
    actual_share_amount: Decimal | None = None
    remaining_requested: Decimal
    can_collect: bool = False


class OpenReceivableItemViewModel(_PayerScopedModel):
    target_type: Literal["common_charge_assessment", "expense_allocation"]
    target_uuid: str
    silo: Literal["building", "ownership"]
    beneficiary_type: Literal["building", "unit_owner"]
    beneficiary_uuid: str
    beneficiary_name: str
    collection_mode: Literal["common_charges", "standalone"]
    title: str | None = None
    billing_year: int | None = None
    billing_month: int | None = None
    due_date: date | None = None
    amount_due: Decimal
    amount_paid: Decimal
    balance_due: Decimal
    can_record_payment: bool = False
    can_apply_credit: bool = False


class PayerInterSiloItemViewModel(BaseModel):
    model_config = _FrozenModel
    public_uuid: str
    counterpart_group_uuid: str
    apartment_uuid: str
    apartment_name: str
    from_silo: Literal["building", "ownership"]
    to_silo: Literal["building", "ownership"]
    currency: str
    amount: Decimal
    effective_date: date
    cash_status: Literal["pending", "settled", "reversed"]
    notes: str | None = None
    can_settle_cash: bool = False
    can_reverse: bool = False


class ReportCurrencyMonth(BaseModel):
    model_config = _FrozenModel
    month: int
    currency: str


class ReportCashItem(ReportCurrencyMonth):
    domain: str
    collected: Decimal
    unallocated_credit: Decimal


class ReportBeneficiaryReceipt(ReportCurrencyMonth):
    beneficiary_uuid: str
    beneficiary_name: str
    collected: Decimal


class ReportRentCycleItem(ReportCurrencyMonth):
    assessed: Decimal
    payments_applied: Decimal
    credits_applied: Decimal
    historical: Decimal
    deposit_offset: Decimal
    correction: Decimal
    outstanding: Decimal
    credit_balance: Decimal


def project_cash(payments: ScopedPayments) -> tuple[ReportCashItem, ...]:
    """Cash uses original currency; unallocated credit is booked in ledger currency."""
    collected, credit = defaultdict(Decimal), defaultdict(Decimal)
    for payment, allocations in payments:
        m = payment.payment_date.month
        cur = payment.currency_original if payment.amount_original is not None else payment.base_currency
        amt = payment.amount_original if payment.amount_original is not None else payment.amount_base
        collected[m, cur, payment.payment_domain] += amt
        rem = payment.amount_base - sum((line.allocated_amount for line in allocations), ZERO)
        if rem > ZERO:
            credit[m, payment.base_currency, payment.payment_domain] += rem
    return tuple(ReportCashItem(month=k[0], currency=k[1], domain=k[2], collected=collected[k], unallocated_credit=credit[k]) for k in sorted(collected.keys() | credit.keys()))


def project_rent_cycles(repo: RentRepositoryPort, charges: Sequence[RentChargeRecord], *, org_id: int) -> tuple[ReportRentCycleItem, ...]:
    """Book a cycle once, in its start month, and compute balances per issued share."""
    if not charges:
        return ()
    cycle_by_charge = {c.id: (c.period_start.month, c.currency) for c in charges if c.id is not None}
    charge_ids = tuple(cycle_by_charge)
    applied_credit = repo.list_applied_rent_credit(charge_ids, organization_id=org_id)
    paid: dict[int, Decimal] = defaultdict(Decimal)
    for payment, alloc in repo.list_payments_by_charge_ids(charge_ids, organization_id=org_id):
        if payment.verification_status == "verified":
            paid[alloc.rent_charge_payer_id] += alloc.allocated_amount
    settlements: dict[int, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for entry in repo.list_settlements_by_charge_ids(charge_ids, organization_id=org_id):
        settlements[entry.rent_charge_payer_id][entry.settlement_type] += entry.amount
    totals: dict[tuple[int, str], dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    for share in repo.list_charge_payers_by_charge_ids(charge_ids, organization_id=org_id):
        row = totals[cycle_by_charge[share.rent_charge_id]]
        row["assessed"] += share.amount_responsible
        row["payments_applied"] += paid[share.id]
        credit = applied_credit.get(share.id, ZERO)
        row["credits_applied"] += credit
        entries = settlements[share.id]
        for kind in ("historical", "deposit_offset", "correction"):
            row[kind] += entries[kind]
        bal = share.amount_responsible - paid[share.id] - credit - sum(entries.values(), ZERO)
        row["outstanding"] += max(bal, ZERO)
        row["credit_balance"] += max(-bal, ZERO)
    return tuple(ReportRentCycleItem(month=m, currency=c, **amts) for (m, c), amts in sorted(totals.items()))


def project_beneficiary_receipts(
    ledger: LedgerRepositoryPort, rent: RentRepositoryPort, buildings: BuildingRepositoryPort,
    charges_by_uuid: Mapping[str, RentChargeRecord], payments: ScopedPayments, *, org_id: int,
) -> tuple[ReportBeneficiaryReceipt, ...]:
    """Use the verified receipt's audited allocation of issued beneficiary rights."""
    rights_by_charge, owners_by_apt, totals, names = {}, {}, defaultdict(Decimal), {}
    for payment, allocations in payments:
        if payment.payment_domain != "rent" or not allocations:
            continue
        snap = ledger.payment_snapshot(payment.public_uuid, organization_id=org_id) or {}
        if snap.get("verification_status") != "verified":
            continue
        lines = {ln["public_uuid"]: ln for ln in snap.get("allocations", ())}
        for alloc in allocations:
            ln = lines.get(alloc.public_uuid, {})
            charge = charges_by_uuid.get(ln.get("target_uuid"))
            split = ln.get("beneficiary_amounts", {})
            if charge is None or charge.id is None or charge.lease_id != payment.lease_id or charge.currency != payment.base_currency or not split:
                continue
            if charge.id not in rights_by_charge:
                rights_by_charge[charge.id] = {r.public_uuid: r.beneficiary_id for r in rent.list_charge_beneficiaries(charge.id, organization_id=org_id)}
            rights = rights_by_charge[charge.id]
            amounts = {u: Decimal(v) for u, v in split.items()}
            if not amounts.keys() <= rights.keys() or sum(amounts.values(), ZERO) != alloc.allocated_amount:
                continue
            if payment.apartment_id not in owners_by_apt:
                owners_by_apt[payment.apartment_id] = {o.id: o for o in buildings.list_unit_owners_for_apartment(payment.apartment_id, organization_id=org_id, active_only=False)}
            for u, amt in amounts.items():
                owner = owners_by_apt[payment.apartment_id].get(rights[u])
                if owner is not None and amt > ZERO:
                    names[owner.public_uuid] = owner.owner_name
                    totals[payment.payment_date.month, charge.currency, owner.public_uuid] += amt
    return tuple(ReportBeneficiaryReceipt(month=m, currency=c, beneficiary_uuid=u, beneficiary_name=names[u], collected=amt) for (m, c, u), amt in sorted(totals.items()))


def compute_currency_totals(rows: Sequence[tuple[str, Decimal, str]]) -> tuple[PaymentCurrencyTotalViewModel, ...]:
    """Aggregate ``(currency, amount, verification_status)`` strictly per currency."""
    ver, pend, cnt, currencies = defaultdict(Decimal), defaultdict(Decimal), defaultdict(int), set()
    for cur, amt, st in rows:
        currencies.add(cur)
        if st == "verified":
            ver[cur] += amt
        elif st == "pending_review":
            pend[cur] += amt
            cnt[cur] += 1
    return tuple(PaymentCurrencyTotalViewModel(currency=c, verified_amount=quantize_money(ver[c], currency=c), pending_amount=quantize_money(pend[c], currency=c), pending_review_count=cnt[c]) for c in sorted(currencies))


def project_open_receivables(
    ctx: LedgerProjectionScope, *, statements: Sequence[CommonChargeStatementRecord],
    assessments_by_stmt: Mapping[int, Sequence[CommonChargeAssessmentRecord]],
    bills_by_id: Mapping[int, ExpenseBillRecord], ledger_repo: LedgerRepositoryPort,
) -> tuple[list[tuple[tuple, OpenReceivableItemViewModel]], tuple[OpenReceivableItemViewModel, ...]]:
    """Collect silo-filtered open issued receivables (never drafts or monthly cost lines)."""
    keyed: list[tuple[tuple, OpenReceivableItemViewModel]] = []
    if ctx.filter_domain in (None, "common_charges"):
        for stmt in statements:
            if stmt.id is None or stmt.status not in {"issued", "partially_paid", "paid"}:
                continue
            for a in assessments_by_stmt.get(stmt.id, ()):
                if a.apartment_id not in ctx.apts_by_id or not (ctx.has_bld_read or a.apartment_id in ctx.ownership_read_ids) or not ctx.match_party(a.apartment_id, a.lease_payer_id, a.unit_owner_id):
                    continue
                due, paid = quantize_money(a.amount_due, currency=a.currency), quantize_money(a.amount_paid, currency=a.currency)
                bal = quantize_money(due - paid, currency=a.currency)
                if bal <= ZERO:
                    continue
                apt = ctx.apts_by_id[a.apartment_id]
                ls_u, lp_u, own_u, p_name, b_u, b_name = ctx.party_refs(lease_id=a.lease_id, lease_payer_id=a.lease_payer_id, unit_owner_id=a.unit_owner_id, beneficiary_type="building", beneficiary_id=ctx.building_id)
                can_apply_credit = ctx.can_write_building or (not ctx.is_ro_role and a.apartment_id in ctx.ownership_write_ids)
                key = (a.apartment_id, a.payer_responsibility, a.lease_payer_id, a.unit_owner_id, "building", "building", ctx.building_id, a.currency)
                keyed.append((key, OpenReceivableItemViewModel(
                    target_type="common_charge_assessment", target_uuid=a.public_uuid, apartment_uuid=apt.public_uuid, apartment_name=apt.name,
                    payer_responsibility=a.payer_responsibility, lease_uuid=ls_u, lease_payer_uuid=lp_u, unit_owner_uuid=own_u, payer_name=p_name,
                    silo="building", beneficiary_type="building", beneficiary_uuid=b_u, beneficiary_name=b_name, collection_mode="common_charges",
                    billing_year=stmt.year, billing_month=stmt.month, due_date=a.due_date, currency=a.currency,
                    amount_due=due, amount_paid=paid, balance_due=bal,
                    can_record_payment=ctx.can_write_building, can_apply_credit=can_apply_credit,
                )))
    if ctx.filter_domain in (None, "private_bill"):
        for ea in ledger_repo.list_expense_allocations(organization_id=ctx.org_id, collection_mode="standalone", unpaid_only=True):
            bill = bills_by_id.get(ea.expense_bill_id)
            if bill is None or bill.status != "issued" or bill.collection_mode != "standalone" or ea.apartment_id not in ctx.apts_by_id:
                continue
            can_r, can_w = ctx.can_access_silo(bill.silo, ea.apartment_id)
            if not can_r or not ctx.match_party(ea.apartment_id, ea.lease_payer_id, ea.unit_owner_id):
                continue
            due, paid = quantize_money(ea.amount_due, currency=ea.currency), quantize_money(ea.amount_paid, currency=ea.currency)
            bal = quantize_money(due - paid, currency=ea.currency)
            if bal <= ZERO:
                continue
            b_id = ea.beneficiary_unit_owner_id if ea.beneficiary_type == "unit_owner" and ea.beneficiary_unit_owner_id else ctx.building_id
            apt = ctx.apts_by_id[ea.apartment_id]
            ls_u, lp_u, own_u, p_name, b_u, b_name = ctx.party_refs(lease_id=ea.lease_id, lease_payer_id=ea.lease_payer_id, unit_owner_id=ea.unit_owner_id, beneficiary_type=ea.beneficiary_type, beneficiary_id=b_id)
            key = (ea.apartment_id, ea.payer_responsibility, ea.lease_payer_id, ea.unit_owner_id, bill.silo, ea.beneficiary_type, b_id, ea.currency)
            keyed.append((key, OpenReceivableItemViewModel(
                target_type="expense_allocation", target_uuid=ea.public_uuid, apartment_uuid=apt.public_uuid, apartment_name=apt.name,
                payer_responsibility=ea.payer_responsibility, lease_uuid=ls_u, lease_payer_uuid=lp_u, unit_owner_uuid=own_u, payer_name=p_name,
                silo=bill.silo, beneficiary_type=ea.beneficiary_type, beneficiary_uuid=b_u, beneficiary_name=b_name, collection_mode="standalone",
                title=bill.title, billing_year=bill.billing_year, billing_month=bill.billing_month, due_date=ea.due_date, currency=ea.currency,
                amount_due=due, amount_paid=paid, balance_due=bal, can_record_payment=can_w, can_apply_credit=can_w,
            )))
    items = sorted(keyed, key=lambda pair: (pair[1].apartment_name, pair[1].billing_year or 0, pair[1].billing_month or 0, pair[1].target_uuid))
    return items, tuple(item for _, item in items)


def project_credit_summaries(
    ctx: LedgerProjectionScope, *, payment_status_by_id: Mapping[int, str],
    keyed_receivables: Sequence[tuple[tuple, OpenReceivableItemViewModel]],
    finance_repo: FinanceLedgerRepositoryPort | None,
    payment_payer_name: Callable[[CreditSourceRecord, set[int]], str | None],
) -> tuple[PayerCreditBeneficiarySummaryViewModel, ...]:
    """Group isolated free/restricted credits and open receivables per relationship & beneficiary."""
    buckets: dict[tuple, dict] = {}
    for key, rec in keyed_receivables:
        b = buckets.setdefault(key, {"meta": (rec.apartment_uuid, rec.apartment_name, rec.payer_responsibility, rec.lease_uuid, rec.lease_payer_uuid, rec.unit_owner_uuid, rec.payer_name, rec.silo, rec.beneficiary_type, rec.beneficiary_uuid, rec.beneficiary_name, rec.currency), "free": ZERO, "restricted": ZERO, "open": ZERO, "sources": []})
        b["open"] += rec.balance_due
    if finance_repo is not None:
        rev_src_totals: dict[int, Decimal] = defaultdict(Decimal)
        eligible: list[CreditSourceRecord] = []
        for s in finance_repo.list_credit_sources(organization_id=ctx.org_id, include_restricted=True):
            if s.relationship.building_id != ctx.building_id or s.id is None:
                continue
            if s.reverses_source_id is not None:
                rev_src_totals[s.reverses_source_id] += s.original_amount
            elif s.payment_id is None or payment_status_by_id.get(s.payment_id) == "verified":
                eligible.append(s)
        if elig_ids := [s.id for s in eligible if s.id is not None]:
            for r in finance_repo.list_reversal_entries(organization_id=ctx.org_id, original_entity_type="credit_source"):
                rev_src_totals[r.original_entity_id] += r.amount
            entries_by_src: dict[int, list[CreditEntryRecord]] = defaultdict(list)
            credited_assessment_ids: set[int] = set()
            for e in finance_repo.list_credit_entries(organization_id=ctx.org_id, credit_source_ids=elig_ids):
                entries_by_src[e.credit_source_id].append(e)
                if e.entry_type == "application" and e.target is not None and e.target.target_type == "common_charge_assessment":
                    credited_assessment_ids.add(e.target.target_id)
            for s in eligible:
                rel = s.relationship
                can_r, can_w = ctx.can_access_silo(rel.silo, rel.apartment_id)
                if not can_r or rel.apartment_id not in ctx.apts_by_id or not ctx.match_party(rel.apartment_id, rel.lease_payer_id, rel.unit_owner_id):
                    continue
                if (ctx.filter_domain == "common_charges" and rel.silo != "building") or (ctx.filter_domain == "rent" and rel.silo not in ("ownership", "tenancy")):
                    continue
                used = sum((e.amount for e in entries_by_src[s.id] if e.currency == s.currency and e.entry_type in ("application", "refund")), ZERO)
                e_rev = sum((e.amount for e in entries_by_src[s.id] if e.currency == s.currency and e.entry_type == "reversal"), ZERO)
                s_rev = rev_src_totals.get(s.id, ZERO)
                avail = quantize_money(max(ZERO, s.original_amount - s_rev - (used - e_rev)), currency=s.currency)
                apt = ctx.apts_by_id[rel.apartment_id]
                ls_u, lp_u, own_u, p_name, b_u, b_name = ctx.party_refs(lease_id=rel.lease_id, lease_payer_id=rel.lease_payer_id, unit_owner_id=rel.unit_owner_id, beneficiary_type=rel.beneficiary_type, beneficiary_id=rel.beneficiary_id)
                ben_arg = b_u if rel.beneficiary_type == "unit_owner" and b_u else None
                can_is = avail > ZERO and not s.is_restricted and not ctx.is_ro_role and ctx.dual_silo_check(rel.apartment_id, apt.public_uuid, ben_arg, True)
                src_vm = PayerCreditSourceItemViewModel(
                    public_uuid=s.public_uuid, source_type=s.source_type, silo=rel.silo,
                    payment_payer_name=payment_payer_name(s, credited_assessment_ids),
                    apartment_uuid=apt.public_uuid, apartment_name=apt.name, payer_responsibility=rel.payer_responsibility,
                    lease_uuid=ls_u, lease_payer_uuid=lp_u, unit_owner_uuid=own_u, payer_name=p_name,
                    beneficiary_type=rel.beneficiary_type, beneficiary_uuid=b_u, beneficiary_name=b_name,
                    currency=s.currency, effective_date=s.effective_date, original_amount=quantize_money(s.original_amount, currency=s.currency),
                    used_amount=quantize_money(used, currency=s.currency), reversed_amount=quantize_money(s_rev + e_rev, currency=s.currency),
                    available_amount=avail, is_restricted=s.is_restricted, notes=s.notes,
                    can_apply=avail > ZERO and not s.is_restricted and can_w, can_refund=avail > ZERO and not s.is_restricted and can_w,
                    can_inter_silo_settle=can_is, can_reverse=s_rev == ZERO and can_w,
                )
                key = (rel.apartment_id, rel.payer_responsibility, rel.lease_payer_id, rel.unit_owner_id, rel.silo, rel.beneficiary_type, rel.beneficiary_id, s.currency)
                b = buckets.setdefault(key, {"meta": (apt.public_uuid, apt.name, rel.payer_responsibility, ls_u, lp_u, own_u, p_name, rel.silo, rel.beneficiary_type, b_u, b_name, s.currency), "free": ZERO, "restricted": ZERO, "open": ZERO, "sources": []})
                b["restricted" if s.is_restricted else "free"] += avail
                b["sources"].append(src_vm)
    out: list[PayerCreditBeneficiarySummaryViewModel] = []
    for b in sorted(buckets.values(), key=lambda b: (b["meta"][1], b["meta"][6], b["meta"][7], b["meta"][10], b["meta"][11])):
        apt_u, apt_n, resp, ls_u, lp_u, own_u, p_name, silo, b_t, b_u, b_n, cur = b["meta"]
        free, rest, opn = quantize_money(b["free"], currency=cur), quantize_money(b["restricted"], currency=cur), quantize_money(b["open"], currency=cur)
        out.append(PayerCreditBeneficiarySummaryViewModel(
            apartment_uuid=apt_u, apartment_name=apt_n, payer_responsibility=resp, lease_uuid=ls_u, lease_payer_uuid=lp_u,
            unit_owner_uuid=own_u, payer_name=p_name, silo=silo, beneficiary_type=b_t, beneficiary_uuid=b_u, beneficiary_name=b_n,
            currency=cur, free_credit_available=free, restricted_credit_amount=rest, open_receivables=opn,
            net_position=quantize_money(opn - free, currency=cur), has_open_receivables=opn > ZERO, sources=tuple(b["sources"]),
        ))
    return tuple(out)


def project_earmarked_advances(
    ctx: LedgerProjectionScope, *, finance_repo: FinanceLedgerRepositoryPort | None,
) -> tuple[tuple[PayerEarmarkedAdvanceItemViewModel, ...], tuple[EarmarkedCurrencyTotalViewModel, ...]]:
    """Project earmarked advance commitments strictly separate from free credits."""
    if finance_repo is None:
        return (), ()
    items, req_tot, col_tot, rem_tot = [], defaultdict(Decimal), defaultdict(Decimal), defaultdict(Decimal)
    for req in finance_repo.list_advance_requests(organization_id=ctx.org_id, building_id=ctx.building_id):
        if req.id is None or (req.status == "draft" and not ctx.can_write_building):
            continue
        for c in finance_repo.list_advance_commitments(organization_id=ctx.org_id, advance_request_id=req.id):
            rel = c.relationship
            if rel.apartment_id not in ctx.apts_by_id or not (ctx.has_bld_read or rel.apartment_id in ctx.ownership_read_ids) or not ctx.match_party(rel.apartment_id, rel.lease_payer_id, rel.unit_owner_id):
                continue
            apt = ctx.apts_by_id[rel.apartment_id]
            ls_u, lp_u, own_u, p_name, _, _ = ctx.party_refs(lease_id=rel.lease_id, lease_payer_id=rel.lease_payer_id, unit_owner_id=rel.unit_owner_id, beneficiary_type="building", beneficiary_id=ctx.building_id)
            rq, cl = quantize_money(c.requested_amount, currency=c.currency), quantize_money(c.collected_amount, currency=c.currency)
            rem = quantize_money(max(ZERO, rq - cl), currency=c.currency) if req.status == "issued" else ZERO
            if req.status == "issued":
                req_tot[c.currency] += rq
                col_tot[c.currency] += cl
                rem_tot[c.currency] += rem
            items.append(PayerEarmarkedAdvanceItemViewModel(
                advance_request_uuid=req.public_uuid, advance_commitment_uuid=c.public_uuid, title=req.title, purpose_type=req.purpose_type,
                status=req.status, apartment_uuid=apt.public_uuid, apartment_name=apt.name, payer_responsibility=rel.payer_responsibility,
                lease_uuid=ls_u, lease_payer_uuid=lp_u, unit_owner_uuid=own_u, payer_name=p_name, currency=c.currency,
                requested_amount=rq, collected_amount=cl, remaining_requested=rem,
                actual_share_amount=quantize_money(c.actual_share_amount, currency=c.currency) if c.actual_share_amount is not None else None,
                can_collect=req.status == "issued" and rem > ZERO and ctx.can_write_building,
            ))
    totals = tuple(EarmarkedCurrencyTotalViewModel(currency=cur, requested_amount=quantize_money(req_tot[cur], currency=cur), collected_amount=quantize_money(col_tot[cur], currency=cur), remaining_requested=quantize_money(rem_tot[cur], currency=cur)) for cur in sorted(req_tot))
    return tuple(items), totals


def project_inter_silo_settlements(
    ctx: LedgerProjectionScope, *, finance_repo: FinanceLedgerRepositoryPort | None,
) -> tuple[PayerInterSiloItemViewModel, ...]:
    """Project inter-silo settlements strictly gated by dual-silo authorization."""
    if finance_repo is None:
        return ()
    rows = [s for s in finance_repo.list_inter_silo_settlements(organization_id=ctx.org_id) if s.building_id == ctx.building_id]
    reversed_ids = {s.reverses_settlement_id for s in rows if s.reverses_settlement_id is not None}
    items: list[PayerInterSiloItemViewModel] = []
    for s in rows:
        apt = ctx.apts_by_id.get(s.apartment_id)
        if apt is None or not ctx.match_party(s.apartment_id, s.lease_payer_id, s.unit_owner_id) or not ctx.dual_silo_check(s.apartment_id, apt.public_uuid, None, False):
            continue
        can_w = not ctx.is_ro_role and ctx.dual_silo_check(s.apartment_id, apt.public_uuid, None, True)
        items.append(PayerInterSiloItemViewModel(
            public_uuid=s.public_uuid, counterpart_group_uuid=s.counterpart_group_uuid, apartment_uuid=apt.public_uuid, apartment_name=apt.name,
            from_silo=s.from_silo, to_silo=s.to_silo, currency=s.currency, amount=quantize_money(s.amount, currency=s.currency),
            effective_date=s.effective_date, cash_status=s.cash_status, notes=s.notes,
            can_settle_cash=can_w and s.cash_status == "pending" and s.reverses_settlement_id is None,
            can_reverse=can_w and s.reverses_settlement_id is None and s.id not in reversed_ids,
        ))
    return tuple(items)
