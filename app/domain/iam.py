"""Pure immutable domain records for IAM organizations, users, roles, delegations, magic links, and sessions.

Zero framework dependencies (no SQLAlchemy, no FastAPI, no Pydantic).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


def _new_uuid() -> str:
    return str(uuid.uuid4())


@dataclass(frozen=True, slots=True)
class IamOrganizationRecord:
    """Domain representation of a tenant organization."""

    name: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    subscription_tier: str = "free"
    is_active: bool = True
    subscription_status: str = "active"
    trial_ends_at: datetime | None = None
    grace_ends_at: datetime | None = None
    current_period_ends_at: datetime | None = None
    max_buildings: int | None = None
    max_units: int | None = None
    billing_customer_id: str | None = None
    property_country_code: str = "GR"
    property_subdivision: str | None = None
    property_time_zone: str = "Europe/Athens"
    allow_multi_country: bool = False
    allow_address_discovery: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class IamUserRecord:
    """Domain representation of an IAM user with locale, accessibility, and emergency preferences."""

    email: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    phone_e164: str | None = None
    password_hash: str | None = None
    totp_secret_enc: str | None = None
    webauthn_json: dict[str, Any] = field(default_factory=dict)
    locale_country_code: str = "GR"
    ui_language: str = "el"
    reporting_currency: str = "EUR"
    tax_residence_country: str = "GR"
    preferred_messaging: str = "email"
    font_scale_pct: int = 100
    theme_mode: str = "light"
    ui_preferences_json: dict[str, Any] = field(default_factory=dict)
    emergency_delegate_email: str | None = None
    emergency_inactivity_days: int = 90
    last_active_at: datetime | None = None
    is_active: bool = True
    is_platform_admin: bool = False
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class IamUserRoleRecord:
    """Scoped RBAC role assignment for a user inside an organization."""

    organization_id: int
    user_id: int
    scope_type: str
    role: str
    id: int | None = None
    scope_id: int | None = None
    is_read_only: bool = False
    granted_by_user_id: int | None = None
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    revocation_reason: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class IamEmergencyDelegationRecord:
    """Break-Glass emergency delegation state machine record."""

    organization_id: int
    grantor_user_id: int
    delegate_email: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    delegate_user_id: int | None = None
    scope_type: str = "organization"
    scope_id: int | None = None
    status: str = "inactive"
    inactivity_threshold_days: int = 90
    triggered_at: datetime | None = None
    grace_ends_at: datetime | None = None
    activated_at: datetime | None = None
    revoked_at: datetime | None = None
    revocation_reason: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class IamMagicLinkRecord:
    """Scoped 256-bit magic link record (stores only SHA-256 token_hash)."""

    token_hash: str
    organization_id: int
    scope_type: str
    expires_at: datetime
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    user_id: int | None = None
    scope_id: int | None = None
    permissions_json: dict[str, Any] = field(default_factory=dict)
    revoked_at: datetime | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class IamSessionRecord:
    """Stateful server-side authenticated session record (stores only SHA-256 token_hash)."""

    token_hash: str
    organization_id: int
    user_id: int
    active_role: str
    expires_at: datetime
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    active_roles: tuple[str, ...] = ()
    ip_address: str | None = None
    user_agent: str | None = None
    revoked_at: datetime | None = None
    created_at: datetime | None = None
    last_seen_at: datetime | None = None

    def __post_init__(self) -> None:
        primary = self.active_role.strip()
        if not primary:
            raise ValueError("active_role must not be empty")
        object.__setattr__(self, "active_role", primary)
        if not self.active_roles:
            object.__setattr__(self, "active_roles", (primary,))
            return
        normalized: list[str] = []
        for raw_role in self.active_roles:
            role = raw_role.strip()
            if not role:
                raise ValueError("active_roles items must not be empty")
            if role not in normalized:
                normalized.append(role)
        if primary not in normalized:
            normalized.insert(0, primary)
        object.__setattr__(self, "active_roles", tuple(normalized))


@dataclass(frozen=True, slots=True)
class IamAuditLogRecord:
    """Immutable append-only IAM and security audit log record."""

    organization_id: int
    action: str
    entity_type: str
    id: int | None = None
    actor_user_id: int | None = None
    actor_magic_link_id: int | None = None
    ip_address: str | None = None
    entity_uuid: str | None = None
    old_value_json: dict[str, Any] | None = None
    new_value_json: dict[str, Any] | None = None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class DocumentTemplateRecord:
    """Domain representation of a Silo-scoped customizable PDF document template."""

    organization_id: int
    template_key: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    scope_type: str = "organization"
    scope_id: int | None = None
    lang: str = "el"
    custom_title: str | None = None
    custom_body: str | None = None
    custom_css: str | None = None
    updated_by_user_id: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
