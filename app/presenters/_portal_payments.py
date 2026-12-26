"""Payment instructions and receipts projected for the tenant portal."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.domain.building import ApartmentRecord, LeasePayerRecord, LeaseRecord
from app.domain.ledger import CreditEntryRecord, CreditSourceRecord, PaymentAllocationRecord, PaymentRecord
from app.engines import quantize_money
from app.engines._common import EngineValidationError
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.presenters._units_loader import BuildingLedgerBundle, UnitRentShare
from app.presenters._units_models import SpecificBillDueItem, UnpaidPeriodAssessmentItem
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services.payment_instructions import PaymentDomain, PaymentInstruction, PaymentInstructionService, PaymentObligation

_ZERO = Decimal("0.00")
_ISSUED_STATEMENT_STATUSES = frozenset({"issued", "partially_paid", "paid"})


class TenantCreditSummaryItem(BaseModel):
    """Isolated free/restricted credit summary for one payer relationship and beneficiary."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    silo: Literal["building", "ownership", "tenancy"]
    beneficiary_type: Literal["building", "unit_owner"]
    beneficiary_uuid: str
    beneficiary_name: str
    currency: str
    free_credit_available: Decimal = _ZERO
    restricted_credit_amount: Decimal = _ZERO
    open_receivables: Decimal = _ZERO
    net_position: Decimal = _ZERO
    has_open_receivables: bool = False


class TenantEarmarkedAdvanceItem(BaseModel):
    """Earmarked advance commitment scoped strictly to the requesting ``lease_payer_id``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    advance_request_uuid: str
    advance_commitment_uuid: str
    title: str
    purpose_type: str
    status: Literal["draft", "issued", "settled", "cancelled"]
    currency: str
    requested_amount: Decimal
    collected_amount: Decimal
    remaining_requested: Decimal
    actual_share_amount: Decimal | None = None


class TenantOilSettlementItem(BaseModel):
    """Move-In or Move-Out oil tank settlement scoped to the authorized tenant payer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    settlement_type: str
    settlement_date: date
    remaining_liters: Decimal
    share_pct: Decimal
    gross_amount: Decimal
    offset_amount: Decimal
    net_amount: Decimal
    currency: str = "EUR"
    status: str
    manual_override: bool = False
    expense_bill_uuid: str | None = None
    payer_name: str | None = None
    payer_split_pct: Decimal | None = None
    payer_gross_amount: Decimal | None = None
    payer_offset_amount: Decimal | None = None
    payer_net_amount: Decimal | None = None


@dataclass(frozen=True, slots=True)
class PaymentInstructionPreview:
    payment_domain: PaymentDomain
    target_uuid: str
    payer_uuid: str
    amount: Decimal

    def apply(self, obligation: PaymentObligation) -> PaymentObligation | None:
        if (obligation.payment_domain, obligation.target_uuid, obligation.payer_uuid) != (
            self.payment_domain, self.target_uuid, self.payer_uuid,
        ):
            return None
        if (not self.amount.is_finite() or not _ZERO < self.amount <= obligation.amount_due
                or quantize_money(self.amount, currency=obligation.currency) != self.amount):
            raise EngineValidationError("Enter an amount within the open share at the currency's precision.")
        return replace(obligation, amount_due=self.amount)


class TenantPaymentReceipt(BaseModel):
    payment_uuid: str
    payment_date: date
    amount: Decimal
    currency: str
    receipt_pdf_url: str


