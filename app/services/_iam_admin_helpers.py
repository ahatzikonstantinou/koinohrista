"""Exceptions, pure DTOs, validators, and view mappers for ``IamAdminService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.domain.iam import (
    IamMagicLinkRecord,
    IamOrganizationRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.iam._policy_magic_links import is_magic_link_read_only
from app.iam.magic_links import is_invite_claim_permissions
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.services._property_auth import ensure_utc
from app.services.setup_service import (
    SetupValidationError,
    _validate_email,
    _validate_password,
    _validate_ui_language,
)

DEFAULT_INVITE_TTL_DAYS = 7
DEFAULT_MAGIC_LINK_TTL_DAYS = 30
MAX_TTL_DAYS = 365
SECONDS_PER_DAY = 86400
_PHONE_E164_RE = re.compile(r"^\+[1-9]\d{6,14}$")

VALID_ROLE_NAMES: frozenset[str] = frozenset(
    {
        "org_admin",
        "building_admin",
        "unit_owner",
        "co_owner",
        "property_manager",
        "tenant",
        "field_staff",
        "accountant",
        "agent",
    }
)
VALID_SCOPE_TYPES: frozenset[str] = frozenset({"organization", "building", "unit", "lease"})
BUILDING_ADMIN_DELEGABLE_ROLES: frozenset[str] = frozenset({"field_staff", "accountant"})
BUILDING_ADMIN_MAGIC_LINK_ROLES: frozenset[str] = frozenset({"field_staff", "accountant", "magic_link"})
UNIT_OWNER_DELEGABLE_ROLES: frozenset[str] = frozenset(
    {"property_manager", "accountant", "agent", "co_owner", "tenant"}
)
UNIT_OWNER_UNIT_MAGIC_LINK_ROLES: frozenset[str] = frozenset(
    {"property_manager", "accountant", "agent", "co_owner", "field_staff", "magic_link"}
)
UNIT_OWNER_LEASE_MAGIC_LINK_ROLES: frozenset[str] = frozenset({"tenant", "magic_link"})
READ_ONLY_FORCED_ROLES: frozenset[str] = frozenset({"accountant", "agent"})


class IamAdminError(Exception):
    """Base exception for IAM user, role delegation, and magic-link administration."""

    http_status: int = 400
    error_key: str = "errors.iam_admin_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class IamAdminNotFoundError(IamAdminError):
    http_status, error_key = 404, "errors.not_found"


class IamAdminValidationError(IamAdminError):
    http_status, error_key = 422, "errors.iam_admin_validation_failed"


class IamAdminConflictError(IamAdminError):
    http_status, error_key = 409, "errors.iam_admin_conflict"


@dataclass(frozen=True, slots=True)
class RoleGrantSpec:
    """Input specification for granting a scoped RBAC role."""

    role: str
    scope_type: str = "organization"
    scope_uuid: str | None = None
    is_read_only: bool = False
    expires_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class RoleAssignmentView:
    """Safe representation of a scoped role assignment."""

    role_id: int
    user_uuid: str
    organization_uuid: str
    scope_type: str
    scope_uuid: str | None
    scope_label: str | None
    role: str
    is_read_only: bool
    expires_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class MagicLinkMetaView:
    """Metadata-only view of an invite or magic link (never exposes token_hash or raw_token)."""

    magic_link_uuid: str
    organization_uuid: str
    user_uuid: str | None
    scope_type: str
    scope_uuid: str | None
    scope_label: str | None
    role: str | None
    is_invite_claim: bool
    is_read_only: bool
    expires_at: datetime
    revoked_at: datetime | None
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class IssuedMagicLinkView:
    """Single-use response returned when issuing or rotating an invite or magic link."""

    magic_link_uuid: str
    organization_uuid: str
    user_uuid: str | None
    scope_type: str
    scope_uuid: str | None
    scope_label: str | None
    role: str | None
    is_invite_claim: bool
    is_read_only: bool
    expires_at: datetime
    raw_token: str
    magic_link_url: str
    revoked_previous_uuid: str | None = None


@dataclass(frozen=True, slots=True)
class OrganizationUserView:
    """Organization member summary including active roles and active link metadata."""

    user_uuid: str
    email: str
    phone_e164: str | None
    ui_language: str
    is_active: bool
    is_anonymized: bool
    is_platform_admin: bool
    has_password: bool
    totp_enabled: bool
    last_active_at: datetime | None
    created_at: datetime | None
    roles: tuple[RoleAssignmentView, ...]
    active_magic_links: tuple[MagicLinkMetaView, ...]
    pending_invite_status: str


@dataclass(frozen=True, slots=True)
class CreateUserResult:
    """Result of ``IamAdminService.create_user`` (includes one-time invite link if invited)."""

    user: OrganizationUserView
    invite_link: IssuedMagicLinkView | None = None


@dataclass(frozen=True, slots=True)
class AnonymizeUserResult:
    """Summary of GDPR erasure & credential/token revocation."""

    user_uuid: str
    anonymized_email: str
    revoked_roles_count: int
    revoked_sessions_count: int
    revoked_magic_links_count: int


@dataclass(frozen=True, slots=True)
class RevokeRoleResult:
    """Result of revoking a role plus count of auto-revoked related magic links."""

    role: RoleAssignmentView
    revoked_magic_links_count: int


def is_anonymized_user(user: IamUserRecord) -> bool:
    return user.email.strip().lower().endswith("@anonymized.local")


def validate_admin_email(email: str) -> str:
    try:
        return _validate_email(email)
    except SetupValidationError as exc:
        raise IamAdminValidationError(str(exc)) from exc


def validate_admin_password(password: str) -> str:
    try:
        return _validate_password(password)
    except SetupValidationError as exc:
        raise IamAdminValidationError(str(exc)) from exc


def validate_admin_language(ui_language: str) -> str:
    try:
        return _validate_ui_language(ui_language)
    except SetupValidationError as exc:
        raise IamAdminValidationError(str(exc)) from exc


def validate_optional_phone_e164(value: str | None) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise IamAdminValidationError("Phone number must be a string.")
    cleaned = re.sub(r"[\s-]+", "", value.strip())
    if not cleaned:
        return None
    if len(cleaned) > 32 or not _PHONE_E164_RE.match(cleaned):
        raise IamAdminValidationError("Phone number must be in E.164 format (e.g. +306912345678).")
    return cleaned


def validate_ttl_days(ttl_days: int, *, field_name: str = "ttl_days") -> int:
    if isinstance(ttl_days, bool) or not isinstance(ttl_days, int) or ttl_days < 1 or ttl_days > MAX_TTL_DAYS:
        raise IamAdminValidationError(f"{field_name} must be an integer between 1 and {MAX_TTL_DAYS}.")
    return ttl_days


def validate_role_name(role: str) -> str:
    if not isinstance(role, str) or role.strip().lower() not in VALID_ROLE_NAMES:
        raise IamAdminValidationError(f"Unsupported role: {role!r}")
    return role.strip().lower()


def validate_scope_type(scope_type: str) -> str:
    if not isinstance(scope_type, str) or scope_type.strip().lower() not in VALID_SCOPE_TYPES:
        raise IamAdminValidationError(f"Unsupported scope_type: {scope_type!r}")
    return scope_type.strip().lower()


def parse_role_grant_spec(item: RoleGrantSpec | Mapping[str, Any]) -> RoleGrantSpec:
    if isinstance(item, RoleGrantSpec):
        return item
    if not isinstance(item, Mapping):
        raise IamAdminValidationError("Invalid role specification.")
    return RoleGrantSpec(
        role=str(item.get("role", "")),
        scope_type=str(item.get("scope_type", "organization")),
        scope_uuid=item.get("scope_uuid"),
        is_read_only=bool(item.get("is_read_only", False)),
        expires_at=item.get("expires_at"),
    )


def count_other_active_org_admins(
    iam_repo: IAMRepositoryPort, *, org_id: int, exclude_user_id: int, as_of: datetime,
) -> int:
    """Count active users in ``org_id`` (excluding ``exclude_user_id``) holding active ``org_admin``."""
    active_users = {
        u.id
        for u in iam_repo.list_users_for_organization(org_id, include_inactive=False)
        if u.id is not None and not is_anonymized_user(u)
    }
    admin_user_ids: set[int] = set()
    for role_rec in iam_repo.list_user_roles_for_organization(org_id, include_revoked=False):
        if (
            role_rec.user_id != exclude_user_id
            and role_rec.user_id in active_users
            and role_rec.role == "org_admin"
            and role_rec.scope_type == "organization"
            and (role_rec.expires_at is None or ensure_utc(role_rec.expires_at) > as_of)
        ):
            admin_user_ids.add(role_rec.user_id)
    return len(admin_user_ids)


def revoke_related_magic_links_for_role(
    iam_repo: IAMRepositoryPort, *, org_id: int, revoked_role: IamUserRoleRecord, now: datetime,
) -> int:
    """Auto-revoke magic links linked to a user's revoked role/scope."""
    remaining_active = iam_repo.list_active_user_roles(revoked_role.user_id, organization_id=org_id, as_of=now)
    if any(
        r.role == revoked_role.role and r.scope_type == revoked_role.scope_type and r.scope_id == revoked_role.scope_id
        for r in remaining_active
    ):
        return 0

    active_links = iam_repo.list_magic_links_for_user(
        revoked_role.user_id, organization_id=org_id, active_only=True, as_of=now
    )
    revoked_count = 0
    for link in active_links:
        perms = link.permissions_json if isinstance(link.permissions_json, Mapping) else {}
        declared_role = str(perms.get("role") or "").strip() or None
        same_scope = link.scope_type == revoked_role.scope_type and link.scope_id == revoked_role.scope_id
        same_role = declared_role is None or declared_role == revoked_role.role
        org_role_match = revoked_role.scope_type == "organization" and declared_role == revoked_role.role
        orphan_invite = is_invite_claim_permissions(perms) and not remaining_active
        if (same_scope and same_role) or org_role_match or orphan_invite:
            if iam_repo.revoke_magic_link(link.public_uuid, organization_id=org_id, revoked_at=now) is not None:
                revoked_count += 1
    return revoked_count


