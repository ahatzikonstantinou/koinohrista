"""Pydantic v2 API schemas for Settings, 2FA TOTP, PDF Templates, and IAM Admin.

Strict security contracts:
- All models use ``ConfigDict(frozen=True, extra="forbid")``.
- Only ``public_uuid`` identifiers are exposed for organizations, users, buildings,
  apartments, leases, and magic links (``role_id`` is used for ``IamUserRole`` which
  has no ``public_uuid``).
- Never exposes password hashes, TOTP secrets, or magic-link ``token_hash``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt

from app.services._setup_helpers import PropertyCountryOptions


# ---------------------------------------------------------------------------
# Settings: Profile, Password & 2FA TOTP
# ---------------------------------------------------------------------------


class SettingsProfileUpdateRequest(BaseModel):
    """Request payload for ``PATCH /api/v2/settings/profile``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    phone_e164: str | None = Field(default=None, max_length=32)
    clear_phone: bool = False
    ui_language: str | None = Field(default=None, min_length=2, max_length=16)
    reporting_currency: str | None = Field(default=None, min_length=3, max_length=3)
    locale_country_code: str | None = Field(default=None, min_length=2, max_length=8)
    tax_residence_country: str | None = Field(default=None, min_length=2, max_length=8)
    preferred_messaging: Literal["email", "sms", "viber", "whatsapp", "telegram"] | None = None
    font_scale_pct: Literal[100, 120, 140] | None = None
    theme_mode: Literal["light", "dark", "high_contrast"] | None = None
    accent_preset: Literal["warm", "calm", "custom"] | None = None
    accent_custom_hex: str | None = Field(default=None, max_length=16)


class SettingsProfileOut(BaseModel):
    """Updated user profile and accessibility preferences."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    email: str
    phone_e164: str | None = None
    ui_language: str
    reporting_currency: str
    locale_country_code: str
    tax_residence_country: str
    preferred_messaging: str
    font_scale_pct: int
    theme_mode: str
    accent_preset: str
    accent_custom_hex: str | None = None
    totp_enabled: bool
    is_platform_admin: bool = False


class SettingsPasswordChangeRequest(BaseModel):
    """Request payload for ``POST /api/v2/settings/password``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    current_password: str = Field(..., min_length=1, max_length=256)
    new_password: str = Field(..., min_length=8, max_length=256)
    revoke_other_sessions: bool = True


class SettingsPasswordChangeResponse(BaseModel):
    """Response payload for ``POST /api/v2/settings/password``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    changed: bool = True
    revoked_sessions_count: int = 0


class TotpSetupResponse(BaseModel):
    """Response payload for ``POST /api/v2/settings/2fa/setup``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    secret_b32: str
    otpauth_uri: str
    qr_svg: str
    issuer: str
    account_name: str


class TotpConfirmRequest(BaseModel):
    """Request payload for ``POST /api/v2/settings/2fa/confirm``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    secret_b32: str = Field(..., min_length=16, max_length=128)
    totp_code: str = Field(..., min_length=6, max_length=16)


class TotpDisableRequest(BaseModel):
    """Request payload for ``POST /api/v2/settings/2fa/disable``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    current_password: str = Field(..., min_length=1, max_length=256)
    totp_code: str = Field(..., min_length=6, max_length=16)


class TotpStatusResponse(BaseModel):
    """Response payload for 2FA confirm/disable actions."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    totp_enabled: bool


# ---------------------------------------------------------------------------
# Document Templates (Receipt / Notice)
# ---------------------------------------------------------------------------


class TemplateUpdateRequest(BaseModel):
    """Request payload for ``PUT /api/v2/settings/templates/{template_key}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lang: str = Field(default="el", min_length=2, max_length=16)
    building_uuid: str | None = Field(default=None, max_length=64)
    scope_type: Literal["organization", "building", "owner"] | None = None
    custom_title: str | None = Field(default=None, max_length=300)
    custom_body: str | None = Field(default=None, max_length=50_000)
    custom_css: str | None = Field(default=None, max_length=20_000)


