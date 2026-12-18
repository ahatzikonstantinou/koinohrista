"""Scope resolution and 3-Silo RBAC authorization helpers for ``IamAdminService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.domain.building import ApartmentRecord, BuildingRecord, LeaseRecord
from app.domain.iam import IamOrganizationRecord, IamUserRoleRecord
from app.iam._auth_helpers import ensure_utc
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import AccessMode, DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._iam_admin_helpers import (
    BUILDING_ADMIN_DELEGABLE_ROLES,
    BUILDING_ADMIN_MAGIC_LINK_ROLES,
    READ_ONLY_FORCED_ROLES,
    UNIT_OWNER_DELEGABLE_ROLES,
    UNIT_OWNER_LEASE_MAGIC_LINK_ROLES,
    UNIT_OWNER_UNIT_MAGIC_LINK_ROLES,
    IamAdminConflictError,
    IamAdminValidationError,
    RevokeRoleResult,
    RoleAssignmentView,
    count_other_active_org_admins,
    is_anonymized_user,
    revoke_related_magic_links_for_role,
    to_role_view,
    validate_role_name,
    validate_scope_type,
)
from app.services._property_auth import normalize_uuid_or_404


@dataclass(frozen=True, slots=True)
class ResolvedScope:
    """Resolved internal scope identifiers and policy target within an organization."""

    scope_type: str
    scope_id: int | None
    scope_uuid: str | None
    scope_label: str | None
    building: BuildingRecord | None = None
    apartment: ApartmentRecord | None = None
    lease: LeaseRecord | None = None

    def to_policy_target(self) -> PolicyTarget:
        return PolicyTarget(
            building_uuid=self.building.public_uuid if self.building is not None else None,
            apartment_uuid=self.apartment.public_uuid if self.apartment is not None else None,
            lease_uuid=self.lease.public_uuid if self.lease is not None else None,
        )


def resolve_scope_by_uuid(
    *, org: IamOrganizationRecord, building_repo: BuildingRepositoryPort, scope_type: str, scope_uuid: str | None,
) -> ResolvedScope:
    """Resolve ``(scope_type, scope_uuid)`` within ``org`` or raise 404 Zero Enumeration."""
    assert org.id is not None
    clean_type = validate_scope_type(scope_type)
    if clean_type == "organization":
        if scope_uuid is not None and scope_uuid.strip() and normalize_uuid_or_404(scope_uuid) != org.public_uuid:
            raise SiloAccessDeniedError("Target not found.")
        return ResolvedScope("organization", None, org.public_uuid, org.name)

    clean_uuid = normalize_uuid_or_404(scope_uuid)
    if clean_type == "building":
        bld = building_repo.get_building_by_uuid(clean_uuid, organization_id=org.id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")
        return ResolvedScope("building", bld.id, bld.public_uuid, bld.name, building=bld)

    if clean_type == "unit":
        apt = building_repo.get_apartment_by_uuid(clean_uuid, organization_id=org.id)
        if apt is None or apt.id is None or not apt.is_active:
            raise SiloAccessDeniedError("Target not found.")
        bld = building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
        if bld is None or bld.id is None or not bld.is_active:
            raise SiloAccessDeniedError("Target not found.")
        return ResolvedScope("unit", apt.id, apt.public_uuid, f"{bld.name} — {apt.name}", building=bld, apartment=apt)

    lease = building_repo.get_lease_by_uuid(clean_uuid, organization_id=org.id)
    if lease is None or lease.id is None:
        raise SiloAccessDeniedError("Target not found.")
    apt = building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org.id)
    if apt is None or apt.id is None or not apt.is_active:
        raise SiloAccessDeniedError("Target not found.")
    bld = building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
    if bld is None or bld.id is None or not bld.is_active:
        raise SiloAccessDeniedError("Target not found.")
    label = f"{bld.name} — {apt.name} ({lease.start_date.isoformat()})"
    return ResolvedScope("lease", lease.id, lease.public_uuid, label, building=bld, apartment=apt, lease=lease)


def resolve_scope_by_id(
    *, org: IamOrganizationRecord, building_repo: BuildingRepositoryPort, scope_type: str, scope_id: int | None,
) -> ResolvedScope:
    """Resolve an already persisted ``(scope_type, scope_id)`` into UUID/label."""
    assert org.id is not None
    if scope_type == "organization":
        return ResolvedScope("organization", None, org.public_uuid, org.name)
    if scope_id is None:
        raise SiloAccessDeniedError("Target not found.")
    if scope_type == "building":
        bld = building_repo.get_building_by_id(scope_id, organization_id=org.id)
        if bld is None or bld.id is None:
            return ResolvedScope("building", scope_id, None, None)
        return ResolvedScope("building", bld.id, bld.public_uuid, bld.name, building=bld)
    if scope_type == "unit":
        apt = building_repo.get_apartment_by_id(scope_id, organization_id=org.id)
        if apt is None or apt.id is None:
            return ResolvedScope("unit", scope_id, None, None)
        bld = building_repo.get_building_by_id(apt.building_id, organization_id=org.id)
        label = f"{bld.name} — {apt.name}" if bld is not None else apt.name
        return ResolvedScope("unit", apt.id, apt.public_uuid, label, building=bld, apartment=apt)
    if scope_type == "lease":
        lease = building_repo.get_lease_by_id(scope_id, organization_id=org.id)
        if lease is None or lease.id is None:
            return ResolvedScope("lease", scope_id, None, None)
        apt = building_repo.get_apartment_by_id(lease.apartment_id, organization_id=org.id)
        bld = building_repo.get_building_by_id(apt.building_id, organization_id=org.id) if apt is not None else None
        prefix = f"{bld.name} — {apt.name}" if (bld is not None and apt is not None) else (apt.name if apt else "")
        label = f"{prefix} ({lease.start_date.isoformat()})".strip()
        return ResolvedScope("lease", lease.id, lease.public_uuid, label, building=bld, apartment=apt, lease=lease)
    raise SiloAccessDeniedError("Target not found.")


def authorize_actor_for_role_mutation(
    *, actor: ActorContext, acting_role: str, policy_engine: SiloPolicyEngine,
    target_role: str, resolved: ResolvedScope, now: datetime, ip_address: str | None,
) -> None:
    """Enforce 3-Silo delegation bounds for ``grant_role`` and ``revoke_role``."""
    if acting_role == "org_admin":
        if target_role == "org_admin" and resolved.scope_type != "organization":
            raise IamAdminValidationError("org_admin role must be scoped to 'organization'.")
        return
    if acting_role == "building_admin":
        if target_role not in BUILDING_ADMIN_DELEGABLE_ROLES or resolved.scope_type not in {"building", "unit"}:
            raise SiloAccessDeniedError("Target not found.")
        policy_engine.evaluate(
            actor, silo=DataSilo.BUILDING_SILO, target=resolved.to_policy_target(),
            mode=AccessMode.WRITE, as_of=now, ip_address=ip_address,
        )
        return
    if acting_role == "unit_owner":
        if target_role not in UNIT_OWNER_DELEGABLE_ROLES:
            raise SiloAccessDeniedError("Target not found.")
        allowed_scopes = {"unit", "lease"} if target_role == "tenant" else {"unit"}
        if resolved.scope_type not in allowed_scopes:
            raise SiloAccessDeniedError("Target not found.")
        policy_engine.evaluate(
            actor, silo=DataSilo.OWNERSHIP_SILO, target=resolved.to_policy_target(),
            mode=AccessMode.WRITE, as_of=now, ip_address=ip_address,
        )
        return
    raise SiloAccessDeniedError("Insufficient permissions to manage roles.")


def authorize_actor_for_magic_link(
    *, actor: ActorContext, acting_role: str, policy_engine: SiloPolicyEngine,
    resolved: ResolvedScope, declared_role: str | None, mode: AccessMode,
    now: datetime, ip_address: str | None,
) -> None:
    """Enforce 3-Silo authorization for listing, issuing, rotating, or revoking magic links."""
    if acting_role == "org_admin":
        return
    if acting_role == "building_admin":
        if resolved.scope_type not in {"building", "unit"}:
            raise SiloAccessDeniedError("Target not found.")
        if declared_role is not None and declared_role not in BUILDING_ADMIN_MAGIC_LINK_ROLES:
            raise SiloAccessDeniedError("Target not found.")
        policy_engine.evaluate(
            actor, silo=DataSilo.BUILDING_SILO, target=resolved.to_policy_target(),
            mode=mode, as_of=now, ip_address=ip_address,
        )
        return
    if acting_role == "unit_owner":
        if resolved.scope_type == "lease":
            if declared_role is not None and declared_role not in UNIT_OWNER_LEASE_MAGIC_LINK_ROLES:
                raise SiloAccessDeniedError("Target not found.")
        elif resolved.scope_type == "unit":
            if declared_role is not None and declared_role not in UNIT_OWNER_UNIT_MAGIC_LINK_ROLES:
                raise SiloAccessDeniedError("Target not found.")
        else:
            raise SiloAccessDeniedError("Target not found.")
        policy_engine.evaluate(
            actor, silo=DataSilo.OWNERSHIP_SILO, target=resolved.to_policy_target(),
            mode=mode, as_of=now, ip_address=ip_address,
        )
        return
    raise SiloAccessDeniedError("Insufficient permissions to manage magic links.")


class _IamAdminRolesMixin:
    """Silo-scoped role delegation methods (``grant_role``, ``revoke_role``) for ``IamAdminService``."""

    def grant_role(
        self, actor: ActorContext, *, user_uuid: str, role: str,
        scope_type: str = "organization", scope_uuid: str | None = None,
        is_read_only: bool = False, expires_at: datetime | None = None,
        ip_address: str | None = None, as_of: datetime | None = None,
    ) -> RoleAssignmentView:
        """Grant a Silo-scoped RBAC role (``org_admin``, ``building_admin``, or ``unit_owner``)."""
        now = self._now(as_of)
        org, acting_user, acting_role = self._resolve_actor(actor, now=now, require_write=True)
        assert org.id is not None and acting_user.id is not None

        target_user = self._require_org_member(org.id, user_uuid)
        assert target_user.id is not None
        if is_anonymized_user(target_user):
            raise IamAdminValidationError("Cannot grant roles to an anonymized user.")

        clean_role = validate_role_name(role)
        resolved = resolve_scope_by_uuid(org=org, building_repo=self._building_repo, scope_type=scope_type, scope_uuid=scope_uuid)
        authorize_actor_for_role_mutation(
            actor=actor, acting_role=acting_role, policy_engine=self._policy_engine,
            target_role=clean_role, resolved=resolved, now=now, ip_address=ip_address,
        )

        clean_exp = ensure_utc(expires_at) if expires_at is not None else None
        if clean_exp is not None and clean_exp <= now:
            raise IamAdminValidationError("expires_at must be in the future.")

        existing = self._iam_repo.list_active_user_roles(target_user.id, organization_id=org.id, as_of=now)
        if any(r.role == clean_role and r.scope_type == resolved.scope_type and r.scope_id == resolved.scope_id for r in existing):
            raise IamAdminConflictError("User already holds this active role in the target scope.")

        eff_ro = True if clean_role in READ_ONLY_FORCED_ROLES else bool(is_read_only)
        created = self._iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org.id, user_id=target_user.id,
                scope_type=resolved.scope_type, scope_id=resolved.scope_id,
                role=clean_role, is_read_only=eff_ro,
                granted_by_user_id=acting_user.id, expires_at=clean_exp,
            )
        )
        self._audit(
            org_id=org.id, actor_user_id=acting_user.id,
            action="role_granted", entity_type="user_role", entity_uuid=target_user.public_uuid,
            new_val={
                "role_id": created.id, "user_uuid": target_user.public_uuid, "role": clean_role,
                "scope_type": resolved.scope_type, "scope_uuid": resolved.scope_uuid, "is_read_only": eff_ro,
            },
            ip_address=ip_address, now=now,
        )
        return to_role_view(
            created, org=org, user_uuid=target_user.public_uuid,
            scope_uuid=resolved.scope_uuid, scope_label=resolved.scope_label,
        )

    def revoke_role(
        self, actor: ActorContext, role_id: int, *,
        reason: str | None = None, ip_address: str | None = None, as_of: datetime | None = None,
    ) -> RevokeRoleResult:
        """Revoke a scoped role and auto-revoke related active magic links."""
        now = self._now(as_of)
        org, acting_user, acting_role = self._resolve_actor(actor, now=now, require_write=True)
        assert org.id is not None and acting_user.id is not None

        role_rec = self._iam_repo.get_user_role_by_id(role_id, organization_id=org.id)
        if role_rec is None:
            raise SiloAccessDeniedError("Target not found.")
        if role_rec.revoked_at is not None:
            raise IamAdminConflictError("Role has already been revoked.")

        resolved = resolve_scope_by_id(org=org, building_repo=self._building_repo, scope_type=role_rec.scope_type, scope_id=role_rec.scope_id)
        authorize_actor_for_role_mutation(
            actor=actor, acting_role=acting_role, policy_engine=self._policy_engine,
            target_role=role_rec.role, resolved=resolved, now=now, ip_address=ip_address,
        )

        if role_rec.role == "org_admin" and role_rec.scope_type == "organization":
            if count_other_active_org_admins(self._iam_repo, org_id=org.id, exclude_user_id=role_rec.user_id, as_of=now) == 0:
                raise IamAdminConflictError("Cannot revoke the last active organization admin role.", error_key="errors.last_org_admin")

        clean_reason = reason.strip()[:255] if isinstance(reason, str) and reason.strip() else "revoked_by_admin"
        revoked = self._iam_repo.revoke_user_role(role_id, organization_id=org.id, revocation_reason=clean_reason, revoked_at=now)
        assert revoked is not None
        auto_revoked_links = revoke_related_magic_links_for_role(self._iam_repo, org_id=org.id, revoked_role=revoked, now=now)

        target_user = self._iam_repo.get_user_by_id(revoked.user_id)
        target_uuid = target_user.public_uuid if target_user is not None else ""
        self._audit(
            org_id=org.id, actor_user_id=acting_user.id,
            action="role_revoked", entity_type="user_role", entity_uuid=target_uuid,
            old_val={"role_id": role_id, "role": revoked.role, "scope_type": revoked.scope_type, "scope_uuid": resolved.scope_uuid},
            new_val={"revocation_reason": clean_reason, "auto_revoked_magic_links_count": auto_revoked_links},
            ip_address=ip_address, now=now,
        )
        return RevokeRoleResult(
            role=to_role_view(
                revoked, org=org, user_uuid=target_uuid,
                scope_uuid=resolved.scope_uuid, scope_label=resolved.scope_label,
            ),
            revoked_magic_links_count=auto_revoked_links,
        )
