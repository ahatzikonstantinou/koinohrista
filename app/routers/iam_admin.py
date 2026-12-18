"""FastAPI v2 IAM Administration Router (``/api/v2/iam/*``).

All routes are synchronous ``def`` endpoints executed in FastAPI's threadpool,
enforcing 3-Silo RBAC + Zero Enumeration (HTTP 404) via ``SiloPolicyEngine``,
GDPR user anonymization, Invite-to-Claim, Magic Link rotation, and SaaS grace periods.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.iam.dependencies import (
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_silo_policy_engine,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.iam.subscription_guard import SubscriptionRequiredError
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.schemas.settings import (
    GrantGracePeriodRequest,
    GrantGracePeriodResponse,
    IamAnonymizeUserResponse,
    IamCreateUserResponse,
    IamInviteRotateRequest,
    IamIssuedMagicLinkOut,
    IamMagicLinkIssueRequest,
    IamMagicLinkMetaOut,
    IamMagicLinkRevokeResponse,
    IamMagicLinkRotateRequest,
    IamMagicLinksListResponse,
    IamOrganizationUserOut,
    IamRevokeRoleResponse,
    IamRoleAssignmentOut,
    IamRoleGrantRequest,
    IamUserCreateRequest,
    IamUsersListResponse,
    IamUserUpdateRequest,
)
from app.services import (
    FirstRunSetupService,
    IamAdminError,
    IamAdminService,
    SetupError,
)
from app.services._iam_admin_helpers import (
    IssuedMagicLinkView,
    MagicLinkMetaView,
    OrganizationUserView,
    RoleAssignmentView,
    RoleGrantSpec,
)
from app.routers._iam_platform_org_routes import router as platform_org_router

router = APIRouter(prefix="/api/v2/iam", tags=["iam-admin-v2"])
router.include_router(platform_org_router)


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _handle_iam_error(exc: Exception) -> HTTPException:
    if isinstance(exc, SiloAccessDeniedError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    if isinstance(exc, SubscriptionRequiredError):
        return HTTPException(status_code=status.HTTP_402_PAYMENT_REQUIRED, detail=str(exc))
    if isinstance(exc, (IamAdminError, SetupError)):
        return HTTPException(status_code=exc.http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _role_to_out(view: RoleAssignmentView) -> IamRoleAssignmentOut:
    return IamRoleAssignmentOut(
        role_id=view.role_id,
        user_uuid=view.user_uuid,
        organization_uuid=view.organization_uuid,
        scope_type=view.scope_type,
        scope_uuid=view.scope_uuid,
        scope_label=view.scope_label,
        role=view.role,
        is_read_only=view.is_read_only,
        expires_at=view.expires_at,
        revoked_at=view.revoked_at,
        created_at=view.created_at,
    )


def _link_meta_to_out(view: MagicLinkMetaView) -> IamMagicLinkMetaOut:
    return IamMagicLinkMetaOut(
        magic_link_uuid=view.magic_link_uuid,
        organization_uuid=view.organization_uuid,
        user_uuid=view.user_uuid,
        scope_type=view.scope_type,
        scope_uuid=view.scope_uuid,
        scope_label=view.scope_label,
        role=view.role,
        is_read_only=view.is_read_only,
        is_invite_claim=view.is_invite_claim,
        expires_at=view.expires_at,
        revoked_at=view.revoked_at,
        created_at=view.created_at,
    )


def _issued_link_to_out(view: IssuedMagicLinkView) -> IamIssuedMagicLinkOut:
    return IamIssuedMagicLinkOut(
        meta=IamMagicLinkMetaOut(
            magic_link_uuid=view.magic_link_uuid,
            organization_uuid=view.organization_uuid,
            user_uuid=view.user_uuid,
            scope_type=view.scope_type,
            scope_uuid=view.scope_uuid,
            scope_label=view.scope_label,
            role=view.role,
            is_read_only=view.is_read_only,
            is_invite_claim=view.is_invite_claim,
            expires_at=view.expires_at,
            revoked_at=None,
            created_at=None,
        ),
        magic_link_url=view.magic_link_url,
        raw_token=view.raw_token,
    )


def _user_to_out(view: OrganizationUserView) -> IamOrganizationUserOut:
    return IamOrganizationUserOut(
        public_uuid=view.user_uuid,
        email=view.email,
        phone_e164=view.phone_e164,
        ui_language=view.ui_language,
        is_active=view.is_active,
        is_platform_admin=view.is_platform_admin,
        is_anonymized=view.is_anonymized,
        has_password=view.has_password,
        totp_enabled=view.totp_enabled,
        last_active_at=view.last_active_at,
        created_at=view.created_at,
        roles=[_role_to_out(r) for r in view.roles],
        magic_links=[_link_meta_to_out(link) for link in view.active_magic_links],
        pending_invite_status=view.pending_invite_status,
    )


@router.get("/users", response_model=IamUsersListResponse)
def list_iam_users(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    include_inactive: bool = Query(default=False),
) -> IamUsersListResponse:
    """List organization users with active roles and magic-link metadata (``org_admin`` only)."""
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        users = svc.list_organization_users(actor, include_inactive=include_inactive)
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return IamUsersListResponse(users=[_user_to_out(u) for u in users])


@router.post("/users", response_model=IamCreateUserResponse, status_code=status.HTTP_201_CREATED)
def create_iam_user(
    request: Request,
    payload: IamUserCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> IamCreateUserResponse:
    """Create an organization user with password or 7-day Invite-to-Claim magic link."""
    if payload.send_invite and payload.password is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Cannot provide both password and send_invite=True.",
        )
    effective_password = None if payload.send_invite else payload.password
    role_specs = [
        RoleGrantSpec(
            role=item.role,
            scope_type=item.scope_type,
            scope_uuid=item.scope_uuid,
            is_read_only=item.is_read_only,
            expires_at=item.expires_at,
        )
        for item in payload.roles
    ]
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        res = svc.create_user(
            actor,
            email=payload.email,
            password=effective_password,
            roles=role_specs,
            ui_language=payload.ui_language,
            phone_e164=payload.phone_e164,
            invite_ttl_days=payload.invite_ttl_days,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return IamCreateUserResponse(
        user=_user_to_out(res.user),
        invite=_issued_link_to_out(res.invite_link) if res.invite_link is not None else None,
    )


@router.patch("/users/{user_uuid}", response_model=IamOrganizationUserOut)
def update_iam_user(
    request: Request,
    user_uuid: str,
    payload: IamUserUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> IamOrganizationUserOut:
    """Activate or deactivate an organization user (protects last active ``org_admin``)."""
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        user_view = svc.set_user_active(
            actor,
            user_uuid,
            is_active=payload.is_active,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return _user_to_out(user_view)


@router.delete("/users/{user_uuid}", response_model=IamAnonymizeUserResponse)
def anonymize_iam_user(
    request: Request,
    user_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> IamAnonymizeUserResponse:
    """GDPR-anonymize a user's PII/credentials and revoke all roles, sessions, and links."""
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        res = svc.anonymize_user_gdpr(actor, user_uuid, ip_address=_client_ip(request))
        db.commit()
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return IamAnonymizeUserResponse(
        user_uuid=res.user_uuid,
        anonymized_email=res.anonymized_email,
        revoked_roles_count=res.revoked_roles_count,
        revoked_sessions_count=res.revoked_sessions_count,
        revoked_magic_links_count=res.revoked_magic_links_count,
    )


