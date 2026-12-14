"""Internal pure Break-Glass policy evaluation helpers for ``SiloPolicyEngine``.

Zero SQLAlchemy or FastAPI imports; depends only on repository ports and ``app.iam.interfaces``.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord
from app.domain.iam import (
    IamAuditLogRecord,
    IamEmergencyDelegationRecord,
    IamOrganizationRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.iam._auth_helpers import ensure_utc
from app.iam.interfaces import SiloAccessDeniedError
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

EvalGrantorRoleFn = Callable[
    [
        IamUserRecord,
        str,
        list[IamUserRoleRecord],
        BuildingRecord | None,
        ApartmentRecord | None,
        LeaseRecord | None,
        str,
    ],
    tuple[str, bool],
]


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _normalize_ip(ip_address: str | None) -> str | None:
    if isinstance(ip_address, str) and ip_address.strip():
        return ip_address.strip()
    return None


def _delegate_matches_user(
    delegation: IamEmergencyDelegationRecord,
    delegate_user: IamUserRecord,
) -> bool:
    if delegation.delegate_user_id is not None:
        return delegation.delegate_user_id == delegate_user.id
    return delegation.delegate_email.strip().lower() == delegate_user.email.strip().lower()


def _delegation_sort_key(delegation: IamEmergencyDelegationRecord) -> tuple[datetime, int]:
    ts = delegation.activated_at or delegation.created_at
    normalized_ts = ensure_utc(ts) if ts is not None else datetime.min.replace(tzinfo=timezone.utc)
    return normalized_ts, delegation.id or 0


def _resolve_audit_entity(
    org: IamOrganizationRecord,
    building: BuildingRecord | None,
    apartment: ApartmentRecord | None,
    lease: LeaseRecord | None,
) -> tuple[str, str]:
    if lease is not None:
        return "lease", lease.public_uuid
    if apartment is not None:
        return "unit", apartment.public_uuid
    if building is not None:
        return "building", building.public_uuid
    return "organization", org.public_uuid


def _resolve_delegation_eval_targets(
    *,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    delegation: IamEmergencyDelegationRecord,
    silo_name: str,
    mode_name: str,
    building: BuildingRecord | None,
    apartment: ApartmentRecord | None,
    lease: LeaseRecord | None,
) -> tuple[list[tuple[BuildingRecord | None, ApartmentRecord | None, LeaseRecord | None]], bool] | None:
    is_empty = building is None and apartment is None and lease is None
    scope_type = delegation.scope_type
    scope_id = delegation.scope_id

    if scope_type == "organization":
        if scope_id is not None and scope_id != org_id:
            return None
        return [(building, apartment, lease)], False

    if scope_type == "building":
        if not _is_positive_int(scope_id):
            return None
        assert scope_id is not None
        if not is_empty:
            if building is None or building.id != scope_id:
                return None
            return [(building, apartment, lease)], False
        if mode_name == "write":
            return None
        del_bld = building_repo.get_building_by_id(scope_id, organization_id=org_id)
        if del_bld is None:
            return None
        apts = building_repo.list_apartments_for_building(scope_id, organization_id=org_id, active_only=True)
        targets: list[tuple[BuildingRecord | None, ApartmentRecord | None, LeaseRecord | None]] = []
        if silo_name == "BUILDING_SILO":
            targets.append((del_bld, None, None))
        targets.extend((del_bld, apt, None) for apt in apts)
        if silo_name == "TENANCY_SILO":
            for apt in apts:
                if apt.id is not None:
                    for apt_lease in building_repo.list_leases_for_apartment(apt.id, organization_id=org_id):
                        targets.append((del_bld, apt, apt_lease))
        return (targets, True) if targets else None

    if scope_type == "unit":
        if not _is_positive_int(scope_id):
            return None
        assert scope_id is not None
        del_unit = building_repo.get_apartment_by_id(scope_id, organization_id=org_id)
        if del_unit is None:
            return None
        del_bld = building_repo.get_building_by_id(del_unit.building_id, organization_id=org_id)
        if del_bld is None:
            return None
        if not is_empty:
            if apartment is not None:
                if apartment.id != del_unit.id:
                    return None
                return [(building, apartment, lease)], False
            if building is None or building.id != del_unit.building_id:
                return None
            return [(building, del_unit, None)], True
        if mode_name == "write":
            return None
        if silo_name == "TENANCY_SILO" and del_unit.id is not None:
            unit_targets: list[tuple[BuildingRecord | None, ApartmentRecord | None, LeaseRecord | None]] = [
                (del_bld, del_unit, None)
            ]
            for unit_lease in building_repo.list_leases_for_apartment(del_unit.id, organization_id=org_id):
                unit_targets.append((del_bld, del_unit, unit_lease))
            return unit_targets, True
        return [(del_bld, del_unit, None)], True

    if scope_type == "lease":
        if silo_name != "TENANCY_SILO" or not _is_positive_int(scope_id):
            return None
        assert scope_id is not None
        del_lease = building_repo.get_lease_by_id(scope_id, organization_id=org_id)
        if del_lease is None:
            return None
        if not is_empty:
            if lease is None or lease.id != del_lease.id:
                return None
            return [(building, apartment, lease)], False
        if mode_name == "write":
            return None
        del_apt = building_repo.get_apartment_by_id(del_lease.apartment_id, organization_id=org_id)
        if del_apt is None:
            return None
        del_bld = building_repo.get_building_by_id(del_apt.building_id, organization_id=org_id)
        if del_bld is None:
            return None
        return [(del_bld, del_apt, del_lease)], True

    return None


def evaluate_break_glass_policy(
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    delegate_user: IamUserRecord,
    org: IamOrganizationRecord,
    silo_name: str,
    mode_name: str,
    building: BuildingRecord | None,
    apartment: ApartmentRecord | None,
    lease: LeaseRecord | None,
    now: datetime,
    ip_address: str | None,
    eval_grantor_role: EvalGrantorRoleFn,
) -> tuple[str, bool, str]:
    """Authorize Break-Glass access via active delegations, inherit grantor access, and append audit log."""
    assert org.id is not None and delegate_user.id is not None
    delegations = iam_repo.list_emergency_delegations_by_delegate(
        organization_id=org.id,
        delegate_user_id=delegate_user.id,
        delegate_email=delegate_user.email,
    )
    active_delegations = sorted(
        (
            d
            for d in delegations
            if d.organization_id == org.id and d.status == "active" and _delegate_matches_user(d, delegate_user)
        ),
        key=_delegation_sort_key,
    )
    if not active_delegations:
        raise SiloAccessDeniedError("Target not found.")

    candidates: list[tuple[bool, str, IamEmergencyDelegationRecord, IamUserRecord]] = []
    for delegation in active_delegations:
        grantor = iam_repo.get_user_by_id(delegation.grantor_user_id)
        if grantor is None or grantor.id is None or not grantor.is_active:
            continue
        grantor_roles = iam_repo.list_active_user_roles(grantor.id, organization_id=org.id, as_of=now)
        if not grantor_roles:
            continue
        resolved_pair = _resolve_delegation_eval_targets(
            building_repo=building_repo,
            org_id=org.id,
            delegation=delegation,
            silo_name=silo_name,
            mode_name=mode_name,
            building=building,
            apartment=apartment,
            lease=lease,
        )
        if resolved_pair is None:
            continue
        eval_targets, force_ro = resolved_pair
        if mode_name == "write" and force_ro:
            continue

        roles_by_name: dict[str, list[IamUserRoleRecord]] = defaultdict(list)
        for role_rec in grantor_roles:
            roles_by_name[role_rec.role].append(role_rec)

        for role_name, role_records in roles_by_name.items():
            role_force_ro = force_ro or (
                delegation.scope_type == "unit"
                and silo_name == "BUILDING_SILO"
                and role_name == "building_admin"
            )
            if mode_name == "write" and role_force_ro:
                continue
            eval_mode = "read" if role_force_ro else mode_name
            for eval_bld, eval_apt, eval_lease in eval_targets:
                try:
                    eff_role, grantor_is_ro = eval_grantor_role(
                        grantor, role_name, role_records, eval_bld, eval_apt, eval_lease, eval_mode
                    )
                except SiloAccessDeniedError:
                    continue
                effective_is_ro = grantor_is_ro or role_force_ro
                if mode_name == "write" and effective_is_ro:
                    continue
                candidates.append((effective_is_ro, eff_role, delegation, grantor))
                break

    if not candidates:
        raise SiloAccessDeniedError("Target not found.")

    best_is_ro, best_role, best_delegation, best_grantor = min(candidates, key=lambda item: item[0])
    entity_type, entity_uuid = _resolve_audit_entity(org, building, apartment, lease)
    iam_repo.append_audit_log(
        IamAuditLogRecord(
            organization_id=org.id,
            actor_user_id=delegate_user.id,
            actor_magic_link_id=None,
            ip_address=_normalize_ip(ip_address),
            action="break_glass_access",
            entity_type=entity_type,
            entity_uuid=entity_uuid,
            old_value_json=None,
            new_value_json={
                "silo": silo_name,
                "mode": mode_name,
                "effective_role": best_role,
                "is_read_only": best_is_ro,
                "via_break_glass": True,
                "delegation_uuid": best_delegation.public_uuid,
                "delegation_scope_type": best_delegation.scope_type,
                "delegation_scope_id": best_delegation.scope_id,
                "grantor_user_id": best_delegation.grantor_user_id,
                "grantor_user_uuid": best_grantor.public_uuid,
                "target": {
                    "building_uuid": building.public_uuid if building is not None else None,
                    "apartment_uuid": apartment.public_uuid if apartment is not None else None,
                    "lease_uuid": lease.public_uuid if lease is not None else None,
                },
            },
            created_at=now,
        )
    )
    return best_role, best_is_ro, best_delegation.public_uuid
