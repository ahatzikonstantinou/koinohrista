"""Preview and atomically confirm historical rent charges and non-cash settlements."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Protocol

from app.countries.registry import EffectiveConfig
from app.domain.building import LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.iam import IamAuditLogRecord
from app.domain.rent import LeaseRentTermRecord, RentChargeRecord, RentSettlementRecord
from app.engines._billing_rules import property_local_date, resolve_property_time_zone
from app.engines._common import EngineValidationError
from app.engines.rent_billing_engine import RentPeriod, calculate_rent_charges, rent_issue_date, rent_periods
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._lease_rules import LeaseConflictError
from app.services.rent_billing_service import (
    RentBillingNotFoundError,
    RentBillingService,
    RentChargeDraft,
    RentIssuanceRepository,
    confirmed_backfill_coverage,
    draft_rent_charge,
    rent_cycle_config,
    rent_property,
)

_ZERO = Decimal("0")


class _BackfillRepository(RentIssuanceRepository, Protocol):
    def revise_rent_term(self, record: LeaseRentTermRecord) -> None: ...

    def get_backfill_commit(self, organization_id: int, lease_uuid: str, key_hash: str) -> dict | None: ...


def _canonical(value):
    if is_dataclass(value):
        return {field.name: getattr(value, field.name) for field in fields(value)}
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, (set, frozenset)):
        return sorted(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return format(value.normalize(), "f")
    raise TypeError(f"Unsupported rent snapshot value: {type(value)}")


def _digest(*values) -> str:
    data = json.dumps(values, default=_canonical, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class RentBackfillTarget:
    period_start: date
    payer_uuid: str


def _selection(through: date | None, selected: Collection[RentBackfillTarget]):
    return through, sorted({(target.period_start, target.payer_uuid) for target in selected})


@dataclass(frozen=True, slots=True)
class RentBackfillPayment:
    payment_uuid: str
    allocation_uuid: str
    payment_date: date
    verification_status: str
    allocated_amount: Decimal


@dataclass(frozen=True, slots=True)
class RentBackfillPayer:
    payer_uuid: str
    amount_due: Decimal
    charge_payer_uuid: str | None = None
    payments: tuple[RentBackfillPayment, ...] = ()
    settlements: tuple[RentSettlementRecord, ...] = ()
    proposed_settlement: Decimal = _ZERO
    applied_credit: Decimal = _ZERO

    @property
    def verified_paid(self) -> Decimal:
        return sum((p.allocated_amount for p in self.payments if p.verification_status == "verified"), _ZERO)

    @property
    def pending_payment(self) -> Decimal:
        return sum((p.allocated_amount for p in self.payments if p.verification_status == "pending_review"), _ZERO)

    @property
    def existing_settled(self) -> Decimal:
        return sum((row.amount for row in self.settlements), self.applied_credit)

    @property
    def balance_before(self) -> Decimal:
        return self.amount_due - self.verified_paid - self.existing_settled

    @property
    def balance_after(self) -> Decimal:
        return self.balance_before - self.proposed_settlement


@dataclass(frozen=True, slots=True)
class RentBackfillIssue:
    code: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class RentBackfillCycle:
    period: RentPeriod
    currency: str | None = None
    amount_due: Decimal = _ZERO
    payers: tuple[RentBackfillPayer, ...] = ()
    issued: RentChargeRecord | None = None
    draft: RentChargeDraft | None = None
    issue: RentBackfillIssue | None = None


@dataclass(frozen=True, slots=True)
class RentBackfillTotals:
    currency: str
    charges: Decimal
    verified_paid: Decimal
    pending_payment: Decimal
    existing_settled: Decimal
    proposed_settlement: Decimal
    outstanding: Decimal
    credit: Decimal
    unassigned: Decimal
    new_cash_received: Decimal = _ZERO


@dataclass(frozen=True, slots=True)
class RentBackfillPreview:
    lease_uuid: str
    window_start: date
    window_end: date
    policy_versions: tuple[str, ...]
    terms: tuple[LeaseRentTermRecord, ...]
    cycles: tuple[RentBackfillCycle, ...]
    totals: tuple[RentBackfillTotals, ...]
    coverage_updates: tuple[LeaseRentTermRecord, ...]
    fingerprint: str


@dataclass(frozen=True, slots=True)
class RentBackfillResult:
    lease_uuid: str
    charge_uuids: tuple[str, ...]
    settlement_uuids: tuple[str, ...]
    replayed: bool = False


def _totals(cycles: tuple[RentBackfillCycle, ...]) -> tuple[RentBackfillTotals, ...]:
    by_currency: dict[str, list[RentBackfillCycle]] = defaultdict(list)
    for cycle in cycles:
        if cycle.currency is not None:
            by_currency[cycle.currency].append(cycle)
    totals = []
    for currency, group in sorted(by_currency.items()):
        payers = [payer for cycle in group for payer in cycle.payers]
        charges = sum((cycle.amount_due for cycle in group), _ZERO)
        totals.append(RentBackfillTotals(
            currency=currency,
            charges=charges,
            verified_paid=sum((payer.verified_paid for payer in payers), _ZERO),
            pending_payment=sum((payer.pending_payment for payer in payers), _ZERO),
            existing_settled=sum((payer.existing_settled for payer in payers), _ZERO),
            proposed_settlement=sum((payer.proposed_settlement for payer in payers), _ZERO),
            outstanding=sum((max(payer.balance_after, _ZERO) for payer in payers), _ZERO),
            credit=sum((max(-payer.balance_after, _ZERO) for payer in payers), _ZERO),
            unassigned=charges - sum((payer.amount_due for payer in payers), _ZERO),
        ))
    return tuple(totals)


def _select_settlements(
    cycles: tuple[RentBackfillCycle, ...],
    through: date | None,
    selected: Collection[RentBackfillTarget],
) -> tuple[RentBackfillCycle, ...]:
    if through is not None and selected:
        raise EngineValidationError("Choose either settlement through a cycle or individual payer targets")
    if through is not None and not any(cycle.period.period_start == through for cycle in cycles):
        raise EngineValidationError("Settlement limit must be the exact start of a cycle in the preview")
    remaining = set(selected)
    rows = []
    for cycle in cycles:
        start = cycle.period.period_start
        payers = []
        for payer in cycle.payers:
            target = RentBackfillTarget(start, payer.payer_uuid)
            if cycle.issue is None and (target in remaining or (through is not None and start <= through)):
                remaining.discard(target)
                payer = replace(payer, proposed_settlement=max(payer.balance_before, _ZERO))
            payers.append(payer)
        rows.append(replace(cycle, payers=tuple(payers)))
    if remaining:
        raise EngineValidationError("Selected payer targets must exist in the preview and have complete data")
    return tuple(rows)


def _draft_cycle(
    lease: LeaseRecord,
    period: RentPeriod,
    historical_terms: Sequence[LeaseRentTermRecord],
    payers: Sequence[LeasePayerRecord],
    owners: Sequence[UnitOwnerRecord],
    config: EffectiveConfig,
    approved_collector_uuid: str | None,
) -> RentBackfillCycle:
    try:
        charge, = calculate_rent_charges(
            lease, historical_terms, rental_settings=config.rental_settings,
            window_start=period.coverage_from, window_end=period.coverage_to,
        )
    except EngineValidationError as exc:
        return RentBackfillCycle(period, issue=RentBackfillIssue("invalid_historical_terms", str(exc)))
    row = RentBackfillCycle(period, charge.currency, charge.amount_due)
    if not charge.amount_due:
        return row
    try:
        draft = draft_rent_charge(lease, charge, payers, owners, config, approved_collector_uuid)
        shares = tuple(
            RentBackfillPayer(draft.resolve_payer(share.payer).public_uuid, share.amount_responsible)
            for share in draft.allocations.payers
        )
    except EngineValidationError as exc:
        return replace(row, issue=RentBackfillIssue("invalid_historical_parties", str(exc)))
    return replace(row, payers=shares, draft=draft)


class RentBackfillService:
    def __init__(self, rent_repo: _BackfillRepository, building_repo: BuildingRepositoryPort) -> None:
        self._rent = rent_repo
        self._buildings = building_repo

    def preview(
        self,
        organization_id: int,
        lease_uuid: str,
        *,
        config: EffectiveConfig,
        window_end: date,
        window_start: date | None = None,
        settled_through_period: date | None = None,
        selected_payers: Collection[RentBackfillTarget] = (),
        now: datetime | None = None,
        approved_collector_uuid: str | None = None,
    ) -> RentBackfillPreview:
        """Preview an authorized lease over a half-open window, selecting whole intersecting cycles.

        A settlement limit is inclusive and identifies a canonical cycle start.
        With no selections, all net balances stay open. Contract validity, unlike
        automatic generation coverage, still limits historical calculations.
        """
        now = now if now is not None else datetime.now(timezone.utc)
        if now.utcoffset() is None:
            raise ValueError("Rent backfill requires a timezone-aware clock")
        lease = self._buildings.get_lease_by_uuid(lease_uuid, organization_id=organization_id)
        if lease is None or lease.id is None:
            raise RentBillingNotFoundError("Lease was not found")
        if lease.is_owner_occupied:
            raise EngineValidationError("An owner-occupied lease cannot be backfilled")
        start = max(lease.start_date, window_start or lease.start_date)
        if start >= window_end:
            raise EngineValidationError("Rent backfill window must be non-empty on or after the lease start")
        building = rent_property(self._buildings, lease, config)
        today = property_local_date(now, resolve_property_time_zone({"time_zone": building.time_zone}))
        terms = self._rent.list_rent_terms(organization_id, lease_id=lease.id)
        config = rent_cycle_config(config, terms)
        historical_terms = [replace(term, coverage_from=None, coverage_to=None) for term in terms]
        payers = self._buildings.list_lease_payers(lease.id, organization_id=organization_id, active_only=False)
        owners = self._buildings.list_unit_owners_for_apartment(
            lease.apartment_id, organization_id=organization_id, active_only=False,
        )
        settings = config.rental_settings
        periods = tuple(rent_periods(lease, cycle=settings["cycle"], window_start=start, window_end=window_end))
        issued = self._rent.list_rent_charges(
            organization_id, lease_id=lease.id,
            period_start=min(start, periods[0].coverage_from) if periods else start,
            period_end=max(window_end, periods[-1].coverage_to) if periods else window_end,
        )
        rows = self._issued_cycles(issued, {payer.id: payer.public_uuid for payer in payers}, organization_id)
        for period in periods:
            existing = rows.get(period.period_start)
            if existing is not None:
                if existing.period != period:
                    rows[period.period_start] = replace(existing, issue=RentBackfillIssue("issued_coverage_differs"))
                continue
            if any(
                (charge.coverage_from or charge.period_start) < period.coverage_to
                and (charge.coverage_to or charge.period_end) > period.coverage_from
                for charge in issued
            ):
                row = RentBackfillCycle(period, issue=RentBackfillIssue("overlapping_issued_charge"))
            elif rent_issue_date(period, settings) > today:
                row = RentBackfillCycle(period, issue=RentBackfillIssue("not_yet_issuable"))
            else:
                row = _draft_cycle(lease, period, historical_terms, payers, owners, config,
                                   approved_collector_uuid)
            rows[period.period_start] = row

        cycles = _select_settlements(tuple(rows[key] for key in sorted(rows)), settled_through_period, selected_payers)
        relevant = tuple(
            term for term in terms
            if any(term.valid_from < row.period.coverage_to
                   and (term.valid_to or date.max) > row.period.coverage_from for row in cycles)
        )
        coverage_periods = () if any(row.issue for row in cycles) else tuple(row.period for row in cycles)
        updates = confirmed_backfill_coverage(relevant, coverage_periods, lease, settings, today)
        versions = tuple(policy.policy_version for policy in config.applied_rental_policies)
        fingerprint = _digest(
            "rent-backfill-v1", organization_id, lease.public_uuid, start, window_end,
            building.public_uuid, building.country_code, building.subdivision, building.locality,
            building.time_zone, building.policy_version, versions, settings, approved_collector_uuid,
            _selection(settled_through_period, selected_payers), relevant, cycles, updates,
        )
        return RentBackfillPreview(
            lease.public_uuid, start, window_end, versions, relevant, cycles, _totals(cycles), updates, fingerprint,
        )

    def commit(
        self, organization_id: int, lease_uuid: str, *, config: EffectiveConfig,
        window_end: date, preview_fingerprint: str, idempotency_key: str,
        window_start: date | None = None, settled_through_period: date | None = None,
        selected_payers: Collection[RentBackfillTarget] = (), now: datetime | None = None,
        approved_collector_uuid: str | None = None, actor_user_id: int | None = None,
    ) -> RentBackfillResult:
        """Confirm an authorized request. The caller owns the outer transaction."""
        now = now or datetime.now(timezone.utc)
        if now.utcoffset() is None:
            raise ValueError("Rent backfill requires a timezone-aware clock")
        now = now.astimezone(timezone.utc)
        if not idempotency_key or not idempotency_key.strip():
            raise EngineValidationError("A backfill idempotency key is required")
        key_hash = _digest(idempotency_key)
        request_hash = _digest(
            preview_fingerprint, window_start, window_end, _selection(settled_through_period, selected_payers),
            approved_collector_uuid, actor_user_id,
        )
        with self._rent.generation_transaction(organization_id, lease_uuid) as found:
            if not found:
                raise RentBillingNotFoundError("Lease was not found")
            prior = self._rent.get_backfill_commit(organization_id, lease_uuid, key_hash)
            if prior is not None:
                if prior["request_hash"] != request_hash:
                    raise LeaseConflictError("Backfill key already used for a different request")
                return RentBackfillResult(
                    lease_uuid, tuple(prior["charge_uuids"]), tuple(prior["settlement_uuids"]), replayed=True,
                )
            try:
                plan = self.preview(
                    organization_id, lease_uuid, config=config, window_start=window_start, window_end=window_end,
                    settled_through_period=settled_through_period, selected_payers=selected_payers,
                    now=now, approved_collector_uuid=approved_collector_uuid,
                )
            except EngineValidationError as exc:
                raise LeaseConflictError("Rent backfill preview is stale") from exc
            if plan.fingerprint != preview_fingerprint:
                raise LeaseConflictError("Rent backfill preview is stale")
            if not plan.cycles or any(row.issue for row in plan.cycles):
                raise EngineValidationError("Rent backfill needs complete, issuable cycles")

            result = self._apply(organization_id, plan, config, now, actor_user_id)
            self._rent.append_generation_audit(IamAuditLogRecord(
                organization_id=organization_id, actor_user_id=actor_user_id, created_at=now,
                action="rent_backfill.committed", entity_type="lease", entity_uuid=lease_uuid,
                new_value_json={
                    "key_hash": key_hash, "request_hash": request_hash, "fingerprint": plan.fingerprint,
                    "window_start": plan.window_start.isoformat(), "window_end": window_end.isoformat(),
                    "policy_versions": list(plan.policy_versions),
                    "charge_uuids": list(result.charge_uuids), "settlement_uuids": list(result.settlement_uuids),
                    "historical_settlement": {row.currency: str(row.proposed_settlement) for row in plan.totals},
                    "coverage": [
                        {"term_uuid": term.public_uuid, "from": term.coverage_from.isoformat(),
                         "to": term.coverage_to.isoformat() if term.coverage_to else None}
                        for term in plan.coverage_updates
                    ],
                },
            ))
            return result

    def _apply(
        self, organization_id: int, plan: RentBackfillPreview, config: EffectiveConfig,
        now: datetime, actor_user_id: int | None,
    ) -> RentBackfillResult:
        lease = self._buildings.get_lease_by_uuid(plan.lease_uuid, organization_id=organization_id)
        if lease is None or lease.id is None:
            raise RentBillingNotFoundError("Lease was not found")
        building = rent_property(self._buildings, lease, config)
        config = rent_cycle_config(config, plan.terms)
        billing = RentBillingService(self._rent, self._buildings)
        for term in plan.coverage_updates:
            self._rent.revise_rent_term(term)
        created, settled, targets = [], [], {}
        for cycle in plan.cycles:
            charge = cycle.issued
            if cycle.draft:
                charge = billing.issue_draft(
                    lease, building, config, cycle.draft, now, actor_user_id, source="backfill",
                )
                created.append(charge.public_uuid)
            if charge is None:  # Zero-rent cycles have no ledger entries.
                continue
            if charge.id is None:
                raise LeaseConflictError("Missing persisted rent charge")
            for payer in cycle.payers:
                if payer.proposed_settlement > 0:
                    targets[charge.id, payer.payer_uuid] = (charge, payer)

        if targets:
            payers = self._buildings.list_lease_payers(lease.id, organization_id=organization_id, active_only=False)
            uuids = {payer.id: payer.public_uuid for payer in payers}
            ids = sorted({charge_id for charge_id, _ in targets})
            for share in self._rent.list_charge_payers_by_charge_ids(ids, organization_id=organization_id):
                target = targets.pop((share.rent_charge_id, uuids[share.payer_id]), None)
                if target is None:
                    continue
                charge, payer = target
                settlement = self._rent.create_settlement(RentSettlementRecord(
                    organization_id=organization_id, rent_charge_payer_id=share.id,
                    settlement_type="historical", amount=payer.proposed_settlement, target_uuid=charge.public_uuid,
                    source="backfill", reason="rent.historical_settlement", effective_at=now, actor_user_id=actor_user_id,
                    snapshot={"charge_payer_uuid": share.public_uuid, "currency": charge.currency,
                              "verified_paid": str(payer.verified_paid), "existing_settled": str(payer.existing_settled),
                              "fingerprint": plan.fingerprint},
                ))
                settled.append(settlement.public_uuid)
            if targets:
                raise LeaseConflictError("Rent backfill payer allocation changed")
        return RentBackfillResult(plan.lease_uuid, tuple(created), tuple(settled))

    def _issued_cycles(
        self, issued: list[RentChargeRecord], payer_uuids: dict[int | None, str], organization_id: int,
    ) -> dict[date, RentBackfillCycle]:
        charge_ids = [charge.id for charge in issued if charge.id is not None]
        payments: dict[int, list[RentBackfillPayment]] = defaultdict(list)
        for payment, allocation in self._rent.list_payments_by_charge_ids(charge_ids, organization_id=organization_id):
            payments[allocation.rent_charge_payer_id].append(RentBackfillPayment(
                payment.public_uuid, allocation.public_uuid, payment.payment_date,
                payment.verification_status, allocation.allocated_amount,
            ))
        settlements: dict[int, list[RentSettlementRecord]] = defaultdict(list)
        for settlement in self._rent.list_settlements_by_charge_ids(charge_ids, organization_id=organization_id):
            settlements[settlement.rent_charge_payer_id].append(settlement)
        applied_credit = self._rent.list_applied_rent_credit(charge_ids, organization_id=organization_id)
        shares: dict[int, list[RentBackfillPayer]] = defaultdict(list)
        for share in self._rent.list_charge_payers_by_charge_ids(charge_ids, organization_id=organization_id):
            shares[share.rent_charge_id].append(RentBackfillPayer(
                payer_uuids[share.payer_id], share.amount_responsible, share.public_uuid,
                tuple(payments.get(share.id, ())), tuple(settlements.get(share.id, ())),
                applied_credit=applied_credit.get(share.id, _ZERO),
            ))

        rows = {}
        for charge in issued:
            period = RentPeriod(
                charge.period_start, charge.period_end,
                charge.coverage_from or charge.period_start, charge.coverage_to or charge.period_end,
            )
            payers = tuple(shares.get(charge.id, ()))
            issue = None
            if (len({payer.payer_uuid for payer in payers}) != len(payers)
                    or sum((payer.amount_due for payer in payers), _ZERO) != charge.amount_due):
                issue = RentBackfillIssue("incomplete_issued_payer_allocations")
            rows[charge.period_start] = RentBackfillCycle(
                period, charge.currency, charge.amount_due, payers, issued=charge, issue=issue,
            )
        return rows
