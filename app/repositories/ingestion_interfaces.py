"""Hexagonal repository port (interface) for Unified Bill Ingestion using typing.Protocol.

This contract depends exclusively on pure ``app.domain.ingestion`` dataclasses and
standard-library primitives so that ingestion services stay completely decoupled
from SQLAlchemy, FastAPI, and Pydantic.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from app.domain.ingestion import (
    BillIngestionJobRecord,
    OcrQuotaStatus,
    UtilitySupplyAccountRecord,
)


@runtime_checkable
class IngestionRepositoryPort(Protocol):
    """Port for utility supply accounts, atomic monthly OCR quotas, and staged bill ingestion jobs."""

    # --- Utility Supply Accounts ---
    def create_supply_account(
        self,
        record: UtilitySupplyAccountRecord,
    ) -> UtilitySupplyAccountRecord: ...

    def get_supply_account_by_id(
        self,
        account_id: int,
        *,
        organization_id: int | None = None,
    ) -> UtilitySupplyAccountRecord | None: ...

    def get_supply_account_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> UtilitySupplyAccountRecord | None: ...

    def list_supply_accounts(
        self,
        organization_id: int,
        *,
        scope_type: str | None = None,
        scope_id: int | None = None,
        provider_code: str | None = None,
        polling_enabled: bool | None = None,
    ) -> list[UtilitySupplyAccountRecord]: ...

    def update_supply_account(
        self,
        record: UtilitySupplyAccountRecord,
        *,
        organization_id: int | None = None,
    ) -> UtilitySupplyAccountRecord | None: ...

    def delete_supply_account(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    # --- Monthly AI OCR Quotas ---
    def get_monthly_quota(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        year: int,
        month: int,
    ) -> OcrQuotaStatus: ...

    def consume_monthly_quota(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        year: int,
        month: int,
        *,
        units: int = 1,
        limit_count: int | None = None,
    ) -> OcrQuotaStatus | None: ...

    def set_monthly_quota_limit(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        year: int,
        month: int,
        *,
        limit_count: int,
    ) -> OcrQuotaStatus: ...

    # --- Bill Ingestion Jobs ---
    def create_ingestion_job(
        self,
        record: BillIngestionJobRecord,
    ) -> BillIngestionJobRecord: ...

    def get_ingestion_job_by_id(
        self,
        job_id: int,
        *,
        organization_id: int | None = None,
    ) -> BillIngestionJobRecord | None: ...

    def get_ingestion_job_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> BillIngestionJobRecord | None: ...

    def list_ingestion_jobs(
        self,
        organization_id: int,
        *,
        scope_type: str | None = None,
        scope_id: int | None = None,
        status: str | None = None,
        source_type: str | None = None,
        limit: int = 100,
    ) -> list[BillIngestionJobRecord]: ...

    def find_active_job_by_sha256(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        file_sha256: str,
    ) -> BillIngestionJobRecord | None: ...

    def update_ingestion_job(
        self,
        record: BillIngestionJobRecord,
        *,
        organization_id: int | None = None,
    ) -> BillIngestionJobRecord | None: ...

    def delete_ingestion_job(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool: ...

    def list_expired_staging_jobs(
        self,
        *,
        as_of: datetime | None = None,
        organization_id: int | None = None,
        only_with_staging_path: bool = True,
        limit: int = 100,
    ) -> list[BillIngestionJobRecord]: ...
