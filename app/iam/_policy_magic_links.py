"""Internal pure magic-link policy evaluation helpers for ``SiloPolicyEngine``.

Zero SQLAlchemy or FastAPI imports; depends only on repository ports and ``app.iam.interfaces``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Any

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord, UnitOwnerRecord
from app.domain.iam import IamOrganizationRecord, IamUserRecord, IamUserRoleRecord
from app.iam._auth_helpers import ensure_utc
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

_VALID_SCOPE_TYPES = frozenset({"organization", "building", "unit", "lease"})
_OWNER_ROLES = frozenset({"unit_owner", "co_owner"})
_ACTIVE_OWNERSHIP_TYPES = frozenset({"full_ownership", "usufruct"})
_MAGIC_LINK_WRITE_ACTIONS = frozenset(
    {
        "*",
        "write",
        "read_write",
        "upload_receipt",
        "submit_payment",
        "complete_task",
        "mark_completed",
        "update",
    }
)


def _is_positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _parse_iso_utc(value: Any) -> datetime:
    if isinstance(value, datetime):
        return ensure_utc(value)
    if isinstance(value, str):
        try:
            return ensure_utc(datetime.fromisoformat(value))
        except ValueError as exc:
            raise SiloAccessDeniedError("Invalid magic link expiration format.") from exc
    raise SiloAccessDeniedError("Invalid magic link expiration value.")


def is_magic_link_read_only(permissions: dict[str, Any]) -> bool:
    """Return True unless the magic-link permissions explicitly allow write actions."""
    if permissions.get("is_read_only") is True or permissions.get("read_only") is True:
        return True
    mode_val = str(permissions.get("mode", "")).strip().lower()
    if mode_val == "read":
        return True
    if (
        mode_val in {"write", "read_write"}
        or permissions.get("allow_write") is True
        or permissions.get("is_read_only") is False
        or permissions.get("read_only") is False
    ):
        return False
    actions = permissions.get("actions")
    if isinstance(actions, (list, tuple, set)):
        normalized = {str(item).strip().lower() for item in actions}
        if normalized & _MAGIC_LINK_WRITE_ACTIONS:
            return False
    return True


def _user_ownerships(
    building_repo: BuildingRepositoryPort,
    org_id: int,
    apartment_id: int,
    user_id: int,
    on_date: date,
) -> list[UnitOwnerRecord]:
    owners = building_repo.list_unit_owners_for_apartment(
        apartment_id, organization_id=org_id, active_only=True, on_date=on_date
    )
    return [owner for owner in owners if owner.user_id == user_id]


def evaluate_magic_link_policy(
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    actor: ActorContext,
    org: IamOrganizationRecord,
    silo_name: str,
    building: BuildingRecord | None,
    apartment: ApartmentRecord | None,
    lease: LeaseRecord | None,
    now: datetime,
    required_action: str | None,
    eval_linked_org_roles: Callable[[IamUserRecord, list[IamUserRoleRecord]], bool],
) -> bool:
    """Validate magic-link scope/revocation/permissions and return effective ``is_read_only``."""
    assert org.id is not None
    scope = actor.magic_link_scope
    if not isinstance(scope, dict):
        raise SiloAccessDeniedError("Missing magic link scope.")

    scope_type, scope_id = scope.get("scope_type"), scope.get("scope_id")
    if scope_type not in _VALID_SCOPE_TYPES or (
        scope_type != "organization" and not _is_positive_int(scope_id)
    ):
        raise SiloAccessDeniedError("Invalid magic link scope.")
    if scope.get("expires_at") is not None and _parse_iso_utc(scope["expires_at"]) <= now:
        raise SiloAccessDeniedError("Magic link has expired.")

    if (ml_uuid := scope.get("magic_link_uuid")) is not None:
        ml = iam_repo.get_magic_link_by_uuid(str(ml_uuid), organization_id=org.id)
        if (
            ml is None
            or ml.revoked_at is not None
            or ensure_utc(ml.expires_at) <= now
            or ml.scope_type != scope_type
            or ml.scope_id != scope_id
        ):
            raise SiloAccessDeniedError("Magic link is invalid, expired, or revoked.")

    linked_user: IamUserRecord | None = None
    if actor.user_uuid is not None:
        if not actor.user_uuid.strip():
            raise SiloAccessDeniedError("Target not found.")
        linked_user = iam_repo.get_user_by_uuid(actor.user_uuid)
        if linked_user is None or linked_user.id is None or not linked_user.is_active:
            raise SiloAccessDeniedError("Target not found.")

    permissions = scope.get("permissions") or {}
    if not isinstance(permissions, dict):
        raise SiloAccessDeniedError("Invalid magic link permissions.")
    declared_role = permissions.get("role")
    if isinstance(declared_role, str) and declared_role.strip():
        if declared_role.strip() != actor.active_role:
            raise SiloAccessDeniedError("Magic link role mismatch.")
    if required_action is not None and isinstance(permissions.get("actions"), (list, tuple, set)):
        if required_action not in permissions["actions"] and "*" not in permissions["actions"]:
            raise SiloAccessDeniedError("Magic link action not permitted.")

    link_ro = is_magic_link_read_only(permissions)
    role_ro = _authorize_magic_link_scope(
        iam_repo=iam_repo,
        building_repo=building_repo,
        org_id=org.id,
        scope_type=scope_type,
        scope_id=scope_id,
        active_role=actor.active_role,
        linked_user=linked_user,
        silo_name=silo_name,
        building=building,
        apartment=apartment,
        lease=lease,
        now=now,
        eval_linked_org_roles=eval_linked_org_roles,
    )
    return link_ro or role_ro


def _authorize_magic_link_scope(
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    scope_type: str,
    scope_id: int | None,
    active_role: str,
    linked_user: IamUserRecord | None,
    silo_name: str,
    building: BuildingRecord | None,
    apartment: ApartmentRecord | None,
    lease: LeaseRecord | None,
    now: datetime,
    eval_linked_org_roles: Callable[[IamUserRecord, list[IamUserRoleRecord]], bool],
) -> bool:
    is_empty = building is None and apartment is None and lease is None
    if is_empty and scope_type != "organization":
        raise SiloAccessDeniedError("Scoped magic link requires a matching target.")

    if scope_type == "lease":
        if active_role not in {"tenant", "magic_link"} or silo_name != "TENANCY_SILO":
            raise SiloAccessDeniedError("Magic link cannot access this silo.")
        if lease is None or lease.id != scope_id:
            raise SiloAccessDeniedError("Target not found.")
        return False

    if scope_type == "unit":
        assert scope_id is not None
        return _authorize_unit_magic_link(
            building_repo=building_repo,
            org_id=org_id,
            unit_id=scope_id,
            active_role=active_role,
            linked_user=linked_user,
            silo_name=silo_name,
            building=building,
            apartment=apartment,
            lease=lease,
            on_date=now.date(),
        )

    if scope_type == "building":
        assert scope_id is not None
        if silo_name != "BUILDING_SILO" or building is None or building.id != scope_id:
            raise SiloAccessDeniedError("Target not found.")
        if active_role in {"building_admin", "field_staff", "magic_link"}:
            return False
        if active_role == "accountant":
            return True
        if active_role in _OWNER_ROLES and linked_user is not None and linked_user.id is not None:
            apts = building_repo.list_apartments_for_building(
                scope_id, organization_id=org_id, active_only=True
            )
            if any(
                a.id is not None and _user_ownerships(building_repo, org_id, a.id, linked_user.id, now.date())
                for a in apts
            ):
                return True
        raise SiloAccessDeniedError("Target not found.")

    # scope_type == "organization"
    if linked_user is None or linked_user.id is None:
        if active_role == "accountant" and silo_name == "BUILDING_SILO":
            return True
        raise SiloAccessDeniedError("Organization magic link requires a linked user.")
    roles = [
        r
        for r in iam_repo.list_active_user_roles(linked_user.id, organization_id=org_id, as_of=now)
        if r.role == active_role
    ]
    if not roles:
        raise SiloAccessDeniedError("Linked user lacks matching active role.")
    return eval_linked_org_roles(linked_user, roles)


def _authorize_unit_magic_link(
    *,
    building_repo: BuildingRepositoryPort,
    org_id: int,
    unit_id: int,
    active_role: str,
    linked_user: IamUserRecord | None,
    silo_name: str,
    building: BuildingRecord | None,
    apartment: ApartmentRecord | None,
    lease: LeaseRecord | None,
    on_date: date,
) -> bool:
    unit = building_repo.get_apartment_by_id(unit_id, organization_id=org_id)
    if unit is None:
        raise SiloAccessDeniedError("Target not found.")

    if active_role in (_OWNER_ROLES | {"property_manager"}):
        if silo_name == "BUILDING_SILO":
            if (
                building is None
                or building.id != unit.building_id
                or (apartment is not None and apartment.id != unit_id)
            ):
                raise SiloAccessDeniedError("Target not found.")
            return True
        if apartment is None or apartment.id != unit_id:
            raise SiloAccessDeniedError("Target not found.")
        if silo_name == "TENANCY_SILO":
            return True
        if active_role in _OWNER_ROLES and linked_user is not None and linked_user.id is not None:
            owners = _user_ownerships(building_repo, org_id, unit_id, linked_user.id, on_date)
            if not owners:
                raise SiloAccessDeniedError("Target not found.")
            return not any(o.ownership_type in _ACTIVE_OWNERSHIP_TYPES for o in owners)
        return False

    if active_role in {"field_staff", "magic_link"}:
        if silo_name != "BUILDING_SILO" or apartment is None or apartment.id != unit_id:
            raise SiloAccessDeniedError("Target not found.")
        return False

    if active_role == "accountant":
        if silo_name == "OWNERSHIP_SILO" and apartment is not None and apartment.id == unit_id:
            return True
        if (
            silo_name == "BUILDING_SILO"
            and building is not None
            and building.id == unit.building_id
            and (apartment is None or apartment.id == unit_id)
        ):
            return True
        raise SiloAccessDeniedError("Target not found.")

    if active_role == "agent" and silo_name == "OWNERSHIP_SILO" and apartment is not None and apartment.id == unit_id:
        return True

    if active_role == "tenant" and silo_name == "TENANCY_SILO" and lease is not None and lease.apartment_id == unit_id:
        return False

    raise SiloAccessDeniedError("Cross-silo access denied.")
