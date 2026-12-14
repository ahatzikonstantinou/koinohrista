"""FastAPI v2 Authentication & Magic-Link Session Router.

Provides cookie-backed password login/logout and zero-token-leakage magic-link
consumption (``GET /m/{token}`` -> ``HttpOnly; SameSite=Strict`` cookie +
``303 See Other`` redirect to the target portal with ``Referrer-Policy: no-referrer``).
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.orm import Session

from app.database import get_db
from app.iam.dependencies import SESSION_COOKIE_NAME, get_auth_provider
from app.iam.interfaces import (
    ActorContext,
    AuthenticationError,
    BaseAuthProvider,
    IssuedSession,
)
from app.presenters.context import ShellType, ShellUrl, resolve_shell_for_role

router = APIRouter(tags=["auth-v2"])

_TRUE_ENV_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_ENV_VALUES = frozenset({"0", "false", "no", "off"})
_PROD_ENV_VALUES = frozenset({"prod", "production"})
_ACTIVE_SHELL_URLS = frozenset({"/", "/portal/tenant"})
_NO_STORE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
}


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


class LoginResponse(BaseModel):
    """Non-secret session summary returned after successful login."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    authenticated: bool = True
    session_uuid: str
    expires_at: datetime
    organization_uuid: str
    user_uuid: str | None = None
    active_role: str
    shell_type: ShellType
    shell_url: ShellUrl
    user_locale_pack: dict[str, Any] = Field(default_factory=dict)


class LogoutResponse(BaseModel):
    """Result returned by ``POST /api/v2/auth/logout``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    logged_out: bool = True
    session_revoked: bool = False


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

    forwarded_proto = request.headers.get("x-forwarded-proto", "")
    first_proto = forwarded_proto.split(",")[0].strip().lower()
    if first_proto == "https":
        return True

    env_name = (
        os.getenv("KOINOHRISTA_ENV")
        or os.getenv("APP_ENV")
        or os.getenv("ENV")
        or ""
    ).strip().lower()
    return env_name in _PROD_ENV_VALUES


def _set_session_cookie(
    response: Response,
    request: Request,
    raw_token: str,
    *,
    max_age: int | None = None,
) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        max_age=max_age,
        path="/",
        httponly=True,
        samesite="strict",
        secure=_is_secure_cookie_request(request),
    )


def _clear_session_cookie(response: Response, request: Request) -> None:
    response.delete_cookie(
        key=SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="strict",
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


def _extract_client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host[:45]
    return None


def _extract_user_agent(request: Request) -> str | None:
    user_agent = request.headers.get("user-agent")
    if user_agent:
        return user_agent[:500]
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
    _set_session_cookie(
        response,
        request,
        issued.raw_token,
        max_age=_seconds_until(issued.expires_at),
    )
    _apply_no_store_headers(response)

    shell_type, shell_url = resolve_shell_for_role(
        issued.actor.active_role,
        magic_link_scope=issued.actor.magic_link_scope,
    )
    return LoginResponse(
        authenticated=True,
        session_uuid=issued.session_uuid,
        expires_at=issued.expires_at,
        organization_uuid=issued.actor.organization_uuid,
        user_uuid=issued.actor.user_uuid,
        active_role=issued.actor.active_role,
        shell_type=shell_type,
        shell_url=shell_url,
        user_locale_pack=dict(issued.actor.user_locale_pack),
    )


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
