"""Pydantic v2 API schemas for Bill Connectors & Utility Supply Accounts.

Strict security contracts:
- Only ``public_uuid`` identifiers are exposed (never internal integer DB IDs).
- Only ``masked_config`` is returned (never plaintext secrets or ``identifier_config_enc``).
- All models use ``ConfigDict(frozen=True, extra="forbid")``.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.ingestion import MAX_POLLING_INTERVAL_HOURS, MIN_POLLING_INTERVAL_HOURS


class IngestionWarningOut(BaseModel):
    """Structured machine- and UI-friendly warning attached to an ingestion job."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    severity: str = "warning"
    message_key: str | None = None
    message: str
    field: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class IngestionJobOut(BaseModel):
    """Public representation of a staged bill ingestion job (UUID-only, zero DB IDs)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    job_id: str
    scope_type: Literal["building", "apartment"]
    scope_uuid: str | None = None
    scope_label: str | None = None
    source_type: str
    parser_tier: str
    status: str
    file_sha256: str
    has_staged_file: bool
    extracted_payload: dict[str, Any] = Field(default_factory=dict)
    validation_warnings: list[IngestionWarningOut] = Field(default_factory=list)
    created_at: datetime | None = None
    expires_at: datetime | None = None


def _reject_bool_int(value: Any, *, field_name: str) -> Any:
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be an integer, not bool.")
    return value


def _require_strict_bool(value: Any, *, field_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field_name} must be an explicit boolean.")
    return value


class ConnectorOut(BaseModel):
    """Public metadata for a registered country-aware bill connector plugin."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_code: str
    supported_countries: list[str]
    default_supply_category: str
    source_type: str
    config_fields: list[str] = Field(default_factory=list)


class ConnectorsListResponse(BaseModel):
    """Response returned by ``GET /api/v2/ingestion/connectors``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    country_code: str | None = None
    items: list[ConnectorOut] = Field(default_factory=list)
    total_count: int = 0


class SupplyAccountCreateRequest(BaseModel):
    """Request payload for ``POST /api/v2/ingestion/supply-accounts``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    scope_type: Literal["building", "apartment"] | None = None
    scope_uuid: str | None = Field(default=None, max_length=64)
    building_uuid: str | None = Field(default=None, max_length=64)
    apartment_uuid: str | None = Field(default=None, max_length=64)
    provider_code: str = Field(..., min_length=1, max_length=64)
    config: dict[str, Any]
    supply_category: str | None = Field(default=None, max_length=40)
    polling_enabled: bool = True
    polling_interval_hours: int = Field(
        default=24,
        ge=MIN_POLLING_INTERVAL_HOURS,
        le=MAX_POLLING_INTERVAL_HOURS,
    )
    notify_target_role: str | None = Field(default=None, max_length=40)
    notify_user_uuid: str | None = Field(default=None, max_length=64)

    @field_validator("polling_interval_hours", mode="before")
    @classmethod
    def _validate_interval(cls, value: Any) -> Any:
        return _reject_bool_int(value, field_name="polling_interval_hours")

    @field_validator("polling_enabled", mode="before")
    @classmethod
    def _validate_polling_enabled(cls, value: Any) -> bool:
        return _require_strict_bool(value, field_name="polling_enabled")


class SupplyAccountUpdateRequest(BaseModel):
    """Request payload for ``PATCH /api/v2/ingestion/supply-accounts/{account_uuid}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    config: dict[str, Any] | None = None
    supply_category: str | None = Field(default=None, max_length=40)
    polling_enabled: bool | None = None
    polling_interval_hours: int | None = Field(
        default=None,
        ge=MIN_POLLING_INTERVAL_HOURS,
        le=MAX_POLLING_INTERVAL_HOURS,
    )
    notify_target_role: str | None = Field(default=None, max_length=40)
    notify_user_uuid: str | None = Field(default=None, max_length=64)

    @field_validator("polling_interval_hours", mode="before")
    @classmethod
    def _validate_interval(cls, value: Any) -> Any:
        if value is None:
            return None
        return _reject_bool_int(value, field_name="polling_interval_hours")

    @field_validator("polling_enabled", mode="before")
    @classmethod
    def _validate_polling_enabled(cls, value: Any) -> bool | None:
        if value is None:
            return None
        return _require_strict_bool(value, field_name="polling_enabled")


class SupplyAccountOut(BaseModel):
    """Redacted utility supply account projection (UUID-only, ``masked_config`` only)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    account_uuid: str
    scope_type: Literal["building", "apartment"]
    scope_uuid: str | None = None
    scope_label: str | None = None
    country_code: str
    provider_code: str
    supply_category: str
    masked_config: dict[str, Any] = Field(default_factory=dict)
    polling_enabled: bool
    polling_interval_hours: int
    last_checked_at: datetime | None = None
    last_external_bill_id: str | None = None
    last_status: str
    consecutive_failures: int
    is_paused: bool
    notify_target_role: str | None = None
    notify_user_uuid: str | None = None
    created_at: datetime | None = None
    updated_at: datetime | None = None


class SupplyAccountListResponse(BaseModel):
    """Response returned by ``GET /api/v2/ingestion/supply-accounts``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    items: list[SupplyAccountOut] = Field(default_factory=list)
    total_count: int = 0


class SupplyAccountDeleteResponse(BaseModel):
    """Response returned by ``DELETE /api/v2/ingestion/supply-accounts/{account_uuid}``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    account_uuid: str
    deleted: bool = True


class SupplyAccountSyncResponse(BaseModel):
    """Response returned by ``POST /api/v2/ingestion/supply-accounts/{account_uuid}/sync``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    account: SupplyAccountOut
    connector_status: str
    ingested_jobs: list[IngestionJobOut] = Field(default_factory=list)
    duplicate_count: int = 0
    failed_attachment_count: int = 0
    auto_paused: bool = False
    error_message: str | None = None


__all__ = [
    "ConnectorOut",
    "ConnectorsListResponse",
    "SupplyAccountCreateRequest",
    "SupplyAccountDeleteResponse",
    "SupplyAccountListResponse",
    "SupplyAccountOut",
    "SupplyAccountSyncResponse",
    "SupplyAccountUpdateRequest",
]
