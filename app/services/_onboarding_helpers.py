"""Pure hexagonal helpers, DTOs, exceptions, and scope validators for ``OnboardingService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from app.domain.building import LeasePayerRecord
from app.domain.iam import (
    IamMagicLinkRecord,
    IamOrganizationRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.repositories.interfaces import BuildingRepositoryPort
from app.services.setup_service import (
    SetupValidationError,
    _validate_email,
    _validate_password,
)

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
UNIT_UPGRADE_ROLES: frozenset[str] = frozenset(
    {"field_staff", "accountant", "agent", "property_manager", "co_owner"}
)
READ_ONLY_UPGRADE_ROLES: frozenset[str] = frozenset({"accountant", "agent"})


class OnboardingError(Exception):
    """Base exception for invite-claim and magic-link upgrade operations."""

    http_status: int = 400
    error_key: str = "errors.onboarding_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class OnboardingInvalidTokenError(OnboardingError):
    """Raised when an invite or magic-link token is invalid, expired, or revoked (HTTP 401)."""

    http_status: int = 401
    error_key: str = "errors.invalid_or_expired_token"


class OnboardingForbiddenError(OnboardingError):
    """Raised when magic-link upgrade is invoked without an active magic-link actor (HTTP 403)."""

    http_status: int = 403
    error_key: str = "errors.forbidden"


class OnboardingConflictError(OnboardingError):
    """Raised when an upgrade email conflicts with an existing account (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.email_already_exists"


class OnboardingValidationError(OnboardingError):
    """Raised when onboarding credentials or target scope fail validation (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.onboarding_validation_failed"


@dataclass(frozen=True, slots=True)
class ClaimInviteResult:
    """Result of claiming a one-time invite token and activating the user account."""

    organization: IamOrganizationRecord
    user: IamUserRecord
    roles: tuple[IamUserRoleRecord, ...]
    magic_link_uuid: str
    preferred_role: str


@dataclass(frozen=True, slots=True)
class UpgradeMagicLinkResult:
    """Result of upgrading an active scoped magic link to a permanent email/password account."""

    organization: IamOrganizationRecord
    user: IamUserRecord
    assigned_role: IamUserRoleRecord
    linked_lease_payer: LeasePayerRecord | None
    magic_link_revoked: bool
    created_new_user: bool


def validate_onboarding_email(email: str) -> str:
    try:
        return _validate_email(email)
    except SetupValidationError as exc:
        raise OnboardingValidationError(str(exc)) from exc


def validate_onboarding_password(password: str) -> str:
    try:
        return _validate_password(password)
    except SetupValidationError as exc:
        raise OnboardingValidationError(str(exc)) from exc


def resolve_upgrade_target_role(
    building_repo: BuildingRepositoryPort | None,
    *,
    org_id: int,
    magic_link: IamMagicLinkRecord,
) -> tuple[str, bool]:
    if building_repo is None:
        raise OnboardingError("Building repository is required to validate upgrade scope.")

    scope_type = magic_link.scope_type
    scope_id = magic_link.scope_id
    declared_role = str(magic_link.permissions_json.get("role") or "").strip()

    if scope_type == "lease":
        if scope_id is None:
            raise OnboardingInvalidTokenError("Magic link lease scope is missing.")
        lease = building_repo.get_lease_by_id(scope_id, organization_id=org_id)
        if lease is None or not lease.is_active:
            raise OnboardingInvalidTokenError("Target lease is no longer active.")
        return "tenant", False

    if scope_type == "building":
        if scope_id is None:
            raise OnboardingInvalidTokenError("Magic link building scope is missing.")
        building = building_repo.get_building_by_id(scope_id, organization_id=org_id)
        if building is None or not building.is_active:
            raise OnboardingInvalidTokenError("Target building is no longer active.")
        target_role = "accountant" if declared_role == "accountant" else "field_staff"
        return target_role, (target_role in READ_ONLY_UPGRADE_ROLES)

    if scope_type == "unit":
        if scope_id is None:
            raise OnboardingInvalidTokenError("Magic link unit scope is missing.")
        apartment = building_repo.get_apartment_by_id(scope_id, organization_id=org_id)
        if apartment is None or not apartment.is_active:
            raise OnboardingInvalidTokenError("Target apartment is no longer active.")
        target_role = declared_role if declared_role in UNIT_UPGRADE_ROLES else "field_staff"
        return target_role, (target_role in READ_ONLY_UPGRADE_ROLES)

    raise OnboardingValidationError("Organization-scoped magic links cannot be self-upgraded.")


def link_lease_payer_if_empty(
    building_repo: BuildingRepositoryPort | None,
    *,
    org_id: int,
    lease_id: int,
    user_id: int,
    permissions: Mapping[str, Any],
) -> LeasePayerRecord | None:
    if building_repo is None:
        return None
    payers = building_repo.list_lease_payers(
        lease_id,
        organization_id=org_id,
        active_only=True,
    )
    if not payers:
        return None

    for payer in payers:
        if payer.user_id == user_id:
            return payer

    target_payer: LeasePayerRecord | None = None
    pinned_id = permissions.get("lease_payer_id")
    pinned_uuid = permissions.get("lease_payer_uuid")
    if isinstance(pinned_id, int) or isinstance(pinned_uuid, str):
        for payer in payers:
            if (isinstance(pinned_id, int) and payer.id == pinned_id) or (
                isinstance(pinned_uuid, str) and payer.public_uuid == pinned_uuid
            ):
                if payer.user_id is None:
                    target_payer = payer
                break
    else:
        unlinked = [p for p in payers if p.user_id is None]
        primary_unlinked = [p for p in unlinked if p.payer_role == "primary_tenant"]
        if len(primary_unlinked) == 1:
            target_payer = primary_unlinked[0]
        elif len(unlinked) == 1:
            target_payer = unlinked[0]

    if target_payer is None:
        return None
    return building_repo.update_lease_payer(
        replace(target_payer, user_id=user_id),
        organization_id=org_id,
    )