def to_role_view(
    role_rec: IamUserRoleRecord, *, org: IamOrganizationRecord, user_uuid: str,
    scope_uuid: str | None, scope_label: str | None,
) -> RoleAssignmentView:
    assert role_rec.id is not None
    return RoleAssignmentView(
        role_id=role_rec.id, user_uuid=user_uuid, organization_uuid=org.public_uuid,
        scope_type=role_rec.scope_type, scope_uuid=scope_uuid, scope_label=scope_label,
        role=role_rec.role, is_read_only=role_rec.is_read_only,
        expires_at=role_rec.expires_at, revoked_at=role_rec.revoked_at, created_at=role_rec.created_at,
    )


def to_magic_link_meta_view(
    link: IamMagicLinkRecord, *, org: IamOrganizationRecord, user_uuid: str | None,
    scope_uuid: str | None, scope_label: str | None,
) -> MagicLinkMetaView:
    perms = dict(link.permissions_json) if isinstance(link.permissions_json, Mapping) else {}
    declared_role = str(perms.get("role") or "").strip() or None
    is_invite = is_invite_claim_permissions(perms)
    is_ro = bool(perms.get("is_read_only", False)) if is_invite else is_magic_link_read_only(perms)
    return MagicLinkMetaView(
        magic_link_uuid=link.public_uuid, organization_uuid=org.public_uuid, user_uuid=user_uuid,
        scope_type=link.scope_type, scope_uuid=scope_uuid, scope_label=scope_label,
        role=declared_role, is_invite_claim=is_invite, is_read_only=is_ro,
        expires_at=link.expires_at, revoked_at=link.revoked_at, created_at=link.created_at,
    )


