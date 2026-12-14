"""Pure DTOs, exceptions, Silo notification rules, and jitter/cooldown helpers for SupplyAccountService.

Zero SQLAlchemy, zero FastAPI, and zero Starlette imports.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from app.countries import CountryPackError, CountryRegistry
from app.domain.building import BuildingRecord
from app.domain.ingestion import (
    AUTO_PAUSE_FAILURE_THRESHOLD,
    INGESTION_SCOPE_TYPES,
    MAX_POLLING_INTERVAL_HOURS,
    MIN_POLLING_INTERVAL_HOURS,
    BillIngestionJobRecord,
    UtilitySupplyAccountRecord,
)
from app.plugins.bill_connectors import (
    BaseBillConnector,
    BillConnectorRegistry,
    UnknownBillConnectorError,
)
from app.repositories.iam_interfaces import IAMRepositoryPort
from app.repositories.interfaces import BuildingRepositoryPort

MANUAL_SYNC_COOLDOWN_MINUTES: int = 15
MANUAL_SYNC_COOLDOWN_SECONDS: int = MANUAL_SYNC_COOLDOWN_MINUTES * 60
DEFAULT_MAX_POLLING_JITTER_MINUTES: int = 60

BUILDING_SILO_NOTIFY_ROLES: frozenset[str] = frozenset({"building_admin", "org_admin"})
OWNERSHIP_SILO_NOTIFY_ROLES: frozenset[str] = frozenset(
    {"unit_owner", "co_owner", "property_manager", "org_admin"}
)
FORBIDDEN_NOTIFY_ROLES: frozenset[str] = frozenset(
    {"tenant", "co_tenant", "magic_link", "field_staff", "accountant", "agent"}
)

NotificationEvent = Literal[
    "new_bill_pending_review",
    "blocked_captcha",
    "auto_paused",
    "poll_error",
]
NotificationSilo = Literal["BUILDING_SILO", "OWNERSHIP_SILO"]


class SupplyAccountError(Exception):
    """Base application error for utility supply account management and polling."""

    http_status: int = 400
    error_key: str = "errors.supply_account_failed"

    def __init__(self, message: str, *, error_key: str | None = None) -> None:
        super().__init__(message)
        if error_key is not None:
            self.error_key = error_key


class SupplyAccountValidationError(SupplyAccountError):
    """Raised when supply account configuration, interval, or Silo target fails validation."""

    http_status: int = 422
    error_key: str = "errors.supply_account_validation_failed"


class SupplyAccountCountryMismatchError(SupplyAccountValidationError):
    """Raised when a connector is incompatible with the target building's country pack."""

    http_status: int = 422
    error_key: str = "errors.supply_account_country_mismatch"


class SupplyAccountNotFoundError(SupplyAccountError):
    """Raised when a supply account or target building/apartment is missing in the Silo."""

    http_status: int = 404
    error_key: str = "errors.not_found"


class SupplyAccountConflictError(SupplyAccountError):
    """Raised when an operation conflicts with current supply account state (e.g. disabled sync)."""

    http_status: int = 409
    error_key: str = "errors.supply_account_conflict"


class SupplyAccountCooldownError(SupplyAccountError):
    """Raised when manual sync is triggered within the 15-minute cooldown window (HTTP 429)."""

    http_status: int = 429
    error_key: str = "errors.supply_account_cooldown"

    def __init__(self, message: str, *, retry_after_seconds: int) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class SupplyAccountCryptoError(SupplyAccountError):
    """Raised when supply account encrypted credentials cannot be encrypted or decrypted."""

    http_status: int = 500
    error_key: str = "errors.supply_account_crypto_failed"


@dataclass(frozen=True, slots=True)
class SupplyAccountView:
    """Redacted supply account projection safe for API/UI consumption (never exposes plaintext secrets)."""

    account: UtilitySupplyAccountRecord
    masked_config: dict[str, Any] = field(default_factory=dict)
    country_code: str = "GR"

    @property
    def is_paused(self) -> bool:
        """Whether periodic polling is currently paused/disabled on this account."""
        return (
            not self.account.polling_enabled
            or self.account.last_status in ("disabled", "blocked_captcha")
            or self.account.consecutive_failures >= AUTO_PAUSE_FAILURE_THRESHOLD
        )


