"""DB-agnostic SQLAlchemy 2.0 ORM models for Unified Bill Ingestion, supply accounts and AI OCR quotas."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.db.models.building import new_uuid, utcnow
from app.db.types import UTCDateTime, UUIDString

if TYPE_CHECKING:
    from app.db.models.ledger import ExpenseBill

_SCOPE_TYPE_CHECK = "scope_type IN ('building', 'apartment')"


class UtilitySupplyAccount(Base):
    """Configured utility portal/API/email supply account (encrypted identifiers) for periodic bill polling."""

    __tablename__ = "utility_supply_accounts"
    __table_args__ = (
        CheckConstraint(_SCOPE_TYPE_CHECK, name="scope_type"),
        CheckConstraint(
            "last_status IN ('ok', 'no_new_bill', 'blocked_captcha', 'parse_error', 'disabled')",
            name="last_status",
        ),
        CheckConstraint(
            "polling_interval_hours >= 24 AND polling_interval_hours <= 72",
            name="polling_interval_range",
        ),
        CheckConstraint("consecutive_failures >= 0", name="non_negative_consecutive_failures"),
        Index(
            "ix_utility_supply_accounts_scope",
            "organization_id",
            "scope_type",
            "scope_id",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    public_uuid: Mapped[str] = mapped_column(
        UUIDString(),
        unique=True,
        index=True,
        nullable=False,
        default=new_uuid,
    )
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("iam_organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[int] = mapped_column(Integer, nullable=False)
    provider_code: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    supply_category: Mapped[str] = mapped_column(String(40), nullable=False, default="general")
    identifier_config_enc: Mapped[str | None] = mapped_column(Text, nullable=True)
    polling_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    polling_interval_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=24)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    last_external_bill_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    last_status: Mapped[str] = mapped_column(String(24), nullable=False, default="ok")
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    notify_target_role: Mapped[str | None] = mapped_column(String(32), nullable=True)
    notify_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )


class OcrMonthlyQuota(Base):
    """Monthly AI OCR usage counter per ``(organization_id, scope_type, scope_id, year, month)``."""

    __tablename__ = "ocr_monthly_quotas"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "scope_type",
            "scope_id",
            "year",
            "month",
            name="uq_ocr_monthly_quotas_scope_period",
        ),
        CheckConstraint(_SCOPE_TYPE_CHECK, name="scope_type"),
        CheckConstraint("year >= 1900 AND year <= 2200", name="valid_year"),
        CheckConstraint("month >= 1 AND month <= 12", name="valid_month"),
        CheckConstraint("used_count >= 0", name="non_negative_used_count"),
        CheckConstraint("limit_count >= 0", name="non_negative_limit_count"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("iam_organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[int] = mapped_column(Integer, nullable=False)
    year: Mapped[int] = mapped_column(Integer, nullable=False)
    month: Mapped[int] = mapped_column(Integer, nullable=False)
    used_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    limit_count: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )


class BillIngestionJob(Base):
    """Staged bill ingestion job (Human-in-the-Loop ``pending_review`` queue) with scoped SHA-256 dedup."""

    __tablename__ = "bill_ingestion_jobs"
    __table_args__ = (
        CheckConstraint(_SCOPE_TYPE_CHECK, name="scope_type"),
        CheckConstraint(
            "source_type IN ('camera_ocr', 'email_inbox', 'provider_api')",
            name="source_type",
        ),
        CheckConstraint("parser_tier IN ('deterministic', 'ai_ocr')", name="parser_tier"),
        CheckConstraint(
            "status IN ('pending_review', 'confirmed', 'discarded', 'failed')",
            name="status",
        ),
        CheckConstraint("length(file_sha256) = 64", name="file_sha256_length"),
        Index(
            "ix_bill_ingestion_jobs_scope_sha256",
            "organization_id",
            "scope_type",
            "scope_id",
            "file_sha256",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    public_uuid: Mapped[str] = mapped_column(
        UUIDString(),
        unique=True,
        index=True,
        nullable=False,
        default=new_uuid,
    )
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("iam_organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[int] = mapped_column(Integer, nullable=False)
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    staging_file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    parser_tier: Mapped[str] = mapped_column(String(24), nullable=False, default="deterministic")
    extracted_payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    validation_warnings_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )
    status: Mapped[str] = mapped_column(String(24), index=True, nullable=False, default="pending_review")
    linked_expense_bill_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_bills.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), index=True, nullable=True)

    linked_expense_bill: Mapped[ExpenseBill | None] = relationship()
