"""Plan and issue canonical rent charges for one authorized lease at a time."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Protocol

from app.countries.registry import EffectiveConfig
from app.domain.building import (
    BuildingRecord, IssuedRentSplit, IssuedRentSplitMember, LeasePayerRecord, LeaseRecord, UnitOwnerRecord,
)
from app.domain.iam import IamAuditLogRecord
from app.domain.ledger import CreditEntryRecord, CreditSourceRecord, ReceivableTargetRef
from app.domain.rent import LeaseRentTermRecord, RentChargeBeneficiaryRecord, RentChargePayerRecord, RentChargeRecord
from app.engines._billing_rules import property_local_date, resolve_property_time_zone
from app.engines._common import EngineValidationError, quantize_money
from app.engines.rent_billing_engine import (
    RentChargeAllocations, RentChargeCalculation, RentPeriod,
    allocate_rent_charge, calculate_rent_charges, contractual_rent_payer, rent_issue_date, rent_periods,
)
from app.repositories.interfaces import BuildingRepositoryPort, FinanceLedgerRepositoryPort, LedgerRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort

_DAY = timedelta(days=1)


class RentIssuanceRepository(RentRepositoryPort, Protocol):
    def generation_transaction(self, organization_id: int, lease_uuid: str) -> AbstractContextManager[bool]: ...

    def append_generation_audit(self, record: IamAuditLogRecord) -> None: ...


class RentBillingNotFoundError(LookupError):
    """The lease or its property is outside the requested organization."""


@dataclass(frozen=True, slots=True)
class RentChargeDraft:
    calculation: RentChargeCalculation
    allocations: RentChargeAllocations
    fallback_payer: LeasePayerRecord | None = None

    def resolve_payer(self, payer: LeasePayerRecord | None) -> LeasePayerRecord:
        resolved = payer or self.fallback_payer
        if resolved is None or resolved.id is None:
            raise EngineValidationError("Rent requires a persisted lease payer")
        return resolved


@dataclass(frozen=True, slots=True)
class SkippedRentCycle:
    period_start: date
    reason: str


@dataclass(frozen=True, slots=True)
class RentBillingResult:
    drafts: tuple[RentChargeDraft, ...] = ()
    created: tuple[RentChargeRecord, ...] = ()
    skipped: tuple[SkippedRentCycle, ...] = ()


def _confirmed_coverage(terms: Sequence[LeaseRentTermRecord]) -> list[tuple[date, date]]:
    """A term's explicit coverage start authorizes automatic recording."""
    intervals: list[tuple[date, date]] = []
    for term in sorted(terms, key=lambda row: row.valid_from):
        if term.coverage_from is None:
            continue
        start = max(term.valid_from, term.coverage_from)
        end = min(term.valid_to or date.max, term.coverage_to or date.max)
        if start >= end:
            continue
        if intervals and intervals[-1][1] == start:
            start = intervals.pop()[0]
        intervals.append((start, end))
    return intervals


def issued_rent_rules(
    charge: RentChargeRecord, payers: Sequence[LeasePayerRecord],
) -> tuple[IssuedRentSplit, ...]:
    """Recover the rule inputs frozen on an issued charge for a linked correction."""
    payer_ids = {payer.public_uuid: payer.id for payer in payers if payer.id is not None}
    rules = []
    for row in charge.calculation_snapshot.get("rent_split_rules", ()):
        remainder_uuid = row["remainder_payer_uuid"]
        rules.append(IssuedRentSplit(
            split_type=row["split_type"],
            valid_from=date.fromisoformat(row["valid_from"]),
            valid_to=date.fromisoformat(row["valid_to"]) if row["valid_to"] else None,
            members=tuple(IssuedRentSplitMember(payer_ids[m["payer_uuid"]], Decimal(m["split_value"]))
                          for m in row["members"]),
            remainder_payer_id=payer_ids[remainder_uuid] if remainder_uuid else None,
        ))
    return tuple(rules)


def _coverage_snapshot(coverage: Sequence[tuple[date, date]]) -> list[list[str]]:
    return [[start.isoformat(), end.isoformat()] for start, end in coverage]


