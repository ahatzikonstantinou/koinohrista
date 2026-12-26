"""FastAPI dependency wiring for pluggable IAM authentication and 3-Silo authorization."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.iam.interfaces import (
    ActorContext,
    AuthenticationError,
    BaseAuthProvider,
    SiloAccessDeniedError,
)
from app.iam.local_provider import LocalBuiltInAuthProvider
from app.iam.policy_engine import (
    AccessMode,
    DataSilo,
    InsuranceScopeTarget,
    PolicyDecision,
    PolicyTarget,
    SiloPolicyEngine,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.interfaces import BuildingRepositoryPort
from app.repositories.rent_interfaces import RentRepositoryPort
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.services.platform_org_service import PlatformOrgService

SESSION_COOKIE_NAME = "koinohrista_session"
MAGIC_LINK_HEADER_NAME = "X-Magic-Link-Token"
DEFAULT_AUTH_PROVIDER = "local"
ZERO_ENUMERATION_DETAIL = "Not found"


def get_iam_repository(db: Session = Depends(get_db)) -> IAMRepositoryPort:
    """Provide a request-scoped ``IAMRepositoryPort`` backed by SQLAlchemy."""
    return SQLAlchemyIAMRepository(db)


def get_building_repository(db: Session = Depends(get_db)) -> BuildingRepositoryPort:
    """Provide a request-scoped ``BuildingRepositoryPort`` backed by SQLAlchemy."""
    return SQLAlchemyBuildingRepository(db)


def get_rent_repository(db: Session = Depends(get_db)) -> RentRepositoryPort:
    """Provide the organization-scoped rent ledger port."""
    return SQLAlchemyRentRepository(db)


def get_auth_provider(
    repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
) -> BaseAuthProvider:
    """Instantiate the active ``BaseAuthProvider`` configured via ``AUTH_PROVIDER``."""
    provider_name = (os.getenv("AUTH_PROVIDER") or DEFAULT_AUTH_PROVIDER).strip().lower()
    if provider_name == "local":
        return LocalBuiltInAuthProvider(repo)
    if provider_name == "oidc":
        raise NotImplementedError("AUTH_PROVIDER='oidc' is not implemented yet.")
    raise ValueError(f"Unsupported AUTH_PROVIDER: {provider_name!r}")


def get_silo_policy_engine(
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
) -> SiloPolicyEngine:
    """Provide a request-scoped ``SiloPolicyEngine`` backed by repository ports."""
    return SiloPolicyEngine(iam_repo, building_repo)


def get_platform_org_service(
    iam_repo: Annotated[IAMRepositoryPort, Depends(get_iam_repository)],
    building_repo: Annotated[BuildingRepositoryPort, Depends(get_building_repository)],
) -> PlatformOrgService:
    """Provide a request-scoped pure platform organization service."""
    return PlatformOrgService(iam_repo, building_repo)


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _extract_bearer_token(authorization_header: str) -> str:
    scheme, _, token = authorization_header.strip().partition(" ")
    stripped_token = token.strip()
    if scheme.lower() != "bearer" or not stripped_token:
        raise _unauthorized("Invalid authorization header.")
    return stripped_token


def _resolve_magic_or_session_token(provider: BaseAuthProvider, token: str) -> ActorContext:
    """Resolve a bearer or cookie secret as a magic-link token first, then a session token."""
    try:
        return provider.resolve_magic_link(token)
    except AuthenticationError:
        try:
            return provider.resolve_session(token)
        except AuthenticationError as exc:
            raise _unauthorized("Invalid or expired authentication credentials.") from exc


def get_current_actor(
    request: Request,
    provider: Annotated[BaseAuthProvider, Depends(get_auth_provider)],
) -> ActorContext:
    """Resolve the current ``ActorContext`` from magic-link headers or session cookie.

    Credential precedence:
    1. ``X-Magic-Link-Token`` header (explicit scoped magic link; never falls back to cookie).
    2. ``Authorization: Bearer <token>`` header (magic link first, then session token).
    3. ``koinohrista_session`` HttpOnly cookie (magic link or stateful server-side session).
    """
    magic_header = request.headers.get(MAGIC_LINK_HEADER_NAME)
    if magic_header is not None:
        magic_token = magic_header.strip()
        if not magic_token:
            raise _unauthorized("Invalid or expired authentication credentials.")
        try:
            return provider.resolve_magic_link(magic_token)
        except AuthenticationError as exc:
            raise _unauthorized("Invalid or expired authentication credentials.") from exc

    auth_header = request.headers.get("Authorization")
    if auth_header is not None:
        bearer_token = _extract_bearer_token(auth_header)
        return _resolve_magic_or_session_token(provider, bearer_token)

    session_cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if session_cookie is not None:
        cookie_token = session_cookie.strip()
        if not cookie_token:
            raise _unauthorized("Invalid or expired authentication credentials.")
        return _resolve_magic_or_session_token(provider, cookie_token)

    raise _unauthorized("Authentication required.")


def _not_found(detail: str = ZERO_ENUMERATION_DETAIL) -> HTTPException:
    """Return a Zero-Enumeration HTTP 404 exception for denied silo access."""
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=detail)


def _extract_client_ip(request: Request) -> str | None:
    if request.client is not None and request.client.host:
        return request.client.host
    return None


def _extract_str_param(request: Request, name: str) -> str | None:
    if name in request.path_params:
        raw = request.path_params[name]
        return None if raw is None else str(raw)
    if name in request.query_params:
        return request.query_params[name]
    return None


def _extract_optional_int_param(request: Request, name: str) -> int | None:
    if name in request.path_params:
        raw: object = request.path_params[name]
    elif name in request.query_params:
        raw = request.query_params[name]
    else:
        return None

    if raw is None:
        return None
    if isinstance(raw, bool):
        raise SiloAccessDeniedError("Invalid scope identifier.")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            raise SiloAccessDeniedError("Invalid scope identifier.")
        try:
            return int(stripped, 10)
        except ValueError as exc:
            raise SiloAccessDeniedError("Invalid scope identifier.") from exc
    raise SiloAccessDeniedError("Invalid scope identifier.")


def require_silo_access(
    silo: DataSilo | str,
    mode: AccessMode | str = AccessMode.READ,
    *,
    building_uuid_param: str = "building_uuid",
    apartment_uuid_param: str = "apartment_uuid",
    lease_uuid_param: str = "lease_uuid",
    required_action: str | None = None,
) -> Callable[..., PolicyDecision]:
    """Build a FastAPI dependency enforcing 3-Silo access with HTTP 404 Zero Enumeration."""

    def _dependency(
        request: Request,
        actor: Annotated[ActorContext, Depends(get_current_actor)],
        engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
        db: Annotated[Session, Depends(get_db)],
    ) -> PolicyDecision:
        target = PolicyTarget(
            building_uuid=_extract_str_param(request, building_uuid_param),
            apartment_uuid=_extract_str_param(request, apartment_uuid_param),
            lease_uuid=_extract_str_param(request, lease_uuid_param),
        )
        try:
            decision = engine.evaluate(
                actor,
                silo=silo,
                target=target,
                mode=mode,
                ip_address=_extract_client_ip(request),
                required_action=required_action,
            )
        except SiloAccessDeniedError as exc:
            raise _not_found() from exc
        if decision.via_break_glass:
            db.commit()
        return decision

    return _dependency


def require_insurance_silo_access(
    mode: AccessMode | str = AccessMode.READ,
    *,
    expected_silo: DataSilo | str | None = None,
    building_id_param: str = "building_id",
    apartment_id_param: str = "apartment_id",
    lease_id_param: str = "lease_id",
    required_action: str | None = None,
) -> Callable[..., PolicyDecision]:
    """Build a FastAPI dependency enforcing 3-Silo Insurance XOR access with HTTP 404."""

    def _dependency(
        request: Request,
        actor: Annotated[ActorContext, Depends(get_current_actor)],
        engine: Annotated[SiloPolicyEngine, Depends(get_silo_policy_engine)],
        db: Annotated[Session, Depends(get_db)],
    ) -> PolicyDecision:
        try:
            scope = InsuranceScopeTarget(
                building_id=_extract_optional_int_param(request, building_id_param),
                apartment_id=_extract_optional_int_param(request, apartment_id_param),
                lease_id=_extract_optional_int_param(request, lease_id_param),
            )
            decision = engine.evaluate_insurance(
                actor,
                scope,
                mode=mode,
                expected_silo=expected_silo,
                ip_address=_extract_client_ip(request),
                required_action=required_action,
            )
        except SiloAccessDeniedError as exc:
            raise _not_found() from exc
        if decision.via_break_glass:
            db.commit()
        return decision

    return _dependency