@router.post("/users/{user_uuid}/invite-rotate", response_model=IamIssuedMagicLinkOut)
def rotate_iam_user_invite(
    request: Request,
    user_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    payload: IamInviteRotateRequest = Body(default_factory=IamInviteRotateRequest),
) -> IamIssuedMagicLinkOut:
    """Revoke previous invite links and issue a fresh Invite-to-Claim URL."""
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        res = svc.rotate_user_invite(
            actor,
            user_uuid,
            ttl_days=payload.ttl_days,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return _issued_link_to_out(res)


@router.post("/roles", response_model=IamRoleAssignmentOut, status_code=status.HTTP_201_CREATED)
def grant_iam_role(
    request: Request,
    payload: IamRoleGrantRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> IamRoleAssignmentOut:
    """Grant a 3-Silo RBAC role delegation."""
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        res = svc.grant_role(
            actor,
            user_uuid=payload.user_uuid,
            role=payload.role,
            scope_type=payload.scope_type,
            scope_uuid=payload.scope_uuid,
            is_read_only=payload.is_read_only,
            expires_at=payload.expires_at,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return _role_to_out(res)


@router.delete("/roles/{role_id}", response_model=IamRevokeRoleResponse)
def revoke_iam_role(
    request: Request,
    role_id: int,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    reason: str | None = Query(default=None),
) -> IamRevokeRoleResponse:
    """Revoke a scoped role and auto-revoke related magic links."""
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        res = svc.revoke_role(actor, role_id, reason=reason, ip_address=_client_ip(request))
        db.commit()
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return IamRevokeRoleResponse(
        role_id=res.role.role_id,
        revoked=True,
        revoked_magic_links_count=res.revoked_magic_links_count,
    )


@router.get("/magic-links", response_model=IamMagicLinksListResponse)
def list_iam_magic_links(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    user_uuid: str | None = Query(default=None),
    include_inactive: bool = Query(default=False),
) -> IamMagicLinksListResponse:
    """List Silo-authorized magic-link metadata (never exposes tokens)."""
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        links = svc.list_magic_links(actor, user_uuid=user_uuid, include_inactive=include_inactive)
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return IamMagicLinksListResponse(magic_links=[_link_meta_to_out(item) for item in links])


@router.post("/magic-links", response_model=IamIssuedMagicLinkOut, status_code=status.HTTP_201_CREATED)
def issue_iam_magic_link(
    request: Request,
    payload: IamMagicLinkIssueRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> IamIssuedMagicLinkOut:
    """Issue a Silo-authorized 256-bit magic link, returning the raw URL once."""
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        res = svc.issue_magic_link(
            actor,
            scope_type=payload.scope_type,
            scope_uuid=payload.scope_uuid,
            role=payload.role,
            user_uuid=payload.user_uuid,
            is_read_only=payload.is_read_only,
            ttl_days=payload.ttl_days,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return _issued_link_to_out(res)


@router.post("/magic-links/{link_uuid}/rotate", response_model=IamIssuedMagicLinkOut)
def rotate_iam_magic_link(
    request: Request,
    link_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
    payload: IamMagicLinkRotateRequest = Body(default_factory=IamMagicLinkRotateRequest),
) -> IamIssuedMagicLinkOut:
    """1-click revoke of old magic link + issuance of fresh replacement link."""
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        res = svc.rotate_magic_link(
            actor,
            link_uuid,
            ttl_days=payload.ttl_days,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return _issued_link_to_out(res)


@router.post("/magic-links/{link_uuid}/revoke", response_model=IamMagicLinkRevokeResponse)
def revoke_iam_magic_link(
    request: Request,
    link_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    policy_engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
) -> IamMagicLinkRevokeResponse:
    """Revoke an active magic link or invite link."""
    svc = IamAdminService(iam_repo, building_repo, policy_engine=policy_engine)
    try:
        res = svc.revoke_magic_link(actor, link_uuid, ip_address=_client_ip(request))
        db.commit()
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return IamMagicLinkRevokeResponse(magic_link_uuid=res.magic_link_uuid, revoked=True)


@router.post("/organizations/{org_uuid}/grant-grace-period", response_model=GrantGracePeriodResponse)
def grant_organization_grace_period(
    request: Request,
    org_uuid: str,
    payload: GrantGracePeriodRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> GrantGracePeriodResponse:
    """Grant a temporary SaaS grace period to an organization (``is_platform_admin`` only)."""
    svc = FirstRunSetupService(iam_repo)
    try:
        res = svc.grant_grace_period(
            org_uuid,
            days=payload.days,
            reason=payload.reason,
            actor=actor,
            via_cli=False,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_iam_error(exc) from exc
    return GrantGracePeriodResponse(
        organization_uuid=res.organization.public_uuid,
        subscription_status=res.organization.subscription_status,
        grace_ends_at=res.grace_ends_at,
    )


