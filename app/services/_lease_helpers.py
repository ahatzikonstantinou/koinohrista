"""Helper mixin, exceptions, and view dataclasses for LeaseService."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal

from app.countries import CountryPackError, CountryRegistry
from app.domain.rent import LeaseRentTermRecord, RentDifference
from app.domain.building import ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord
from app.engines._billing_rules import property_local_date, resolve_property_time_zone
from app.engines._common import EngineValidationError, quantize_money, to_decimal
from app.engines._split_ledger_payers import matches_charge_category
from app.engines.rent_billing_engine import allocate_rent_charge, calculate_rent_charges, rent_periods
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget
from app.services.rent_billing_service import _contractual_payer
from app.services._property_auth import (
    authorize_silo,
    normalize_uuid_or_404,
    resolve_org_and_user,
)
from app.services._property_helpers import UNSET

_DAY = timedelta(days=1)
_VALID_PAYER_ROLES: frozenset[str] = frozenset({"primary_tenant", "roommate", "guarantor", "third_party"})
_VALID_CHARGE_CATEGORIES: frozenset[str] = frozenset({"all", "rent", "common_charges", "heating", "utilities"})
_VALID_SPLIT_TYPES: frozenset[str] = frozenset({"percentage", "fixed_amount"})


def ensure_distinct_payer_window(proposed: LeasePayerRecord, others: list[LeasePayerRecord]) -> None:
    """Reject duplicate responsibilities while allowing concurrent co-payers."""
    for other in others:
        if not other.is_active and other.valid_to is None:
            continue
        same_person = (
            proposed.user_id == other.user_id if proposed.user_id is not None and other.user_id is not None
            else proposed.payer_name.strip().casefold() == other.payer_name.strip().casefold()
        )
        shared_category = (
            matches_charge_category(proposed.charge_category, other.charge_category)
            or matches_charge_category(other.charge_category, proposed.charge_category)
        )
        overlaps = (
            (proposed.valid_from or date.min) < (other.valid_to or date.max)
            and (other.valid_from or date.min) < (proposed.valid_to or date.max)
        )
        if same_person and shared_category and overlaps:
            raise LeaseConflictError(
                "This payer already has an overlapping responsibility for the charge category.",
                error_key="leases.payer_overlapping",
            )


class LeaseError(Exception):
    """Base application error for leases and lease payers."""

    http_status: int = 400
    error_key: str = "errors.lease_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class LeaseValidationError(LeaseError):
    """Raised when lease or payer inputs violate domain invariants (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.lease_validation_failed"


class LeaseConflictError(LeaseError):
    """Raised on overlapping active leases or invalid state transitions (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.lease_conflict"


@dataclass(frozen=True, slots=True)
class LeasePayerView:
    """LeasePayer projection with parent lease public UUID."""

    payer: LeasePayerRecord
    lease_uuid: str


@dataclass(frozen=True, slots=True)
class LeaseView:
    """Lease projection with apartment/building UUIDs and active payers."""

    lease: LeaseRecord
    apartment_uuid: str
    apartment_name: str
    building_uuid: str
    status: str
    payers: tuple[LeasePayerView, ...] = ()



class _LeaseServiceHelpersMixin:
    def _today(self, building):
        return property_local_date(self._now(), resolve_property_time_zone({"time_zone": building.time_zone}))

    @staticmethod
    def _money(value, currency):
        try:
            amount = to_decimal(value)
            if amount < 0:
                raise LeaseValidationError("Negative amount.")
            return quantize_money(amount, currency=currency)
        except EngineValidationError as exc:
            raise LeaseValidationError(str(exc)) from exc

    @staticmethod
    def _clean_opt(value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None

    @staticmethod
    def _derive_status(lease: LeaseRecord, *, today: date) -> str:
        if not lease.is_active:
            return "terminated"
        if lease.end_date is not None and lease.end_date < today:
            return "expired"
        return "active"

    @staticmethod
    def _dates_overlap(s1: date, e1: date | None, s2: date, e2: date | None) -> bool:
        end1 = e1 or date.max
        end2 = e2 or date.max
        return s1 <= end2 and s2 <= end1

    def _check_active_overlap(
        self,
        *,
        org_id: int,
        apartment_id: int,
        start_date: date,
        end_date: date | None,
        exclude_lease_id: int | None = None,
    ) -> None:
        for other in self._building_repo.list_leases_for_apartment(apartment_id, organization_id=org_id):
            if exclude_lease_id is not None and other.id == exclude_lease_id:
                continue
            if self._dates_overlap(start_date, end_date, other.start_date, other.end_date):
                raise LeaseConflictError("Apartment already has an overlapping lease.")

    def _build_lease_view(
        self,
        lease: LeaseRecord,
        *,
        apartment: ApartmentRecord,
        building: BuildingRecord,
        org_id: int,
    ) -> LeaseView:
        assert lease.id is not None
        today = self._today(building)
        day = max(lease.start_date, min(today, lease.end_date or date.max))
        terms = self._rent.list_rent_terms(org_id, lease_id=lease.id, as_of=day)
        if terms:
            lease = replace(lease, monthly_rent=terms[0].monthly_amount, currency=terms[0].currency)
        payers = self._building_repo.list_lease_payers(lease.id, organization_id=org_id, active_only=False)
        return LeaseView(
            lease=lease,
            apartment_uuid=apartment.public_uuid,
            apartment_name=apartment.name,
            building_uuid=building.public_uuid,
            status=self._derive_status(lease, today=today),
            payers=tuple(LeasePayerView(payer=p, lease_uuid=lease.public_uuid) for p in payers
                         if lease.is_active and (p.is_active or p.valid_to) and p.is_valid_on(day)),
        )

    def _require_lease_target(
        self,
        actor: ActorContext,
        lease_uuid: str,
        *,
        mode: AccessMode,
        ip_address: str | None,
    ) -> tuple[int, int, BuildingRecord, ApartmentRecord, LeaseRecord]:
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        lease = self._building_repo.get_lease_by_uuid(normalize_uuid_or_404(lease_uuid), organization_id=org.id)
        if lease is None or lease.id is None:
            raise SiloAccessDeniedError("Target not found.")
        apt = self._building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org.id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        bld = self._building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")

        silo = DataSilo.TENANCY_SILO if (mode == AccessMode.READ and role in ("tenant", "co_tenant")) else DataSilo.OWNERSHIP_SILO
        authorize_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=role,
            silo=silo,
            target=PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid, lease_uuid=lease.public_uuid),
            mode=mode,
            iam_repo=self._iam_repo,
            policy_engine=self._policy_engine,
            now=self._now(),
            ip_address=ip_address,
        )
        return org.id, user.id, bld, apt, lease

    def _term(self, building, lease, start, *, amount, currency, previous=None,
              coverage_from=UNSET, billing_cycle=None, due_day=None, proration_strategy=None,
              clause_code=UNSET, contract_category="residential"):
        if previous:
            contract_category = previous.snapshot.get("contract_category", contract_category)
        try:
            def resolve(overrides):
                return CountryRegistry.resolve(
                    building.country_code, subdivision=building.subdivision, locality=building.locality,
                    contract_category=contract_category, reference_date=start,
                    lease_overrides={"rental_overrides": overrides},
                )

            config = resolve({})
            defaults = config.rental_settings
            cycle = previous.snapshot.get("cycle", defaults["cycle"]) if previous else defaults["cycle"]
            if billing_cycle is not None:
                if isinstance(billing_cycle, Mapping):
                    cycle = dict(billing_cycle)
                elif billing_cycle != {"month": "monthly", "week": "weekly"}[cycle["unit"]]:
                    raise LeaseValidationError("Provide a permitted billing cycle.")
            day = due_day if due_day is not None else (previous.due_day if previous else defaults["due"]["billing_day"])
            if cycle["unit"] == "week" and day > 7:
                raise LeaseValidationError("A weekly due day must be between 1 and 7.")
            strategy = proration_strategy if proration_strategy is not None else (
                previous.proration_strategy if previous else defaults["proration"]
            )
            requested = {"cycle": cycle, "due": {**defaults["due"], "billing_day": day}, "proration": strategy}
            config = resolve({k: v for k, v in requested.items() if v != defaults[k]})
        except CountryPackError as exc:
            raise LeaseValidationError(str(exc)) from exc

        if previous and cycle != previous.snapshot.get("cycle", defaults["cycle"]):
            raise LeaseConflictError("Changing the schedule requires a new cycle boundary review.")
        if previous and (strategy != previous.proration_strategy or currency != previous.currency):
            period = next(rent_periods(lease, cycle=cycle, window_start=start, window_end=start + _DAY))
            if period.coverage_from != start:
                raise LeaseValidationError("Currency and proration can change only at a cycle boundary.")
        if coverage_from is UNSET:
            if previous and previous.coverage_to and previous.coverage_to <= start:
                coverage_from = None
            elif previous:
                coverage_from = max(start, previous.coverage_from) if previous.coverage_from else None
            else:
                coverage_from = start if start >= self._today(building) else None
        if coverage_from and not start <= coverage_from <= (lease.end_date or date.max):
            raise LeaseValidationError("Coverage must begin within the contract.")
        if clause_code is UNSET:
            clause_code = previous.clause_code if previous else None
        return LeaseRentTermRecord(
            organization_id=lease.organization_id, lease_id=lease.id, valid_from=start,
            coverage_from=coverage_from, currency=currency, monthly_amount=amount,
            billing_cycle={"month": "monthly", "week": "weekly"}[cycle["unit"]],
            due_day=day, proration_strategy=strategy, clause_code=self._clean_opt(clause_code),
            snapshot={"contract_category": contract_category, "cycle": dict(cycle),
                      "policy_version": config.applied_rental_policies[-1].policy_version},
        )

    @staticmethod
    def _close_term(term, stop):
        confirmed = term.coverage_from and term.coverage_from < stop
        return replace(
            term, valid_to=stop, coverage_from=term.coverage_from if confirmed else None,
            coverage_to=min(term.coverage_to or stop, stop) if confirmed else None,
        )

    def _differences(self, lease, terms, charges):
        """Reprice each issued cycle with its frozen schedule, including earlier corrections."""
        org = lease.organization_id
        payers = self._building_repo.list_lease_payers(lease.id, organization_id=org, active_only=False)
        owners = self._building_repo.list_unit_owners_for_apartment(
            lease.apartment_id, organization_id=org, active_only=False,
        )
        prior = defaultdict(Decimal)
        for row in self._rent.list_settlements_by_charge_ids([c.id for c in charges], organization_id=org):
            if row.settlement_type == "correction" and row.source == "lease_change":
                prior[row.rent_charge_payer_id] += row.amount
        for charge in charges:
            targets = self._rent.list_charge_payers(charge.id, organization_id=org)
            if (not targets or len({p.payer_id for p in targets}) != len(targets)
                    or sum(p.amount_responsible for p in targets) != charge.amount_due):
                raise LeaseConflictError("Issued payer amounts need review.")
            amounts = {}
            if lease.end_date is None or lease.end_date >= charge.period_start:
                snapshot = charge.calculation_snapshot
                try:
                    settings = dict(cycle=snapshot["cycle"], issue=snapshot["issue"],
                                    due={"short_month": snapshot["short_month"]})
                    calculation, = calculate_rent_charges(
                        lease, terms, rental_settings=settings,
                        window_start=charge.period_start, window_end=charge.period_end,
                    )
                    if (calculation.period_start, calculation.period_end, calculation.currency) != (
                        charge.period_start, charge.period_end, charge.currency,
                    ):
                        raise LeaseConflictError("Issued cycle or currency cannot change.")
                    split = allocate_rent_charge(lease, calculation, payers, owners, rental_settings=settings)
                    for allocation in split.payers:
                        payer = allocation.payer or _contractual_payer(lease, calculation, payers)
                        amounts[payer.id] = allocation.amount_responsible
                except (KeyError, ValueError) as exc:
                    raise LeaseConflictError("Cannot reconstruct the issued allocation.") from exc
            for target in targets:
                old = target.amount_responsible - prior[target.id]
                new = amounts.pop(target.payer_id, Decimal(0))
                if old != new:
                    yield target.id, RentDifference(
                        charge.public_uuid, target.public_uuid, charge.currency, old, new,
                    )
            if amounts:
                raise LeaseConflictError("A new payer needs a separate charge target.")

    @contextmanager
    def _write_target(self, actor, lease_uuid, ip_address, *, dry_run=False, allow_terminated=False):
        org, user, building, apartment, lease = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.WRITE, ip_address=ip_address
        )
        transaction = nullcontext(True) if dry_run else self._rent.generation_transaction(org, lease.public_uuid)
        with transaction as found:
            if not dry_run:
                lease = self._building_repo.get_lease_by_uuid(lease.public_uuid, organization_id=org)
            if not found or lease is None or lease.apartment_id != apartment.id:
                raise SiloAccessDeniedError("Target not found.")
            if not lease.is_active and not allow_terminated:
                raise LeaseConflictError("Lease is terminated.")
            yield org, user, building, apartment, lease

    def _revoke_links(self, lease, user_id, ip_address):
        count = self._iam_repo.revoke_magic_links_by_scope(
            lease.organization_id, "lease", lease.id, revoked_at=self._now(),
        )
        if count:
            self._audit(
                org_id=lease.organization_id, user_id=user_id, ip=ip_address,
                action="magic_links.auto_revoked_on_lease_termination",
                entity_type="lease", entity_uuid=lease.public_uuid,
                new_val={"scope_type": "lease", "scope_id": lease.id, "revoked_count": count},
            )
        return count

    def _payer_record(
        self, lease: LeaseRecord, start: date, *, full_name: str, payer_role="primary_tenant",
        charge_category="all", split_type="percentage", split_value=100, grace_days=0,
        valid_to=None, user_id=None,
    ) -> LeasePayerRecord:
        name = full_name.strip()
        if not name or payer_role not in _VALID_PAYER_ROLES or charge_category not in _VALID_CHARGE_CATEGORIES:
            raise LeaseValidationError("Invalid payer name, role or charge category.")
        if split_type not in _VALID_SPLIT_TYPES:
            raise LeaseValidationError("Unsupported split type.")
        value = self._money(split_value, lease.currency if split_type == "fixed_amount" else None)
        if split_type == "percentage" and value > 100:
            raise LeaseValidationError("Percentage cannot exceed 100.")
        if type(grace_days) is not int or not 0 <= grace_days <= 90:
            raise LeaseValidationError("Invalid payer grace days.")
        if start < lease.start_date or (lease.end_date and start > lease.end_date) or (valid_to and valid_to <= start):
            raise LeaseValidationError("Invalid payer validity interval.")
        if valid_to and lease.end_date and (valid_to - _DAY) > lease.end_date:
            raise LeaseValidationError("Payer validity exceeds the lease end date.")
        return LeasePayerRecord(
            organization_id=lease.organization_id, lease_id=lease.id, payer_name=name, user_id=user_id,
            payer_role=payer_role, charge_category=charge_category, split_type=split_type, split_value=value,
            grace_days=grace_days, preferred_currency=lease.currency, valid_from=start, valid_to=valid_to,
        )

    def _save_payer(self, record):
        saved = self._building_repo.update_lease_payer(record, organization_id=record.organization_id)
        if saved is None:
            raise SiloAccessDeniedError("Target not found.")
        return saved

    def _close_payer(self, payer, stop):
        # A cancelled, never-effective version has no historical window.
        if payer.valid_from and stop <= payer.valid_from:
            stop = None
        return self._save_payer(replace(payer, valid_to=stop, is_active=False))

    def _payer_change(self, actor, lease_uuid, payer_uuid, effective_from, ip_address, fields):
        with self._write_target(actor, lease_uuid, ip_address) as (org, user, building, _, lease):
            existing = None
            if payer_uuid is not None:
                existing = self._building_repo.get_lease_payer_by_uuid(
                    normalize_uuid_or_404(payer_uuid), organization_id=org,
                )
                if existing is None or existing.lease_id != lease.id or not existing.is_active:
                    raise SiloAccessDeniedError("Target not found.")
            start = effective_from or max(lease.start_date, self._today(building))
            if not lease.start_date <= start <= (lease.end_date or date.max):
                raise LeaseValidationError("Payer change is outside the lease.")
            if existing and (start < (existing.valid_from or lease.start_date)
                             or (existing.valid_to and start >= existing.valid_to)):
                raise LeaseValidationError("Change is outside payer validity.")
            proposed = None
            replacing_person = False
            if fields is not None:
                values = {}
                if existing:
                    values = dict(
                        full_name=existing.payer_name, payer_role=existing.payer_role, user_id=existing.user_id,
                        split_type=existing.split_type, charge_category=existing.charge_category,
                        split_value=existing.split_value, grace_days=existing.grace_days, valid_to=existing.valid_to,
                    )
                values.update({
                    k: v for k, v in fields.items() if v is not UNSET and (v is not None or k == "valid_to")
                })
                replacing_person = bool(
                    existing and values["full_name"].strip().casefold() != existing.payer_name.strip().casefold()
                )
                if replacing_person:
                    values["user_id"] = None
                proposed = self._payer_record(lease, start, **values)
                others = self._building_repo.list_lease_payers(lease.id, organization_id=org, active_only=False)
                ensure_distinct_payer_window(proposed, [p for p in others if existing is None or p.id != existing.id])
            rent_bounds = [p.valid_to for p in (existing, proposed) if p and p.charge_category in {"rent", "all"}]
            if rent_bounds and self._rent.list_rent_charges(
                org, lease_id=lease.id, period_start=start, period_end=max(bound or date.max for bound in rent_bounds),
            ):
                raise LeaseConflictError(
                    "Issued payer changes require a linked correction preview.",
                    error_key="leases.payer_issued_conflict",
                )
            if proposed is None:
                assert existing is not None
                saved, action = self._close_payer(existing, start), "delete"
            elif existing and existing.valid_from == start and not replacing_person:
                saved = self._save_payer(replace(
                    proposed, id=existing.id, public_uuid=existing.public_uuid, created_at=existing.created_at,
                ))
                action = "update"
            else:
                if existing:
                    self._close_payer(existing, start)
                saved = self._building_repo.create_lease_payer(proposed)
                action = "update" if existing else "create"
            self._audit(
                org_id=org, user_id=user, action=f"lease_payer.{action}", entity_type="lease_payer",
                entity_uuid=saved.public_uuid, ip=ip_address,
                old_val={"payer_uuid": existing.public_uuid, "split_value": str(existing.split_value)} if existing else None,
                new_val={"lease_uuid": lease.public_uuid, "effective_from": start.isoformat(),
                         "valid_to": saved.valid_to.isoformat() if saved.valid_to else None,
                         "charge_category": saved.charge_category, "split_type": saved.split_type,
                         "split_value": str(saved.split_value), "grace_days": saved.grace_days},
            )
            return LeasePayerView(payer=saved, lease_uuid=lease.public_uuid)

    def create_lease_payer(
        self, actor: ActorContext, lease_uuid: str, *, full_name: str, payer_role="primary_tenant",
        charge_category="all", split_type="percentage", split_value=100, grace_days=0,
        effective_from: date | None = None, valid_to: date | None = None, ip_address=None,
    ) -> LeasePayerView:
        return self._payer_change(actor, lease_uuid, None, effective_from, ip_address, dict(
            full_name=full_name, payer_role=payer_role, charge_category=charge_category,
            split_type=split_type, split_value=split_value, grace_days=grace_days, valid_to=valid_to,
        ))

    def update_lease_payer(
        self, actor: ActorContext, lease_uuid: str, payer_uuid: str, *, full_name=UNSET, payer_role=UNSET,
        charge_category=UNSET, split_type=UNSET, split_value=UNSET, grace_days=UNSET,
        effective_from: date | None = None, valid_to=UNSET, ip_address=None,
    ) -> LeasePayerView:
        return self._payer_change(actor, lease_uuid, payer_uuid, effective_from, ip_address, dict(
            full_name=full_name, payer_role=payer_role, charge_category=charge_category,
            split_type=split_type, split_value=split_value, grace_days=grace_days, valid_to=valid_to,
        ))

    def delete_lease_payer(
        self, actor: ActorContext, lease_uuid: str, payer_uuid: str, *,
        effective_from: date | None = None, ip_address=None,
    ) -> None:
        self._payer_change(actor, lease_uuid, payer_uuid, effective_from, ip_address, None)
