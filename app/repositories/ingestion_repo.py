"""SQLAlchemy 2.0 repository adapter implementing ``IngestionRepositoryPort``."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models.building import utcnow
from app.db.models.ingestion import (
    BillIngestionJob,
    OcrMonthlyQuota,
    UtilitySupplyAccount,
)
from app.domain.ingestion import (
    ACTIVE_INGESTION_JOB_STATUSES,
    BillIngestionJobRecord,
    OcrQuotaStatus,
    UtilitySupplyAccountRecord,
    default_ocr_monthly_limit,
)
from app.repositories._building_mappers import copy_json_dict
from app.repositories._ingestion_mappers import (
    BILL_INGESTION_JOB_FIELDS,
    UTILITY_SUPPLY_ACCOUNT_FIELDS,
    copy_json_list,
    normalize_sha256,
    to_ingestion_job_record,
    to_ocr_quota_record,
    to_supply_account_record,
    validate_quota_period,
    validate_scope_type,
)
from app.repositories.base import BaseRepository


def _assign_ingestion_job_payload(orm: BillIngestionJob, record: BillIngestionJobRecord) -> None:
    orm.file_sha256 = normalize_sha256(record.file_sha256)
    orm.extracted_payload_json = copy_json_dict(record.extracted_payload_json)
    orm.validation_warnings_json = copy_json_list(record.validation_warnings_json)


def _assign_supply_account_normalized(
    orm: UtilitySupplyAccount,
    record: UtilitySupplyAccountRecord,
) -> None:
    orm.provider_code = record.provider_code.strip()


def _quota_predicates(
    organization_id: int,
    scope_type: str,
    scope_id: int,
    year: int,
    month: int,
) -> tuple[Any, ...]:
    return (
        OcrMonthlyQuota.organization_id == organization_id,
        OcrMonthlyQuota.scope_type == scope_type,
        OcrMonthlyQuota.scope_id == scope_id,
        OcrMonthlyQuota.year == year,
        OcrMonthlyQuota.month == month,
    )


class SQLAlchemyIngestionRepository(BaseRepository[BillIngestionJob]):
    """SQLAlchemy 2.0 adapter satisfying ``IngestionRepositoryPort`` with immutable domain outputs."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, BillIngestionJob)

    # --- Utility Supply Accounts ---

    def create_supply_account(
        self,
        record: UtilitySupplyAccountRecord,
    ) -> UtilitySupplyAccountRecord:
        validate_scope_type(record.scope_type)
        return self._create_entity(
            UtilitySupplyAccount,
            record,
            UTILITY_SUPPLY_ACCOUNT_FIELDS,
            to_supply_account_record,
            extra_kwargs={"provider_code": record.provider_code.strip()},
        )

    def get_supply_account_by_id(
        self,
        account_id: int,
        *,
        organization_id: int | None = None,
    ) -> UtilitySupplyAccountRecord | None:
        return self._get_record(
            UtilitySupplyAccount,
            to_supply_account_record,
            entity_id=account_id,
            organization_id=organization_id,
        )

    def get_supply_account_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> UtilitySupplyAccountRecord | None:
        return self._get_record(
            UtilitySupplyAccount,
            to_supply_account_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_supply_accounts(
        self,
        organization_id: int,
        *,
        scope_type: str | None = None,
        scope_id: int | None = None,
        provider_code: str | None = None,
        polling_enabled: bool | None = None,
    ) -> list[UtilitySupplyAccountRecord]:
        criteria: list[Any] = []
        if scope_type is not None:
            validate_scope_type(scope_type)
            criteria.append(UtilitySupplyAccount.scope_type == scope_type)
        if scope_id is not None:
            criteria.append(UtilitySupplyAccount.scope_id == scope_id)
        if provider_code is not None:
            criteria.append(UtilitySupplyAccount.provider_code == provider_code.strip())
        if polling_enabled is not None:
            criteria.append(UtilitySupplyAccount.polling_enabled.is_(polling_enabled))
        return self._list_records(
            UtilitySupplyAccount,
            to_supply_account_record,
            *criteria,
            organization_id=organization_id,
            order_by=(
                UtilitySupplyAccount.scope_type,
                UtilitySupplyAccount.scope_id,
                UtilitySupplyAccount.id,
            ),
        )

    def update_supply_account(
        self,
        record: UtilitySupplyAccountRecord,
        *,
        organization_id: int | None = None,
    ) -> UtilitySupplyAccountRecord | None:
        validate_scope_type(record.scope_type)
        return self._update_entity(
            UtilitySupplyAccount,
            record,
            UTILITY_SUPPLY_ACCOUNT_FIELDS,
            to_supply_account_record,
            organization_id=organization_id,
            extra_assign=_assign_supply_account_normalized,
        )

    def delete_supply_account(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool:
        return self._delete_by_uuid(
            UtilitySupplyAccount,
            public_uuid,
            organization_id=organization_id,
        )

    # --- Monthly AI OCR Quotas ---

    def _query_quota_orm(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        year: int,
        month: int,
        *,
        populate_existing: bool = False,
    ) -> OcrMonthlyQuota | None:
        stmt = self.select(OcrMonthlyQuota).where(
            *_quota_predicates(organization_id, scope_type, scope_id, year, month)
        )
        if populate_existing:
            stmt = stmt.execution_options(populate_existing=True)
        return self.session.scalar(stmt)

    def _try_atomic_quota_increment(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        year: int,
        month: int,
        units: int,
    ) -> OcrQuotaStatus | None:
        stmt = (
            update(OcrMonthlyQuota)
            .where(
                *_quota_predicates(organization_id, scope_type, scope_id, year, month),
                OcrMonthlyQuota.used_count + units <= OcrMonthlyQuota.limit_count,
            )
            .values(used_count=OcrMonthlyQuota.used_count + units, updated_at=utcnow())
        )
        result = self.session.execute(stmt)
        if (result.rowcount or 0) == 0:
            return None
        orm = self._query_quota_orm(
            organization_id, scope_type, scope_id, year, month, populate_existing=True
        )
        if orm is None:  # pragma: no cover - defensive invariant after rowcount == 1
            return None
        return to_ocr_quota_record(orm).to_status()

    def get_monthly_quota(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        year: int,
        month: int,
    ) -> OcrQuotaStatus:
        validate_scope_type(scope_type)
        validate_quota_period(year, month)
        orm = self._query_quota_orm(organization_id, scope_type, scope_id, year, month)
        if orm is None:
            return OcrQuotaStatus.for_default_scope(
                organization_id=organization_id,
                scope_type=scope_type,
                scope_id=scope_id,
                year=year,
                month=month,
            )
        return to_ocr_quota_record(orm).to_status()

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
    ) -> OcrQuotaStatus | None:
        """Atomically consume monthly AI OCR quota; returns ``None`` if quota is exhausted."""
        default_limit = default_ocr_monthly_limit(scope_type)
        validate_quota_period(year, month)
        if units < 1:
            raise ValueError("units must be >= 1.")
        resolved_limit = default_limit if limit_count is None else limit_count
        if resolved_limit < 0:
            raise ValueError("limit_count must be >= 0.")

        # Flush pending session state (autoflush=False) before direct UPDATE.
        self.session.flush()
        incremented = self._try_atomic_quota_increment(
            organization_id, scope_type, scope_id, year, month, units
        )
        if incremented is not None:
            return incremented

        existing = self._query_quota_orm(
            organization_id, scope_type, scope_id, year, month, populate_existing=True
        )
        if existing is not None:
            if existing.used_count + units > existing.limit_count:
                return None
            return self._try_atomic_quota_increment(
                organization_id, scope_type, scope_id, year, month, units
            )

        if units > resolved_limit:
            return None

        orm = OcrMonthlyQuota(
            organization_id=organization_id,
            scope_type=scope_type,
            scope_id=scope_id,
            year=year,
            month=month,
            used_count=units,
            limit_count=resolved_limit,
        )
        try:
            with self.session.begin_nested():
                self.session.add(orm)
                self.session.flush()
            return to_ocr_quota_record(orm).to_status()
        except IntegrityError:
            # Another concurrent writer won the initial insert on uq_ocr_monthly_quotas_scope_period.
            return self._try_atomic_quota_increment(
                organization_id, scope_type, scope_id, year, month, units
            )

    def set_monthly_quota_limit(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        year: int,
        month: int,
        *,
        limit_count: int,
    ) -> OcrQuotaStatus:
        """Create or update the monthly AI OCR quota cap for a scope without consuming units."""
        validate_scope_type(scope_type)
        validate_quota_period(year, month)
        if limit_count < 0:
            raise ValueError("limit_count must be >= 0.")

        self.session.flush()
        stmt = (
            update(OcrMonthlyQuota)
            .where(*_quota_predicates(organization_id, scope_type, scope_id, year, month))
            .values(limit_count=limit_count, updated_at=utcnow())
        )
        result = self.session.execute(stmt)
        if (result.rowcount or 0) == 0:
            orm = OcrMonthlyQuota(
                organization_id=organization_id,
                scope_type=scope_type,
                scope_id=scope_id,
                year=year,
                month=month,
                used_count=0,
                limit_count=limit_count,
            )
            try:
                with self.session.begin_nested():
                    self.session.add(orm)
                    self.session.flush()
                return to_ocr_quota_record(orm).to_status()
            except IntegrityError:
                self.session.execute(stmt)

        updated = self._query_quota_orm(
            organization_id, scope_type, scope_id, year, month, populate_existing=True
        )
        assert updated is not None
        return to_ocr_quota_record(updated).to_status()

    # --- Bill Ingestion Jobs ---

    def create_ingestion_job(
        self,
        record: BillIngestionJobRecord,
    ) -> BillIngestionJobRecord:
        validate_scope_type(record.scope_type)
        return self._create_entity(
            BillIngestionJob,
            record,
            BILL_INGESTION_JOB_FIELDS,
            to_ingestion_job_record,
            extra_kwargs={
                "file_sha256": normalize_sha256(record.file_sha256),
                "extracted_payload_json": copy_json_dict(record.extracted_payload_json),
                "validation_warnings_json": copy_json_list(record.validation_warnings_json),
            },
        )

    def get_ingestion_job_by_id(
        self,
        job_id: int,
        *,
        organization_id: int | None = None,
    ) -> BillIngestionJobRecord | None:
        return self._get_record(
            BillIngestionJob,
            to_ingestion_job_record,
            entity_id=job_id,
            organization_id=organization_id,
        )

    def get_ingestion_job_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> BillIngestionJobRecord | None:
        return self._get_record(
            BillIngestionJob,
            to_ingestion_job_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_ingestion_jobs(
        self,
        organization_id: int,
        *,
        scope_type: str | None = None,
        scope_id: int | None = None,
        status: str | None = None,
        source_type: str | None = None,
        limit: int = 100,
    ) -> list[BillIngestionJobRecord]:
        if limit < 0:
            raise ValueError("limit must be non-negative.")
        stmt = self.select(BillIngestionJob, organization_id=organization_id)
        if scope_type is not None:
            validate_scope_type(scope_type)
            stmt = stmt.where(BillIngestionJob.scope_type == scope_type)
        if scope_id is not None:
            stmt = stmt.where(BillIngestionJob.scope_id == scope_id)
        if status is not None:
            stmt = stmt.where(BillIngestionJob.status == status)
        if source_type is not None:
            stmt = stmt.where(BillIngestionJob.source_type == source_type)
        stmt = stmt.order_by(BillIngestionJob.created_at.desc(), BillIngestionJob.id.desc()).limit(limit)
        return [to_ingestion_job_record(orm) for orm in self.session.scalars(stmt).all()]

    def find_active_job_by_sha256(
        self,
        organization_id: int,
        scope_type: str,
        scope_id: int,
        file_sha256: str,
    ) -> BillIngestionJobRecord | None:
        """Return an active (``pending_review``/``confirmed``) job for the scoped SHA-256."""
        validate_scope_type(scope_type)
        normalized_sha = normalize_sha256(file_sha256)
        stmt = (
            self.select(BillIngestionJob, organization_id=organization_id)
            .where(
                BillIngestionJob.scope_type == scope_type,
                BillIngestionJob.scope_id == scope_id,
                BillIngestionJob.file_sha256 == normalized_sha,
                BillIngestionJob.status.in_(ACTIVE_INGESTION_JOB_STATUSES),
            )
            .order_by(BillIngestionJob.id.desc())
            .limit(1)
        )
        orm = self.session.scalar(stmt)
        return None if orm is None else to_ingestion_job_record(orm)

    def update_ingestion_job(
        self,
        record: BillIngestionJobRecord,
        *,
        organization_id: int | None = None,
    ) -> BillIngestionJobRecord | None:
        validate_scope_type(record.scope_type)
        return self._update_entity(
            BillIngestionJob,
            record,
            BILL_INGESTION_JOB_FIELDS,
            to_ingestion_job_record,
            organization_id=organization_id,
            extra_assign=_assign_ingestion_job_payload,
        )

    def delete_ingestion_job(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
    ) -> bool:
        return self._delete_by_uuid(
            BillIngestionJob,
            public_uuid,
            organization_id=organization_id,
        )

    def list_expired_staging_jobs(
        self,
        *,
        as_of: datetime | None = None,
        organization_id: int | None = None,
        only_with_staging_path: bool = True,
        limit: int = 100,
    ) -> list[BillIngestionJobRecord]:
        """List ingestion jobs whose staging TTL has expired (oldest-expired first)."""
        if limit < 0:
            raise ValueError("limit must be non-negative.")
        ref_time = utcnow() if as_of is None else as_of
        stmt = self.select(BillIngestionJob, organization_id=organization_id).where(
            BillIngestionJob.expires_at.is_not(None),
            BillIngestionJob.expires_at <= ref_time,
        )
        if only_with_staging_path:
            stmt = stmt.where(BillIngestionJob.staging_file_path.is_not(None))
        stmt = stmt.order_by(BillIngestionJob.expires_at.asc(), BillIngestionJob.id.asc()).limit(limit)
        return [to_ingestion_job_record(orm) for orm in self.session.scalars(stmt).all()]
