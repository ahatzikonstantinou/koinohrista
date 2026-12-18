"""Lifecycle operations for platform organization activation state."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime

from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam.crypto import get_field_crypto_service
from app.iam.interfaces import ActorContext
from app.services._platform_org_helpers import (
    PlatformOrgConflictError,
    PlatformOrgGrantSelfAdminResult,
    PlatformOrgNotFoundError,
    PlatformOrgReactivateResult,
    normalize_uuid,
    verify_platform_org_step_up,
)


def reactivate_organization(
    service,
    actor: ActorContext | IamUserRecord,
    organization_uuid: str,
    *,
    totp_code: str | None = None,
    current_password: str | None = None,
    ip_address: str | None = None,
    as_of: datetime | None = None,
) -> PlatformOrgReactivateResult:
    platform_admin = service._require_platform_actor(actor)
    org = service._iam_repo.get_organization_by_uuid(normalize_uuid(organization_uuid))
    if org is None or org.id is None:
        raise PlatformOrgNotFoundError("Organization not found.")
    if org.is_active:
        raise PlatformOrgConflictError("The organization is already active.")
    now = service._now(as_of)
    crypto = (
        (service._crypto or get_field_crypto_service())
        if platform_admin.totp_secret_enc
        else None
    )
    verify_platform_org_step_up(
        platform_admin,
        crypto_service=crypto,
        password_service=service._passwords,
        totp_code=totp_code,
        current_password=current_password,
        now=now,
    )
    reactivated = service._iam_repo.update_organization(replace(org, is_active=True))
    if reactivated is None:
        raise PlatformOrgNotFoundError("Organization not found.")
    service._audit(
        org_id=org.id,
        actor_user_id=platform_admin.id,
        action="platform_org_reactivated",
        entity_uuid=org.public_uuid,
        old_val={"is_active": False},
        new_val={"is_active": True},
        ip_address=ip_address,
        now=now,
    )
    return PlatformOrgReactivateResult(
        organization=reactivated,
        reactivated_at=now,
    )


def grant_self_admin(
    service,
    actor: ActorContext | IamUserRecord,
    organization_uuid: str,
    *,
    ip_address: str | None = None,
    as_of: datetime | None = None,
) -> PlatformOrgGrantSelfAdminResult:
    platform_admin = service._require_platform_actor(actor)
    org = service._require_org(organization_uuid)
    assert org.id is not None
    now = service._now(as_of)
    active_roles = service._iam_repo.list_active_user_roles(
        platform_admin.id, organization_id=org.id, as_of=now
    )
    existing = next(
        (
            role
            for role in active_roles
            if role.role == "org_admin" and role.scope_type == "organization"
        ),
        None,
    )
    role = existing or service._iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=platform_admin.id,
            scope_type="organization",
            role="org_admin",
            granted_by_user_id=platform_admin.id,
        )
    )
    service._audit(
        org_id=org.id,
        actor_user_id=platform_admin.id,
        action="platform_admin_self_granted_org_admin",
        entity_uuid=org.public_uuid,
        new_val={"role": role.role, "scope_type": role.scope_type},
        ip_address=ip_address,
        now=now,
    )
    return PlatformOrgGrantSelfAdminResult(organization=org, role=role)