class TemplatePreviewRequest(BaseModel):
    """Request payload for ``POST /api/v2/settings/templates/{template_key}/preview``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lang: str = Field(default="el", min_length=2, max_length=16)
    building_uuid: str | None = Field(default=None, max_length=64)
    custom_title: str | None = Field(default=None, max_length=300)
    custom_body: str | None = Field(default=None, max_length=50_000)
    custom_css: str | None = Field(default=None, max_length=20_000)
    combined_mode: bool = True
    fmt: Literal["pdf", "html"] = "pdf"


class TemplatePlaceholderOut(BaseModel):
    """Placeholder descriptor returned with template responses."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    key: str
    group: str


class TemplateOut(BaseModel):
    """Resolved Silo-scoped PDF template response."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    template_key: Literal["receipt", "notice"]
    lang: str
    scope_type: Literal["organization", "building", "owner", "default"]
    scope_uuid: str | None = None
    is_customized: bool
    custom_title: str | None = None
    custom_body: str
    custom_css: str | None = None
    default_body: str
    placeholder_catalog: list[TemplatePlaceholderOut] = Field(default_factory=list)
    updated_at: datetime | None = None


class TemplateDeleteResponse(BaseModel):
    """Response payload for ``DELETE /api/v2/settings/templates/{template_key}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    deleted: bool = True
    template_key: Literal["receipt", "notice"]
    scope_type: str


# ---------------------------------------------------------------------------
# IAM Admin: Users, Roles, Invites, Magic Links & Grace Period
# ---------------------------------------------------------------------------


class IamRoleGrantInput(BaseModel):
    """Role specification nested inside ``IamUserCreateRequest``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role: str = Field(..., min_length=1, max_length=64)
    scope_type: Literal["organization", "building", "unit", "lease"] = "organization"
    scope_uuid: str | None = Field(default=None, max_length=64)
    is_read_only: bool = False
    expires_at: datetime | None = None


class IamUserCreateRequest(BaseModel):
    """Request payload for ``POST /api/v2/iam/users``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    email: str = Field(..., min_length=3, max_length=254)
    password: str | None = Field(default=None, min_length=8, max_length=256)
    send_invite: bool = False
    invite_ttl_days: int = Field(default=7, ge=1, le=365)
    phone_e164: str | None = Field(default=None, max_length=32)
    ui_language: str = Field(default="el", min_length=2, max_length=16)
    roles: list[IamRoleGrantInput] = Field(default_factory=list)


class IamUserUpdateRequest(BaseModel):
    """Request payload for ``PATCH /api/v2/iam/users/{user_uuid}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_active: bool


class IamRoleGrantRequest(BaseModel):
    """Request payload for ``POST /api/v2/iam/roles``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    user_uuid: str = Field(..., min_length=1, max_length=64)
    role: str = Field(..., min_length=1, max_length=64)
    scope_type: Literal["organization", "building", "unit", "lease"] = "organization"
    scope_uuid: str | None = Field(default=None, max_length=64)
    is_read_only: bool = False
    expires_at: datetime | None = None


class IamRoleAssignmentOut(BaseModel):
    """Public representation of an active RBAC role assignment."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role_id: int
    user_uuid: str
    organization_uuid: str
    scope_type: str
    scope_uuid: str | None = None
    scope_label: str | None = None
    role: str
    is_read_only: bool = False
    expires_at: datetime | None = None
    revoked_at: datetime | None = None
    created_at: datetime | None = None


class IamMagicLinkMetaOut(BaseModel):
    """Metadata-only view of a magic link or invite (never exposes token_hash)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    magic_link_uuid: str
    organization_uuid: str
    user_uuid: str | None = None
    scope_type: str
    scope_uuid: str | None = None
    scope_label: str | None = None
    role: str | None = None
    is_read_only: bool = False
    is_invite_claim: bool = False
    expires_at: datetime
    revoked_at: datetime | None = None
    created_at: datetime | None = None