def build_payment_instructions(
    rent_repo: RentRepositoryPort, apt: ApartmentRecord, lease: LeaseRecord, bundle: BuildingLedgerBundle,
    rent_shares: list[UnitRentShare], assessments: tuple[UnpaidPeriodAssessmentItem, ...],
    bills: tuple[SpecificBillDueItem, ...], crypto: FieldCryptoService | None,
    *, preview: PaymentInstructionPreview | None = None,
) -> tuple[PaymentInstruction, ...]:
    building = bundle.building
    resolver = PaymentInstructionService(
        rent_repo, building=building, apartment=apt, lease=lease,
        owners=bundle.owners_by_apt.get(apt.id, ()), crypto=crypto,
    )
    payer_uuids = {
        bundle.payers_by_id[payer_id].public_uuid for payer_id in bundle.my_payer_ids
    }
    single_payer = (
        next(iter(payer_uuids))
        if len(payer_uuids) == 1 and len(bundle.payers_by_lease[lease.id]) == 1 else None
    )
    instructions = []
    select = preview.apply if preview else lambda obligation: obligation
    for row in assessments:
        payer_uuid = row.lease_payer_uuid or single_payer
        if (
            payer_uuid not in payer_uuids
            or row.balance_due <= _ZERO
            or row.statement_status not in _ISSUED_STATEMENT_STATUSES
        ):
            continue
        reference = f"{building.name} - {apt.name} - {row.year:04d}-{row.month:02d} - {row.assessment_uuid}"
        obligation = select(PaymentObligation(
            "common_charges", row.assessment_uuid, payer_uuid, row.balance_due, row.currency,
            reference, row.due_date, row.is_overdue,
        ))
        if obligation is not None:
            instructions.append(resolver.common_charges(obligation))
    for share in rent_shares:
        if share.balance <= _ZERO:
            continue
        charge = share.charge
        reference = f"{building.name} - {apt.name} - {charge.period_start:%Y-%m-%d} - {share.charge_payer_uuid}"
        obligation = select(PaymentObligation(
            "rent", charge.public_uuid, share.payer.public_uuid, share.balance, charge.currency,
            reference, share.due_date, share.days_overdue > 0,
        ))
        if obligation is not None:
            instructions.extend(resolver.rent(obligation, charge))
    bills_by_uuid = {bill.public_uuid: bill for bill in bundle.all_bills}
    for bill in bills:
        if bill.entry_direction == "refund":
            continue
        bill_rec = bills_by_uuid.get(bill.bill_uuid)
        if bill_rec is None or bill_rec.status != "issued" or bill_rec.collection_mode != "standalone":
            continue
        for share in bill.payer_settlements:
            payer_uuid = share.lease_payer_uuid or single_payer
            if payer_uuid not in payer_uuids or share.balance_due <= _ZERO:
                continue
            reference = f"{building.name} - {apt.name} - {bill.billing_year:04d}-{bill.billing_month:02d} - {bill.bill_uuid}"
            obligation = select(PaymentObligation(
                "private_bill", bill.bill_uuid, payer_uuid, share.balance_due, share.currency,
                reference, share.due_date, bill.is_overdue,
            ))
            if obligation is not None:
                instructions.append(resolver.private_bill(obligation, bill_rec))
    if preview is not None and not instructions:
        raise SiloAccessDeniedError("Target not found.")
    return tuple(instructions)


def _reversed_payment_ids(payments: Sequence[PaymentRecord]) -> frozenset[int]:
    return frozenset(p.reverses_payment_id for p in payments if p.reverses_payment_id is not None)


def payment_receipts(
    ledger_repo: LedgerRepositoryPort, lease: LeaseRecord, bundle: BuildingLedgerBundle, year: int, month: int, lang: str,
) -> tuple[TenantPaymentReceipt, ...]:
    if not bundle.my_payer_ids:
        return ()
    allocations: dict[int, list[PaymentAllocationRecord]] = {}
    for allocation in bundle.all_allocations:
        allocations.setdefault(allocation.payment_id, []).append(allocation)
    reversed_ids = _reversed_payment_ids(bundle.all_payments)
    receipts = []
    for payment in bundle.all_payments:
        if (
            payment.id is None or payment.lease_id != lease.id or payment.apartment_id != lease.apartment_id
            or payment.payer_type == "owner" or payment.verification_status != "verified"
            or payment.reverses_payment_id is not None or payment.id in reversed_ids
            or payment.lease_payer_id is None or payment.lease_payer_id not in bundle.my_payer_ids
        ):
            continue
        lines = (
            ledger_repo.list_allocations_for_payment(payment.id, organization_id=lease.organization_id)
            if payment.payment_domain == "rent" else allocations.get(payment.id, [])
        )
        if (
            not lines
            or any(line.lease_payer_id != payment.lease_payer_id for line in lines)
            or not any((line.billing_year, line.billing_month) == (year, month) for line in lines)
        ):
            continue
        receipts.append(TenantPaymentReceipt(
            payment_uuid=payment.public_uuid, payment_date=payment.payment_date,
            amount=payment.amount_original if payment.amount_original is not None else payment.amount_base,
            currency=payment.currency_original if payment.amount_original is not None else payment.base_currency,
            receipt_pdf_url=f"/api/v2/payments/{payment.public_uuid}/pdf/receipt?lang={lang}",
        ))
    return tuple(sorted(receipts, key=lambda row: (row.payment_date, row.payment_uuid), reverse=True))