def confirmed_backfill_coverage(
    terms: Sequence[LeaseRentTermRecord], periods: Sequence[RentPeriod],
    lease: LeaseRecord, settings: Mapping, today: date,
) -> tuple[LeaseRentTermRecord, ...]:
    """Continue automatically only after review through the last issuable cycle."""
    if not periods:
        return ()
    start, stop = periods[0].coverage_from, periods[-1].coverage_to
    if stop < date.max:
        following = next(rent_periods(
            lease, cycle=settings["cycle"], window_start=stop, window_end=stop + timedelta(days=1),
        ), None)
        if following and rent_issue_date(following, settings) > today:
            stop = date.max
    updates = []
    for term in terms:
        low = max(start, term.valid_from)
        high = min(term.valid_to or date.max, stop)
        if term.coverage_from is not None:
            previous_end = term.coverage_to or date.max
            # One term holds one automatic interval. Issued charges retain older,
            # disjoint coverage without authorizing the gap between intervals.
            if high < term.coverage_from:
                continue
            if previous_end >= low:
                low = min(low, term.coverage_from)
                high = max(high, previous_end)
        updated = replace(term, coverage_from=low, coverage_to=None if high == date.max else high)
        if updated != term:
            updates.append(updated)
    return tuple(updates)


def rent_cycle_config(config: EffectiveConfig, terms: Sequence[LeaseRentTermRecord]) -> EffectiveConfig:
    cycles = [term.snapshot["cycle"] for term in terms if "cycle" in term.snapshot]
    if not cycles:
        return config
    cycle = cycles[0]
    if any(other != cycle for other in cycles[1:]):
        raise EngineValidationError("Rent terms disagree on the lease billing cycle")
    return replace(config, rental_settings={**config.rental_settings, "cycle": cycle})


def rent_property(
    buildings: BuildingRepositoryPort, lease: LeaseRecord, config: EffectiveConfig,
) -> BuildingRecord:
    organization_id = lease.organization_id
    apartment = buildings.get_apartment_by_id(lease.apartment_id, organization_id=organization_id)
    building = apartment and buildings.get_building_by_id(apartment.building_id, organization_id=organization_id)
    if building is None:
        raise RentBillingNotFoundError("Lease property was not found")
    if config.country_code != building.country_code or not config.applied_rental_policies:
        raise EngineValidationError("A resolved rental policy for the property's jurisdiction is required")
    return building


def draft_rent_charge(
    lease: LeaseRecord, charge: RentChargeCalculation, payers: Sequence[LeasePayerRecord],
    owners: Sequence[UnitOwnerRecord], config: EffectiveConfig, approved_collector_uuid: str | None,
) -> RentChargeDraft:
    allocations = allocate_rent_charge(
        lease, charge, payers, owners, rental_settings=config.rental_settings,
        approved_collector_uuid=approved_collector_uuid,
    )
    fallback = None
    if any(row.payer is None for row in allocations.payers):
        fallback = contractual_rent_payer(lease, payers, charge.coverage_from, charge.coverage_to)
    return RentChargeDraft(charge, allocations, fallback)