class IamOrganizationUserOut(BaseModel):
    """Safe organization user summary for IAM administration."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    public_uuid: str
    email: str
    phone_e164: str | None = None
    ui_language: str
    is_active: bool
    is_platform_admin: bool = False
    is_anonymized: bool = False
    has_password: bool = False
    totp_enabled: bool = False
    last_active_at: datetime | None = None
    created_at: datetime | None = None
    roles: list[IamRoleAssignmentOut] = Field(default_factory=list)
    magic_links: list[IamMagicLinkMetaOut] = Field(default_factory=list)
    pending_invite_status: Literal["none", "pending", "expired", "revoked"] = "none"


class IamUsersListResponse(BaseModel):
    """Response payload for ``GET /api/v2/iam/users``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    users: list[IamOrganizationUserOut] = Field(default_factory=list)


class IamIssuedMagicLinkOut(BaseModel):
    """Issued/rotated magic link or invite (raw token returned once)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    meta: IamMagicLinkMetaOut
    magic_link_url: str
    raw_token: str


class IamCreateUserResponse(BaseModel):
    """Response payload for ``POST /api/v2/iam/users``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    user: IamOrganizationUserOut
    invite: IamIssuedMagicLinkOut | None = None


class IamAnonymizeUserResponse(BaseModel):
    """Response payload for ``DELETE /api/v2/iam/users/{user_uuid}`` (GDPR)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    user_uuid: str
    anonymized_email: str
    revoked_roles_count: int
    revoked_sessions_count: int
    revoked_magic_links_count: int


class IamRevokeRoleResponse(BaseModel):
    """Response payload for ``DELETE /api/v2/iam/roles/{role_id}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    role_id: int
    revoked: bool = True
    revoked_magic_links_count: int = 0


class IamMagicLinkIssueRequest(BaseModel):
    """Request payload for ``POST /api/v2/iam/magic-links``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope_type: Literal["building", "unit", "lease"]
    scope_uuid: str = Field(..., min_length=1, max_length=64)
    role: str | None = Field(default=None, max_length=64)
    is_read_only: bool = False
    ttl_days: int = Field(default=30, ge=1, le=365)
    user_uuid: str | None = Field(default=None, max_length=64)


class IamMagicLinkRotateRequest(BaseModel):
    """Request payload for ``POST /api/v2/iam/magic-links/{link_uuid}/rotate``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ttl_days: int = Field(default=30, ge=1, le=365)


class IamInviteRotateRequest(BaseModel):
    """Request payload for ``POST /api/v2/iam/users/{user_uuid}/invite-rotate``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ttl_days: int = Field(default=7, ge=1, le=365)


class IamMagicLinksListResponse(BaseModel):
    """Response payload for ``GET /api/v2/iam/magic-links``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    magic_links: list[IamMagicLinkMetaOut] = Field(default_factory=list)


class IamMagicLinkRevokeResponse(BaseModel):
    """Response payload for ``POST /api/v2/iam/magic-links/{link_uuid}/revoke``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    magic_link_uuid: str
    revoked: bool = True


class GrantGracePeriodRequest(BaseModel):
    """Request payload for ``POST /api/v2/iam/organizations/{org_uuid}/grant-grace-period``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    days: int = Field(..., ge=1, le=365)
    reason: str = Field(..., min_length=3, max_length=500)


class GrantGracePeriodResponse(BaseModel):
    """Response payload for ``POST /api/v2/iam/organizations/{org_uuid}/grant-grace-period``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    subscription_status: str
    grace_ends_at: datetime


# ---------------------------------------------------------------------------
# IAM Admin: Platform Organization Management
# ---------------------------------------------------------------------------


class PlatformOrganizationCreateRequest(BaseModel):
    """Request payload for ``POST /api/v2/iam/organizations``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(..., min_length=1, max_length=200)
    initial_admin_email: str = Field(..., min_length=3, max_length=320)
    grant_self_org_admin: bool = True
    subscription_status: str = "active"
    max_buildings: StrictInt | None = Field(default=None, ge=0)
    max_units: StrictInt | None = Field(default=None, ge=0)
    subscription_tier: str | None = Field(default=None, max_length=100)
    trial_ends_at: datetime | None = None
    grace_ends_at: datetime | None = None
    current_period_ends_at: datetime | None = None
    billing_customer_id: str | None = Field(default=None, max_length=255)
    property_country_code: str | None = Field(default=None, min_length=2, max_length=4)
    property_subdivision: str | None = Field(default=None, min_length=1, max_length=64)
    property_time_zone: str | None = Field(default=None, min_length=1, max_length=128)
    allow_multi_country: StrictBool = False