@dataclass(frozen=True, slots=True)
class SupplyAccountNotification:
    """Silo-targeted notification event emitted after connector polling."""

    organization_id: int
    account_uuid: str
    scope_type: str
    scope_id: int
    silo: NotificationSilo
    provider_code: str
    event_type: NotificationEvent
    target_role: str
    target_user_id: int | None
    recipient_user_ids: tuple[int, ...] = ()
    created_job_uuids: tuple[str, ...] = ()
    status: str = "ok"
    consecutive_failures: int = 0
    message_key: str = ""
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class SupplyAccountSyncResult:
    """Outcome of a manual or scheduled connector poll for one utility supply account."""

    view: SupplyAccountView
    connector_status: str
    ingested_jobs: tuple[BillIngestionJobRecord, ...] = ()
    duplicate_count: int = 0
    failed_attachment_count: int = 0
    auto_paused: bool = False
    error_message: str | None = None
    notifications: tuple[SupplyAccountNotification, ...] = ()


@dataclass(frozen=True, slots=True)
class DuePollingRunReport:
    """Aggregated deterministic summary returned by ``run_due_connector_polls(...)``."""

    evaluated_at: datetime
    organizations_scanned: int
    accounts_evaluated: int
    due_accounts_polled: int
    skipped_not_due: int
    ingested_jobs_count: int
    auto_paused_count: int
    error_count: int
    results: tuple[SupplyAccountSyncResult, ...] = ()
    notifications: tuple[SupplyAccountNotification, ...] = ()


