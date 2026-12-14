"""Pure immutable domain records and constants for Unified Bill Ingestion & 2-Tier OCR.

Zero framework dependencies (no SQLAlchemy, no FastAPI, no Pydantic).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

BUILDING_OCR_MONTHLY_LIMIT: int = 25
APARTMENT_OCR_MONTHLY_LIMIT: int = 15

DEFAULT_POLLING_INTERVAL_HOURS: int = 24
MIN_POLLING_INTERVAL_HOURS: int = 24
MAX_POLLING_INTERVAL_HOURS: int = 72
AUTO_PAUSE_FAILURE_THRESHOLD: int = 5
STAGING_FILE_TTL_HOURS: int = 24

INGESTION_SCOPE_TYPES: tuple[str, ...] = ("building", "apartment")
SUPPLY_ACCOUNT_STATUSES: tuple[str, ...] = (
    "ok",
    "no_new_bill",
    "blocked_captcha",
    "parse_error",
    "disabled",
)
INGESTION_SOURCE_TYPES: tuple[str, ...] = (
    "camera_ocr",
    "email_inbox",
    "provider_api",
)
PARSER_TIERS: tuple[str, ...] = ("deterministic", "ai_ocr")
INGESTION_JOB_STATUSES: tuple[str, ...] = (
    "pending_review",
    "confirmed",
    "discarded",
    "failed",
)
ACTIVE_INGESTION_JOB_STATUSES: tuple[str, ...] = (
    "pending_review",
    "confirmed",
)
EXPENSE_BILL_INGESTION_SOURCES: tuple[str, ...] = (
    "manual",
    "camera_ocr",
    "email_inbox",
    "provider_api",
    "import",
)
EXPENSE_BILL_VERIFICATION_STATUSES: tuple[str, ...] = (
    "verified",
    "pending_review",
    "rejected",
)

SUPPLY_ACCOUNT_AUDIT_EVENTS: tuple[str, ...] = (
    "supply_account_created",
    "supply_account_updated",
    "supply_account_credentials_rotated",
    "supply_account_credentials_decrypted",
    "supply_account_unpaused",
    "supply_account_manual_sync",
    "supply_account_auto_paused",
    "supply_account_disabled",
    "supply_account_deleted",
)

_AUTO_INT_SENTINEL: int = -1


def _new_uuid() -> str:
    return str(uuid.uuid4())


def default_ocr_monthly_limit(scope_type: str) -> int:
    """Return the default monthly AI OCR quota cap for a ``building`` or ``apartment`` scope."""
    if scope_type == "building":
        return BUILDING_OCR_MONTHLY_LIMIT
    if scope_type == "apartment":
        return APARTMENT_OCR_MONTHLY_LIMIT
    raise ValueError(
        f"Unsupported OCR quota scope_type {scope_type!r}; expected 'building' or 'apartment'."
    )


@dataclass(frozen=True, slots=True)
class UtilitySupplyAccountRecord:
    """Configured utility portal/API/email supply account for periodic bill ingestion."""

    organization_id: int
    scope_type: str
    scope_id: int
    provider_code: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    supply_category: str = "general"
    identifier_config_enc: str | None = None
    polling_enabled: bool = True
    polling_interval_hours: int = DEFAULT_POLLING_INTERVAL_HOURS
    last_checked_at: datetime | None = None
    last_external_bill_id: str | None = None
    last_status: str = "ok"
    consecutive_failures: int = 0
    notify_target_role: str | None = None
    notify_user_id: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None

    @property
    def is_auto_paused(self) -> bool:
        """Whether consecutive polling failures reached the auto-pause threshold."""
        return self.consecutive_failures >= AUTO_PAUSE_FAILURE_THRESHOLD


@dataclass(frozen=True, slots=True)
class OcrQuotaStatus:
    """Evaluated monthly AI OCR quota snapshot for a building or apartment scope."""

    used_count: int
    limit_count: int
    remaining_count: int = _AUTO_INT_SENTINEL
    organization_id: int | None = None
    scope_type: str | None = None
    scope_id: int | None = None
    year: int | None = None
    month: int | None = None

    def __post_init__(self) -> None:
        if self.used_count < 0:
            raise ValueError("used_count must be >= 0.")
        if self.limit_count < 0:
            raise ValueError("limit_count must be >= 0.")
        if self.remaining_count == _AUTO_INT_SENTINEL:
            object.__setattr__(
                self,
                "remaining_count",
                max(0, self.limit_count - self.used_count),
            )
        elif self.remaining_count < 0:
            raise ValueError("remaining_count must be >= 0.")

    @property
    def is_exhausted(self) -> bool:
        """Whether all monthly AI OCR quota units have been consumed."""
        return self.remaining_count <= 0

    @classmethod
    def for_default_scope(
        cls,
        *,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        year: int,
        month: int,
    ) -> OcrQuotaStatus:
        """Build an unused default quota status snapshot when no DB row exists yet."""
        limit = default_ocr_monthly_limit(scope_type)
        return cls(
            used_count=0,
            limit_count=limit,
            remaining_count=limit,
            organization_id=organization_id,
            scope_type=scope_type,
            scope_id=scope_id,
            year=year,
            month=month,
        )


@dataclass(frozen=True, slots=True)
class OcrMonthlyQuotaRecord:
    """Persisted monthly AI OCR usage counter per ``(organization_id, scope_type, scope_id, year, month)``."""

    organization_id: int
    scope_type: str
    scope_id: int
    year: int
    month: int
    id: int | None = None
    used_count: int = 0
    limit_count: int = _AUTO_INT_SENTINEL
    updated_at: datetime | None = None

    def __post_init__(self) -> None:
        if self.used_count < 0:
            raise ValueError("used_count must be >= 0.")
        if self.limit_count == _AUTO_INT_SENTINEL:
            object.__setattr__(
                self,
                "limit_count",
                default_ocr_monthly_limit(self.scope_type),
            )
        elif self.limit_count < 0:
            raise ValueError("limit_count must be >= 0.")

    @property
    def remaining_count(self) -> int:
        """Remaining monthly AI OCR quota calls available."""
        return max(0, self.limit_count - self.used_count)

    @property
    def is_exhausted(self) -> bool:
        """Whether all monthly AI OCR quota calls have been consumed."""
        return self.remaining_count <= 0

    def to_status(self) -> OcrQuotaStatus:
        """Project this quota record into an immutable ``OcrQuotaStatus`` snapshot."""
        return OcrQuotaStatus(
            used_count=self.used_count,
            limit_count=self.limit_count,
            remaining_count=self.remaining_count,
            organization_id=self.organization_id,
            scope_type=self.scope_type,
            scope_id=self.scope_id,
            year=self.year,
            month=self.month,
        )


@dataclass(frozen=True, slots=True)
class BillIngestionJobRecord:
    """Staged bill ingestion job awaiting Human-in-the-Loop review or finalized confirmation."""

    organization_id: int
    scope_type: str
    scope_id: int
    source_type: str
    file_sha256: str
    id: int | None = None
    public_uuid: str = field(default_factory=_new_uuid)
    staging_file_path: str | None = None
    parser_tier: str = "deterministic"
    extracted_payload_json: dict[str, Any] = field(default_factory=dict)
    validation_warnings_json: list[dict[str, Any]] = field(default_factory=list)
    status: str = "pending_review"
    linked_expense_bill_id: int | None = None
    created_by_user_id: int | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None
    expires_at: datetime | None = None

    @property
    def is_active_for_dedup(self) -> bool:
        """Whether this job participates in scoped SHA-256 deduplication."""
        return self.status in ACTIVE_INGESTION_JOB_STATUSES
