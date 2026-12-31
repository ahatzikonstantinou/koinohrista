"""Schemas and pure UUID mappers for ``/api/v2/expenses/advances*`` routes."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.building import BuildingRecord
from app.engines._common import quantize_money
from app.engines.advance_engine import AdvanceSettlementPlan
from app.repositories.interfaces import BuildingRepositoryPort, LedgerRepositoryPort
from app.services.advance_service import AdvanceRequestView

_Frozen = ConfigDict(frozen=True, extra="forbid")


class AdvanceDraftCreateRequest(BaseModel):
    model_config = _Frozen
    building_uuid: str = Field(..., min_length=1, max_length=64)
    title: str = Field(..., min_length=1, max_length=200)
    total_requested: Decimal | None = Field(default=None, gt=Decimal("0"))
    amount_base: Decimal | None = Field(default=None, gt=Decimal("0"))
    expense_bill_uuid: str = Field(..., min_length=1, max_length=64)
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _require_amount(self) -> AdvanceDraftCreateRequest:
        if self.total_requested is None and self.amount_base is None:
            raise ValueError("Provide total_requested or amount_base.")
        return self


class AdvanceDraftUpdateRequest(BaseModel):
    model_config = _Frozen
    title: str | None = Field(default=None, min_length=1, max_length=200)
    total_requested: Decimal | None = Field(default=None, gt=Decimal("0"))
    expense_bill_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)


class AdvanceIssueRequest(BaseModel):
    model_config = _Frozen
    confirmed_owner_apartments: frozenset[str] = frozenset()
    issue_date: date | None = None
    amount_by_apartment: dict[str, Decimal] | None = None
    fallback_closed_to_owner: bool = True


class AdvanceCollectionRequest(BaseModel):
    model_config = _Frozen
    commitment_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    apartment_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    lease_payer_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    unit_owner_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    amount: Decimal | None = Field(default=None, gt=Decimal("0"))
    amount_base: Decimal | None = Field(default=None, gt=Decimal("0"))
    payment_date: date
    payment_method: str = Field(default="bank_transfer", min_length=1, max_length=32)
    reference_code: str | None = Field(default=None, max_length=120)
    notes: str | None = Field(default=None, max_length=1000)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _validate_target_and_amount(self) -> AdvanceCollectionRequest:
        if self.amount is None and self.amount_base is None:
            raise ValueError("Provide amount or amount_base.")
        if self.commitment_uuid is None and (
            self.apartment_uuid is None or (self.lease_payer_uuid is None) == (self.unit_owner_uuid is None)
        ):
            raise ValueError("Provide commitment_uuid or apartment_uuid with exactly one payer UUID.")
        return self


class AdvancePurchaseRequest(BaseModel):
    model_config = _Frozen
    confirmed_owner_apartments: frozenset[str] = frozenset()
    purchase_kind: Literal["oil_purchase", "expense_bill"] = "expense_bill"
    purchase_date: date
    title: str | None = Field(default=None, min_length=1, max_length=200)
    total_cost: Decimal | None = Field(default=None, gt=Decimal("0"))
    amount_base: Decimal | None = Field(default=None, gt=Decimal("0"))
    liters: Decimal | None = Field(default=None, gt=Decimal("0"))
    price_per_liter: Decimal | None = Field(default=None, gt=Decimal("0"))
    supplier_name: str | None = Field(default=None, max_length=200)
    invoice_number: str | None = Field(default=None, max_length=120)
    due_date: date | None = None
    notes: str | None = Field(default=None, max_length=1000)
    auto_settle: bool = False
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class AdvanceSettlePayload(BaseModel):
    model_config = _Frozen
    confirmed_owner_apartments: frozenset[str] = frozenset()
    expense_bill_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    oil_purchase_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    actual_total_amount: Decimal | None = Field(default=None, gt=Decimal("0"))
    actual_shares_by_apartment: dict[str, Decimal] | None = None
    settlement_date: date | None = None
    receivable_due_date: date | None = None
    fallback_closed_to_owner: bool = True
    notes: str | None = Field(default=None, max_length=1000)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _exclusive_source(self) -> AdvanceSettlePayload:
        if (self.expense_bill_uuid is not None) == (self.oil_purchase_uuid is not None):
            raise ValueError("Provide exactly one of expense_bill_uuid or oil_purchase_uuid.")
        return self


class AdvanceCancelPayload(BaseModel):
    model_config = _Frozen
    reason: str = Field(..., min_length=1, max_length=500)
    cancel_date: date | None = None
    cancellation_date: date | None = None


class AdvanceCommitmentItemOut(BaseModel):
    model_config = _Frozen
    public_uuid: str
    advance_request_uuid: str
    apartment_uuid: str
    apartment_name: str
    payer_responsibility: Literal["tenant", "owner"]
    lease_uuid: str | None = None
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    payer_name: str
    currency: str
    requested_amount: Decimal
    collected_amount: Decimal
    remaining_requested: Decimal
    actual_share_amount: Decimal | None = None
    can_collect: bool = False


class AdvanceRequestViewOut(BaseModel):
    model_config = _Frozen
    public_uuid: str
    building_uuid: str
    allocation_profile_uuid: str | None = None
    allocation_profile_name: str | None = None
    title: str
    purpose_type: str
    payer_responsibility: str
    status: Literal["draft", "issued", "settled", "cancelled"]
    currency: str
    total_requested: Decimal
    total_collected: Decimal
    total_remaining_requested: Decimal
    due_date: date | None = None
    expense_bill_uuid: str | None = None
    expense_bill_title: str | None = None
    expense_bill_amount: Decimal | None = None
    can_delete: bool = False
    settled_expense_bill_uuid: str | None = None
    settled_oil_purchase_uuid: str | None = None
    notes: str | None = None
    issued_at: datetime | None = None
    settled_at: datetime | None = None
    cancelled_at: datetime | None = None
    created_at: datetime | None = None
    commitments: list[AdvanceCommitmentItemOut] = Field(default_factory=list)


class AdvanceSettlementLineOut(BaseModel):
    model_config = _Frozen
    apartment_uuid: str
    apartment_name: str
    payer_responsibility: str
    lease_payer_uuid: str | None = None
    unit_owner_uuid: str | None = None
    payer_name: str
    requested_amount: Decimal
    collected_amount: Decimal
    actual_share_amount: Decimal
    delta: Decimal
    outcome: Literal["credit", "receivable", "settled_exact"]
    credit_amount: Decimal
    receivable_amount: Decimal


class AdvanceSettlementPreviewOut(BaseModel):
    model_config = _Frozen
    advance_request_uuid: str
    currency: str
    total_requested: Decimal
    total_collected: Decimal
    actual_total_amount: Decimal
    total_credits: Decimal
    total_receivables: Decimal
    net_difference: Decimal
    lines: list[AdvanceSettlementLineOut]


class AdvanceSettlementViewOut(BaseModel):
    model_config = _Frozen
    settlement_uuid: str
    advance: AdvanceRequestViewOut
    preview: AdvanceSettlementPreviewOut
    created_credit_source_uuids: list[str]
    created_expense_allocation_uuids: list[str]


class AdvanceCollectionOut(BaseModel):
    model_config = _Frozen
    payment_uuid: str
    allocation_uuid: str
    advance: AdvanceRequestViewOut


class AdvancePurchaseOut(BaseModel):
    model_config = _Frozen
    purchase_kind: Literal["oil_purchase", "expense_bill"]
    oil_purchase_uuid: str | None = None
    expense_bill_uuid: str | None = None
    actual_total_amount: Decimal
    currency: str
    preview: AdvanceSettlementPreviewOut
    advance: AdvanceRequestViewOut


class AdvanceCancellationOut(BaseModel):
    model_config = _Frozen
    advance: AdvanceRequestViewOut
    released_credit_source_uuids: list[str]
    total_released_credit: Decimal


def build_advance_party_maps(building_repo: BuildingRepositoryPort, bld: BuildingRecord) -> dict[str, Any]:
    assert bld.id is not None
    org_id = bld.organization_id
    apts = {a.id: a for a in building_repo.list_apartments_for_building(bld.id, organization_id=org_id, active_only=False) if a.id is not None}
    profiles = {p.id: p for p in building_repo.list_allocation_profiles_for_building(bld.id, organization_id=org_id) if p.id is not None}
    leases, payers, owners = {}, {}, {}
    for apt_id in apts:
        for own in building_repo.list_unit_owners_for_apartment(apt_id, organization_id=org_id, active_only=False):
            if own.id is not None:
                owners[own.id] = own
        for ls in building_repo.list_leases_for_apartment(apt_id, organization_id=org_id):
            if ls.id is not None:
                leases[ls.id] = ls
                for lp in building_repo.list_lease_payers(ls.id, organization_id=org_id, active_only=False):
                    if lp.id is not None:
                        payers[lp.id] = lp
    return {"apts": apts, "profiles": profiles, "leases": leases, "payers": payers, "owners": owners}


def advance_view_to_out(
    view: AdvanceRequestView,
    *,
    building_repo: BuildingRepositoryPort,
    ledger_repo: LedgerRepositoryPort,
    can_write: bool = True,
    maps: dict[str, Any] | None = None,
) -> AdvanceRequestViewOut:
    req = view.request
    org_id = req.organization_id
    bld = building_repo.get_building_by_id(req.building_id, organization_id=org_id)
    assert bld is not None
    m = maps or build_advance_party_maps(building_repo, bld)
    prof = m["profiles"].get(req.allocation_profile_id) if req.allocation_profile_id is not None else None
    bill = None
    if req.expense_bill_id is not None:
        bill = ledger_repo.get_expense_bill_by_id(req.expense_bill_id, organization_id=org_id)
        if bill and (bill.silo != "building" or bill.building_id != req.building_id):
            bill = None
    oil_uuid = None
    if req.oil_purchase_id is not None and bld.id is not None:
        oil = next((o for o in building_repo.list_oil_purchases(bld.id, organization_id=org_id) if o.id == req.oil_purchase_id), None)
        oil_uuid = oil.public_uuid if oil is not None else None
    zero = quantize_money(Decimal("0"), currency=req.currency)
    commit_out: list[AdvanceCommitmentItemOut] = []
    for c in view.commitments:
        rel = c.relationship
        apt = m["apts"].get(rel.apartment_id)
        ls = m["leases"].get(rel.lease_id) if rel.lease_id is not None else None
        lp = m["payers"].get(rel.lease_payer_id) if rel.lease_payer_id is not None else None
        own = m["owners"].get(rel.unit_owner_id) if rel.unit_owner_id is not None else None
        p_name = lp.payer_name if lp else (own.owner_name if own else (ls.tenant_name if ls else ""))
        rem = quantize_money(max(zero, c.requested_amount - c.collected_amount), currency=c.currency) if req.status == "issued" else zero
        commit_out.append(AdvanceCommitmentItemOut(
            public_uuid=c.public_uuid, advance_request_uuid=req.public_uuid,
            apartment_uuid=apt.public_uuid if apt else "", apartment_name=apt.name if apt else "",
            payer_responsibility=rel.payer_responsibility,  # type: ignore[arg-type]
            lease_uuid=ls.public_uuid if ls else None, lease_payer_uuid=lp.public_uuid if lp else None,
            unit_owner_uuid=own.public_uuid if own else None, payer_name=p_name, currency=c.currency,
            requested_amount=quantize_money(c.requested_amount, currency=c.currency),
            collected_amount=quantize_money(c.collected_amount, currency=c.currency),
            remaining_requested=rem,
            actual_share_amount=quantize_money(c.actual_share_amount, currency=c.currency) if c.actual_share_amount is not None else None,
            can_collect=can_write and req.status == "issued" and rem > zero,
        ))
    return AdvanceRequestViewOut(
        public_uuid=req.public_uuid, building_uuid=bld.public_uuid,
        allocation_profile_uuid=prof.public_uuid if prof else None,
        allocation_profile_name=prof.name if prof else None,
        title=req.title, purpose_type=req.purpose_type, payer_responsibility=req.payer_responsibility,
        status=req.status,  # type: ignore[arg-type]
        currency=req.currency, total_requested=view.request.total_requested,
        total_collected=view.total_collected, total_remaining_requested=view.total_remaining_requested,
        due_date=req.due_date, expense_bill_uuid=bill.public_uuid if bill else None,
        expense_bill_title=bill.title if bill else None,
        expense_bill_amount=bill.amount_base if bill else None,
        can_delete=can_write and req.status in {"draft", "cancelled"} and not (
            req.issued_at or req.oil_purchase_id or view.commitments
        ),
        settled_expense_bill_uuid=bill.public_uuid if bill and req.status == "settled" else None,
        settled_oil_purchase_uuid=oil_uuid,
        notes=req.notes, issued_at=req.issued_at, settled_at=req.settled_at, cancelled_at=req.cancelled_at,
        created_at=req.created_at, commitments=commit_out,
    )


def settlement_plan_to_out(
    plan: AdvanceSettlementPlan, req_uuid: str, maps: dict[str, Any]
) -> AdvanceSettlementPreviewOut:
    lines: list[AdvanceSettlementLineOut] = []
    for ln in plan.lines:
        rel = ln.relationship
        apt = maps["apts"].get(rel.apartment_id)
        lp = maps["payers"].get(rel.lease_payer_id) if rel.lease_payer_id is not None else None
        own = maps["owners"].get(rel.unit_owner_id) if rel.unit_owner_id is not None else None
        ls = maps["leases"].get(rel.lease_id) if rel.lease_id is not None else None
        p_name = ln.payer_name or (lp.payer_name if lp else (own.owner_name if own else (ls.tenant_name if ls else "")))
        lines.append(AdvanceSettlementLineOut(
            apartment_uuid=apt.public_uuid if apt else "", apartment_name=apt.name if apt else "",
            payer_responsibility=rel.payer_responsibility,
            lease_payer_uuid=lp.public_uuid if lp else None, unit_owner_uuid=own.public_uuid if own else None,
            payer_name=p_name, requested_amount=ln.requested_amount, collected_amount=ln.collected_amount,
            actual_share_amount=ln.actual_share_amount, delta=ln.delta, outcome=ln.outcome,
            credit_amount=ln.credit_amount, receivable_amount=ln.receivable_amount,
        ))
    return AdvanceSettlementPreviewOut(
        advance_request_uuid=req_uuid, currency=plan.currency,
        total_requested=plan.total_requested, total_collected=plan.total_collected,
        actual_total_amount=plan.actual_total_amount, total_credits=plan.total_credits,
        total_receivables=plan.total_receivables, net_difference=plan.net_difference, lines=lines,
    )
