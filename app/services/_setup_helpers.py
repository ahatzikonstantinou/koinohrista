"""Pure hexagonal DTOs, exceptions, and validators for ``FirstRunSetupService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from datetime import datetime

from app.domain.iam import (
    IamOrganizationRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.iam._auth_helpers import MAX_PASSWORD_LENGTH
from app.iam.subscription_guard import DeploymentMode, get_deployment_mode

DEFAULT_TRIAL_DAYS = 14
MIN_PASSWORD_LENGTH = 8
MAX_GRACE_DAYS = 365
_SUPPORTED_LANGUAGES: frozenset[str] = frozenset({"el", "en"})
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_COUNTRY_RE = re.compile(r"^[A-Z]{2,4}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_TRUE_VALUES: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES: frozenset[str] = frozenset({"0", "false", "no", "off"})


class SetupError(Exception):
    """Base exception for instance setup, self-registration, and grace-period administration."""

    http_status: int = 400
    error_key: str = "errors.setup_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class SetupAlreadyCompletedError(SetupError):
    """Raised when first-run setup is invoked after at least one user exists (HTTP 404)."""

    http_status: int = 404
    error_key: str = "errors.not_found"


class SelfRegistrationDisabledError(SetupError):
    """Raised when self-registration is attempted while disabled (HTTP 404)."""

    http_status: int = 404
    error_key: str = "errors.not_found"


class SetupNotFoundError(SetupError):
    """Raised when a target organization does not exist (HTTP 404)."""

    http_status: int = 404
    error_key: str = "errors.not_found"


class SetupValidationError(SetupError):
    """Raised when setup, registration, or grace inputs fail validation (HTTP 422)."""

    http_status: int = 422
    error_key: str = "errors.setup_validation_failed"


class SetupConflictError(SetupError):
    """Raised when a self-service registration conflicts with an existing account (HTTP 409)."""

    http_status: int = 409
    error_key: str = "errors.setup_conflict"


@dataclass(frozen=True, slots=True)
class SetupResult:
    """Result of first-run setup or self-service organization registration."""

    organization: IamOrganizationRecord
    user: IamUserRecord
    roles: tuple[IamUserRoleRecord, ...]
    deployment_mode: DeploymentMode


@dataclass(frozen=True, slots=True)
class GrantGraceResult:
    """Result of granting a temporary SaaS grace period to an organization."""

    organization: IamOrganizationRecord
    previous_status: str
    grace_ends_at: datetime
    days: int
    reason: str


def get_self_registration_enabled(
    *,
    deployment_mode: str | None = None,
    env_value: str | None = None,
) -> bool:
    """Resolve ``ENABLE_SELF_REGISTRATION`` (default ``False`` in ``self_hosted``, ``True`` in ``saas``)."""
    mode = get_deployment_mode(deployment_mode)
    raw = os.getenv("ENABLE_SELF_REGISTRATION") if env_value is None else env_value
    if raw is None or not raw.strip():
        return mode == "saas"
    normalized = raw.strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ValueError(f"Unsupported ENABLE_SELF_REGISTRATION: {raw!r}")


def _validate_org_name(org_name: str) -> str:
    if not isinstance(org_name, str):
        raise SetupValidationError("Organization name must be a string.")
    cleaned = org_name.strip()
    if not cleaned or len(cleaned) > 200:
        raise SetupValidationError("Organization name must be between 1 and 200 characters.")
    return cleaned


def _validate_email(email: str) -> str:
    if not isinstance(email, str):
        raise SetupValidationError("Email must be a string.")
    cleaned = email.strip().lower()
    if not cleaned or len(cleaned) > 320 or not _EMAIL_RE.match(cleaned):
        raise SetupValidationError("Invalid email address.")
    return cleaned


def _validate_password(password: str) -> str:
    if not isinstance(password, str) or not password.strip():
        raise SetupValidationError("Password must not be empty.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise SetupValidationError(f"Password must be at least {MIN_PASSWORD_LENGTH} characters long.")
    if len(password) > MAX_PASSWORD_LENGTH:
        raise SetupValidationError(f"Password exceeds maximum length of {MAX_PASSWORD_LENGTH}.")
    return password


def _validate_ui_language(ui_language: str) -> str:
    if not isinstance(ui_language, str):
        raise SetupValidationError("UI language must be a string.")
    cleaned = ui_language.strip().lower()
    if cleaned not in _SUPPORTED_LANGUAGES:
        raise SetupValidationError(f"Unsupported UI language: {ui_language!r}")
    return cleaned


def _validate_country(value: str, *, field_name: str) -> str:
    if not isinstance(value, str):
        raise SetupValidationError(f"{field_name} must be a string.")
    cleaned = value.strip().upper()
    if not _COUNTRY_RE.match(cleaned):
        raise SetupValidationError(f"Invalid country code for {field_name}: {value!r}")
    return cleaned


def _validate_currency(value: str) -> str:
    if not isinstance(value, str):
        raise SetupValidationError("Currency must be a string.")
    cleaned = value.strip().upper()
    if not _CURRENCY_RE.match(cleaned):
        raise SetupValidationError(f"Invalid reporting currency: {value!r}")
    return cleaned


def _validate_uuid(raw_uuid: str) -> str:
    if not isinstance(raw_uuid, str) or not raw_uuid.strip():
        raise SetupNotFoundError("Organization not found.")
    try:
        return str(uuid.UUID(raw_uuid.strip()))
    except ValueError as exc:
        raise SetupNotFoundError("Organization not found.") from exc