def resolve_tenant_payer_ids(
    actor: ActorContext, lease_payers: list[LeasePayerRecord], *, user_id: int | None,
) -> frozenset[int]:
    permissions = (actor.magic_link_scope or {}).get("permissions") if actor.is_magic_link else None
    candidates = [payer for payer in lease_payers if payer.id is not None]
    if isinstance(permissions, Mapping) and {"lease_payer_id", "lease_payer_uuid"} & permissions.keys():
        payer_ids = frozenset(
            payer.id for payer in candidates
            if ("lease_payer_id" not in permissions
                or (type(permissions["lease_payer_id"]) is int and payer.id == permissions["lease_payer_id"]))
            and ("lease_payer_uuid" not in permissions or payer.public_uuid == permissions["lease_payer_uuid"])
            and (user_id is None or payer.user_id == user_id)
        )
        if len(payer_ids) != 1:
            raise SiloAccessDeniedError("Target not found.")
        return payer_ids
    matched = frozenset(payer.id for payer in candidates if user_id is not None and payer.user_id == user_id)
    if matched or not candidates:
        return matched
    if len(candidates) == 1 and (user_id is None or candidates[0].user_id is None):
        return frozenset({candidates[0].id})
    raise SiloAccessDeniedError("Target not found.")


def resolve_last_payment(
    *, apt_id: int, lease_id: int, lease_payers: list[LeasePayerRecord], my_payer_ids: frozenset[int],
    all_payments: list[PaymentRecord], all_allocations: list[PaymentAllocationRecord], default_currency: str,
) -> tuple[Decimal | None, date | None, str | None, bool]:
    if not my_payer_ids:
        return None, None, None, True
    alloc_payer_by_pmt: dict[int, set[int]] = {}
    for alloc in all_allocations:
        if alloc.lease_payer_id is not None:
            alloc_payer_by_pmt.setdefault(alloc.payment_id, set()).add(alloc.lease_payer_id)

    reversed_ids = _reversed_payment_ids(all_payments)
    single_payer = len(lease_payers) == 1
    eligible: list[PaymentRecord] = []
    for pmt in all_payments:
        if (
            pmt.apartment_id != apt_id or pmt.lease_id != lease_id
            or pmt.payer_type == "owner" or pmt.verification_status != "verified"
            or pmt.reverses_payment_id is not None or (pmt.id is not None and pmt.id in reversed_ids)
        ):
            continue
        alloc_payers = alloc_payer_by_pmt.get(pmt.id, set()) if pmt.id is not None else set()
        if alloc_payers and not alloc_payers <= my_payer_ids:
            continue
        if pmt.lease_payer_id is not None:
            if pmt.lease_payer_id not in my_payer_ids:
                continue
        elif not alloc_payers and not single_payer:
            continue
        eligible.append(pmt)
    if not eligible:
        return None, None, None, True
    latest = max(eligible, key=lambda p: (p.payment_date, p.id or 0))
    curr = latest.base_currency or default_currency
    return quantize_money(latest.amount_base, currency=curr), latest.payment_date, curr, False