class RentBillingService:
    def __init__(
        self, rent_repo: RentIssuanceRepository, building_repo: BuildingRepositoryPort, *,
        finance_repo: FinanceLedgerRepositoryPort | None = None, ledger_repo: LedgerRepositoryPort | None = None,
    ) -> None:
        self._rent, self._buildings, self._finance, self._ledger = rent_repo, building_repo, finance_repo, ledger_repo

    def generate_missing(
        self, organization_id: int, lease_uuid: str, *, config: EffectiveConfig,
        now: datetime | None = None, dry_run: bool = False,
        window_start: date | None = None, window_end: date | None = None,
        actor_user_id: int | None = None, approved_collector_uuid: str | None = None,
    ) -> RentBillingResult:
        """Select the same eligible cycles for preview and issue within the caller's transaction."""
        now = now if now is not None else datetime.now(timezone.utc)
        if now.utcoffset() is None:
            raise ValueError("Rent billing requires a timezone-aware clock")
        now = now.astimezone(timezone.utc)
        if window_start is not None and window_end is not None and window_end <= window_start:
            raise ValueError("Rent billing window must be non-empty")

        finance_tx = self._finance.finance_transaction(organization_id) if (not dry_run and self._finance is not None) else nullcontext()
        transaction = nullcontext(True) if dry_run else self._rent.generation_transaction(organization_id, lease_uuid)
        with finance_tx:
            with transaction as found:
                lease = self._buildings.get_lease_by_uuid(lease_uuid, organization_id=organization_id) if found else None
                if lease is None or lease.id is None:
                    raise RentBillingNotFoundError("Lease was not found")
                if lease.is_owner_occupied:
                    return RentBillingResult()

                building = rent_property(self._buildings, lease, config)
                today = property_local_date(now, resolve_property_time_zone({"time_zone": building.time_zone}))

                terms = self._rent.list_rent_terms(organization_id, lease_id=lease.id)
                config = rent_cycle_config(config, terms)
                existing = self._rent.list_rent_charges(organization_id, lease_id=lease.id)
                calculated, skipped = self._calculate_missing(
                    lease, terms, existing, config.rental_settings, today, window_start, window_end,
                )
                if not calculated:
                    return RentBillingResult(skipped=skipped)

                payers = self._buildings.list_lease_payers(lease.id, organization_id=organization_id, active_only=False)
                owners = self._buildings.list_unit_owners_for_apartment(
                    lease.apartment_id, organization_id=organization_id, active_only=False,
                )
                drafts = tuple(
                    draft_rent_charge(lease, charge, payers, owners, config, approved_collector_uuid)
                    for charge in calculated
                )
                created = () if dry_run else tuple(
                    self.issue_draft(lease, building, config, draft, now, actor_user_id) for draft in drafts
                )
                if not dry_run and created and self._finance is not None:
                    self._apply_fifo_rent_credits(
                        lease=lease, building=building, effective_date=today,
                        now=now, actor_user_id=actor_user_id,
                    )
                return RentBillingResult(drafts, created, skipped)

    @staticmethod
    def _calculate_missing(
        lease: LeaseRecord,
        terms: Sequence[LeaseRentTermRecord],
        existing: Sequence[RentChargeRecord],
        settings: Mapping[str, Any],
        today: date,
        window_start: date | None,
        window_end: date | None,
    ) -> tuple[list[RentChargeCalculation], tuple[SkippedRentCycle, ...]]:
        issue_rule = settings["issue"]
        offset = timedelta(days=issue_rule["offset_days"])
        start = window_start or lease.start_date
        # A negative offset can make a future cycle eligible before its coverage begins.
        horizon = today - min(offset, timedelta(0)) + _DAY
        end = min(window_end or horizon, horizon)
        if start >= end:
            return [], ()

        confirmed = _confirmed_coverage(terms)
        existing_by_start = {row.period_start: row for row in existing}
        charges, skipped = [], []
        for period in rent_periods(lease, cycle=settings["cycle"], window_start=start, window_end=end):
            if rent_issue_date(period, settings) > today:
                continue
            issued = existing_by_start.get(period.period_start)
            if issued is not None:
                if issued.period_end != period.period_end:
                    raise EngineValidationError("Rent cycle end differs from the issued charge")
                skipped.append(SkippedRentCycle(period.period_start, "already_issued"))
                continue
            if not any(low <= period.coverage_from and period.coverage_to <= high for low, high in confirmed):
                skipped.append(SkippedRentCycle(period.period_start, "unconfirmed_coverage"))
                continue
            charge, = calculate_rent_charges(
                lease, terms, rental_settings=settings,
                window_start=period.coverage_from, window_end=period.coverage_to,
            )
            if not charge.amount_due:
                skipped.append(SkippedRentCycle(period.period_start, "zero_rent"))
                continue
            if any(
                (record.coverage_from or record.period_start) < period.coverage_to
                and (record.coverage_to or record.period_end) > period.coverage_from
                for record in existing
            ):
                raise EngineValidationError("Rent cycle overlaps an issued charge with a different cycle start")
            charges.append(charge)
        return charges, tuple(skipped)

    def issue_draft(
        self,
        lease: LeaseRecord,
        building: BuildingRecord,
        config: EffectiveConfig,
        draft: RentChargeDraft,
        now: datetime,
        actor_user_id: int | None,
        *,
        source: str = "generated",
    ) -> RentChargeRecord:
        """Persist a freshly calculated draft inside the caller's locked lease transaction."""
        calculation = draft.calculation
        organization_id = lease.organization_id
        policies = config.applied_rental_policies
        settings = config.rental_settings
        snapshot = {
            "lease_uuid": lease.public_uuid,
            "building_uuid": building.public_uuid,
            "country_code": building.country_code,
            "subdivision": building.subdivision,
            "locality": building.locality,
            "time_zone": building.time_zone,
            "policy_version": policies[-1].policy_version,
            "policy_versions": [row.policy_version for row in policies],
            "policy_sources": list(dict.fromkeys(source for row in policies for source in row.sources)),
            "cycle": dict(settings["cycle"]),
            "issue": dict(settings["issue"]),
            "short_month": settings["due"]["short_month"],
            "issue_date": calculation.issue_date.isoformat(),
            "billing_day": calculation.billing_day,
            "proration_strategy": calculation.proration_strategy,
            "grace_days": calculation.grace_days,
            "overdue_from": calculation.overdue_from.isoformat(),
            "collector_uuid": draft.allocations.collector_uuid,
            "terms": [
                {"uuid": row.term_uuid, "amount": str(row.cycle_amount),
                 "from": row.start.isoformat(), "to": row.end.isoformat()}
                for row in calculation.segments
            ],
        }
        if "calendar" in settings:
            calendar = settings["calendar"]
            snapshot["calendar"] = {
                "adjustment": calendar["adjustment"],
                "working_weekdays": list(calendar["working_weekdays"]),
                "holidays": [day.isoformat() for day in calendar["holidays"]],
            }
        charge = self._rent.create_rent_charge(RentChargeRecord(
            organization_id=organization_id, lease_id=lease.id,
            rent_term_id=calculation.segments[0].term_id,
            period_start=calculation.period_start, period_end=calculation.period_end,
            coverage_from=calculation.coverage_from, coverage_to=calculation.coverage_to,
            contractual_amount=calculation.contractual_amount, amount_due=calculation.amount_due,
            currency=calculation.currency, issued_at=now, due_date=calculation.due_date, created_at=now,
            calculation_snapshot=snapshot, source=source,
        ))
        self._persist_allocations(charge, draft)
        self._rent.append_generation_audit(IamAuditLogRecord(
            organization_id=organization_id, actor_user_id=actor_user_id,
            action="rent_charge.generated", entity_type="rent_charge", entity_uuid=charge.public_uuid,
            new_value_json={
                "lease_uuid": lease.public_uuid, "period_start": charge.period_start.isoformat(),
                "amount_due": str(calculation.amount_due), "currency": charge.currency,
                "policy_version": snapshot["policy_version"],
            },
            created_at=now,
        ))
        return charge

    def _persist_allocations(self, charge: RentChargeRecord, draft: RentChargeDraft) -> None:
        for allocation in draft.allocations.payers:
            payer = draft.resolve_payer(allocation.payer)
            self._rent.create_charge_payer(RentChargePayerRecord(
                organization_id=charge.organization_id, rent_charge_id=charge.id, payer_id=payer.id,
                amount_responsible=allocation.amount_responsible, due_date=allocation.due_date,
                grace_days=allocation.grace_days, valid_from=allocation.coverage[0][0],
                valid_to=allocation.coverage[-1][1],
                allocation_type=allocation.allocation_type,
                allocation_value=allocation.allocation_value,
                allocation_snapshot={
                    "payer_uuid": payer.public_uuid, "coverage": _coverage_snapshot(allocation.coverage),
                    "contractual_tenant": allocation.payer is None,
                    "overdue_from": allocation.overdue_from.isoformat(),
                },
            ))
        for allocation in draft.allocations.beneficiaries:
            owner = allocation.owner
            if owner.id is None:
                raise EngineValidationError("Rent requires a persisted beneficiary")
            self._rent.create_charge_beneficiary(RentChargeBeneficiaryRecord(
                organization_id=charge.organization_id, rent_charge_id=charge.id, beneficiary_id=owner.id,
                amount_expected=allocation.amount_expected, ownership_right=owner.ownership_type,
                share_percentage=allocation.share_percentage,
                beneficiary_snapshot={
                    "owner_uuid": owner.public_uuid, "coverage": _coverage_snapshot(allocation.coverage),
                    "collector_uuid": draft.allocations.collector_uuid,
                },
            ))

    def _is_eligible_rent_credit(
        self, *, org_id: int, building_id: int, apartment_id: int, lease_id: int, src: CreditSourceRecord
    ) -> bool:
        assert self._finance is not None
        rel = src.relationship
        if (
            src.id is None or src.is_restricted or src.reverses_source_id is not None
            or rel.organization_id != org_id or rel.building_id != building_id or rel.apartment_id != apartment_id
            or rel.silo != "ownership" or rel.beneficiary_type != "unit_owner"
            or rel.payer_responsibility != "tenant" or rel.lease_id != lease_id
            or rel.lease_payer_id is None or rel.unit_owner_id is not None
            or src.source_type in {"third_party_expense", "advance_settlement"}
            or src.expense_bill_id is not None or src.advance_settlement_id is not None
        ):
            return False
        if src.payment_id is not None:
            pmt = (
                self._ledger.get_payment_by_id(src.payment_id, organization_id=org_id)
                if self._ledger is not None
                else next((
                    p for p in self._finance.list_payments_for_relationship(
                        organization_id=org_id, relationship=rel, verification_status="verified"
                    ) if p.id == src.payment_id
                ), None)
            )
            if pmt is None or pmt.id is None or pmt.verification_status != "verified":
                return False
            if pmt.payment_domain == "combined" and self._ledger is not None:
                allocs = self._ledger.list_allocations_for_payment(pmt.id, organization_id=org_id)
                return any(a.payment_domain == "rent" for a in allocs) and not any(
                    a.payment_domain == "private_bill" for a in allocs
                )
            return pmt.payment_domain in {"rent", "combined"}
        return True

    def _apply_fifo_rent_credits(
        self, *, lease: LeaseRecord, building: BuildingRecord,
        effective_date: date, now: datetime, actor_user_id: int | None,
    ) -> None:
        assert self._finance is not None and lease.id is not None and building.id is not None
        org_id = lease.organization_id
        eligible = [
            s for s in self._finance.list_credit_sources(organization_id=org_id, include_restricted=False)
            if self._is_eligible_rent_credit(
                org_id=org_id, building_id=building.id, apartment_id=lease.apartment_id, lease_id=lease.id, src=s
            )
        ]
        if not eligible:
            return
        by_key: dict[tuple[int, int, str], list[CreditSourceRecord]] = {}
        for s in sorted(eligible, key=lambda r: (r.effective_date, r.id or 0)):
            assert s.relationship.lease_payer_id is not None
            by_key.setdefault((s.relationship.lease_payer_id, s.relationship.beneficiary_id, s.currency), []).append(s)

        charges = sorted(
            self._rent.list_rent_charges(org_id, lease_id=lease.id),
            key=lambda c: (c.period_start, c.due_date or date.max, c.id or 0),
        )
        charge_ids = [c.id for c in charges if c.id is not None]
        if not charge_ids:
            return
        base_open = self._rent.list_open_payer_balances(charge_ids, organization_id=org_id)
        cash_by_rcp: dict[int, Decimal] = {}
        for pmt, alloc in self._rent.list_payments_by_charge_ids(charge_ids, organization_id=org_id):
            if pmt.verification_status == "verified" and alloc.payment_domain == "rent" and alloc.rent_charge_payer_id is not None:
                cash_by_rcp[alloc.rent_charge_payer_id] = cash_by_rcp.get(alloc.rent_charge_payer_id, Decimal("0")) + alloc.allocated_amount

        all_org_sources = {
            s.id: s for s in self._finance.list_credit_sources(organization_id=org_id, include_restricted=True)
            if s.id is not None and s.reverses_source_id is None
        }
        total_cred_by_rcp: dict[int, Decimal] = {}
        ben_cred_by_rcp: dict[tuple[int, int], Decimal] = {}
        if all_org_sources:
            entries = self._finance.list_credit_entries(organization_id=org_id, credit_source_ids=tuple(all_org_sources))
            rev_by_entry: dict[int, Decimal] = {}
            for e in entries:
                if e.entry_type == "reversal" and e.reverses_entry_id is not None:
                    rev_by_entry[e.reverses_entry_id] = rev_by_entry.get(e.reverses_entry_id, Decimal("0")) + e.amount
            for e in entries:
                if e.entry_type == "application" and e.target is not None and e.target.target_type == "rent_charge_payer":
                    src_meta = all_org_sources.get(e.credit_source_id)
                    net = e.amount - rev_by_entry.get(e.id or 0, Decimal("0"))
                    if src_meta is not None and net > Decimal("0"):
                        tid = e.target.target_id
                        total_cred_by_rcp[tid] = total_cred_by_rcp.get(tid, Decimal("0")) + net
                        if src_meta.relationship.beneficiary_type == "unit_owner":
                            bk = (tid, src_meta.relationship.beneficiary_id)
                            ben_cred_by_rcp[bk] = ben_cred_by_rcp.get(bk, Decimal("0")) + net

        for charge in charges:
            assert charge.id is not None
            currency = charge.currency
            zero = quantize_money(Decimal("0"), currency=currency)
            charge_bens = sorted(self._rent.list_charge_beneficiaries(charge.id, organization_id=org_id), key=lambda b: b.beneficiary_id)
            if not charge_bens or charge.amount_due <= zero:
                continue
            for rcp in sorted(self._rent.list_charge_payers(charge.id, organization_id=org_id), key=lambda p: p.id or 0):
                if rcp.id is None:
                    continue
                pre_cred = max(
                    zero, quantize_money(base_open.get(rcp.id, zero), currency=currency)
                    - quantize_money(cash_by_rcp.get(rcp.id, zero), currency=currency),
                )
                rcp_open = max(zero, pre_cred - quantize_money(total_cred_by_rcp.get(rcp.id, zero), currency=currency))
                for ben in charge_bens:
                    if rcp_open <= zero:
                        break
                    sources = by_key.get((rcp.payer_id, ben.beneficiary_id, currency))
                    if not sources:
                        continue
                    ben_cap = pre_cred if len(charge_bens) == 1 else quantize_money((pre_cred * ben.amount_expected) / charge.amount_due, currency=currency)
                    max_for_ben = min(rcp_open, max(zero, ben_cap - quantize_money(ben_cred_by_rcp.get((rcp.id, ben.beneficiary_id), zero), currency=currency)))
                    for src in sources:
                        if max_for_ben <= zero or rcp_open <= zero or src.id is None:
                            break
                        locked = self._finance.lock_credit_source(src.id, organization_id=org_id)
                        if locked is None or locked.id is None or not self._is_eligible_rent_credit(
                            org_id=org_id, building_id=building.id, apartment_id=lease.apartment_id, lease_id=lease.id, src=locked
                        ):
                            continue
                        avail = quantize_money(self._finance.get_credit_source_available_balance(locked.id, organization_id=org_id), currency=currency)
                        apply_amt = quantize_money(min(avail, max_for_ben, rcp_open), currency=currency)
                        if apply_amt <= zero:
                            continue
                        prior = self._finance.list_credit_entries(organization_id=org_id, credit_source_id=locked.id)
                        seq = sum(
                            1 for e in prior if e.entry_type == "application" and e.target is not None
                            and e.target.target_type == "rent_charge_payer" and e.target.target_id == rcp.id
                        ) + 1
                        entry = self._finance.create_credit_entry(
                            CreditEntryRecord(
                                organization_id=org_id, credit_source_id=locked.id, entry_type="application",
                                amount=apply_amt, currency=currency, effective_date=effective_date,
                                target=ReceivableTargetRef(
                                    target_type="rent_charge_payer", target_id=rcp.id,
                                    target_uuid=rcp.public_uuid, currency=currency, due_date=rcp.due_date or charge.due_date,
                                ),
                                recorded_by_user_id=actor_user_id,
                                idempotency_key=f"auto_rent:{locked.public_uuid}:{rcp.public_uuid}:{seq}",
                                notes=f"Automatic FIFO rent offset ({charge.period_start.isoformat()})",
                            ),
                            allow_inter_silo=False, allow_restricted=False,
                        )
                        self._rent.append_generation_audit(IamAuditLogRecord(
                            organization_id=org_id, actor_user_id=actor_user_id,
                            action="credit_auto_applied", entity_type="credit_entry", entity_uuid=entry.public_uuid,
                            new_value_json={
                                "credit_source_uuid": locked.public_uuid, "lease_uuid": lease.public_uuid,
                                "rent_charge_uuid": charge.public_uuid, "target_type": "rent_charge_payer",
                                "target_uuid": rcp.public_uuid, "beneficiary_owner_id": ben.beneficiary_id,
                                "amount": str(apply_amt), "currency": currency,
                            },
                            created_at=now,
                        ))
                        rcp_open = quantize_money(rcp_open - apply_amt, currency=currency)
                        max_for_ben = quantize_money(max_for_ben - apply_amt, currency=currency)
                        total_cred_by_rcp[rcp.id] = total_cred_by_rcp.get(rcp.id, zero) + apply_amt
                        ben_cred_by_rcp[(rcp.id, ben.beneficiary_id)] = ben_cred_by_rcp.get((rcp.id, ben.beneficiary_id), zero) + apply_amt
