"""FastAPI v2 Authentication & Magic-Link Session Router.

Provides cookie-backed password login/logout, zero-token-leakage magic-link
consumption (``GET /m/{token}`` -> ``HttpOnly; SameSite=Strict`` cookie +
``303 See Other`` redirect to the target portal with ``Referrer-Policy: no-referrer``),
and onboarding routes mounted from ``app.routers._auth_onboarding``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.database import get_db
from app.iam.dependencies import SESSION_COOKIE_NAME, get_auth_provider, get_current_actor
from app.iam.interfaces import (
    ActorContext,
    AuthenticationError,
    BaseAuthProvider,
    InvalidCredentialsError,
    InvalidTokenError,
    IssuedSession,
    validate_active_roles_combination,
)
from app.presenters.context import ShellType, ShellUrl, resolve_shell_for_role
from app.routers._auth_onboarding import (
    _NO_STORE_HEADERS,
    LoginResponse,
    _apply_no_store_headers,
    _clear_session_cookie,
    _extract_client_ip,
    _extract_user_agent,
    _seconds_until,
    _set_session_cookie,
    build_login_response_from_session,
    onboarding_router,
)

router = APIRouter(tags=["auth-v2"])
router.include_router(onboarding_router)

_ACTIVE_SHELL_URLS = frozenset({"/", "/portal/tenant"})


class LoginRequest(BaseModel):
    """Credentials payload for ``POST /api/v2/auth/login``."""

    model_config = ConfigDict(extra="forbid")

    email: str = Field(..., min_length=1, max_length=320)
    password: str = Field(..., min_length=1, max_length=1024)
    organization_uuid: str | None = Field(default=None, min_length=1, max_length=64)
    preferred_role: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("email")
    @classmethod
    def _validate_email(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Email must not be empty.")
        return cleaned

    @field_validator("password")
    @classmethod
    def _validate_password(cls, value: str) -> str:
        if not value:
            raise ValueError("Password must not be empty.")
        return value

    @field_validator("organization_uuid", "preferred_role")
    @classmethod
    def _strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class LogoutResponse(BaseModel):
    """Result returned by ``POST /api/v2/auth/logout``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    logged_out: bool = True
    session_revoked: bool = False


class SwitchOrganizationRequest(BaseModel):
    """Target organization payload for ``POST /api/v2/auth/switch-organization``."""

    model_config = ConfigDict(extra="forbid")

    organization_uuid: str = Field(..., min_length=1, max_length=64)

    @field_validator("organization_uuid")
    @classmethod
    def _validate_organization_uuid(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Organization UUID must not be empty.")
        return cleaned


class SwitchOrganizationResponse(BaseModel):
    """Authenticated organization and role selected after a session switch."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    active_role: str


class UpdateActiveRolesRequest(BaseModel):
    """Target active role set for ``PUT /api/v2/auth/active-roles``."""

    model_config = ConfigDict(extra="forbid")

    active_roles: list[str] = Field(..., min_length=1, max_length=16)

    @field_validator("active_roles")
    @classmethod
    def _validate_active_roles(cls, value: list[str]) -> list[str]:
        normalized = validate_active_roles_combination(value, is_magic_link=False)
        return list(normalized)


class ActiveRolesResponse(BaseModel):
    """Updated active role set and shell target returned by ``PUT /api/v2/auth/active-roles``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    active_role: str
    active_roles: list[str]
    shell_type: ShellType
    shell_url: ShellUrl


def _magic_link_max_age(actor: ActorContext) -> int | None:
    if not isinstance(actor.magic_link_scope, dict):
        return None
    raw_expires = actor.magic_link_scope.get("expires_at")
    if isinstance(raw_expires, datetime):
        return _seconds_until(raw_expires)
    if isinstance(raw_expires, str) and raw_expires.strip():
        try:
            return _seconds_until(datetime.fromisoformat(raw_expires))
        except ValueError:
            return None
    return None


def _extract_logout_tokens(request: Request) -> list[str]:
    tokens: list[str] = []
    auth_header = request.headers.get("Authorization")
    if auth_header:
        scheme, _, raw_token = auth_header.strip().partition(" ")
        stripped_bearer = raw_token.strip()
        if scheme.lower() == "bearer" and stripped_bearer:
            tokens.append(stripped_bearer)

    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if cookie_token:
        stripped_cookie = cookie_token.strip()
        if stripped_cookie and stripped_cookie not in tokens:
            tokens.append(stripped_cookie)
    return tokens


def _revoke_token(auth_provider: BaseAuthProvider, raw_token: str) -> bool:
    revoke_by_token_fn = getattr(auth_provider, "revoke_session_by_token", None)
    if callable(revoke_by_token_fn):
        return bool(revoke_by_token_fn(raw_token))
    try:
        actor = auth_provider.resolve_session(raw_token, touch_last_seen=False)
    except AuthenticationError:
        return False
    if not actor.session_uuid:
        return False
    return bool(
        auth_provider.revoke_session(
            actor.session_uuid,
            organization_uuid=actor.organization_uuid,
        )
    )


@router.post("/api/v2/auth/login", response_model=LoginResponse)
def login_with_password(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    auth_provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
) -> LoginResponse:
    """Authenticate email/password via ``BaseAuthProvider`` and set ``HttpOnly`` session cookie."""
    auth_fn = getattr(auth_provider, "authenticate_with_password", None)
    if not callable(auth_fn):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Active auth provider does not support password authentication.",
        )

    try:
        issued: IssuedSession = auth_fn(
            email=payload.email,
            password=payload.password,
            organization_uuid=payload.organization_uuid,
            preferred_role=payload.preferred_role,
            ip_address=_extract_client_ip(request),
            user_agent=_extract_user_agent(request),
        )
    except AuthenticationError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials.",
            headers={"WWW-Authenticate": "Bearer", **_NO_STORE_HEADERS},
        ) from exc

    db.commit()
    return build_login_response_from_session(issued=issued, request=request, response=response)


