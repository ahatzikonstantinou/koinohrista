"""DB-agnostic SQLAlchemy 2.0 ORM models for common-charge statements, expense bills, payments, and allocations."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.db.models.building import new_uuid, utcnow
from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

if TYPE_CHECKING:
    from app.db.models.building import (
        AllocationProfile,
        Apartment,
        Building,
        Lease,
        LeasePayer,
        UnitOwner,
    )

_ZERO = Decimal("0.0000")
_ONE_FX = Decimal("1.000000")


class CommonChargeStatement(Base):
    """Single consolidated monthly common-charge instance per (building_id, year, month)."""

    __tablename__ = "common_charge_statements"
    __table_args__ = (
        UniqueConstraint(
            "building_id",
            "year",
            "month",
            name="uq_common_charge_statements_building_period",
        ),
        CheckConstraint("year >= 1900 AND year <= 2200", name="valid_year"),
        CheckConstraint("month >= 1 AND month <= 12", name="valid_month"),
        CheckConstraint("total_amount >= 0", name="non_negative_total_amount"),
        CheckConstraint(
            "status IN ('draft', 'issued', 'partially_paid', 'paid', 'void')",
            name="status",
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
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    year: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    month: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft")
    total_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    issued_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    building: Mapped[Building] = relationship()
    assessments: Mapped[list[CommonChargeAssessment]] = relationship(
        back_populates="statement",
        cascade="all, delete-orphan",
    )
    expense_bills: Mapped[list[ExpenseBill]] = relationship(back_populates="common_charge_statement")


class CommonChargeAssessment(Base):
    """Consolidated period common-charge liability per unit and responsible payer split."""

    __tablename__ = "common_charge_assessments"
    __table_args__ = (
        CheckConstraint(
            "payer_responsibility IN ('tenant', 'owner')",
            name="payer_responsibility",
        ),
        CheckConstraint("amount_due >= 0", name="non_negative_amount_due"),
        CheckConstraint("amount_paid >= 0", name="non_negative_amount_paid"),
        CheckConstraint(
            "status IN ('unpaid', 'partially_paid', 'paid')",
            name="status",
        ),
        CheckConstraint(
            "NOT (lease_payer_id IS NOT NULL AND unit_owner_id IS NOT NULL)",
            name="single_payer_target",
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
    statement_id: Mapped[int] = mapped_column(
        ForeignKey("common_charge_statements.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    apartment_id: Mapped[int] = mapped_column(
        ForeignKey("apartments.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    lease_id: Mapped[int | None] = mapped_column(
        ForeignKey("leases.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    lease_payer_id: Mapped[int | None] = mapped_column(
        ForeignKey("lease_payers.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    unit_owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("unit_owners.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    payer_responsibility: Mapped[str] = mapped_column(String(20), nullable=False, default="tenant")
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    amount_due: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    amount_paid: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="unpaid")
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    statement: Mapped[CommonChargeStatement] = relationship(back_populates="assessments")
    apartment: Mapped[Apartment] = relationship()
    lease: Mapped[Lease | None] = relationship()
    lease_payer: Mapped[LeasePayer | None] = relationship()
    unit_owner: Mapped[UnitOwner | None] = relationship()
    payment_allocations: Mapped[list[PaymentAllocation]] = relationship(
        back_populates="common_charge_assessment",
    )


class ExpenseBill(Base):
    """Building or unit expense bill (monthly common-charge sheet item or tracked specific_bill)."""

    __tablename__ = "expense_bills"
    __table_args__ = (
        CheckConstraint(
            "payer_responsibility IN ('tenant', 'owner', 'shared')",
            name="payer_responsibility",
        ),
        CheckConstraint("billing_year >= 1900 AND billing_year <= 2200", name="valid_billing_year"),
        CheckConstraint("billing_month >= 1 AND billing_month <= 12", name="valid_billing_month"),
        CheckConstraint("amount_base >= 0", name="non_negative_amount_base"),
        CheckConstraint(
            "amount_original IS NULL OR amount_original >= 0",
            name="non_negative_amount_original",
        ),
        CheckConstraint("exchange_rate_to_base > 0", name="positive_exchange_rate"),
        CheckConstraint(
            "ingestion_source IN ('manual', 'camera_ocr', 'email_inbox', 'provider_api', 'import')",
            name="ingestion_source",
        ),
        CheckConstraint(
            "verification_status IN ('verified', 'pending_review', 'rejected')",
            name="verification_status",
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
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    apartment_id: Mapped[int | None] = mapped_column(
        ForeignKey("apartments.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    common_charge_statement_id: Mapped[int | None] = mapped_column(
        ForeignKey("common_charge_statements.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    allocation_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("allocation_profiles.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False, default="general")
    payer_responsibility: Mapped[str] = mapped_column(String(20), nullable=False, default="tenant")
    include_in_monthly_sheet: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    track_settlement: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    billing_year: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    billing_month: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    bill_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    reminder_start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    provider_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    provider_paid_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    receipt_document_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    currency_original: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    amount_original: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    exchange_rate_to_base: Mapped[Decimal] = mapped_column(
        MoneyDecimal(12, 6),
        nullable=False,
        default=_ONE_FX,
    )
    base_currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    amount_base: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )
    contract_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payment_reference_code: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)
    ingestion_source: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="manual",
        server_default="manual",
    )
    verification_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="verified",
        server_default="verified",
    )

    building: Mapped[Building] = relationship()
    apartment: Mapped[Apartment | None] = relationship()
    common_charge_statement: Mapped[CommonChargeStatement | None] = relationship(
        back_populates="expense_bills",
    )
    allocation_profile: Mapped[AllocationProfile | None] = relationship()
    payment_allocations: Mapped[list[PaymentAllocation]] = relationship(
        back_populates="expense_bill",
    )


class Payment(Base):
    """Incoming payment from a tenant, co-tenant, third-party payer, or apartment co-owner."""

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint(
            "payer_type IN ('tenant', 'co_tenant', 'third_party', 'owner')",
            name="payer_type",
        ),
        CheckConstraint("amount_base >= 0", name="non_negative_amount_base"),
        CheckConstraint(
            "amount_original IS NULL OR amount_original >= 0",
            name="non_negative_amount_original",
        ),
        CheckConstraint("exchange_rate_to_base > 0", name="positive_exchange_rate"),
        CheckConstraint("withholding_tax_amount >= 0", name="non_negative_withholding_tax"),
        CheckConstraint(
            "verification_status IN ('verified', 'pending_review', 'rejected')",
            name="verification_status",
        ),
        CheckConstraint(
            "NOT (lease_payer_id IS NOT NULL AND unit_owner_id IS NOT NULL)",
            name="single_payer_target",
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
    building_id: Mapped[int] = mapped_column(
        ForeignKey("buildings.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    apartment_id: Mapped[int] = mapped_column(
        ForeignKey("apartments.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    lease_id: Mapped[int | None] = mapped_column(
        ForeignKey("leases.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    lease_payer_id: Mapped[int | None] = mapped_column(
        ForeignKey("lease_payers.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    unit_owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("unit_owners.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    payer_type: Mapped[str] = mapped_column(String(24), nullable=False, default="tenant")
    payment_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    payment_method: Mapped[str] = mapped_column(String(32), nullable=False, default="bank_transfer")
    currency_original: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    amount_original: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    exchange_rate_to_base: Mapped[Decimal] = mapped_column(
        MoneyDecimal(12, 6),
        nullable=False,
        default=_ONE_FX,
    )
    base_currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    amount_base: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    withholding_tax_amount: Mapped[Decimal] = mapped_column(
        MoneyDecimal(14, 4),
        nullable=False,
        default=_ZERO,
    )
    verification_status: Mapped[str] = mapped_column(String(24), nullable=False, default="verified")
    receipt_document_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    receipt_file_metadata_flag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reference_code: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    building: Mapped[Building] = relationship()
    apartment: Mapped[Apartment] = relationship()
    lease: Mapped[Lease | None] = relationship()
    lease_payer: Mapped[LeasePayer | None] = relationship()
    unit_owner: Mapped[UnitOwner | None] = relationship()
    allocations: Mapped[list[PaymentAllocation]] = relationship(
        back_populates="payment",
        cascade="all, delete-orphan",
    )


class PaymentAllocation(Base):
    """Allocation of a payment toward a period common-charge assessment, specific_bill, rent, or oil."""

    __tablename__ = "payment_allocations"
    __table_args__ = (
        CheckConstraint(
            "target_type IN ("
            "'common_charge_assessment', 'specific_bill', 'rent', "
            "'oil', 'oil_buy_in', 'reserve_fund', 'opening_balance'"
            ")",
            name="target_type",
        ),
        CheckConstraint("allocated_amount > 0", name="positive_allocated_amount"),
        CheckConstraint(
            "billing_year IS NULL OR (billing_year >= 1900 AND billing_year <= 2200)",
            name="valid_billing_year",
        ),
        CheckConstraint(
            "billing_month IS NULL OR (billing_month >= 1 AND billing_month <= 12)",
            name="valid_billing_month",
        ),
        CheckConstraint(
            "NOT (common_charge_assessment_id IS NOT NULL AND expense_bill_id IS NOT NULL)",
            name="single_allocation_target",
        ),
        CheckConstraint(
            "NOT (lease_payer_id IS NOT NULL AND unit_owner_id IS NOT NULL)",
            name="single_allocation_payer",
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
    payment_id: Mapped[int] = mapped_column(
        ForeignKey("payments.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    target_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="common_charge_assessment",
    )
    common_charge_assessment_id: Mapped[int | None] = mapped_column(
        ForeignKey("common_charge_assessments.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    expense_bill_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_bills.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    lease_payer_id: Mapped[int | None] = mapped_column(
        ForeignKey("lease_payers.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    unit_owner_id: Mapped[int | None] = mapped_column(
        ForeignKey("unit_owners.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    billing_year: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    billing_month: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    allocated_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)

    payment: Mapped[Payment] = relationship(back_populates="allocations")
    common_charge_assessment: Mapped[CommonChargeAssessment | None] = relationship(
        back_populates="payment_allocations",
    )
    expense_bill: Mapped[ExpenseBill | None] = relationship(back_populates="payment_allocations")
    lease_payer: Mapped[LeasePayer | None] = relationship()
    unit_owner: Mapped[UnitOwner | None] = relationship()
