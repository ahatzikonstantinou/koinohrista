"""Pure DTOs, exceptions, validators, and step-up helpers for platform organization management."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import datetime

from app.domain.iam import IamOrganizationRecord, IamUserRecord, IamUserRoleRecord
from app.iam._auth_helpers import Argon2PasswordService, ensure_utc
from app.iam.crypto import CryptoError, FieldCryptoService
from app.iam.magic_links import IssuedMagicLink
from app.iam.step_up import StepUpCryptoError, StepUpRequiredError, verify_step_up_auth
from app.services._setup_helpers import PropertyJurisdiction, SetupValidationError, _validate_property_jurisdiction

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_SUBSCRIPTION_STATUSES = frozenset({"active", "trialing", "grace", "expired", "suspended"})


class PlatformOrgError(Exception):
    http_status: int = 400
    error_key: str = "errors.platform_org_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class PlatformOrgNotFoundError(PlatformOrgError):
    http_status, error_key = 404, "errors.not_found"


class PlatformOrgValidationError(PlatformOrgError):
    http_status, error_key = 422, "errors.platform_org_validation_failed"


class PlatformOrgConflictError(PlatformOrgError):
    http_status, error_key = 409, "errors.platform_org_conflict"


class PlatformOrgStepUpRequiredError(PlatformOrgError):
    http_status, error_key = 403, "errors.platform_org_step_up_required"


class PlatformOrgCryptoError(PlatformOrgError):
    http_status, error_key = 500, "errors.platform_org_crypto_failed"


@dataclass(frozen=True, slots=True)
class PlatformOrgView:
    organization: IamOrganizationRecord
    user_count: int
    building_count: int

    @property
    def organization_uuid(self) -> str:
        return self.organization.public_uuid

    @property
    def name(self) -> str:
        return self.organization.name

    @property
    def is_active(self) -> bool:
        return self.organization.is_active

    @property
    def subscription_status(self) -> str:
        return self.organization.subscription_status

    @property
    def max_buildings(self) -> int | None:
        return self.organization.max_buildings

    @property
    def max_units(self) -> int | None:
        return self.organization.max_units


@dataclass(frozen=True, slots=True)
class PlatformOrgCreateResult:
    organization: IamOrganizationRecord
    initial_admin: IamUserRecord
    invite_link: IssuedMagicLink | None
    self_admin_granted: bool


@dataclass(frozen=True, slots=True)
class PlatformOrgDeleteResult:
    organization: IamOrganizationRecord
    deleted_at: datetime


@dataclass(frozen=True, slots=True)
class PlatformOrgReactivateResult:
    organization: IamOrganizationRecord
    reactivated_at: datetime


@dataclass(frozen=True, slots=True)
class PlatformOrgGrantSelfAdminResult:
    organization: IamOrganizationRecord
    role: IamUserRoleRecord


def validate_org_name(value: str) -> str:
    if not isinstance(value, str):
        raise PlatformOrgValidationError("Organization name must be a string.")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 200:
        raise PlatformOrgValidationError("Organization name must be between 1 and 200 characters.")
    return cleaned


def validate_property_defaults(
    country: str | None, subdivision: str | None, time_zone: str | None, now: datetime,
) -> PropertyJurisdiction:
    try:
        return _validate_property_jurisdiction(country, subdivision, time_zone, now.date())
    except SetupValidationError as exc:
        raise PlatformOrgValidationError(str(exc)) from exc


def validate_multi_country(value: object) -> bool:
    if not isinstance(value, bool):
        raise PlatformOrgValidationError("allow_multi_country must be a boolean.")
    return value


def validate_email(value: str) -> str:
    if not isinstance(value, str):
        raise PlatformOrgValidationError("Email must be a string.")
    cleaned = value.strip().lower()
    if not cleaned or len(cleaned) > 320 or not _EMAIL_RE.match(cleaned):
        raise PlatformOrgValidationError("Invalid email address.")
    return cleaned


def normalize_uuid(value: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PlatformOrgNotFoundError("Organization not found.")
    try:
        return str(uuid.UUID(value.strip()))
    except ValueError as exc:
        raise PlatformOrgNotFoundError("Organization not found.") from exc


def validate_subscription_status(value: str) -> str:
    if not isinstance(value, str) or value.strip().lower() not in _SUBSCRIPTION_STATUSES:
        raise PlatformOrgValidationError("Invalid subscription status.")
    return value.strip().lower()


def validate_subscription_tier(value: str) -> str:
    if not isinstance(value, str):
        raise PlatformOrgValidationError("Subscription tier must be a string.")
    cleaned = value.strip()
    if not cleaned or len(cleaned) > 100:
        raise PlatformOrgValidationError("Subscription tier must be between 1 and 100 characters.")
    return cleaned


def validate_optional_limit(value: int | None, *, field_name: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PlatformOrgValidationError(f"{field_name} must be a non-negative integer or null.")
    return value


def verify_platform_org_step_up(
    user: IamUserRecord,
    *,
    crypto_service: FieldCryptoService | None,
    password_service: Argon2PasswordService,
    totp_code: str | None,
    current_password: str | None,
    now: datetime,
) -> None:
    try:
        verify_step_up_auth(
            user,
            crypto_service=crypto_service,
            password_service=password_service,
            totp_code=totp_code,
            current_password=current_password,
            now=ensure_utc(now),
        )
    except StepUpRequiredError as exc:
        raise PlatformOrgStepUpRequiredError(str(exc)) from exc
    except StepUpCryptoError as exc:
        raise PlatformOrgCryptoError(str(exc)) from exc
    except CryptoError as exc:
        raise PlatformOrgCryptoError(str(exc)) from exc