@router.post("/api/v2/auth/logout", response_model=LogoutResponse)
def logout_session(
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    auth_provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
) -> LogoutResponse:
    """Revoke any server-side session token and expire the ``koinohrista_session`` cookie."""
    session_revoked = False
    for candidate_token in _extract_logout_tokens(request):
        if _revoke_token(auth_provider, candidate_token):
            session_revoked = True

    if session_revoked:
        db.commit()

    _clear_session_cookie(response, request)
    _apply_no_store_headers(response)
    return LogoutResponse(logged_out=True, session_revoked=session_revoked)


@router.post(
    "/api/v2/auth/switch-organization",
    response_model=SwitchOrganizationResponse,
)
def switch_organization(
    payload: SwitchOrganizationRequest,
    request: Request,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    auth_provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
) -> SwitchOrganizationResponse:
    """Switch the current stateful session to a granted active organization."""
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token or not raw_token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication credentials.",
            headers={"WWW-Authenticate": "Bearer", **_NO_STORE_HEADERS},
        )

    try:
        actor = auth_provider.resolve_session(raw_token, touch_last_seen=False)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication credentials.",
            headers={"WWW-Authenticate": "Bearer", **_NO_STORE_HEADERS},
        ) from exc

    if actor.is_magic_link or actor.session_uuid is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication credentials.",
            headers={"WWW-Authenticate": "Bearer", **_NO_STORE_HEADERS},
        )

    try:
        switched = auth_provider.switch_session_organization(
            actor.session_uuid,
            payload.organization_uuid,
            organization_uuid=actor.organization_uuid,
        )
    except (InvalidCredentialsError, InvalidTokenError) as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization unavailable.",
            headers=_NO_STORE_HEADERS,
        ) from exc

    db.commit()
    _apply_no_store_headers(response)
    return SwitchOrganizationResponse(
        organization_uuid=switched.organization_uuid,
        active_role=switched.active_role,
    )


@router.put("/api/v2/auth/active-roles", response_model=ActiveRolesResponse)
def update_active_roles(
    payload: UpdateActiveRolesRequest,
    response: Response,
    db: Annotated[Session, Depends(get_db)],
    actor: Annotated[ActorContext, Depends(get_current_actor)],
    auth_provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
) -> ActiveRolesResponse:
    """Update the current stateful session's active management checkboxes or exclusive portal role."""
    if actor.is_magic_link or actor.session_uuid is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Magic-link actors cannot update active roles.",
            headers=_NO_STORE_HEADERS,
        )

    try:
        updated = auth_provider.update_session_active_roles(
            actor.session_uuid,
            payload.active_roles,
            organization_uuid=actor.organization_uuid,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
            headers=_NO_STORE_HEADERS,
        ) from exc
    except InvalidCredentialsError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
            headers=_NO_STORE_HEADERS,
        ) from exc
    except InvalidTokenError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired authentication credentials.",
            headers={"WWW-Authenticate": "Bearer", **_NO_STORE_HEADERS},
        ) from exc

    db.commit()
    _apply_no_store_headers(response)
    shell_type, shell_url = resolve_shell_for_role(
        updated.active_role,
        magic_link_scope=updated.magic_link_scope,
    )
    return ActiveRolesResponse(
        organization_uuid=updated.organization_uuid,
        active_role=updated.active_role,
        active_roles=list(updated.active_roles),
        shell_type=shell_type,
        shell_url=shell_url,
    )


@router.get("/m/{token}")
def consume_magic_link(
    token: str,
    request: Request,
    auth_provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
) -> RedirectResponse:
    """Validate a 256-bit magic link, store it in an ``HttpOnly`` cookie, and redirect via 303."""
    try:
        actor = auth_provider.resolve_magic_link(token)
    except AuthenticationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired magic link.",
            headers={"WWW-Authenticate": "Bearer", **_NO_STORE_HEADERS},
        ) from exc

    _, shell_url = resolve_shell_for_role(
        actor.active_role,
        magic_link_scope=actor.magic_link_scope,
    )
    redirect_target = shell_url if shell_url in _ACTIVE_SHELL_URLS else "/portal/tenant"

    redirect = RedirectResponse(
        url=redirect_target,
        status_code=status.HTTP_303_SEE_OTHER,
        headers=_NO_STORE_HEADERS,
    )
    _set_session_cookie(
        redirect,
        request,
        token.strip(),
        max_age=_magic_link_max_age(actor),
    )
    return redirect