def build_organization_user_view(
    user: IamUserRecord,
    *,
    org: IamOrganizationRecord,
    roles: Sequence[IamUserRoleRecord],
    links: Sequence[IamMagicLinkRecord],
    scope_resolver: Callable[[str, int | None], tuple[str | None, str | None]],
    now: datetime,
    pending_links: Sequence[IamMagicLinkRecord] | None = None,
) -> OrganizationUserView:
    role_views = []
    for role in roles:
        scope_uuid, scope_label = scope_resolver(role.scope_type, role.scope_id)
        role_views.append(to_role_view(role, org=org, user_uuid=user.public_uuid, scope_uuid=scope_uuid, scope_label=scope_label))
    link_views = []
    for link in links:
        scope_uuid, scope_label = scope_resolver(link.scope_type, link.scope_id)
        link_views.append(to_magic_link_meta_view(link, org=org, user_uuid=user.public_uuid, scope_uuid=scope_uuid, scope_label=scope_label))
    invite_links = [
        link
        for link in (pending_links if pending_links is not None else links)
        if is_invite_claim_permissions(link.permissions_json)
    ]
    invite_links.sort(key=lambda link: ensure_utc(link.created_at or link.expires_at), reverse=True)
    pending_invite_status = "none"
    if invite_links:
        latest = invite_links[0]
        if latest.revoked_at is not None:
            pending_invite_status = "revoked"
        elif ensure_utc(latest.expires_at) <= now:
            pending_invite_status = "expired"
        else:
            pending_invite_status = "pending"
    return OrganizationUserView(
        user_uuid=user.public_uuid,
        email=user.email,
        phone_e164=user.phone_e164,
        ui_language=user.ui_language,
        is_active=user.is_active,
        is_anonymized=is_anonymized_user(user),
        is_platform_admin=user.is_platform_admin,
        has_password=bool(user.password_hash),
        totp_enabled=bool(user.totp_secret_enc),
        last_active_at=user.last_active_at,
        created_at=user.created_at,
        roles=tuple(role_views),
        active_magic_links=tuple(link_views),
        pending_invite_status=pending_invite_status,
    )
