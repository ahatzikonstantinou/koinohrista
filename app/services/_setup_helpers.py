"""Pure hexagonal DTOs, exceptions, and validators for ``FirstRunSetupService``.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import TypedDict

from app.countries import CountryPack, CountryPackError, CountryRegistry
from app.countries.rental_policy import RentalPolicy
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


class PropertyJurisdiction(TypedDict):
    property_country_code: str
    property_subdivision: str | None
    property_time_zone: str


@dataclass(frozen=True, slots=True)
class PropertySubdivisionOptions:
    subdivision: str | None
    time_zones: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class PropertyCountryOptions:
    country_code: str
    country_name: str
    subdivisions: tuple[PropertySubdivisionOptions, ...]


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


def _active_property_policies(pack: CountryPack, reference_date: date) -> list[RentalPolicy]:
    return [
        policy for policy in pack.rental_policies
        if policy.locality is None
        and policy.effective_from <= reference_date
        and (policy.effective_to is None or reference_date < policy.effective_to)
    ]


def _property_subdivisions(active_policies: list[RentalPolicy]) -> list[str]:
    return sorted({policy.subdivision for policy in active_policies if policy.subdivision is not None})


def _property_time_zones(active_policies: list[RentalPolicy], subdivision: str | None) -> list[str]:
    # A regional zone replaces the national zone for the same contract category.
    zone_rules = {
        policy.contract_category: policy.rent["time_zone"]
        for scope in (None, subdivision)
        for policy in active_policies
        if policy.subdivision == scope and "time_zone" in policy.rent
    }
    zones = {rule.default for rule in zone_rules.values()}
    for rule in zone_rules.values():
        if "organization" in rule.override_at:
            zones.update(rule.allowed)

    return sorted(zones)


def list_property_jurisdiction_options(reference_date: date) -> list[PropertyCountryOptions]:
    """Expose installed, selectable combinations without returning policy details."""
    countries: list[PropertyCountryOptions] = []
    for country_code in CountryRegistry.list_available():
        try:
            pack = CountryRegistry.load(country_code)
        except CountryPackError:
            continue
        active_policies = _active_property_policies(pack, reference_date)
        subdivisions: list[PropertySubdivisionOptions] = []
        for subdivision in _property_subdivisions(active_policies) or [None]:
            zones = _property_time_zones(active_policies, subdivision)
            if zones:
                subdivisions.append(PropertySubdivisionOptions(subdivision, tuple(zones)))
        if subdivisions:
            countries.append(PropertyCountryOptions(pack.country_code, pack.country_name, tuple(subdivisions)))
    return countries


def _validate_property_jurisdiction(
    country_code: str | None,
    subdivision: str | None,
    time_zone: str | None,
    reference_date: date,
) -> PropertyJurisdiction:
    if country_code is None:
        countries = CountryRegistry.list_available()
        if len(countries) != 1:
            raise SetupValidationError("Select a property country from the installed country packs.")
        country_code = countries[0]
    country_code = _validate_country(country_code, field_name="property_country_code")
    try:
        pack = CountryRegistry.load(country_code)
    except CountryPackError as exc:
        raise SetupValidationError(f"Property country {country_code} is unavailable: {exc}") from exc

    active_policies = _active_property_policies(pack, reference_date)
    subdivisions = _property_subdivisions(active_policies)
    if subdivision is not None:
        if not isinstance(subdivision, str) or subdivision.strip().upper() not in subdivisions:
            raise SetupValidationError(f"Select a supported property subdivision for {country_code}.")
        subdivision = subdivision.strip().upper()
    elif len(subdivisions) > 1:
        raise SetupValidationError(f"Select a property subdivision for {country_code}.")
    elif subdivisions:
        subdivision = subdivisions[0]

    zones = _property_time_zones(active_policies, subdivision)
    if not zones:
        raise SetupValidationError(f"No active property time zone is configured for {subdivision or country_code}.")
    if time_zone is None and len(zones) == 1:
        time_zone = zones[0]
    if not isinstance(time_zone, str) or time_zone.strip() not in zones:
        raise SetupValidationError(f"Select a supported property time zone ({', '.join(zones)}).")

    return {
        "property_country_code": country_code,
        "property_subdivision": subdivision,
        "property_time_zone": time_zone.strip(),
    }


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