class PlatformOrganizationUpdateRequest(BaseModel):
    """Request payload for ``PATCH /api/v2/iam/organizations/{org_uuid}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=200)
    subscription_status: str | None = None
    max_buildings: StrictInt | None = Field(default=None, ge=0)
    max_units: StrictInt | None = Field(default=None, ge=0)
    subscription_tier: str | None = Field(default=None, max_length=100)
    trial_ends_at: datetime | None = None
    grace_ends_at: datetime | None = None
    current_period_ends_at: datetime | None = None
    billing_customer_id: str | None = Field(default=None, max_length=255)
    property_country_code: str | None = Field(default=None, min_length=2, max_length=4)
    property_subdivision: str | None = Field(default=None, min_length=1, max_length=64)
    property_time_zone: str | None = Field(default=None, min_length=1, max_length=128)
    allow_multi_country: StrictBool = False


class PlatformOrganizationDeleteRequest(BaseModel):
    """Step-up payload for ``DELETE /api/v2/iam/organizations/{org_uuid}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    confirm_name: str = Field(..., min_length=1, max_length=200)
    totp_code: str | None = Field(default=None, min_length=6, max_length=16)
    current_password: str | None = Field(default=None, min_length=1, max_length=256)


class PlatformOrganizationOut(BaseModel):
    """Safe platform organization summary."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    name: str
    is_active: bool
    subscription_tier: str
    subscription_status: str
    trial_ends_at: datetime | None = None
    grace_ends_at: datetime | None = None
    current_period_ends_at: datetime | None = None
    max_buildings: int | None = None
    max_units: int | None = None
    property_country_code: str
    property_subdivision: str | None
    property_time_zone: str
    allow_multi_country: bool
    user_count: int
    building_count: int
    created_at: datetime | None = None
    updated_at: datetime | None = None


class PlatformOrganizationsListResponse(BaseModel):
    """Response payload for ``GET /api/v2/iam/organizations``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organizations: list[PlatformOrganizationOut] = Field(default_factory=list)
    property_jurisdiction_options: list[PropertyCountryOptions]


class PlatformOrganizationInviteOut(BaseModel):
    """One-time invite metadata returned during organization creation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    magic_link_uuid: str
    raw_token: str
    organization_uuid: str
    user_uuid: str | None = None
    expires_at: datetime


class PlatformOrganizationCreateResponse(BaseModel):
    """Response payload for ``POST /api/v2/iam/organizations``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization: PlatformOrganizationOut
    initial_admin_uuid: str
    invite: PlatformOrganizationInviteOut | None = None
    self_admin_granted: bool


class PlatformOrganizationDeleteResponse(BaseModel):
    """Response payload for ``DELETE /api/v2/iam/organizations/{org_uuid}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    deleted: bool = True
    deleted_at: datetime


class PlatformOrganizationReactivateRequest(BaseModel):
    """Step-up payload for ``POST /api/v2/iam/organizations/{org_uuid}/reactivate``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    totp_code: str | None = Field(default=None, min_length=6, max_length=16)
    current_password: str | None = Field(default=None, min_length=1, max_length=256)


class PlatformOrganizationReactivateResponse(BaseModel):
    """Response payload for organization reactivation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    is_active: bool = True
    reactivated_at: datetime


class PlatformOrganizationGrantSelfAdminResponse(BaseModel):
    """Response payload for ``POST .../grant-self-admin``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    organization_uuid: str
    role: str
    scope_type: str
