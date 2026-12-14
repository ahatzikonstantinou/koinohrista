"""Pure ORM <-> domain record mapping and validation helpers for ``SQLAlchemyIngestionRepository``."""

from __future__ import annotations

import copy
from typing import Any

from app.db.models.ingestion import (
    BillIngestionJob,
    OcrMonthlyQuota,
    UtilitySupplyAccount,
)
from app.domain.ingestion import (
    BillIngestionJobRecord,
    OcrMonthlyQuotaRecord,
    UtilitySupplyAccountRecord,
    default_ocr_monthly_limit,
)
from app.repositories._building_mappers import copy_json_dict
from app.repositories.base import extract_fields

UTILITY_SUPPLY_ACCOUNT_FIELDS = (
    "scope_type",
    "scope_id",
    "provider_code",
    "supply_category",
    "identifier_config_enc",
    "polling_enabled",
    "polling_interval_hours",
    "last_checked_at",
    "last_external_bill_id",
    "last_status",
    "consecutive_failures",
    "notify_target_role",
    "notify_user_id",
)

BILL_INGESTION_JOB_FIELDS = (
    "scope_type",
    "scope_id",
    "source_type",
    "file_sha256",
    "staging_file_path",
    "parser_tier",
    "status",
    "linked_expense_bill_id",
    "created_by_user_id",
    "expires_at",
)


def copy_json_list(value: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return a deep copy of a JSON list to isolate immutable domain records from ORM state."""
    return copy.deepcopy(list(value or []))


def normalize_sha256(file_sha256: str) -> str:
    """Normalize a SHA-256 hex digest for consistent scoped deduplication."""
    return file_sha256.strip().lower()


def validate_scope_type(scope_type: str) -> str:
    """Validate an ingestion scope type (``'building'`` or ``'apartment'``)."""
    default_ocr_monthly_limit(scope_type)
    return scope_type


def validate_quota_period(year: int, month: int) -> None:
    """Validate calendar year and month bounds matching DB check constraints."""
    if year < 1900 or year > 2200:
        raise ValueError(f"year must be between 1900 and 2200, got {year!r}")
    if month < 1 or month > 12:
        raise ValueError(f"month must be between 1 and 12, got {month!r}")


def to_supply_account_record(orm: UtilitySupplyAccount) -> UtilitySupplyAccountRecord:
    """Convert a ``UtilitySupplyAccount`` ORM entity to an immutable domain record."""
    return UtilitySupplyAccountRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, UTILITY_SUPPLY_ACCOUNT_FIELDS),
    )


def to_ocr_quota_record(orm: OcrMonthlyQuota) -> OcrMonthlyQuotaRecord:
    """Convert an ``OcrMonthlyQuota`` ORM entity to an immutable domain record."""
    return OcrMonthlyQuotaRecord(
        id=orm.id,
        organization_id=orm.organization_id,
        scope_type=orm.scope_type,
        scope_id=orm.scope_id,
        year=orm.year,
        month=orm.month,
        used_count=orm.used_count,
        limit_count=orm.limit_count,
        updated_at=orm.updated_at,
    )


def to_ingestion_job_record(orm: BillIngestionJob) -> BillIngestionJobRecord:
    """Convert a ``BillIngestionJob`` ORM entity to an immutable domain record."""
    return BillIngestionJobRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        extracted_payload_json=copy_json_dict(orm.extracted_payload_json),
        validation_warnings_json=copy_json_list(orm.validation_warnings_json),
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, BILL_INGESTION_JOB_FIELDS),
    )
