"""Pluggable IAM authentication contracts, ActorContext, DTOs, and exceptions.

This module is completely decoupled from SQLAlchemy and FastAPI so both domain
engines and future external providers (e.g. OIDC/Keycloak) share one clean contract.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

MANAGEMENT_ROLES: frozenset[str] = frozenset(
    {
        "org_admin",
        "building_admin",
        "unit_owner",
        "co_owner",
        "property_manager",
        "accountant",
    }
)
MANAGEMENT_ROLE_PRIORITY: tuple[str, ...] = (
    "org_admin",
    "building_admin",
    "unit_owner",
    "co_owner",
    "property_manager",
    "accountant",
)
PORTAL_ROLES: frozenset[str] = frozenset(
    {
        "tenant",
        "co_tenant",
        "field_staff",
        "agent",
        "emergency_delegate",
    }
)


def validate_active_roles_combination(
    roles: Sequence[str],
    *,
    is_magic_link: bool = False,
) -> tuple[str, ...]:
    """Normalize and validate an actor/session ``active_roles`` combination.

    Enforces that:
    - At least one non-empty role is present (deduplicated preserving order).
    - Magic-link actors carry exactly one role.
    - Portal roles (``tenant``, ``co_tenant``, ``field_staff``, ``agent``,
      ``emergency_delegate``) are strictly exclusive and can never coexist with
      management roles or with another portal role.
    - Multi-role sets (len > 1) may contain management roles only.
    """
    if isinstance(roles, str) or not isinstance(roles, Sequence):
        raise ValueError("active_roles must be a sequence of role names")

    normalized: list[str] = []
    for raw_role in roles:
        if not isinstance(raw_role, str) or not raw_role.strip():
            raise ValueError("active_roles items must be non-empty strings")
        role = raw_role.strip()
        if role not in normalized:
            normalized.append(role)

    if not normalized:
        raise ValueError("active_roles must not be empty")

    if is_magic_link and len(normalized) > 1:
        raise ValueError("Magic-link actors must have a single active role")

    if len(normalized) > 1:
        if any(role in PORTAL_ROLES for role in normalized):
            raise ValueError("Portal roles cannot be combined with other roles")
        if any(role not in MANAGEMENT_ROLES for role in normalized):
            raise ValueError("Only management roles can be combined in active_roles")

    return tuple(normalized)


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
    active_roles: tuple[str, ...]
    user_locale_pack: dict[str, Any] = Field(default_factory=dict)
    is_magic_link: bool = False
    magic_link_scope: dict[str, Any] | None = None
    session_uuid: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def active_role(self) -> str:
        """Primary active role (read-only projection of ``active_roles[0]``)."""
        return self.active_roles[0]

    def has_role(self, role: str) -> bool:
        """Return True if ``role`` is currently active in this actor context."""
        return role in self.active_roles

    def has_any_role(self, roles: Iterable[str]) -> bool:
        """Return True if any role in ``roles`` is currently active in this actor context."""
        return any(role in self.active_roles for role in roles)

    @model_validator(mode="before")
    @classmethod
    def _coerce_active_role_input(cls, value: Any) -> Any:
        if not isinstance(value, Mapping):
            return value
        data = dict(value)
        if "active_role" in data:
            raw_single = data.pop("active_role")
            if not isinstance(raw_single, str) or not raw_single.strip():
                raise ValueError("active_role must not be empty")
            primary = raw_single.strip()
            raw_roles = data.get("active_roles")
            if raw_roles is None:
                data["active_roles"] = (primary,)
            else:
                if isinstance(raw_roles, str) or not isinstance(raw_roles, Sequence):
                    raise ValueError("active_roles must be a sequence of role names")
                cleaned = [r.strip() for r in raw_roles if isinstance(r, str) and r.strip()]
                if primary not in cleaned:
                    raise ValueError("active_role must be included in active_roles")
        return data

    @field_validator("active_roles", mode="before")
    @classmethod
    def _validate_active_roles_type(cls, value: Any) -> Any:
        if isinstance(value, str):
            raise ValueError("active_roles must be a sequence of role names, not a string")
        return value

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
        normalized_roles = validate_active_roles_combination(
            self.active_roles,
            is_magic_link=self.is_magic_link,
        )
        object.__setattr__(self, "active_roles", normalized_roles)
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

    def update_session_active_roles(
        self,
        session_uuid: str,
        active_roles: Sequence[str],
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
