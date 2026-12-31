"""FastAPI v2 Auth Onboarding sub-router & shared cookie/session response helpers.

Provides synchronous ``def`` endpoints for:
- ``GET /api/v2/auth/setup-status``
- ``POST /api/v2/auth/first-run-setup``
- ``POST /api/v2/auth/register``
- ``POST /api/v2/auth/claim-invite``
- ``POST /api/v2/auth/upgrade-magic-link``
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.iam.dependencies import (
    SESSION_COOKIE_NAME,
    get_auth_provider,
    get_building_repository,
    get_current_actor,
    get_iam_repository,
)
from app.iam.interfaces import ActorContext, AuthenticationError, BaseAuthProvider, IssuedSession
from app.iam.subscription_guard import DeploymentMode
from app.presenters.context import ShellType, ShellUrl, resolve_shell_for_role
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort
from app.services._setup_helpers import PropertyCountryOptions
from app.services.onboarding_service import (
    OnboardingConflictError,
    OnboardingError,
    OnboardingForbiddenError,
    OnboardingInvalidTokenError,
    OnboardingService,
    OnboardingValidationError,
)
from app.services.setup_service import (
    FirstRunSetupService,
    SelfRegistrationDisabledError,
    SetupAlreadyCompletedError,
    SetupConflictError,
    SetupError,
    SetupValidationError,
)

onboarding_router = APIRouter(tags=["auth-v2"])

_TRUE_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_ENV_VALUES = frozenset({"0", "false", "no", "off"})
_PROD_ENV_VALUES = frozenset({"prod", "production"})
_NO_STORE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
}


class LoginResponse(BaseModel):
    """Non-secret session summary returned after successful login or onboarding."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    authenticated: bool = True
    session_uuid: str
    expires_at: datetime
    organization_uuid: str
    user_uuid: str | None = None
    active_role: str
    active_roles: list[str] = Field(default_factory=list)
    shell_type: ShellType
    shell_url: ShellUrl
    user_locale_pack: dict[str, Any] = Field(default_factory=dict)


class SetupStatusResponse(BaseModel):
    """Public instance bootstrap status."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    setup_required: bool
    self_registration_enabled: bool
    deployment_mode: DeploymentMode
    property_jurisdiction_options: list[PropertyCountryOptions]


class OrganizationOnboardingRequest(BaseModel):
    """Credentials & organization payload for First-Run Setup and Self-Registration."""

    model_config = ConfigDict(extra="forbid")

    organization_name: str = Field(..., min_length=1, max_length=200)
    email: str = Field(..., min_length=1, max_length=320)
    password: str = Field(..., min_length=8, max_length=1024)
    enable_dual_role: bool = True
    ui_language: str = Field(default="el", min_length=2, max_length=10)
    locale_country_code: str = Field(default="GR", min_length=2, max_length=4)
    reporting_currency: str = Field(default="EUR", min_length=3, max_length=3)
    tax_residence_country: str = Field(default="GR", min_length=2, max_length=4)
    property_country_code: str | None = Field(default=None, min_length=2, max_length=4)
    property_subdivision: str | None = Field(default=None, min_length=1, max_length=64)
    property_time_zone: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator(
        "organization_name", "email", "ui_language",
        "locale_country_code", "reporting_currency", "tax_residence_country",
    )
    @classmethod
    def _strip_required(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be empty.")
        return cleaned


class ClaimInviteRequest(BaseModel):
    """Payload for ``POST /api/v2/auth/claim-invite``."""

    model_config = ConfigDict(extra="forbid")

    token: str = Field(..., min_length=1, max_length=512)
    password: str = Field(..., min_length=8, max_length=1024)

    @field_validator("token")
    @classmethod
    def _strip_token(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Token must not be empty.")
        return cleaned


class UpgradeMagicLinkRequest(BaseModel):
    """Payload for ``POST /api/v2/auth/upgrade-magic-link``."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=1, max_length=320)
    password: str = Field(..., min_length=8, max_length=1024)
    revoke_magic_link: bool = False

    @field_validator("email")
    @classmethod
    def _strip_email(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Email must not be empty.")
        return cleaned


def _is_secure_cookie_request(request: Request) -> bool:
    """Return True when cookies must carry the ``Secure`` attribute (HTTPS or prod)."""
    explicit = os.getenv("KOINOHRISTA_COOKIE_SECURE")
    if explicit is not None:
        normalized = explicit.strip().lower()
        if normalized in _TRUE_ENV_VALUES:
            return True
        if normalized in _FALSE_ENV_VALUES:
            return False
    if request.url.scheme.lower() == "https":
        return True
    first_proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if first_proto == "https":
        return True
    env_name = (os.getenv("KOINOHRISTA_ENV") or os.getenv("APP_ENV") or os.getenv("ENV") or "").strip().lower()
    return env_name in _PROD_ENV_VALUES


def _set_session_cookie(
    response: Response, request: Request, raw_token: str, *, max_age: int | None = None
) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME, value=raw_token, max_age=max_age, path="/",
        httponly=True, samesite="strict", secure=_is_secure_cookie_request(request),
    )


