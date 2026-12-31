"""Ownership-scoped lease reminders for the dashboard."""

from datetime import datetime

from app.domain.building import BuildingRecord
from app.engines._billing_rules import property_local_date, resolve_property_time_zone
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters._dashboard_models import LeaseExpiryReminder, LeaseFilingReminder
from app.presenters._helpers import resolve_lease_scope
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._lease_filing import filing_history

# Same window as the rent-reminder scheduler, evaluated against current lease dates.
_EXPIRY_DAYS = 30
_OWNER_ROLES = frozenset({"unit_owner", "co_owner"})


def build_lease_reminders(
    *, actor: ActorContext, org_id: int, building: BuildingRecord,
    building_repo: BuildingRepositoryPort, policy_engine: SiloPolicyEngine,
    iam_repo: IAMRepositoryPort, now: datetime,
) -> tuple[tuple[LeaseFilingReminder, ...], tuple[LeaseExpiryReminder, ...]]:
    try:
        scope = resolve_lease_scope(
            actor=actor, org_id=org_id, building=building, building_repo=building_repo,
            policy_engine=policy_engine, as_of=now,
        )
    except SiloAccessDeniedError:
        return (), ()
    if not scope.writable_apartment_ids:
        return (), ()
    apartment_names = {apartment.id: apartment.name for apartment in scope.visible_apartments}
    leases = {
        lease.public_uuid: lease for lease in scope.accessible_leases
        if lease.apartment_id in scope.writable_apartment_ids
    }
    filings = tuple(
        LeaseFilingReminder(
            change_uuid=row["uuid"], lease_uuid=row["lease_uuid"],
            apartment_name=apartment_names[leases[row["lease_uuid"]].apartment_id],
            effective_from=row["effective_from"], action=row["action"], authority=row["authority"],
        )
        for row in filing_history(iam_repo, org_id, list(leases))
        if row["status"] in {"pending", "needs_review"}
    )
    if actor.active_role not in _OWNER_ROLES:
        return filings, ()
    # Resolve expiry access using only the selected owner role; another role
    # must not expand the owner's apartment scope.
    if tuple(actor.active_roles) != (actor.active_role,):
        owner_actor = actor.model_copy(update={"active_roles": (actor.active_role,)})
        try:
            scope = resolve_lease_scope(
                actor=owner_actor, org_id=org_id, building=building, building_repo=building_repo,
                policy_engine=policy_engine, as_of=now,
            )
        except SiloAccessDeniedError:
            return filings, ()
    if scope.effective_role not in _OWNER_ROLES or scope.is_read_only:
        return filings, ()
    apartment_names = {apartment.id: apartment.name for apartment in scope.visible_apartments}
    leases = {
        lease.public_uuid: lease for lease in scope.accessible_leases
        if lease.apartment_id in scope.writable_apartment_ids
    }
    today = property_local_date(now, resolve_property_time_zone({"time_zone": building.time_zone}))
    expiries = []
    for lease in leases.values():
        if not lease.is_active or lease.is_owner_occupied or lease.end_date is None or lease.start_date > today:
            continue
        remaining = (lease.end_date - today).days
        if 0 <= remaining <= _EXPIRY_DAYS:
            expiries.append(LeaseExpiryReminder(
                lease_uuid=lease.public_uuid, apartment_name=apartment_names[lease.apartment_id],
                end_date=lease.end_date, days_remaining=remaining,
            ))
    return filings, tuple(sorted(expiries, key=lambda row: (row.end_date, row.apartment_name, row.lease_uuid)))
