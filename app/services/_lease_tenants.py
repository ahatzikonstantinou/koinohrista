"""Atomic validation and persistence of contractual tenant compositions."""

from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal

from app.domain.building import LeasePayerRecord
from app.iam.interfaces import SiloAccessDeniedError
from app.services._lease_rules import (
    IssuedTenantChangeConflict, LeaseConflictError, LeaseValidationError,
    TenantCompositionDateConflict,
)


@dataclass(frozen=True, slots=True)
class TenantChange:
    updates: list[LeasePayerRecord]
    additions: list[LeasePayerRecord]
    removals: list[LeasePayerRecord]
    primary_name: str
    before: dict[str, str]
    after: dict[str, str]


def tenant_records(lease, tenants, start, make_payer):
    percentages = [item["percentage"] for item in tenants]
    if not percentages or any(value <= 0 or value > 100 for value in percentages) or sum(percentages) != Decimal(100):
        raise LeaseValidationError("Tenant shares must total 100%.", error_key="leases.tenant_share_error")
    return [
        replace(
            make_payer(
                lease, start, full_name=item["full_name"],
                payer_role="primary_tenant" if index == 0 else "roommate",
                charge_category="rent", split_value=item["percentage"],
            ),
            split_value=item["percentage"],
            contact_email=(item.get("contact_email") or "").strip() or None,
            contact_phone=(item.get("contact_phone") or "").strip() or None,
        )
        for index, item in enumerate(tenants)
    ]


def plan_tenant_change(service, lease, tenants, current_day, effective_from):
    org_id = lease.organization_id
    repo = service._building_repo
    day = effective_from or current_day
    all_payers = repo.list_lease_payers(lease.id, organization_id=org_id, active_only=False)
    contractual = [
        payer for payer in all_payers
        if payer.payer_role in {"primary_tenant", "roommate"} and payer.charge_category in {"rent", "all"}
    ]
    latest_start = max((payer.valid_from or lease.start_date for payer in contractual if payer.is_active),
                       default=lease.start_date)
    if effective_from is not None and effective_from < latest_start:
        raise TenantCompositionDateConflict(latest_start)
    if effective_from is None:
        day = max(current_day, latest_start)
    current = {
        payer.public_uuid: payer for payer in contractual
        if (payer.is_active or payer.valid_to is not None) and payer.is_valid_on(day)
    }
    proposed = tenant_records(lease, tenants, day, service._payer_record)
    selected = set()
    updates, additions, removals = [], [], []
    financial_change = False
    for fields, candidate in zip(tenants, proposed, strict=True):
        uuid = str(fields["public_uuid"]) if fields.get("public_uuid") else None
        if uuid is None:
            additions.append(replace(candidate, valid_from=effective_from or lease.start_date))
            financial_change = True
            continue
        existing = current.get(uuid)
        if existing is None:
            raise SiloAccessDeniedError("Target not found.")
        if uuid in selected:
            raise LeaseValidationError("Duplicate tenant.")
        selected.add(uuid)
        changed = (
            candidate.payer_name != existing.payer_name or candidate.split_value != existing.split_value
            or existing.split_type != "percentage"
        )
        financial_change |= changed
        if changed and effective_from is not None and effective_from > (existing.valid_from or lease.start_date):
            removals.append(existing)
            additions.append(replace(
                candidate, user_id=existing.user_id if candidate.payer_name == existing.payer_name else None,
                charge_category=existing.charge_category, valid_to=existing.valid_to,
            ))
        else:
            updated = replace(
                existing, payer_name=candidate.payer_name, split_type="percentage", split_value=candidate.split_value,
                contact_email=candidate.contact_email, contact_phone=candidate.contact_phone,
            )
            if updated != existing:
                updates.append(updated)
    removals.extend(payer for uuid, payer in current.items() if uuid not in selected)
    financial_change |= bool(removals)

    if financial_change:
        start = effective_from or lease.start_date
        if any(payer.is_active and (payer.valid_from or lease.start_date) > day for payer in contractual):
            raise LeaseConflictError("A later tenant composition is already scheduled.")
        issued = service._rent.list_rent_charges(org_id, lease_id=lease.id, period_start=start)
        if issued:
            raise IssuedTenantChangeConflict(max(charge.coverage_to or charge.period_end for charge in issued))
        originals = {payer.id: payer for payer in current.values()}
        corrections = [
            originals[updated.id] for updated in updates
            if updated.payer_name != originals[updated.id].payer_name
            or updated.split_value != originals[updated.id].split_value
            or originals[updated.id].split_type != "percentage"
        ]
        deletions = [
            payer for payer in removals
            if effective_from is None or effective_from == (payer.valid_from or lease.start_date)
        ]
        if repo.referenced_lease_payer_ids([*deletions, *corrections]):
            if effective_from is not None:
                raise TenantCompositionDateConflict(effective_from + timedelta(days=1))
            raise LeaseConflictError("Connected records protect this tenant.", error_key="leases.tenant_delete_protected")
    def summary(payers):
        return {
            "tenant_names": ", ".join(sorted(payer.payer_name for payer in payers)),
            "tenant_shares": ", ".join(sorted(
                f"{payer.payer_name} ({format(payer.split_value.normalize(), 'f')}%)" for payer in payers
            )),
        }

    return TenantChange(
        updates, additions, removals, proposed[0].payer_name, summary(current.values()), summary(proposed),
    )


def save_tenant_change(service, lease, change: TenantChange, effective_from):
    repo = service._building_repo
    for payer in change.removals:
        if effective_from is not None and effective_from > (payer.valid_from or lease.start_date):
            service._close_payer(payer, effective_from)
        elif not repo.delete_lease_payer(payer.public_uuid, organization_id=payer.organization_id):
            raise LeaseConflictError("Connected records protect this tenant.", error_key="leases.tenant_delete_protected")
    for payer in change.updates:
        service._save_payer(payer)
    for payer in change.additions:
        repo.create_lease_payer(payer)