def ensure_utc(dt: datetime) -> datetime:
    """Normalize a datetime value to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def validate_polling_interval(hours: int) -> int:
    """Ensure ``polling_interval_hours`` is an integer within ``[24, 72]``."""
    if isinstance(hours, bool) or not isinstance(hours, int):
        raise SupplyAccountValidationError("polling_interval_hours must be an integer.")
    if hours < MIN_POLLING_INTERVAL_HOURS or hours > MAX_POLLING_INTERVAL_HOURS:
        raise SupplyAccountValidationError(
            f"polling_interval_hours must be between {MIN_POLLING_INTERVAL_HOURS} and {MAX_POLLING_INTERVAL_HOURS}."
        )
    return hours


def validate_scope_target(scope_type: str, scope_id: int) -> tuple[str, int]:
    """Validate ``scope_type`` ('building'|'apartment') and positive integer ``scope_id``."""
    if not isinstance(scope_type, str) or scope_type.strip() not in INGESTION_SCOPE_TYPES:
        raise SupplyAccountValidationError(
            f"Unsupported scope_type {scope_type!r}; expected one of {INGESTION_SCOPE_TYPES}."
        )
    if isinstance(scope_id, bool) or not isinstance(scope_id, int) or scope_id <= 0:
        raise SupplyAccountValidationError("scope_id must be a positive integer.")
    return scope_type.strip(), scope_id


def validate_supply_category(raw_category: str | None, *, default_category: str) -> str:
    """Normalize ``supply_category`` falling back to connector default."""
    if raw_category is None:
        return default_category
    if not isinstance(raw_category, str):
        raise SupplyAccountValidationError("supply_category must be a string.")
    cleaned = raw_category.strip().lower()
    if not cleaned:
        return default_category
    if len(cleaned) > 40:
        raise SupplyAccountValidationError("supply_category cannot exceed 40 characters.")
    return cleaned


def resolve_silo_and_notify_role(
    scope_type: str,
    notify_target_role: str | None,
) -> tuple[NotificationSilo, str]:
    """Enforce strict 3-Silo notification role boundaries for supply accounts."""
    silo: NotificationSilo = "BUILDING_SILO" if scope_type == "building" else "OWNERSHIP_SILO"
    default_role = "building_admin" if scope_type == "building" else "unit_owner"
    allowed = BUILDING_SILO_NOTIFY_ROLES if scope_type == "building" else OWNERSHIP_SILO_NOTIFY_ROLES

    if notify_target_role is None or (isinstance(notify_target_role, str) and not notify_target_role.strip()):
        return silo, default_role
    if not isinstance(notify_target_role, str):
        raise SupplyAccountValidationError("notify_target_role must be a string.")

    cleaned = notify_target_role.strip().lower()
    if cleaned in FORBIDDEN_NOTIFY_ROLES or cleaned not in allowed:
        raise SupplyAccountValidationError(
            f"notify_target_role {notify_target_role!r} is not permitted for {silo} ({scope_type} scope)."
        )
    return silo, cleaned


def compute_account_jitter_seconds(
    account_uuid: str,
    *,
    last_checked_at: datetime | None = None,
    max_jitter_minutes: int = DEFAULT_MAX_POLLING_JITTER_MINUTES,
) -> int:
    """Compute a deterministic per-account/per-cycle jitter in ``[0, max_jitter_minutes * 60]`` seconds."""
    if isinstance(max_jitter_minutes, bool) or not isinstance(max_jitter_minutes, int) or max_jitter_minutes < 0:
        raise ValueError("max_jitter_minutes must be a non-negative integer.")
    if max_jitter_minutes == 0:
        return 0
    max_seconds = max_jitter_minutes * 60
    seed_ts = ensure_utc(last_checked_at).isoformat() if last_checked_at is not None else "initial"
    digest = hashlib.sha256(f"{account_uuid}:{seed_ts}".encode("utf-8")).digest()
    raw_int = int.from_bytes(digest[:8], "big")
    return raw_int % (max_seconds + 1)


def is_supply_account_due(
    account: UtilitySupplyAccountRecord,
    *,
    now: datetime,
    jitter_seconds: int | None = None,
    max_jitter_minutes: int = DEFAULT_MAX_POLLING_JITTER_MINUTES,
) -> bool:
    """Return ``True`` when an enabled supply account is mature for scheduled polling."""
    if not account.polling_enabled:
        return False
    if account.last_status in ("disabled", "blocked_captcha"):
        return False
    if account.consecutive_failures >= AUTO_PAUSE_FAILURE_THRESHOLD:
        return False
    if account.last_checked_at is None:
        return True

    now_utc = ensure_utc(now)
    last_utc = ensure_utc(account.last_checked_at)
    resolved_jitter = (
        compute_account_jitter_seconds(
            account.public_uuid,
            last_checked_at=last_utc,
            max_jitter_minutes=max_jitter_minutes,
        )
        if jitter_seconds is None
        else max(0, int(jitter_seconds))
    )
    due_at = last_utc + timedelta(hours=account.polling_interval_hours, seconds=resolved_jitter)
    return due_at <= now_utc


def check_manual_sync_cooldown(
    last_checked_at: datetime | None,
    *,
    now: datetime,
    cooldown_seconds: int = MANUAL_SYNC_COOLDOWN_SECONDS,
) -> None:
    """Raise ``SupplyAccountCooldownError`` (HTTP 429) if polled less than ``cooldown_seconds`` ago."""
    if last_checked_at is None or cooldown_seconds <= 0:
        return
    now_utc = ensure_utc(now)
    last_utc = ensure_utc(last_checked_at)
    elapsed = (now_utc - last_utc).total_seconds()
    if elapsed < cooldown_seconds:
        remaining = int(cooldown_seconds - elapsed) + (
            1 if (cooldown_seconds - elapsed) % 1 > 0 else 0
        )
        raise SupplyAccountCooldownError(
            f"Manual sync cooldown active; retry after {max(1, remaining)} seconds.",
            retry_after_seconds=max(1, remaining),
        )


def resolve_scope_building_and_country(
    *,
    building_repo: BuildingRepositoryPort,
    organization_id: int,
    scope_type: str,
    scope_id: int,
) -> tuple[BuildingRecord, str]:
    """Load the active building for a ``building`` or ``apartment`` scope and validate its Country Pack."""
    if scope_type == "building":
        building = building_repo.get_building_by_id(scope_id, organization_id=organization_id)
        if building is None or not building.is_active:
            raise SupplyAccountNotFoundError("Target building not found in organization.")
    else:
        apt = building_repo.get_apartment_by_id(scope_id, organization_id=organization_id)
        if apt is None or not apt.is_active:
            raise SupplyAccountNotFoundError("Target apartment not found in organization.")
        building = building_repo.get_building_by_id(apt.building_id, organization_id=organization_id)
        if building is None or not building.is_active:
            raise SupplyAccountNotFoundError("Target building not found in organization.")

    try:
        pack = CountryRegistry.load(building.country_code)
    except CountryPackError as exc:
        raise SupplyAccountValidationError(str(exc)) from exc
    return building, pack.country_code


def resolve_connector_for_country(
    registry: BillConnectorRegistry,
    provider_code: str,
    *,
    country_code: str,
) -> BaseBillConnector:
    """Resolve a registered connector and ensure it supports ``country_code``."""
    if not isinstance(provider_code, str) or not provider_code.strip():
        raise SupplyAccountValidationError("provider_code must be a non-empty string.")
    try:
        connector = registry.get(provider_code)
    except (UnknownBillConnectorError, ValueError) as exc:
        raise SupplyAccountValidationError(f"Unknown bill connector: {provider_code!r}") from exc

    if not connector.supports_country(country_code):
        raise SupplyAccountCountryMismatchError(
            f"Connector {connector.provider_code!r} is not supported for country {country_code!r}."
        )
    return connector


def validate_notify_user_in_silo(
    *,
    iam_repo: IAMRepositoryPort,
    building_repo: BuildingRepositoryPort,
    organization_id: int,
    building: BuildingRecord,
    scope_type: str,
    scope_id: int,
    target_role: str,
    notify_user_id: int | None,
    now: datetime,
) -> int | None:
    """Verify ``notify_user_id`` belongs to the organization and is authorized in the target Silo."""
    if notify_user_id is None:
        return None
    if isinstance(notify_user_id, bool) or not isinstance(notify_user_id, int) or notify_user_id <= 0:
        raise SupplyAccountValidationError("notify_user_id must be a positive integer.")

    user = iam_repo.get_user_by_id(notify_user_id)
    if user is None or not user.is_active:
        raise SupplyAccountNotFoundError("Target notification user not found.")

    roles = iam_repo.list_active_user_roles(notify_user_id, organization_id=organization_id, as_of=now)
    if not roles:
        raise SupplyAccountNotFoundError("Target notification user has no active role in organization.")

    for role_rec in roles:
        r_name = role_rec.role.strip().lower()
        if r_name == "org_admin" and role_rec.scope_type == "organization":
            return notify_user_id
        if scope_type == "building":
            if r_name == "building_admin" and (
                role_rec.scope_type == "organization"
                or (role_rec.scope_type == "building" and role_rec.scope_id == building.id)
            ):
                return notify_user_id
        elif r_name in ("unit_owner", "co_owner", "property_manager") and (
            (role_rec.scope_type in ("unit", "apartment") and role_rec.scope_id == scope_id)
            or (role_rec.scope_type == "building" and role_rec.scope_id == building.id)
            or role_rec.scope_type == "organization"
        ):
            return notify_user_id

    if scope_type == "apartment":
        owners = building_repo.list_unit_owners_for_apartment(
            scope_id, organization_id=organization_id, active_only=True, on_date=now.date()
        )
        if any(o.user_id == notify_user_id and o.ownership_type in ("full_ownership", "usufruct") for o in owners):
            return notify_user_id

    raise SupplyAccountValidationError(
        f"notify_user_id {notify_user_id} is not authorized in the {scope_type} Silo ({target_role})."
    )