def _clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME, path="/", httponly=True, samesite="strict",
        secure=_is_secure_cookie_request(request),
    )


def _apply_no_store_headers(response: Response) -> None:
    for header_name, header_value in _NO_STORE_HEADERS.items():
        response.headers[header_name] = header_value


def _seconds_until(expires_at: datetime | None) -> int | None:
    if expires_at is None:
        return None
    normalized = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=timezone.utc)
    delta = int((normalized.astimezone(timezone.utc) - datetime.now(timezone.utc)).total_seconds())
    return max(1, delta)


def _extract_client_ip(request: Request) -> str | None:
    return request.client.host[:45] if (request.client is not None and request.client.host) else None


def _extract_user_agent(request: Request) -> str | None:
    user_agent = request.headers.get("user-agent")
    return user_agent[:500] if user_agent else None


def build_login_response_from_session(
    *, issued: IssuedSession, request: Request, response: Response
) -> LoginResponse:
    """Attach the ``HttpOnly`` session cookie + no-store headers and serialize ``LoginResponse``."""
    _set_session_cookie(response, request, issued.raw_token, max_age=_seconds_until(issued.expires_at))
    _apply_no_store_headers(response)
    shell_type, shell_url = resolve_shell_for_role(
        issued.actor.active_role, magic_link_scope=issued.actor.magic_link_scope
    )
    return LoginResponse(
        authenticated=True,
        session_uuid=issued.session_uuid,
        expires_at=issued.expires_at,
        organization_uuid=issued.actor.organization_uuid,
        user_uuid=issued.actor.user_uuid,
        active_role=issued.actor.active_role,
        active_roles=list(issued.actor.active_roles),
        shell_type=shell_type,
        shell_url=shell_url,
        user_locale_pack=dict(issued.actor.user_locale_pack),
    )


def _issue_session_for_user(
    *,
    auth_provider: BaseAuthProvider,
    user_uuid: str,
    organization_uuid: str,
    active_role: str | None,
    request: Request,
) -> IssuedSession:
    create_session_fn = getattr(auth_provider, "create_session_for_user", None)
    if not callable(create_session_fn):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Active auth provider does not support session creation.",
            headers=_NO_STORE_HEADERS,
        )
    try:
        return create_session_fn(
            user_uuid=user_uuid, organization_uuid=organization_uuid, active_role=active_role,
            ip_address=_extract_client_ip(request), user_agent=_extract_user_agent(request),
        )
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials.",
            headers={"WWW-Authenticate": "Bearer", **_NO_STORE_HEADERS},
        ) from exc


def _setup_http_exception(exc: SetupError) -> HTTPException:
    if isinstance(exc, (SetupAlreadyCompletedError, SelfRegistrationDisabledError)):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found", headers=_NO_STORE_HEADERS)
    if isinstance(exc, SetupConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc), headers=_NO_STORE_HEADERS)
    if isinstance(exc, SetupValidationError):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc), headers=_NO_STORE_HEADERS)
    return HTTPException(status_code=exc.http_status, detail=str(exc), headers=_NO_STORE_HEADERS)


def _onboarding_http_exception(exc: OnboardingError) -> HTTPException:
    if isinstance(exc, OnboardingInvalidTokenError):
        return HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc),
            headers={"WWW-Authenticate": "Bearer", **_NO_STORE_HEADERS},
        )
    if isinstance(exc, OnboardingForbiddenError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc), headers=_NO_STORE_HEADERS)
    if isinstance(exc, OnboardingConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc), headers=_NO_STORE_HEADERS)
    if isinstance(exc, OnboardingValidationError):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc), headers=_NO_STORE_HEADERS)
    return HTTPException(status_code=exc.http_status, detail=str(exc), headers=_NO_STORE_HEADERS)


