"""Pluggable IAM authentication contracts, ActorContext, DTOs, and exceptions.

This module is completely decoupled from SQLAlchemy and FastAPI so both domain
engines and future external providers (e.g. OIDC/Keycloak) share one clean contract.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class AuthenticationError(Exception):
    """Base exception for IAM authentication and delegation failures."""


class InvalidCredentialsError(AuthenticationError):
    """Raised when login credentials or target organization/role grants are invalid."""


class InvalidTokenError(AuthenticationError):
    """Raised when a session or magic-link token is missing, unknown, expired, or revoked."""


class EmergencyDelegationError(AuthenticationError):
    """Raised when a Break-Glass emergency delegation state transition or precondition fails."""


class SiloAccessDeniedError(Exception):
    """Raised when an actor lacks authorization for a data silo or target resource."""


def _copy_mapping(value: Any) -> Any:
    if isinstance(value, Mapping):
        return copy.deepcopy(dict(value))
    return value


class ActorContext(BaseModel):
    """Immutable authenticated actor identity passed into policies, engines, and presenters."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    user_uuid: str | None = None
    organization_uuid: str
    active_role: str
    user_locale_pack: dict[str, Any] = Field(default_factory=dict)
    is_magic_link: bool = False
    magic_link_scope: dict[str, Any] | None = None
    session_uuid: str | None = None

    @field_validator("user_locale_pack", mode="before")
    @classmethod
    def _validate_locale_pack(cls, value: Any) -> Any:
        if value is None:
            return {}
        return _copy_mapping(value)

    @field_validator("magic_link_scope", mode="before")
    @classmethod
    def _validate_magic_link_scope(cls, value: Any) -> Any:
        if value is None:
            return None
        return _copy_mapping(value)

    @model_validator(mode="after")
    def _validate_actor_invariants(self) -> ActorContext:
        if not self.organization_uuid.strip():
            raise ValueError("organization_uuid must not be empty")
        if not self.active_role.strip():
            raise ValueError("active_role must not be empty")
        if not self.is_magic_link and (self.user_uuid is None or not self.user_uuid.strip()):
            raise ValueError("Non-magic-link ActorContext requires a non-empty user_uuid")
        return self


class IssuedSession(BaseModel):
    """Result of creating an authenticated server-side session (raw_token returned once)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    raw_token: str = Field(..., repr=False)
    session_uuid: str
    expires_at: datetime
    actor: ActorContext


class IssuedMagicLink(BaseModel):
    """Result of issuing a scoped 256-bit magic link (raw_token returned once)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    raw_token: str = Field(..., repr=False)
    magic_link_uuid: str
    organization_uuid: str
    scope_type: str
    scope_id: int | None = None
    permissions: dict[str, Any] = Field(default_factory=dict)
    expires_at: datetime
    user_uuid: str | None = None

    @field_validator("permissions", mode="before")
    @classmethod
    def _validate_permissions(cls, value: Any) -> Any:
        if value is None:
            return {}
        return _copy_mapping(value)


@runtime_checkable
class BaseAuthProvider(Protocol):
    """Pluggable IAM provider contract for session and magic-link resolution/management."""

    def resolve_session(
        self,
        raw_token: str,
        *,
        as_of: datetime | None = None,
        touch_last_seen: bool = True,
    ) -> ActorContext: ...

    def resolve_magic_link(
        self,
        raw_token: str,
        *,
        as_of: datetime | None = None,
    ) -> ActorContext: ...

    def revoke_session(
        self,
        session_uuid: str,
        *,
        organization_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> bool: ...

    def switch_session_organization(
        self,
        session_uuid: str,
        target_organization_uuid: str,
        *,
        organization_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> ActorContext: ...

    def issue_magic_link(
        self,
        *,
        organization_uuid: str,
        scope_type: str,
        scope_id: int | None = None,
        user_uuid: str | None = None,
        permissions: dict[str, Any] | None = None,
        ttl_seconds: int | None = None,
        as_of: datetime | None = None,
    ) -> IssuedMagicLink: ...

    def revoke_magic_link(
        self,
        magic_link_uuid: str,
        *,
        organization_uuid: str | None = None,
        as_of: datetime | None = None,
    ) -> bool: ...
