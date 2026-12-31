"""Preview and confirm a lease closeout against the rent and deposit ledgers."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, time, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import UUID, uuid5

from app.domain.building import LeaseRecord
from app.domain.rent import DepositMovementRecord, LeaseChangePreview, RentSettlementRecord
from app.engines._billing_rules import resolve_property_time_zone
from app.engines._common import EngineValidationError, to_decimal
from app.engines.escrow_deposit_engine import (
    DepositDeduction,
    DepositRentClaim,
    LeaseDepositAccountRecord,
    settle_deposit_return,
)
from app.iam.interfaces import ActorContext
from app.repositories.interfaces import FinanceLedgerRepositoryPort
from app.services._lease_rules import LeaseConflictError, LeaseValidationError, LeaseView
from app.services._lease_filing import evaluate_filing
from app.services._property_auth import normalize_uuid_or_404
from app.services.lease_service import LeaseService
from app.services.payment_service import PaymentLedgerPort
from app.services._rent_oil_closeout import (
    SettlementOilExpenseBalance,
    SettlementOilMoveOutSummary,
    SettlementPayerSummary,
    _deserialize_oil_closeout,
    _deserialize_payer_summaries,
    _serialize_oil_closeout,
    _serialize_payer_summaries,
    project_oil_closeout,
    project_payer_closeout_summaries,
)

_ZERO = Decimal(0)
_AUDIT_ACTION = "rent_settlement.confirmed"
_STALE_PREVIEW = "Review and confirm the current rent settlement preview."


@dataclass(frozen=True, slots=True)
class SettlementDeduction:
    category: str
    description: str
    amount: Decimal
    charge_payer_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class SettlementRentBalance:
    charge_uuid: str
    charge_payer_uuid: str
    payer_uuid: str
    cycle_start: date
    currency: str
    outstanding_amount: Decimal
    applied_offset: Decimal
    remaining_due: Decimal
    offset_eligible: bool


@dataclass(frozen=True, slots=True)
class RentSettlementPreview:
    lease_change: LeaseChangePreview
    fingerprint: str
    currency: str
    principal_amount: Decimal
    accrued_interest: Decimal
    available_deposit: Decimal
    applied_items: tuple[SettlementDeduction, ...]
    refund_to_tenant: Decimal
    additional_owed_by_tenant: Decimal
    rent_balances: tuple[SettlementRentBalance, ...]
    open_oil_expenses: tuple[SettlementOilExpenseBalance, ...] = ()
    oil_move_out: SettlementOilMoveOutSummary | None = None
    payer_summaries: tuple[SettlementPayerSummary, ...] = ()


@dataclass(frozen=True, slots=True)
class RentSettlementConfirmation:
    lease_view: LeaseView
    settlement_uuids: tuple[str, ...]
    deposit_movement_uuids: tuple[str, ...]
    refund_to_tenant: Decimal
    currency: str
    open_oil_expenses: tuple[SettlementOilExpenseBalance, ...] = ()
    oil_move_out: SettlementOilMoveOutSummary | None = None
    payer_summaries: tuple[SettlementPayerSummary, ...] = ()


@dataclass(frozen=True, slots=True)
class _SettlementPlan:
    preview: RentSettlementPreview
    payer_ids: dict[str, int]


def _fingerprint(*values: object) -> str:
    payload = json.dumps(values, default=str, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode()).hexdigest()


def _request_fingerprint(
    termination_date: date, deductions: Sequence[SettlementDeduction], allow_rent_offset: bool, notes: str | None,
) -> str:
    try:
        items = [(item.category, item.description, to_decimal(item.amount, field_name="deduction.amount"),
                  item.charge_payer_uuid) for item in deductions]
    except EngineValidationError as exc:
        raise LeaseValidationError(str(exc)) from exc
    return _fingerprint(termination_date, items, allow_rent_offset, notes)


class RentSettlementService:
    """Use the existing lease write policy and lifecycle for financial closeout."""

    def __init__(
        self,
        lease_service: LeaseService,
        ledger_repo: PaymentLedgerPort,
        finance_repo: FinanceLedgerRepositoryPort | None = None,
    ) -> None:
        self._leases = lease_service
        self._rent = lease_service._rent
        self._ledger = ledger_repo
        self._finance = finance_repo

    def record_deposit_receipt(
        self, actor: ActorContext, lease_uuid: str, *, amount: Decimal, received_on: date, reason: str,
        idempotency_key: str, ip_address: str | None = None,
    ) -> DepositMovementRecord:
        with self._leases._write_target(actor, lease_uuid, ip_address, allow_terminated=True) as (
            org, user, building, _, lease,
        ):
            receipt_uuid = str(uuid5(UUID(lease.public_uuid), f"deposit.receipt:{idempotency_key}"))
            zone = resolve_property_time_zone({"time_zone": building.time_zone})
            effective_at = datetime.combine(received_on, time.min, tzinfo=zone).astimezone(timezone.utc)
            movements = self._rent.list_deposit_movements(organization_id=org, lease_id=lease.id)
            existing = next((row for row in movements if row.public_uuid == receipt_uuid), None)
            if existing is not None:
                if (existing.movement_type, existing.amount, existing.effective_at, existing.reason) != (
                    "receipt", amount, effective_at, reason,
                ):
                    raise LeaseConflictError("The deposit receipt key already identifies another request.")
                return existing
            if not lease.is_active:
                raise LeaseConflictError("Lease is terminated.")
            if received_on > self._leases._today(building):
                raise LeaseValidationError("Deposit receipt date must be on or before the local date.")
            if not amount or self._leases._money(amount, lease.currency) != amount:
                raise LeaseValidationError("Deposit receipt amount must match the currency precision.")
            receipt = self._rent.create_deposit_movement(DepositMovementRecord(
                organization_id=org, lease_id=lease.id, public_uuid=receipt_uuid, movement_type="receipt",
                amount=amount, currency=lease.currency, reason=reason, effective_at=effective_at, actor_user_id=user,
            ))
            self._leases._audit(
                org_id=org, user_id=user, action="deposit.receipt_recorded", entity_type="lease",
                entity_uuid=lease.public_uuid, new_val={"receipt_uuid": receipt.public_uuid, "amount": str(amount),
                                                       "currency": receipt.currency, "received_on": received_on.isoformat()},
                ip=ip_address,
            )
            return receipt

    def _open_balances(self, lease: LeaseRecord, change: LeaseChangePreview, currency: str):
        scope = {"organization_id": lease.organization_id}
        charges = self._rent.list_rent_charges(lease.organization_id, lease_id=lease.id)
        by_charge = {charge.id: charge for charge in charges}
        charge_ids = list(by_charge)
        reductions: dict[int, Decimal] = defaultdict(
            Decimal, self._rent.list_applied_rent_credit(charge_ids, **scope),
        )
        previously_offset = set()
        for row in self._rent.list_settlements_by_charge_ids(charge_ids, **scope):
            reductions[row.rent_charge_payer_id] += row.amount
            if row.settlement_type == "deposit_offset":
                previously_offset.add(row.rent_charge_payer_id)
        for payment, allocation in self._rent.list_payments_by_charge_ids(charge_ids, **scope):
            if payment.verification_status == "verified":
                reductions[allocation.rent_charge_payer_id] += allocation.allocated_amount
        pending_corrections = {diff.charge_payer_uuid: diff.amount for diff in change.corrections}
        payer_uuids = {
            payer.id: payer.public_uuid for payer in self._leases._building_repo.list_lease_payers(
                lease.id, **scope, active_only=False,
            )
        }
        balances = {}
        for share in self._rent.list_charge_payers_by_charge_ids(charge_ids, **scope):
            outstanding = share.amount_responsible - reductions[share.id] - pending_corrections.get(share.public_uuid, _ZERO)
            if outstanding <= _ZERO:
                continue
            charge = by_charge[share.rent_charge_id]
            balances[share.public_uuid] = (share.id, SettlementRentBalance(
                charge.public_uuid, share.public_uuid, payer_uuids[share.payer_id], charge.period_start, charge.currency,
                outstanding, _ZERO, outstanding, charge.currency == currency and share.id not in previously_offset,
            ))
        return balances

    def _plan(
        self, lease: LeaseRecord, change: LeaseChangePreview, deductions: Sequence[SettlementDeduction],
        *, allow_rent_offset: bool, request_fingerprint: str,
    ) -> _SettlementPlan:
        movements = self._rent.list_deposit_movements(organization_id=lease.organization_id, lease_id=lease.id)
        currencies = {row.currency for row in movements}
        if len(currencies) > 1:
            raise LeaseConflictError("Deposit movements require a single settlement currency.")
        currency = next(iter(currencies), change.currency)
        if currency != change.currency:
            raise LeaseConflictError("The closing rent term uses a different currency from the recorded deposit.")
        principal = sum((row.amount for row in movements if row.movement_type == "receipt"), _ZERO)
        interest = sum((row.amount for row in movements if row.movement_type == "interest"), _ZERO)
        debits = sum((-row.balance_change for row in movements if row.balance_change < 0), _ZERO)
        balances = self._open_balances(lease, change, currency)
        engine_deductions = []
        for item in deductions:
            target_id = None
            if item.charge_payer_uuid is not None:
                target = balances.get(item.charge_payer_uuid)
                if target is None or target[1].currency != currency or (allow_rent_offset and not target[1].offset_eligible):
                    raise LeaseValidationError("Deposit offset requires an eligible outstanding rent payer share.")
                target_id = target[0]
            engine_deductions.append(DepositDeduction(item.category, item.description, item.amount, target_id))
        try:
            result = settle_deposit_return(
                LeaseDepositAccountRecord(
                    lease.id, holder_type="landlord", principal_amount=principal, currency=currency,
                    accrued_interest=interest,
                ),
                engine_deductions,
                rent_claims=tuple(
                    DepositRentClaim(share_id, row.cycle_start, row.outstanding_amount)
                    for share_id, row in balances.values() if row.currency == currency
                ),
                allow_rent_offset=allow_rent_offset,
                prior_debits=debits,
            )
        except EngineValidationError as exc:
            raise LeaseValidationError(str(exc)) from exc

        uuids = {share_id: uuid for uuid, (share_id, _) in balances.items()}
        applied_items = tuple(
            SettlementDeduction(row.category, row.description, row.amount, uuids.get(row.rent_charge_payer_id))
            for row in result.applied_items
        )
        claims = {row.claim.rent_charge_payer_id: row for row in result.rent_balances}
        rent_balances = tuple(
            replace(row, applied_offset=claims[share_id].applied_offset, remaining_due=claims[share_id].remaining_due)
            if share_id in claims else row
            for share_id, row in balances.values()
        )
        open_oil_expenses, oil_move_out = project_oil_closeout(self._leases._building_repo, self._ledger, lease)
        payer_summaries = project_payer_closeout_summaries(
            self._leases._building_repo,
            self._finance,
            lease,
            currency=currency,
            rent_balances=rent_balances,
            open_oil_expenses=open_oil_expenses,
        )
        fingerprint = _fingerprint(
            request_fingerprint, asdict(change), currency, [row.public_uuid for row in movements],
            result.gross_available, result.refund_to_tenant, result.additional_owed_by_tenant,
            [asdict(row) for row in applied_items], [asdict(row) for row in rent_balances],
            [asdict(row) for row in open_oil_expenses],
            asdict(oil_move_out) if oil_move_out is not None else None,
            [asdict(row) for row in payer_summaries],
        )
        preview = RentSettlementPreview(
            change, fingerprint, currency, result.principal_amount, result.total_accrued_interest,
            result.gross_available, applied_items, result.refund_to_tenant, result.additional_owed_by_tenant,
            rent_balances, open_oil_expenses=open_oil_expenses, oil_move_out=oil_move_out,
            payer_summaries=payer_summaries,
        )
        return _SettlementPlan(preview, {uuid: share_id for uuid, (share_id, _) in balances.items()})

    def _plan_termination(
        self, actor: ActorContext, lease: LeaseRecord, termination_date: date, notes: str | None,
        deductions: Sequence[SettlementDeduction], allow_rent_offset: bool, request: str,
        ip_address: str | None,
    ) -> _SettlementPlan:
        change = self._leases.terminate_lease(
            actor, lease.public_uuid, termination_date=termination_date, notes=notes, dry_run=True, ip_address=ip_address,
        )
        return self._plan(lease, change, deductions, allow_rent_offset=allow_rent_offset, request_fingerprint=request)

    def preview(
        self, actor: ActorContext, lease_uuid: str, *, termination_date: date,
        deductions: Sequence[SettlementDeduction] = (), allow_rent_offset: bool = False,
        notes: str | None = None, ip_address: str | None = None,
    ) -> RentSettlementPreview:
        with self._leases._write_target(actor, lease_uuid, ip_address, dry_run=True) as (_, _, _, _, lease):
            request = _request_fingerprint(termination_date, deductions, allow_rent_offset, notes)
            plan = self._plan_termination(
                actor, lease, termination_date, notes, deductions, allow_rent_offset, request, ip_address,
            )
            return plan.preview

    def _apply(
        self, lease: LeaseRecord, user: int, plan: _SettlementPlan, now: datetime,
    ) -> tuple[list[str], list[str]]:
        org = lease.organization_id
        preview = plan.preview
        # A future version keeps its contractual history but must lose automatic coverage.
        for term in self._rent.list_rent_terms(org, lease_id=lease.id):
            if term.valid_from > preview.lease_change.end_date and term.coverage_from is not None:
                self._rent.revise_rent_term(replace(term, coverage_from=None, coverage_to=None))
        charge_by_share = {
            row.charge_payer_uuid: row.charge_uuid for row in preview.rent_balances if row.applied_offset
        }
        settlement_uuids = []
        movement_uuids = []
        for item in preview.applied_items:
            reason = f"{item.category}: {item.description}"
            if item.charge_payer_uuid is None:
                movement = self._rent.create_deposit_movement(DepositMovementRecord(
                    organization_id=org, lease_id=lease.id, movement_type="deduction", amount=item.amount,
                    currency=preview.currency, reason=reason, effective_at=now, actor_user_id=user,
                ))
            else:
                settlement, movement = self._rent.create_deposit_offset(RentSettlementRecord(
                    organization_id=org, rent_charge_payer_id=plan.payer_ids[item.charge_payer_uuid],
                    settlement_type="deposit_offset", amount=item.amount, reason=reason, effective_at=now,
                    target_uuid=charge_by_share[item.charge_payer_uuid], actor_user_id=user,
                    source="rent_settlement", snapshot={"currency": preview.currency},
                ), lease_id=lease.id)
                settlement_uuids.append(settlement.public_uuid)
            movement_uuids.append(movement.public_uuid)
        return settlement_uuids, movement_uuids

    def confirm(
        self, actor: ActorContext, lease_uuid: str, *, termination_date: date, preview_fingerprint: str,
        deductions: Sequence[SettlementDeduction] = (), allow_rent_offset: bool = False,
        notes: str | None = None, ip_address: str | None = None, filing_reminder: bool | None = None,
    ) -> RentSettlementConfirmation:
        # Acquire the payment lock first so verification and correction see the same rent balance.
        with self._ledger.payment_transaction(normalize_uuid_or_404(actor.organization_uuid)), self._leases._write_target(
            actor, lease_uuid, ip_address, allow_terminated=True,
        ) as (org, user, building, apartment, lease):
            request = _request_fingerprint(termination_date, deductions, allow_rent_offset, notes)
            if lease.is_active:
                try:
                    plan = self._plan_termination(
                        actor, lease, termination_date, notes, deductions, allow_rent_offset, request, ip_address,
                    )
                except LeaseValidationError as exc:
                    raise LeaseConflictError(_STALE_PREVIEW) from exc
                preview = plan.preview
                if preview.fingerprint != preview_fingerprint:
                    raise LeaseConflictError(_STALE_PREVIEW)
                view = self._leases.terminate_lease(
                    actor, lease.public_uuid, termination_date=termination_date, notes=notes,
                    confirmed_preview=preview.lease_change, ip_address=ip_address,
                )
                settlements, movements = self._apply(lease, user, plan, self._leases._now())
                if filing_reminder is not None:
                    filing = evaluate_filing(
                        building, lease, "residential", "termination",
                        {"end_date": None}, {"end_date": termination_date.isoformat()},
                    )
                    self._leases._record_filing_change(
                        org, user, lease, filing, termination_date, reminder=filing_reminder, ip_address=ip_address,
                    )
                exp_json, mo_json = _serialize_oil_closeout(preview.open_oil_expenses, preview.oil_move_out)
                audit = {
                    "request_fingerprint": request, "preview_fingerprint": preview.fingerprint,
                    "settlement_uuids": settlements, "deposit_movement_uuids": movements,
                    "refund_to_tenant": str(preview.refund_to_tenant), "currency": preview.currency,
                    "open_oil_expenses": exp_json, "oil_move_out": mo_json,
                    "payer_summaries": _serialize_payer_summaries(preview.payer_summaries),
                }
                self._leases._audit(
                    org_id=org, user_id=user, action=_AUDIT_ACTION, entity_type="lease", entity_uuid=lease.public_uuid,
                    new_val=audit, ip=ip_address,
                )
            else:
                logs = self._leases._iam_repo.list_audit_logs(
                    org, entity_type="lease", entity_uuid=lease.public_uuid, action=_AUDIT_ACTION, limit=1,
                )
                audit = (logs[0].new_value_json or {}) if logs else {}
                if (audit.get("request_fingerprint"), audit.get("preview_fingerprint")) != (request, preview_fingerprint):
                    raise LeaseConflictError("Lease is terminated.")
                view = self._leases._build_lease_view(lease, apartment=apartment, building=building, org_id=org)
            open_oil_expenses, oil_move_out = _deserialize_oil_closeout(audit)
            payer_summaries = _deserialize_payer_summaries(audit)
            return RentSettlementConfirmation(
                view, tuple(audit["settlement_uuids"]), tuple(audit["deposit_movement_uuids"]),
                Decimal(audit["refund_to_tenant"]), audit["currency"],
                open_oil_expenses=open_oil_expenses, oil_move_out=oil_move_out,
                payer_summaries=payer_summaries,
            )