def project_tenant_credits_and_advances(
    *,
    finance_repo: FinanceLedgerRepositoryPort | None,
    rent_repo: RentRepositoryPort,
    bundle: BuildingLedgerBundle,
    apt: ApartmentRecord,
    lease: LeaseRecord,
    my_payer_ids: frozenset[int],
    unpaid_cc: Sequence[UnpaidPeriodAssessmentItem],
    specific_bills: Sequence[SpecificBillDueItem],
    rent_shares: Sequence[UnitRentShare],
    base_currency: str,
) -> tuple[
    tuple[TenantCreditSummaryItem, ...],
    tuple[TenantEarmarkedAdvanceItem, ...],
    Decimal,
    Decimal,
    Decimal,
]:
    """Project free/restricted credits and earmarked advances strictly for ``my_payer_ids``."""
    zero_base = quantize_money(_ZERO, currency=base_currency)
    if finance_repo is None or not my_payer_ids or apt.id is None or lease.id is None or bundle.building.id is None:
        return (), (), zero_base, zero_base, zero_base

    org_id = lease.organization_id
    building = bundle.building
    building_id = building.id
    reversed_pmt_ids = _reversed_payment_ids(bundle.all_payments)
    payments_by_id = {p.id: p for p in bundle.all_payments if p.id is not None}
    bills_by_uuid = {b.public_uuid: b for b in bundle.all_bills}

    # Bucket open receivables strictly by (silo, beneficiary_type, beneficiary_id, currency)
    buckets: dict[tuple[str, str, int, str], dict] = {}

    def _bucket(silo: str, ben_type: str, ben_id: int, cur: str) -> dict:
        if ben_type == "unit_owner":
            owner = bundle.owners_by_id.get(ben_id)
            ben_uuid, ben_name = (owner.public_uuid, owner.owner_name) if owner else ("", "")
        else:
            ben_uuid, ben_name = building.public_uuid, building.name
        return buckets.setdefault(
            (silo, ben_type, ben_id, cur),
            {"ben_uuid": ben_uuid, "ben_name": ben_name, "free": Decimal(0), "restricted": Decimal(0), "open": Decimal(0)},
        )

    for row in unpaid_cc:
        if row.balance_due > 0 and row.statement_status in _ISSUED_STATEMENT_STATUSES:
            _bucket("building", "building", building_id, row.currency)["open"] += row.balance_due

    for bill in specific_bills:
        if bill.entry_direction == "refund" or bill.balance_due <= 0:
            continue
        bill_rec = bills_by_uuid.get(bill.bill_uuid)
        if bill_rec is None or bill_rec.status != "issued" or bill_rec.collection_mode != "standalone":
            continue
        ben_id = (
            bill_rec.beneficiary_unit_owner_id
            if bill_rec.beneficiary_type == "unit_owner" and bill_rec.beneficiary_unit_owner_id is not None
            else building_id
        )
        _bucket(bill_rec.silo, bill_rec.beneficiary_type, ben_id, bill.currency)["open"] += bill.balance_due

    # Credit sources scoped strictly to this tenant's lease_payer_id(s)
    rev_src_totals: dict[int, Decimal] = defaultdict(Decimal)
    eligible_sources: list[CreditSourceRecord] = []
    for src in finance_repo.list_credit_sources(organization_id=org_id, include_restricted=True):
        rel = src.relationship
        if src.id is None or rel.building_id != building_id:
            continue
        if src.reverses_source_id is not None:
            rev_src_totals[src.reverses_source_id] += src.original_amount
            continue
        if (
            rel.apartment_id != apt.id
            or rel.lease_id != lease.id
            or rel.payer_responsibility != "tenant"
            or rel.lease_payer_id not in my_payer_ids
        ):
            continue
        if src.payment_id is not None:
            pmt = payments_by_id.get(src.payment_id)
            if (
                pmt is None
                or pmt.verification_status != "verified"
                or pmt.reverses_payment_id is not None
                or pmt.id in reversed_pmt_ids
                or pmt.lease_payer_id not in my_payer_ids
            ):
                continue
        eligible_sources.append(src)

    if eligible_sources:
        elig_ids = [src.id for src in eligible_sources if src.id is not None]
        for rev in finance_repo.list_reversal_entries(organization_id=org_id, original_entity_type="credit_source"):
            rev_src_totals[rev.original_entity_id] += rev.amount
        entries_by_src: dict[int, list[CreditEntryRecord]] = defaultdict(list)
        for entry in finance_repo.list_credit_entries(organization_id=org_id, credit_source_ids=elig_ids):
            entries_by_src[entry.credit_source_id].append(entry)
        for src in eligible_sources:
            rel = src.relationship
            used = sum(
                (e.amount for e in entries_by_src[src.id] if e.currency == src.currency and e.entry_type in ("application", "refund")),
                Decimal(0),
            )
            entry_rev = sum(
                (e.amount for e in entries_by_src[src.id] if e.currency == src.currency and e.entry_type == "reversal"),
                Decimal(0),
            )
            avail = quantize_money(
                max(Decimal(0), src.original_amount - rev_src_totals.get(src.id, Decimal(0)) - (used - entry_rev)),
                currency=src.currency,
            )
            if avail <= 0:
                continue
            b = _bucket(rel.silo, rel.beneficiary_type, rel.beneficiary_id, src.currency)
            b["restricted" if src.is_restricted else "free"] += avail

    # Match open rent shares to their beneficiary buckets only when relevant credit buckets or rent shares exist
    has_rent_credit = any(k[0] in ("ownership", "tenancy") and k[1] == "unit_owner" for k in buckets)
    if rent_shares and has_rent_credit:
        for share in rent_shares:
            if share.balance <= 0 or share.charge.id is None:
                continue
            bens = rent_repo.list_charge_beneficiaries(share.charge.id, organization_id=org_id)
            if len(bens) == 1:
                ben_id = bens[0].beneficiary_id
                for k in list(buckets):
                    if k[0] in ("ownership", "tenancy") and k[1] == "unit_owner" and k[2] == ben_id and k[3] == share.charge.currency:
                        buckets[k]["open"] += share.balance

    summaries: list[TenantCreditSummaryItem] = []
    free_total = Decimal(0)
    restricted_total = Decimal(0)
    for (silo, ben_type, _ben_id, cur), b in sorted(buckets.items()):
        free = quantize_money(b["free"], currency=cur)
        restricted = quantize_money(b["restricted"], currency=cur)
        opn = quantize_money(b["open"], currency=cur)
        if free <= 0 and restricted <= 0:
            continue
        if cur == base_currency:
            free_total += free
            restricted_total += restricted
        summaries.append(TenantCreditSummaryItem(
            silo=silo,  # type: ignore[arg-type]
            beneficiary_type=ben_type,  # type: ignore[arg-type]
            beneficiary_uuid=b["ben_uuid"],
            beneficiary_name=b["ben_name"],
            currency=cur,
            free_credit_available=free,
            restricted_credit_amount=restricted,
            open_receivables=opn,
            net_position=quantize_money(opn - free, currency=cur),
            has_open_receivables=opn > 0,
        ))

    advances: list[TenantEarmarkedAdvanceItem] = []
    earmarked_collected = Decimal(0)
    for req in finance_repo.list_advance_requests(organization_id=org_id, building_id=building_id):
        if req.id is None or req.status == "draft":
            continue
        for c in finance_repo.list_advance_commitments(organization_id=org_id, advance_request_id=req.id):
            rel = c.relationship
            if (
                rel.apartment_id != apt.id
                or rel.lease_id != lease.id
                or rel.payer_responsibility != "tenant"
                or rel.lease_payer_id not in my_payer_ids
            ):
                continue
            rq = quantize_money(c.requested_amount, currency=c.currency)
            cl = quantize_money(c.collected_amount, currency=c.currency)
            rem = quantize_money(max(Decimal(0), rq - cl), currency=c.currency) if req.status == "issued" else quantize_money(Decimal(0), currency=c.currency)
            if req.status == "issued" and c.currency == base_currency:
                earmarked_collected += cl
            advances.append(TenantEarmarkedAdvanceItem(
                advance_request_uuid=req.public_uuid,
                advance_commitment_uuid=c.public_uuid,
                title=req.title,
                purpose_type=req.purpose_type,
                status=req.status,  # type: ignore[arg-type]
                currency=c.currency,
                requested_amount=rq,
                collected_amount=cl,
                remaining_requested=rem,
                actual_share_amount=(
                    quantize_money(c.actual_share_amount, currency=c.currency)
                    if c.actual_share_amount is not None
                    else None
                ),
            ))

    return (
        tuple(summaries),
        tuple(advances),
        quantize_money(free_total, currency=base_currency),
        quantize_money(restricted_total, currency=base_currency),
        quantize_money(earmarked_collected, currency=base_currency),
    )


