"""Hexagonal service for Leases and Lease Payers (Roommates / Third-Party Payers).

Enforces ``OWNERSHIP_SILO`` write authorization (``unit_owner``, ``co_owner``,
``property_manager``, ``org_admin``) and ``TENANCY_SILO`` read isolation with
Zero Enumeration, active-lease date overlap protection, lease lifecycle
transitions (create, update, terminate), ``LeasePayer`` CRUD, and
append-only ``IamAuditLog`` entries.
Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any, Protocol

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord
from app.domain.iam import IamAuditLogRecord
from app.domain.rent import LeaseChangePreview, LeaseRentTermRecord, RentSettlementRecord
from app.iam._auth_helpers import utcnow
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.services._property_auth import (
    authorize_silo,
    ensure_utc,
    normalize_uuid_or_404,
    resolve_org_and_user,
)
from app.services._property_helpers import UNSET

from app.services._lease_helpers import _LeaseServiceHelpersMixin
from app.services._lease_filing import LeaseFilingMixin, evaluate_filing
from app.services._lease_tenants import plan_tenant_change, save_tenant_change, tenant_records
from app.services._lease_rules import (
    LeaseConflictError,
    LeaseError,
    LeasePayerView,
    LeaseValidationError,
    LeaseView,
    ensure_distinct_payer_window,
)

_DAY = timedelta(days=1)


class _LeaseLedger(RentRepositoryPort, Protocol):
    def lease_creation_transaction(self, organization_id: int, apartment_id: int) -> AbstractContextManager[bool]: ...

    def generation_transaction(self, organization_id: int, lease_uuid: str) -> AbstractContextManager[bool]: ...

    def revise_rent_term(self, record: LeaseRentTermRecord) -> None: ...


class LeaseService(_LeaseServiceHelpersMixin, LeaseFilingMixin):
    """Hexagonal CRUD & lifecycle service for leases and lease payers."""

    def __init__(
        self,
        *,
        building_repo: BuildingRepositoryPort,
        iam_repo: IAMRepositoryPort,
        rent_repo: _LeaseLedger,
        policy_engine: SiloPolicyEngine | None = None,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._building_repo = building_repo
        self._iam_repo = iam_repo
        self._rent = rent_repo
        self._policy_engine = policy_engine or SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
        self._now_fn: Callable[[], datetime] = now_fn if now_fn is not None else utcnow

    def _now(self) -> datetime:
        return ensure_utc(self._now_fn())

    def _audit(
        self,
        *,
        org_id: int,
        user_id: int | None,
        action: str,
        entity_type: str,
        entity_uuid: str,
        ip: str | None = None,
        old_val: dict[str, Any] | None = None,
        new_val: dict[str, Any] | None = None,
    ) -> None:
        self._iam_repo.append_audit_log(
            IamAuditLogRecord(
                organization_id=org_id,
                actor_user_id=user_id,
                ip_address=ip,
                action=action,
                entity_type=entity_type,
                entity_uuid=entity_uuid,
                old_value_json=old_val,
                new_value_json=new_val,
            )
        )

    def list_leases(
        self,
        actor: ActorContext,
        *,
        building_uuid: str | None = None,
        apartment_uuid: str | None = None,
        active_only: bool = False,
        ip_address: str | None = None,
    ) -> list[LeaseView]:
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        now = self._now()

        buildings_by_id: dict[int, BuildingRecord] = {}
        apartments: list[ApartmentRecord] = []

        if apartment_uuid is not None:
            apt = self._building_repo.get_apartment_by_uuid(
                normalize_uuid_or_404(apartment_uuid), organization_id=org.id
            )
            if apt is None or apt.id is None or not apt.is_active:
                raise SiloAccessDeniedError("Target not found.")
            bld = self._building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
            if bld is None or bld.id is None or not bld.is_active:
                raise SiloAccessDeniedError("Target not found.")
            if building_uuid is not None and bld.public_uuid != normalize_uuid_or_404(building_uuid):
                raise SiloAccessDeniedError("Target not found.")
            buildings_by_id[bld.id] = bld
            apartments = [apt]
        elif building_uuid is not None:
            bld = self._building_repo.get_building_by_uuid(
                normalize_uuid_or_404(building_uuid), organization_id=org.id
            )
            if bld is None or bld.id is None or not bld.is_active:
                raise SiloAccessDeniedError("Target not found.")
            buildings_by_id[bld.id] = bld
            apartments = self._building_repo.list_apartments_for_building(bld.id, organization_id=org.id)
        else:
            for bld in self._building_repo.list_buildings(organization_id=org.id, active_only=True):
                if bld.id is not None:
                    buildings_by_id[bld.id] = bld
                    apartments.extend(self._building_repo.list_apartments_for_building(bld.id, organization_id=org.id))

        results: list[LeaseView] = []
        silo = DataSilo.TENANCY_SILO if role in ("tenant", "co_tenant") else DataSilo.OWNERSHIP_SILO
        for apt in apartments:
            if apt.id is None or not apt.is_active or apt.building_id not in buildings_by_id:
                continue
            bld = buildings_by_id[apt.building_id]
            for lease in self._building_repo.list_leases_for_apartment(apt.id, organization_id=org.id):
                if lease.id is None:
                    continue
                if active_only and not lease.is_active:
                    continue
                try:
                    authorize_silo(
                        actor=actor,
                        org=org,
                        user=user,
                        normalized_role=role,
                        silo=silo,
                        target=PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid, lease_uuid=lease.public_uuid),
                        mode=AccessMode.READ,
                        iam_repo=self._iam_repo,
                        policy_engine=self._policy_engine,
                        now=now,
                        ip_address=ip_address,
                    )
                except SiloAccessDeniedError:
                    continue
                results.append(self._build_lease_view(lease, apartment=apt, building=bld, org_id=org.id))
        return results

    def get_lease(
        self,
        actor: ActorContext,
        lease_uuid: str,
        *,
        ip_address: str | None = None,
    ) -> LeaseView:
        org_id, _, bld, apt, lease = self._require_lease_target(
            actor, lease_uuid, mode=AccessMode.READ, ip_address=ip_address
        )
        return self._build_lease_view(lease, apartment=apt, building=bld, org_id=org_id)

    # --- Lease Mutations ---

    def create_lease(
        self,
        actor: ActorContext,
        *,
        apartment_uuid: str,
        start_date: date,
        end_date: date | None = None,
        monthly_rent: Decimal | int | str | float = Decimal("0"),
        deposit_amount: Decimal | int | str | float = Decimal("0"),
        currency: str = "EUR",
        notes: str | None = None,
        payers: Sequence[Mapping[str, Any]] = (),
        tenants: Sequence[Mapping[str, Any]] | None = None,
        coverage_from: date | None = UNSET,
        require_history_decision: bool = False,
        contract_category: str = "residential",
        billing_cycle: Mapping[str, Any] | str | None = None,
        due_day: int | None = None,
        proration_strategy: str | None = None,
        clause_code: str | None = None,
        ip_address: str | None = None,
        filing_reminder: bool | None = None,
    ) -> LeaseView:
        org, user, role = resolve_org_and_user(actor=actor, iam_repo=self._iam_repo)
        assert org.id is not None and user.id is not None
        apt = self._building_repo.get_apartment_by_uuid(
            normalize_uuid_or_404(apartment_uuid), organization_id=org.id
        )
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        bld = self._building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")

        authorize_silo(
            actor=actor,
            org=org,
            user=user,
            normalized_role=role,
            silo=DataSilo.OWNERSHIP_SILO,
            target=PolicyTarget(building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid),
            mode=AccessMode.WRITE,
            iam_repo=self._iam_repo,
            policy_engine=self._policy_engine,
            now=self._now(),
            ip_address=ip_address,
        )

        if require_history_decision:
            today = self._today(bld)
            if start_date < today and coverage_from is UNSET:
                raise LeaseValidationError(
                    "Choose when rent generation begins or defer historical coverage.",
                    error_key="leases.history_required",
                )
            if coverage_from not in (UNSET, None) and coverage_from < today:
                raise LeaseValidationError(
                    "Past coverage requires historical review.",
                    error_key="leases.history_required",
                )

        if start_date == date.max or end_date == date.max or (end_date is not None and end_date < start_date):
            raise LeaseValidationError("end_date must be on or after start_date.")
        cur = currency.strip().upper()
        lease = LeaseRecord(
            organization_id=org.id, apartment_id=apt.id, tenant_name="—",
            start_date=start_date, end_date=end_date, currency=cur, notes=self._clean_opt(notes),
            monthly_rent=self._money(monthly_rent, cur), deposit_amount=self._money(deposit_amount, cur),
        )
        term = self._term(
            bld, lease, start_date, amount=lease.monthly_rent, currency=cur, coverage_from=coverage_from,
            billing_cycle=billing_cycle, due_day=due_day, proration_strategy=proration_strategy,
            clause_code=clause_code, contract_category=contract_category,
        )
        records = [self._payer_record(
            lease, item.get("valid_from") or start_date, full_name=item.get("full_name", ""),
            payer_role=item.get("payer_role", "primary_tenant"), charge_category=item.get("charge_category", "all"),
            split_type=item.get("split_type", "percentage"), split_value=item.get("split_value", 100),
            grace_days=item.get("grace_days", 0), valid_to=item.get("valid_to"),
        ) for item in payers]
        if tenants is not None:
            if payers or any(item.get("public_uuid") for item in tenants):
                raise LeaseValidationError("Invalid initial tenant composition.")
            records = tenant_records(lease, tenants, start_date, self._payer_record)
        for index, payer in enumerate(records):
            ensure_distinct_payer_window(payer, records[:index])
        if records:
            primary = next((p for p in records if p.payer_role == "primary_tenant"), records[0])
            lease = replace(lease, tenant_name=primary.payer_name)

        with self._rent.lease_creation_transaction(org.id, apt.id) as found:
            if not found:
                raise SiloAccessDeniedError("Target not found.")
            self._check_active_overlap(org_id=org.id, apartment_id=apt.id, start_date=start_date, end_date=end_date)
            saved = self._building_repo.create_lease(lease)
            self._rent.create_rent_term(replace(term, lease_id=saved.id))
            for payer in records:
                self._building_repo.create_lease_payer(replace(payer, lease_id=saved.id))
            self._audit(
                org_id=org.id, user_id=user.id, action="lease.create", entity_type="lease",
                entity_uuid=saved.public_uuid, ip=ip_address,
                new_val={"apartment_uuid": apt.public_uuid, "start_date": start_date.isoformat(),
                         "end_date": end_date.isoformat() if end_date else None, "monthly_rent": str(saved.monthly_rent),
                         "currency": cur, "term_uuid": term.public_uuid,
                         "coverage_from": term.coverage_from.isoformat() if term.coverage_from else None},
            )
            if filing_reminder is not None:
                filing = evaluate_filing(
                    bld, saved, contract_category, "new_lease",
                    {"start_date": None}, {"start_date": start_date.isoformat()},
                )
                self._record_filing_change(
                    org.id, user.id, saved, filing, start_date, reminder=filing_reminder, ip_address=ip_address,
                )
            return self._build_lease_view(saved, apartment=apt, building=bld, org_id=org.id)

    def update_lease(
        self, actor: ActorContext, lease_uuid: str, *, start_date=UNSET, end_date=UNSET,
        monthly_rent=UNSET, deposit_amount=UNSET, currency=UNSET, notes=UNSET,
        effective_from: date | None = None, billing_cycle=None, due_day=None,
        proration_strategy=None, clause_code=UNSET, dry_run=False, confirmed_preview=None, ip_address=None,
        tenants=None, tenant_change_from=None, tenant_declaration_number=None,
        change_intent=None, filing_reminder=False,
    ) -> LeaseView | LeaseChangePreview:
        return self._change(
            actor, lease_uuid, "update", end_date, effective_from, notes, dry_run, confirmed_preview, ip_address,
            start_date=start_date, deposit_amount=deposit_amount, monthly_rent=monthly_rent, currency=currency,
            billing_cycle=billing_cycle, due_day=due_day, proration_strategy=proration_strategy, clause_code=clause_code,
            tenants=tenants, tenant_change_from=tenant_change_from, tenant_declaration_number=tenant_declaration_number,
            change_intent=change_intent, filing_reminder=filing_reminder,
        )

    def terminate_lease(
        self, actor: ActorContext, lease_uuid: str, *, termination_date: date, notes=None,
        dry_run=False, confirmed_preview=None, ip_address=None,
    ) -> LeaseView | LeaseChangePreview:
        return self._change(
            actor, lease_uuid, "terminate", termination_date, None, notes if notes is not None else UNSET,
            dry_run, confirmed_preview, ip_address,
        )

    def _change(
        self, actor, lease_uuid, action, end_date, effective_from, notes, dry_run, confirmed_preview, ip_address,
        *, start_date=UNSET, deposit_amount=UNSET, monthly_rent=UNSET, currency=UNSET,
        tenants=None, tenant_change_from=None, tenant_declaration_number=None,
        change_intent=None, filing_reminder=False, **options,
    ):
        with self._write_target(actor, lease_uuid, ip_address, dry_run=dry_run) as (org, user, bld, apt, lease):
            end = lease.end_date if end_date is UNSET else end_date
            terminating = action == "terminate"
            if start_date not in (UNSET, None, lease.start_date):
                raise LeaseConflictError("The start date anchors the rent history.")
            if (action != "update" and end is None) or (end is not None and (end < lease.start_date or end == date.max)):
                raise LeaseValidationError("Invalid contract end date.")
            if change_intent == "extension" and (
                end is None or (lease.end_date and end <= lease.end_date)
            ):
                raise LeaseValidationError("The new end date must extend the lease.")
            if terminating and lease.end_date and end > lease.end_date:
                raise LeaseValidationError("Termination cannot extend the contract.")
            if end != lease.end_date and not terminating:
                self._check_active_overlap(org_id=org, apartment_id=apt.id, start_date=lease.start_date,
                                           end_date=end, exclude_lease_id=lease.id)
            today = self._today(bld)
            day = max(lease.start_date, min(today, end or date.max))
            if terminating:
                effective = end
            elif effective_from is not None:
                effective = effective_from
            else:
                effective = day
            if not lease.start_date <= effective <= (end or date.max):
                raise LeaseValidationError("Effective date is outside the contract.")

            proposed = replace(lease, end_date=end, is_active=not terminating,
                               notes=lease.notes if notes is UNSET else self._clean_opt(notes))
            tenant_change = None
            if tenants is not None:
                declaration = self._clean_opt(tenant_declaration_number)
                tenant_change = plan_tenant_change(self, proposed, tenants, day, tenant_change_from)
            terms = self._rent.list_rent_terms(org, lease_id=lease.id)
            current = next((t for t in terms if t.valid_from <= effective < (t.valid_to or date.max)), None)
            if current is None:
                raise LeaseConflictError("Missing historical rent term.")
            revision = addition = None
            if terminating:
                revision = self._close_term(current, end + _DAY)
            elif any(v is not UNSET and v is not None for v in (monthly_rent, currency, *options.values())) or (
                options.get("clause_code", UNSET) is None
            ):
                cur = current.currency if currency in (UNSET, None) else currency.strip().upper()
                amount = current.monthly_amount if monthly_rent in (UNSET, None) else monthly_rent
                candidate = self._term(
                    bld, proposed, effective, previous=current, currency=cur, amount=self._money(amount, cur), **options,
                )
                if any(getattr(candidate, k) != getattr(current, k) for k in (
                    "monthly_amount", "currency", "billing_cycle", "due_day", "proration_strategy", "clause_code",
                )):
                    candidate = replace(candidate, valid_to=current.valid_to,
                                        coverage_to=current.coverage_to if candidate.coverage_from else None,
                                        source=action)
                    if effective == current.valid_from:
                        revision = replace(candidate, id=current.id, public_uuid=current.public_uuid)
                    else:
                        revision, addition = self._close_term(current, effective), candidate
            if revision:
                terms[terms.index(current)] = revision
            if addition:
                terms.append(addition)
            projection = next((t for t in terms if t.valid_from <= day < (t.valid_to or date.max)), None)
            if projection is None:
                raise LeaseConflictError("Missing current rent term.")
            proposed = replace(proposed, monthly_rent=projection.monthly_amount, currency=projection.currency)
            if deposit_amount not in (UNSET, None):
                proposed = replace(proposed, deposit_amount=self._money(deposit_amount, projection.currency))

            affected = effective if revision and not terminating else date.max
            if end != lease.end_date:
                affected = min(affected, min(lease.end_date or date.max, end or date.max) + _DAY)
            charges = []
            if affected < date.max:
                charges = [c for c in self._rent.list_rent_charges(org, lease_id=lease.id)
                           if c.period_end > affected]
            differences = list(self._differences(proposed, terms, charges)) if charges else []
            agreed = addition or revision or current
            filing = None
            if change_intent:
                before = {
                    "monthly_rent": format(current.monthly_amount.normalize(), "f"), "currency": current.currency,
                    "end_date": lease.end_date.isoformat() if lease.end_date else None,
                    "proration_strategy": current.proration_strategy, "due_day": str(current.due_day),
                    "deposit_amount": format(lease.deposit_amount.normalize(), "f"),
                }
                after = {
                    "monthly_rent": format(agreed.monthly_amount.normalize(), "f"), "currency": agreed.currency,
                    "end_date": end.isoformat() if end else None,
                    "proration_strategy": agreed.proration_strategy, "due_day": str(agreed.due_day),
                    "deposit_amount": format(proposed.deposit_amount.normalize(), "f"),
                }
                if tenant_change is not None:
                    before.update(tenant_change.before)
                    after.update(tenant_change.after)
                filing = evaluate_filing(
                    bld, lease, agreed.snapshot.get("contract_category", "residential"),
                    change_intent, before, after,
                )
                if change_intent == "extension" and filing and filing.after.keys() != {"end_date"}:
                    raise LeaseValidationError("An extension only changes the end date.")
            preview = LeaseChangePreview(
                lease.public_uuid, action, effective, end, tuple(c.public_uuid for c in charges),
                agreed.monthly_amount, agreed.currency, agreed.due_day, agreed.proration_strategy,
                agreed.clause_code, tuple(d for _, d in differences), filing,
            )
            if dry_run:
                return preview
            if (charges or filing or confirmed_preview is not None) and preview != confirmed_preview:
                raise LeaseConflictError("Review and confirm the current rent correction preview.")
            if filing_reminder and (filing is None or filing.action == "none"):
                raise LeaseValidationError("This change has no filing reminder.")

            if tenant_change is not None:
                save_tenant_change(self, lease, tenant_change, tenant_change_from)
                if not tenant_change_from or tenant_change_from <= day:
                    proposed = replace(proposed, tenant_name=tenant_change.primary_name)
            if revision:
                self._rent.revise_rent_term(revision)
            if addition:
                self._rent.create_rent_term(addition)
            for target, diff in differences:
                self._rent.create_settlement(RentSettlementRecord(
                    organization_id=org, rent_charge_payer_id=target, settlement_type="correction",
                    amount=diff.amount, target_uuid=diff.charge_uuid, source="lease_change", reason=f"lease.{action}",
                    actor_user_id=user, effective_at=self._now(),
                    snapshot={"previous": str(diff.previous), "proposed": str(diff.proposed),
                              "currency": diff.currency, "effective_from": effective.isoformat()},
                ))
            saved = self._building_repo.update_lease(proposed, organization_id=org)
            if saved is None:
                raise SiloAccessDeniedError("Target not found.")
            audit = {"monthly_rent": str(saved.monthly_rent), "end_date": str(end),
                     "effective_from": effective.isoformat(), "corrections": len(differences),
                     "term_uuid": agreed.public_uuid, "agreed_rent": str(agreed.monthly_amount),
                     "currency": agreed.currency}
            if terminating:
                for payer in self._building_repo.list_lease_payers(lease.id, organization_id=org, active_only=False):
                    if payer.is_active or (payer.valid_to and payer.valid_to > end + _DAY):
                        self._close_payer(payer, min(payer.valid_to or date.max, end + _DAY))
                audit.update(is_active=False, auto_revoked_magic_links_count=self._revoke_links(saved, user, ip_address))
            if tenant_change is not None:
                audit.update(
                    tenant_change_from=str(tenant_change_from or lease.start_date),
                    tenant_declaration_number=declaration,
                )
            self._audit(
                org_id=org, user_id=user, action=f"lease.{action}", entity_type="lease", entity_uuid=saved.public_uuid,
                ip=ip_address, old_val={"monthly_rent": str(lease.monthly_rent), "end_date": str(lease.end_date)},
                new_val=audit,
            )
            if filing:
                self._record_filing_change(
                    org, user, saved, filing, effective, reminder=filing_reminder, ip_address=ip_address,
                )
            return self._build_lease_view(saved, apartment=apt, building=bld, org_id=org)
