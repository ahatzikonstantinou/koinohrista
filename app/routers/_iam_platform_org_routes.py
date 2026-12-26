"""Thin platform organization routes mounted by ``iam_admin.py``."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.iam._auth_helpers import utcnow
from app.iam.dependencies import get_current_actor, get_platform_org_service
from app.iam.interfaces import ActorContext
from app.schemas.settings import (
    PlatformOrganizationCreateRequest,
    PlatformOrganizationCreateResponse,
    PlatformOrganizationDeleteRequest,
    PlatformOrganizationDeleteResponse,
    PlatformOrganizationGrantSelfAdminResponse,
    PlatformOrganizationInviteOut,
    PlatformOrganizationOut,
    PlatformOrganizationsListResponse,
    PlatformOrganizationReactivateRequest,
    PlatformOrganizationReactivateResponse,
    PlatformOrganizationUpdateRequest,
)
from app.services import (
    PlatformOrgError,
    PlatformOrgNotFoundError,
    PlatformOrgService,
    PlatformOrgView,
)
from app.services._setup_helpers import list_property_jurisdiction_options

router = APIRouter(tags=["iam-admin-v2"])


def _client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _handle_error(exc: Exception) -> HTTPException:
    if isinstance(exc, PlatformOrgError):
        return HTTPException(status_code=exc.http_status, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


def _platform_org_to_out(view: PlatformOrgView) -> PlatformOrganizationOut:
    org = view.organization
    return PlatformOrganizationOut(
        organization_uuid=org.public_uuid,
        name=org.name,
        is_active=org.is_active,
        subscription_tier=org.subscription_tier,
        subscription_status=org.subscription_status,
        trial_ends_at=org.trial_ends_at,
        grace_ends_at=org.grace_ends_at,
        current_period_ends_at=org.current_period_ends_at,
        max_buildings=org.max_buildings,
        max_units=org.max_units,
        property_country_code=org.property_country_code,
        property_subdivision=org.property_subdivision,
        property_time_zone=org.property_time_zone,
        allow_multi_country=org.allow_multi_country,
        user_count=view.user_count,
        building_count=view.building_count,
        created_at=org.created_at,
        updated_at=org.updated_at,
    )


def _find_platform_org_view(
    svc: PlatformOrgService,
    actor: ActorContext,
    organization_uuid: str,
) -> PlatformOrgView:
    for view in svc.list_organizations(actor):
        if view.organization_uuid == organization_uuid:
            return view
    raise PlatformOrgNotFoundError("Organization not found.")


@router.get("/organizations", response_model=PlatformOrganizationsListResponse)
def list_platform_organizations(
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    svc: Annotated[PlatformOrgService, Depends(get_platform_org_service)],
) -> PlatformOrganizationsListResponse:
    """List organizations for a persisted platform administrator."""
    try:
        views = svc.list_organizations(actor)
    except Exception as exc:
        raise _handle_error(exc) from exc
    return PlatformOrganizationsListResponse(
        organizations=[_platform_org_to_out(view) for view in views],
        property_jurisdiction_options=list_property_jurisdiction_options(utcnow().date()),
    )


@router.post(
    "/organizations",
    response_model=PlatformOrganizationCreateResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_platform_organization(
    request: Request,
    payload: PlatformOrganizationCreateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    svc: Annotated[PlatformOrgService, Depends(get_platform_org_service)],
) -> PlatformOrganizationCreateResponse:
    """Create an organization and its initial administrator."""
    try:
        result = svc.create_organization(
            actor,
            name=payload.name,
            initial_admin_email=payload.initial_admin_email,
            grant_self_org_admin=payload.grant_self_org_admin,
            subscription_status=payload.subscription_status,
            max_buildings=payload.max_buildings,
            max_units=payload.max_units,
            subscription_tier=payload.subscription_tier,
            trial_ends_at=payload.trial_ends_at,
            grace_ends_at=payload.grace_ends_at,
            current_period_ends_at=payload.current_period_ends_at,
            billing_customer_id=payload.billing_customer_id,
            property_country_code=payload.property_country_code,
            property_subdivision=payload.property_subdivision,
            property_time_zone=payload.property_time_zone,
            allow_multi_country=payload.allow_multi_country,
            ip_address=_client_ip(request),
        )
        view = _find_platform_org_view(svc, actor, result.organization.public_uuid)
        db.commit()
    except Exception as exc:
        raise _handle_error(exc) from exc
    invite = result.invite_link
    return PlatformOrganizationCreateResponse(
        organization=_platform_org_to_out(view),
        initial_admin_uuid=result.initial_admin.public_uuid,
        invite=(
            PlatformOrganizationInviteOut(
                magic_link_uuid=invite.magic_link_uuid,
                raw_token=invite.raw_token,
                organization_uuid=invite.organization_uuid,
                user_uuid=invite.user_uuid,
                expires_at=invite.expires_at,
            )
            if invite is not None
            else None
        ),
        self_admin_granted=result.self_admin_granted,
    )


@router.patch(
    "/organizations/{org_uuid}",
    response_model=PlatformOrganizationOut,
)
def update_platform_organization(
    request: Request,
    org_uuid: str,
    payload: PlatformOrganizationUpdateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    svc: Annotated[PlatformOrgService, Depends(get_platform_org_service)],
) -> PlatformOrganizationOut:
    """Update organization identity, property defaults, and SaaS fields."""
    try:
        svc.update_organization(
            actor,
            org_uuid,
            **payload.model_dump(exclude_unset=True),
            ip_address=_client_ip(request),
        )
        view = _find_platform_org_view(svc, actor, org_uuid)
        db.commit()
    except Exception as exc:
        raise _handle_error(exc) from exc
    return _platform_org_to_out(view)


@router.delete(
    "/organizations/{org_uuid}",
    response_model=PlatformOrganizationDeleteResponse,
)
def delete_platform_organization(
    request: Request,
    org_uuid: str,
    payload: PlatformOrganizationDeleteRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    svc: Annotated[PlatformOrgService, Depends(get_platform_org_service)],
) -> PlatformOrganizationDeleteResponse:
    """Soft-delete an organization after exact-name and step-up verification."""
    try:
        result = svc.delete_organization(
            actor,
            org_uuid,
            confirm_name=payload.confirm_name,
            totp_code=payload.totp_code,
            current_password=payload.current_password,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_error(exc) from exc
    return PlatformOrganizationDeleteResponse(
        organization_uuid=result.organization.public_uuid,
        deleted_at=result.deleted_at,
    )


@router.post(
    "/organizations/{org_uuid}/reactivate",
    response_model=PlatformOrganizationReactivateResponse,
)
def reactivate_platform_organization(
    request: Request,
    org_uuid: str,
    payload: PlatformOrganizationReactivateRequest,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    svc: Annotated[PlatformOrgService, Depends(get_platform_org_service)],
) -> PlatformOrganizationReactivateResponse:
    """Reactivate a dormant organization after platform-admin step-up."""
    try:
        result = svc.reactivate_organization(
            actor,
            org_uuid,
            totp_code=payload.totp_code,
            current_password=payload.current_password,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_error(exc) from exc
    return PlatformOrganizationReactivateResponse(
        organization_uuid=result.organization.public_uuid,
        is_active=result.organization.is_active,
        reactivated_at=result.reactivated_at,
    )


@router.post(
    "/organizations/{org_uuid}/grant-self-admin",
    response_model=PlatformOrganizationGrantSelfAdminResponse,
)
def grant_platform_self_admin(
    request: Request,
    org_uuid: str,
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    db: Annotated[Session, Depends(get_db)],
    svc: Annotated[PlatformOrgService, Depends(get_platform_org_service)],
) -> PlatformOrganizationGrantSelfAdminResponse:
    """Grant the persisted platform administrator organization-admin access."""
    try:
        result = svc.grant_self_admin(
            actor,
            org_uuid,
            ip_address=_client_ip(request),
        )
        db.commit()
    except Exception as exc:
        raise _handle_error(exc) from exc
    return PlatformOrganizationGrantSelfAdminResponse(
        organization_uuid=result.organization.public_uuid,
        role=result.role.role,
        scope_type=result.role.scope_type,
    )