def load_tenant_oil_settlements(
    building_repo: BuildingRepositoryPort,
    *,
    org_id: int,
    building_id: int,
    lease_id: int,
    my_payer_ids: frozenset[int],
    bill_uuid_by_id: Mapping[int, str],
) -> tuple[TenantOilSettlementItem, ...]:
    """Load confirmed oil settlements scoped strictly to the requesting ``lease_payer_id``."""
    raw = building_repo.list_oil_tank_settlements(
        organization_id=org_id,
        building_id=building_id,
        lease_id=lease_id,
    )
    items: list[TenantOilSettlementItem] = []
    for s in raw:
        if s.status == "void":
            continue
        matched_payer = None
        if s.payers:
            if not my_payer_ids:
                continue
            matched_payer = next((p for p in s.payers if p.lease_payer_id in my_payer_ids), None)
            if matched_payer is None:
                continue
        is_multi = len(s.payers) > 1 and matched_payer is not None
        items.append(
            TenantOilSettlementItem(
                public_uuid=s.public_uuid,
                settlement_type=s.settlement_type,
                settlement_date=s.settlement_date,
                remaining_liters=s.remaining_liters,
                share_pct=matched_payer.split_pct if is_multi else s.share_pct,
                gross_amount=matched_payer.gross_amount if is_multi else s.gross_amount,
                offset_amount=matched_payer.offset_amount if is_multi else s.offset_amount,
                net_amount=matched_payer.net_amount if is_multi else s.net_amount,
                currency=s.currency,
                status=s.status,
                manual_override=s.manual_override,
                expense_bill_uuid=(
                    bill_uuid_by_id.get(s.expense_bill_id)
                    if s.expense_bill_id is not None
                    else None
                ),
                payer_name=matched_payer.payer_name if matched_payer is not None else None,
                payer_split_pct=matched_payer.split_pct if matched_payer is not None else None,
                payer_gross_amount=matched_payer.gross_amount if matched_payer is not None else None,
                payer_offset_amount=matched_payer.offset_amount if matched_payer is not None else None,
                payer_net_amount=matched_payer.net_amount if matched_payer is not None else None,
            )
        )
    items.sort(key=lambda it: (it.settlement_date, it.public_uuid), reverse=True)
    return tuple(items)