@onboarding_router.get("/api/v2/auth/setup-status", response_model=SetupStatusResponse)
def get_setup_status(
    response: Response,
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> SetupStatusResponse:
    """Return instance bootstrap status (whether First-Run Setup or Self-Registration is available)."""
    setup_service = FirstRunSetupService(iam_repo)
    _apply_no_store_headers(response)
    setup_required = setup_service.is_setup_required()
    self_registration_enabled = setup_service.is_self_registration_enabled()
    return SetupStatusResponse(
        setup_required=setup_required,
        self_registration_enabled=self_registration_enabled,
        deployment_mode=setup_service.deployment_mode,
        property_jurisdiction_options=(
            setup_service.get_property_jurisdiction_options()
            if setup_required or self_registration_enabled else []
        ),
    )


@onboarding_router.post("/api/v2/auth/first-run-setup", response_model=LoginResponse, status_code=status.HTTP_201_CREATED)
def first_run_setup(
    payload: OrganizationOnboardingRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    auth_provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
) -> LoginResponse:
    """Bootstrap the initial organization and platform admin when zero users exist, then auto-login."""
    setup_service = FirstRunSetupService(iam_repo)
    try:
        result = setup_service.complete_first_run_setup(
            org_name=payload.organization_name, email=payload.email, password=payload.password,
            enable_dual_role=payload.enable_dual_role, ui_language=payload.ui_language,
            locale_country_code=payload.locale_country_code, reporting_currency=payload.reporting_currency,
            tax_residence_country=payload.tax_residence_country,
            property_country_code=payload.property_country_code,
            property_subdivision=payload.property_subdivision,
            property_time_zone=payload.property_time_zone,
            ip_address=_extract_client_ip(request),
        )
        issued = _issue_session_for_user(
            auth_provider=auth_provider, user_uuid=result.user.public_uuid,
            organization_uuid=result.organization.public_uuid,
            active_role=result.roles[0].role if result.roles else None, request=request,
        )
        db.commit()
    except SetupError as exc:
        db.rollback()
        raise _setup_http_exception(exc) from exc
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        if not setup_service.is_setup_required():
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found", headers=_NO_STORE_HEADERS) from exc
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Account already exists.", headers=_NO_STORE_HEADERS) from exc
    return build_login_response_from_session(issued=issued, request=request, response=response)


@onboarding_router.post("/api/v2/auth/register", response_model=LoginResponse, status_code=status.HTTP_201_CREATED)
def register_organization(
    payload: OrganizationOnboardingRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    auth_provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
) -> LoginResponse:
    """Self-service organization registration (returns HTTP 404 when disabled), then auto-login."""
    setup_service = FirstRunSetupService(iam_repo)
    try:
        result = setup_service.register_self_service_org(
            org_name=payload.organization_name, email=payload.email, password=payload.password,
            enable_dual_role=payload.enable_dual_role, ui_language=payload.ui_language,
            locale_country_code=payload.locale_country_code, reporting_currency=payload.reporting_currency,
            tax_residence_country=payload.tax_residence_country,
            property_country_code=payload.property_country_code,
            property_subdivision=payload.property_subdivision,
            property_time_zone=payload.property_time_zone,
            ip_address=_extract_client_ip(request),
        )
        issued = _issue_session_for_user(
            auth_provider=auth_provider, user_uuid=result.user.public_uuid,
            organization_uuid=result.organization.public_uuid,
            active_role=result.roles[0].role if result.roles else None, request=request,
        )
        db.commit()
    except SetupError as exc:
        db.rollback()
        raise _setup_http_exception(exc) from exc
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An account with this email already exists.", headers=_NO_STORE_HEADERS) from exc
    return build_login_response_from_session(issued=issued, request=request, response=response)


@onboarding_router.post("/api/v2/auth/claim-invite", response_model=LoginResponse)
def claim_invite(
    payload: ClaimInviteRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    auth_provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
) -> LoginResponse:
    """Verify a one-time invite-claim token, set password, activate user, and auto-login."""
    onboarding_service = OnboardingService(iam_repo)
    try:
        result = onboarding_service.claim_invite(
            raw_token=payload.token, password=payload.password, ip_address=_extract_client_ip(request),
        )
        issued = _issue_session_for_user(
            auth_provider=auth_provider, user_uuid=result.user.public_uuid,
            organization_uuid=result.organization.public_uuid, active_role=result.preferred_role, request=request,
        )
        db.commit()
    except OnboardingError as exc:
        db.rollback()
        raise _onboarding_http_exception(exc) from exc
    except HTTPException:
        db.rollback()
        raise
    return build_login_response_from_session(issued=issued, request=request, response=response)


@onboarding_router.post("/api/v2/auth/upgrade-magic-link", response_model=LoginResponse)
def upgrade_magic_link(
    payload: UpgradeMagicLinkRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
    auth_provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
) -> LoginResponse:
    """Upgrade an active magic-link actor into a permanent email/password session."""
    onboarding_service = OnboardingService(iam_repo, building_repo)
    try:
        result = onboarding_service.upgrade_magic_link(
            actor=actor, email=payload.email, password=payload.password,
            revoke_magic_link=payload.revoke_magic_link, ip_address=_extract_client_ip(request),
        )
        issued = _issue_session_for_user(
            auth_provider=auth_provider, user_uuid=result.user.public_uuid,
            organization_uuid=result.organization.public_uuid, active_role=result.assigned_role.role, request=request,
        )
        db.commit()
    except OnboardingError as exc:
        db.rollback()
        raise _onboarding_http_exception(exc) from exc
    except HTTPException:
        db.rollback()
        raise
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="An account with this email already exists.", headers=_NO_STORE_HEADERS) from exc
    return build_login_response_from_session(issued=issued, request=request, response=response)
