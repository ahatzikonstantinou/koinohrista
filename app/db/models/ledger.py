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
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    and_,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.db.models.building import OilPurchase, new_uuid, utcnow
from app.db.models.rent import RentChargeBeneficiary, RentChargePayer
from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

if TYPE_CHECKING:
    from app.db.models.building import (
        AllocationProfile,
        Apartment,
        Building,
        Lease,
        LeasePayer,
        MeterReadingSnapshot,
        UnitOwner,
    )
    from app.db.models.iam import IamUser

_ZERO = Decimal("0.0000")
_HUNDRED = Decimal("100.0000")
_ONE_FX = Decimal("1.000000")


class CommonChargeStatement(Base):
    """Single consolidated monthly common-charge instance per (building_id, year, month)."""

    __tablename__ = "common_charge_statements"
    __table_args__ = (
        Index(
            "ux_common_charge_statements_building_scope",
            "id",
            "building_id",
            "organization_id",
            unique=True,
        ),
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
        CheckConstraint("revision_number >= 1", name="positive_revision_number"),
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
    revision_number: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=1,
        server_default=text("1"),
    )

    building: Mapped[Building] = relationship()
    assessments: Mapped[list[CommonChargeAssessment]] = relationship(
        back_populates="statement",
        cascade="all, delete-orphan",
    )
    expense_bills: Mapped[list[ExpenseBill]] = relationship(
        back_populates="common_charge_statement",
        foreign_keys="[ExpenseBill.common_charge_statement_id]",
    )


class CommonChargeAssessment(Base):
    """Consolidated period common-charge liability per unit and responsible payer split."""

    __tablename__ = "common_charge_assessments"
    __table_args__ = (
        Index("ux_common_charge_assessments_org_scope", "id", "organization_id", unique=True),
        Index(
            "ux_common_charge_assessments_apt_scope",
            "id",
            "apartment_id",
            "organization_id",
            unique=True,
        ),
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
        foreign_keys="[PaymentAllocation.common_charge_assessment_id]",
        passive_deletes="all",
    )
    expense_allocations: Mapped[list[ExpenseAllocation]] = relationship(
        foreign_keys="[ExpenseAllocation.common_charge_assessment_id, ExpenseAllocation.apartment_id, ExpenseAllocation.organization_id]",
        viewonly=True,
    )


class ExpenseBill(Base):
    """Building or unit expense bill collected via monthly common charges or standalone receivables."""

    __tablename__ = "expense_bills"
    __table_args__ = (
        Index("ux_expense_bills_scope", "id", "organization_id", unique=True),
        Index("ux_expense_bills_building_scope", "id", "building_id", "organization_id", unique=True),
        Index(
            "ux_expense_bills_mode_scope",
            "id",
            "building_id",
            "organization_id",
            "collection_mode",
            unique=True,
        ),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_expense_bills_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_expense_bills_apartment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["allocation_profile_id", "building_id", "organization_id"],
            ["allocation_profiles.id", "allocation_profiles.building_id", "allocation_profiles.organization_id"],
            name="fk_expense_bills_profile_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["common_charge_statement_id", "building_id", "organization_id"],
            [
                "common_charge_statements.id",
                "common_charge_statements.building_id",
                "common_charge_statements.organization_id",
            ],
            name="fk_expense_bills_statement_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_expense_bills_beneficiary_owner_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "payer_responsibility IN ('tenant', 'owner', 'shared')",
            name="payer_responsibility",
        ),
        CheckConstraint(
            "collection_mode IN ('common_charges', 'standalone')",
            name="collection_mode",
        ),
        CheckConstraint(
            "status IN ('draft', 'issued', 'void')",
            name="status",
        ),
        CheckConstraint(
            "silo IN ('building', 'ownership')",
            name="silo",
        ),
        CheckConstraint(
            "beneficiary_type IN ('building', 'unit_owner')",
            name="beneficiary_type",
        ),
        CheckConstraint(
            "(beneficiary_type = 'building' AND beneficiary_unit_owner_id IS NULL AND silo = 'building') OR "
            "(beneficiary_type = 'unit_owner' AND beneficiary_unit_owner_id IS NOT NULL AND silo = 'ownership')",
            name="beneficiary_target",
        ),
        CheckConstraint(
            "collection_mode = 'common_charges' OR common_charge_statement_id IS NULL",
            name="collection_statement_exclusivity",
        ),
        CheckConstraint(
            "silo = 'building' OR collection_mode = 'standalone'",
            name="ownership_standalone_only",
        ),
        CheckConstraint(
            "NOT (apartment_id IS NOT NULL AND allocation_profile_id IS NOT NULL)",
            name="single_distribution_target",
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
        CheckConstraint(
            "entry_direction IN ('charge', 'refund')",
            name="entry_direction",
        ),
        CheckConstraint(
            "origin_type IN ("
            "'manual', 'oil_purchase', 'oil_move_in', 'oil_move_out', "
            "'advance_settlement', 'reserve_fund', 'correction'"
            ")",
            name="origin_type",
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
    payer_responsibility: Mapped[str] = mapped_column(String(20), nullable=False, default="tenant")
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
    lease_id: Mapped[int | None] = mapped_column(
        ForeignKey("leases.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    entry_direction: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="charge",
        server_default="charge",
    )
    origin_type: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="manual",
        server_default="manual",
    )
    manual_amounts: Mapped[dict[str, str] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    manual_override: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    collection_mode: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="common_charges",
        server_default="common_charges",
    )
    status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="draft",
        server_default="draft",
    )
    issued_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    silo: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="building",
        server_default="building",
    )
    beneficiary_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="building",
        server_default="building",
    )
    beneficiary_unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    building: Mapped[Building] = relationship(
        foreign_keys=[building_id],
    )
    apartment: Mapped[Apartment | None] = relationship(
        foreign_keys=[apartment_id],
    )
    lease: Mapped[Lease | None] = relationship()
    common_charge_statement: Mapped[CommonChargeStatement | None] = relationship(
        back_populates="expense_bills",
        foreign_keys=[common_charge_statement_id],
    )
    allocation_profile: Mapped[AllocationProfile | None] = relationship(
        foreign_keys=[allocation_profile_id],
    )
    beneficiary_unit_owner: Mapped[UnitOwner | None] = relationship(
        foreign_keys=[beneficiary_unit_owner_id, organization_id],
        overlaps="apartment,allocation_profile,building,common_charge_statement",
    )
    allocations: Mapped[list[ExpenseAllocation]] = relationship(
        back_populates="expense_bill",
        foreign_keys="[ExpenseAllocation.expense_bill_id, ExpenseAllocation.building_id, ExpenseAllocation.organization_id, ExpenseAllocation.collection_mode]",
        cascade="all, delete-orphan",
        overlaps="beneficiary_unit_owner",
    )
    provider_payments: Mapped[list[ProviderPayment]] = relationship(
        back_populates="expense_bill",
        foreign_keys="[ProviderPayment.expense_bill_id, ProviderPayment.building_id, ProviderPayment.organization_id]",
        passive_deletes="all",
    )
    meter_reading_snapshots: Mapped[list[MeterReadingSnapshot]] = relationship(
        foreign_keys="[MeterReadingSnapshot.expense_bill_id, MeterReadingSnapshot.organization_id]",
        viewonly=True,
    )
    payment_allocations: Mapped[list[PaymentAllocation]] = relationship(
        back_populates="expense_bill",
        foreign_keys="[PaymentAllocation.expense_bill_id]",
        passive_deletes="all",
        overlaps="allocations,expense_allocation,payment,payment_allocations",
    )


class ProviderPayment(Base):
    """Actual payment made to a utility or service provider, decoupled from tenant collections."""

    __tablename__ = "provider_payments"
    __table_args__ = (
        Index("ux_provider_payments_org_scope", "id", "organization_id", unique=True),
        Index(
            "ux_provider_payments_bill_scope",
            "id",
            "expense_bill_id",
            "organization_id",
            unique=True,
        ),
        Index(
            "ix_provider_payments_org_bill_date",
            "organization_id",
            "expense_bill_id",
            "payment_date",
        ),
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_provider_payments_org_idempotency_key",
        ),
        UniqueConstraint("reverses_id", name="uq_provider_payments_reverses_id"),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_provider_payments_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["expense_bill_id", "building_id", "organization_id"],
            ["expense_bills.id", "expense_bills.building_id", "expense_bills.organization_id"],
            name="fk_provider_payments_bill_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["reverses_id", "expense_bill_id", "organization_id"],
            [
                "provider_payments.id",
                "provider_payments.expense_bill_id",
                "provider_payments.organization_id",
            ],
            name="fk_provider_payments_reverses_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint("amount > 0", name="positive_amount"),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        CheckConstraint(
            "funding_source IN ("
            "'building_cash', 'building_bank', 'reserve_fund', "
            "'manager_personal', 'third_party', 'other'"
            ")",
            name="funding_source",
        ),
        CheckConstraint("length(trim(payment_method)) > 0", name="required_payment_method"),
        CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
        ),
        CheckConstraint(
            "reverses_id IS NULL OR reverses_id != id",
            name="no_self_reversal",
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
    building_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    expense_bill_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    payment_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    funding_source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="building_bank",
        server_default="building_bank",
    )
    payment_method: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="bank_transfer",
        server_default="bank_transfer",
    )
    payer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    paid_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    recorded_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    reference_code: Mapped[str | None] = mapped_column(String(120), index=True, nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    reverses_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    receipt_document_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)

    expense_bill: Mapped[ExpenseBill] = relationship(
        back_populates="provider_payments",
        foreign_keys=[expense_bill_id, building_id, organization_id],
    )
    building: Mapped[Building] = relationship(
        foreign_keys=[building_id, organization_id],
        overlaps="expense_bill,provider_payments",
    )
    paid_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[paid_by_user_id])
    recorded_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[recorded_by_user_id])


class ExpenseAllocation(Base):
    """Per-obligor split of an ExpenseBill (either monthly cost-breakdown line or standalone receivable)."""

    __tablename__ = "expense_allocations"
    __table_args__ = (
        Index("ux_expense_allocations_revision_scope", "id", "statement_revision", "apartment_id", "organization_id", unique=True),
        Index("ux_expense_allocations_org_scope", "id", "organization_id", unique=True),
        Index("ux_expense_allocations_scope", "id", "organization_id", "expense_bill_id", unique=True),
        Index(
            "ux_expense_allocations_mode_scope",
            "id",
            "organization_id",
            "expense_bill_id",
            "collection_mode",
            unique=True,
        ),
        Index("ix_expense_allocations_org_lease_payer", "organization_id", "lease_id", "lease_payer_id"),
        UniqueConstraint(
            "expense_bill_id",
            "lease_payer_id",
            name="uq_expense_allocations_bill_lease_payer",
        ),
        UniqueConstraint(
            "expense_bill_id",
            "unit_owner_id",
            name="uq_expense_allocations_bill_unit_owner",
        ),
        ForeignKeyConstraint(
            ["expense_bill_id", "organization_id"],
            ["expense_bills.id", "expense_bills.organization_id"],
            name="fk_expense_allocations_bill_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["expense_bill_id", "building_id", "organization_id", "collection_mode"],
            [
                "expense_bills.id",
                "expense_bills.building_id",
                "expense_bills.organization_id",
                "expense_bills.collection_mode",
            ],
            name="fk_expense_allocations_bill_mode_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "organization_id"],
            ["apartments.id", "apartments.organization_id"],
            name="fk_expense_allocations_apartment_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_expense_allocations_apartment_building_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_expense_allocations_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_expense_allocations_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_expense_allocations_beneficiary_owner_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["common_charge_assessment_id", "apartment_id", "organization_id"],
            [
                "common_charge_assessments.id",
                "common_charge_assessments.apartment_id",
                "common_charge_assessments.organization_id",
            ],
            name="fk_expense_allocations_assessment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["meter_reading_snapshot_id", "apartment_id", "building_id", "organization_id"],
            [
                "meter_reading_snapshots.id",
                "meter_reading_snapshots.apartment_id",
                "meter_reading_snapshots.building_id",
                "meter_reading_snapshots.organization_id",
            ],
            name="fk_expense_allocations_meter_snapshot_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "payer_responsibility IN ('tenant', 'owner')",
            name="payer_responsibility",
        ),
        CheckConstraint(
            "collection_mode IN ('common_charges', 'standalone')",
            name="collection_mode",
        ),
        CheckConstraint(
            "collection_mode = 'common_charges' OR common_charge_assessment_id IS NULL",
            name="standalone_no_assessment",
        ),
        CheckConstraint(
            "collection_mode = 'standalone' OR (amount_paid = 0 AND status = 'unpaid')",
            name="common_charges_no_direct_payment",
        ),
        CheckConstraint(
            "beneficiary_type IN ('building', 'unit_owner')",
            name="beneficiary_type",
        ),
        CheckConstraint(
            "(beneficiary_type = 'building' AND beneficiary_unit_owner_id IS NULL) OR "
            "(beneficiary_type = 'unit_owner' AND beneficiary_unit_owner_id IS NOT NULL)",
            name="beneficiary_target",
        ),
        CheckConstraint("share_pct >= 0 AND share_pct <= 100", name="share_pct_range"),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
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
        CheckConstraint(
            "(payer_responsibility = 'tenant' AND unit_owner_id IS NULL) OR "
            "(payer_responsibility = 'owner' AND lease_payer_id IS NULL)",
            name="responsibility_target",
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
    expense_bill_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    apartment_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    lease_id: Mapped[int | None] = mapped_column(
        ForeignKey("leases.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    lease_payer_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    payer_responsibility: Mapped[str] = mapped_column(String(20), nullable=False, default="tenant")
    payer_name: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    share_pct: Mapped[Decimal] = mapped_column(MoneyDecimal(7, 4), nullable=False, default=_HUNDRED)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    amount_due: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    amount_paid: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="unpaid")
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )
    building_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    collection_mode: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="standalone",
        server_default="standalone",
    )
    beneficiary_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="building",
        server_default="building",
    )
    beneficiary_unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    common_charge_assessment_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    meter_reading_snapshot_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    category_key: Mapped[str | None] = mapped_column(String(32), nullable=True)
    statement_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)

    expense_bill: Mapped[ExpenseBill] = relationship(
        back_populates="allocations",
        foreign_keys=[expense_bill_id, building_id, organization_id, collection_mode],
        overlaps="beneficiary_unit_owner",
    )
    apartment: Mapped[Apartment] = relationship(
        foreign_keys=[apartment_id, building_id, organization_id],
        overlaps="allocations,expense_bill",
    )
    lease: Mapped[Lease | None] = relationship()
    lease_payer: Mapped[LeasePayer | None] = relationship(
        foreign_keys=[lease_payer_id, organization_id],
        overlaps="allocations,apartment,expense_bill",
    )
    unit_owner: Mapped[UnitOwner | None] = relationship(
        foreign_keys=[unit_owner_id, organization_id],
        overlaps="allocations,apartment,expense_bill,lease_payer",
    )
    beneficiary_unit_owner: Mapped[UnitOwner | None] = relationship(
        foreign_keys=[beneficiary_unit_owner_id, organization_id],
        overlaps="allocations,apartment,expense_bill,lease_payer,unit_owner",
    )
    common_charge_assessment: Mapped[CommonChargeAssessment | None] = relationship(
        foreign_keys=[common_charge_assessment_id, apartment_id, organization_id],
        overlaps="allocations,apartment,beneficiary_unit_owner,expense_bill,lease_payer,unit_owner",
    )
    meter_reading_snapshot: Mapped[MeterReadingSnapshot | None] = relationship(
        foreign_keys=[meter_reading_snapshot_id, apartment_id, building_id, organization_id],
        overlaps="allocations,apartment,beneficiary_unit_owner,common_charge_assessment,expense_bill,lease_payer,unit_owner",
    )
    payment_allocations: Mapped[list[PaymentAllocation]] = relationship(
        back_populates="expense_allocation",
        foreign_keys="[PaymentAllocation.expense_allocation_id, PaymentAllocation.organization_id, PaymentAllocation.expense_bill_id]",
        overlaps="expense_bill,payment_allocations,payment",
        passive_deletes="all",
    )


class Payment(Base):
    """Incoming payment with a single receipt identity that may allocate across multiple domains."""

    __tablename__ = "payments"
    __table_args__ = (
        CheckConstraint(
            "payment_domain IN ('common_charges', 'private_bill', 'rent', 'combined')",
            name="payment_domain",
        ),
        CheckConstraint(
            "length(trim(idempotency_operation)) > 0 AND "
            "(idempotency_key IS NULL OR length(trim(idempotency_key)) > 0)",
            name="idempotency",
        ),
        UniqueConstraint(
            "organization_id", "idempotency_operation", "idempotency_key",
            name="uq_payments_org_operation_key",
        ),
        UniqueConstraint("id", "organization_id", "payment_domain", name="uq_payments_scope"),
        UniqueConstraint("reverses_payment_id", name="uq_payments_reverses_payment_id"),
        Index("ux_payments_org_scope", "id", "organization_id", unique=True),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_payments_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_payments_apartment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_payments_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_payments_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_payments_beneficiary_owner_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["reverses_payment_id", "organization_id"],
            ["payments.id", "payments.organization_id"],
            name="fk_payments_reverses_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "payer_type IN ('tenant', 'co_tenant', 'third_party', 'owner')",
            name="payer_type",
        ),
        CheckConstraint(
            "actual_payer_kind IN ('obligor', 'co_tenant', 'co_owner', 'third_party', 'benefit_agency', 'manager', 'other')",
            name="actual_payer_kind",
        ),
        CheckConstraint(
            "beneficiary_type IN ('building', 'unit_owner')",
            name="beneficiary_type",
        ),
        CheckConstraint(
            "(beneficiary_type = 'building' AND beneficiary_unit_owner_id IS NULL) OR "
            "(beneficiary_type = 'unit_owner' AND beneficiary_unit_owner_id IS NOT NULL)",
            name="beneficiary_target",
        ),
        CheckConstraint(
            "reverses_payment_id IS NULL OR reverses_payment_id != id",
            name="no_self_reversal",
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

    payment_domain: Mapped[str] = mapped_column(String(32), default="common_charges")
    idempotency_operation: Mapped[str] = mapped_column(String(64), default="create")
    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    actual_payer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    actual_payer_kind: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="obligor",
        server_default="obligor",
    )
    actual_payer_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    recorded_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    beneficiary_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="building",
        server_default="building",
    )
    beneficiary_unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    reverses_payment_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    building: Mapped[Building] = relationship(foreign_keys=[building_id])
    apartment: Mapped[Apartment] = relationship(foreign_keys=[apartment_id])
    lease: Mapped[Lease | None] = relationship()
    lease_payer: Mapped[LeasePayer | None] = relationship(foreign_keys=[lease_payer_id])
    unit_owner: Mapped[UnitOwner | None] = relationship(foreign_keys=[unit_owner_id])
    beneficiary_unit_owner: Mapped[UnitOwner | None] = relationship(
        foreign_keys=[beneficiary_unit_owner_id, organization_id],
        overlaps="apartment,building,lease_payer,unit_owner",
    )
    actual_payer_user: Mapped[IamUser | None] = relationship(foreign_keys=[actual_payer_user_id])
    recorded_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[recorded_by_user_id])
    allocations: Mapped[list[PaymentAllocation]] = relationship(
        back_populates="payment",
        foreign_keys="[PaymentAllocation.payment_id, PaymentAllocation.organization_id]",
        cascade="all, delete-orphan",
        overlaps="beneficiary_unit_owner,expense_allocation,payment_allocations",
    )


# The composite reference prevents an allocation from targeting another organization's payer.
Index("ux_rent_charge_payers_scope", RentChargePayer.id, RentChargePayer.organization_id, unique=True)
Index(
    "ux_oil_purchases_building_scope",
    OilPurchase.id,
    OilPurchase.building_id,
    OilPurchase.organization_id,
    unique=True,
)


class PaymentAllocation(Base):
    """Allocation of a payment toward a period common-charge assessment, specific_bill, rent, or oil."""

    __tablename__ = "payment_allocations"
    __table_args__ = (
        Index("ux_payment_allocations_org_scope", "id", "organization_id", unique=True),
        ForeignKeyConstraint(
            ["payment_id", "organization_id"],
            ["payments.id", "payments.organization_id"],
            name="fk_payment_allocations_payment_org_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["common_charge_assessment_id", "organization_id"],
            ["common_charge_assessments.id", "common_charge_assessments.organization_id"],
            name="fk_payment_allocations_assessment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["expense_bill_id", "organization_id"],
            ["expense_bills.id", "expense_bills.organization_id"],
            name="fk_payment_allocations_bill_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_payment_allocations_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_payment_allocations_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["rent_charge_payer_id", "organization_id"],
            ["rent_charge_payers.id", "rent_charge_payers.organization_id"],
            name="fk_payment_allocations_rent_payer_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["expense_allocation_id", "organization_id", "expense_bill_id"],
            ["expense_allocations.id", "expense_allocations.organization_id", "expense_allocations.expense_bill_id"],
            name="fk_payment_allocations_expense_allocation_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["advance_commitment_id", "organization_id"],
            ["advance_commitments.id", "advance_commitments.organization_id"],
            name="fk_payment_allocations_advance_commitment_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "payment_domain IN ('common_charges', 'private_bill', 'rent')",
            name="payment_domain",
        ),
        CheckConstraint(
            "target_type IN ("
            "'common_charge_assessment', 'specific_bill', 'rent', "
            "'oil', 'oil_buy_in', 'reserve_fund', 'opening_balance', "
            "'advance_request_payer'"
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
            "(target_type = 'rent') = (rent_charge_payer_id IS NOT NULL) AND "
            "(target_type = 'common_charge_assessment') = (common_charge_assessment_id IS NOT NULL) AND "
            "(target_type = 'specific_bill') = (expense_bill_id IS NOT NULL) AND "
            "(expense_allocation_id IS NULL OR target_type = 'specific_bill') AND "
            "(target_type = 'advance_request_payer') = (advance_commitment_id IS NOT NULL)",
            name="single_allocation_target",
        ),
        CheckConstraint(
            "(payment_domain = 'rent' AND target_type = 'rent') OR "
            "(payment_domain = 'private_bill' AND target_type = 'specific_bill') OR "
            "(payment_domain = 'common_charges' AND target_type <> 'rent')",
            name="domain_target",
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
    payment_id: Mapped[int] = mapped_column(Integer, index=True)
    target_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="common_charge_assessment",
    )
    common_charge_assessment_id: Mapped[int | None] = mapped_column(
        ForeignKey("common_charge_assessments.id", ondelete="RESTRICT"),
        index=True,
        nullable=True,
    )
    expense_bill_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_bills.id", ondelete="RESTRICT"),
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
    payment_domain: Mapped[str] = mapped_column(String(32), default="common_charges")
    rent_charge_payer_id: Mapped[int | None] = mapped_column(Integer, index=True)
    expense_allocation_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    advance_commitment_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    payment: Mapped[Payment] = relationship(
        back_populates="allocations",
        foreign_keys=[payment_id, organization_id],
        overlaps="expense_allocation,payment_allocations",
    )
    common_charge_assessment: Mapped[CommonChargeAssessment | None] = relationship(
        back_populates="payment_allocations",
        foreign_keys=[common_charge_assessment_id],
        overlaps="payment",
    )
    expense_bill: Mapped[ExpenseBill | None] = relationship(
        back_populates="payment_allocations",
        foreign_keys=[expense_bill_id],
        overlaps="expense_allocation,payment,payment_allocations",
    )
    expense_allocation: Mapped[ExpenseAllocation | None] = relationship(
        back_populates="payment_allocations",
        foreign_keys=[expense_allocation_id, organization_id, expense_bill_id],
        overlaps="allocations,common_charge_assessment,expense_bill,payment,payment_allocations",
    )
    rent_charge_payer: Mapped[RentChargePayer | None] = relationship(
        foreign_keys=[rent_charge_payer_id, organization_id],
        overlaps="allocations,common_charge_assessment,expense_allocation,expense_bill,payment,payment_allocations",
    )
    _rent_beneficiaries: Mapped[list[RentChargeBeneficiary]] = relationship(
        secondary=RentChargePayer.__table__,
        primaryjoin=rent_charge_payer_id == RentChargePayer.id,
        secondaryjoin=and_(
            RentChargePayer.rent_charge_id == RentChargeBeneficiary.rent_charge_id,
            RentChargePayer.organization_id == RentChargeBeneficiary.organization_id,
        ),
        viewonly=True,
    )
    lease_payer: Mapped[LeasePayer | None] = relationship(
        foreign_keys=[lease_payer_id],
        overlaps="allocations,common_charge_assessment,expense_allocation,expense_bill,payment,rent_charge_payer",
    )
    unit_owner: Mapped[UnitOwner | None] = relationship(
        foreign_keys=[unit_owner_id],
        overlaps="allocations,common_charge_assessment,expense_allocation,expense_bill,lease_payer,payment,rent_charge_payer",
    )
    advance_commitment: Mapped[AdvanceCommitment | None] = relationship(
        back_populates="payment_allocations",
        foreign_keys=[advance_commitment_id, organization_id],
        overlaps="allocations,common_charge_assessment,expense_allocation,expense_bill,lease_payer,payment,payment_allocations,rent_charge_payer,unit_owner",
    )

    @property
    def verified_rent_beneficiaries(self) -> tuple[RentChargeBeneficiary, ...]:
        """Historical rights for this installment, available only once verified."""
        if self.target_type != "rent" or self.payment.verification_status != "verified":
            return ()
        return tuple(self._rent_beneficiaries)


class CreditSource(Base):
    """Immutable credit source isolated to one financial relationship and currency."""

    __tablename__ = "credit_sources"
    __table_args__ = (
        Index("ux_credit_sources_org_scope", "id", "organization_id", unique=True),
        Index("ux_credit_sources_currency_scope", "id", "organization_id", "currency", unique=True),
        Index(
            "ix_credit_sources_org_rel",
            "organization_id",
            "building_id",
            "apartment_id",
            "silo",
            "currency",
        ),
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_credit_sources_org_idempotency_key",
        ),
        UniqueConstraint("reverses_source_id", name="uq_credit_sources_reverses_source_id"),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_credit_sources_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_credit_sources_apartment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_credit_sources_lease_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_credit_sources_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_credit_sources_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_credit_sources_beneficiary_owner_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["payment_id", "organization_id"],
            ["payments.id", "payments.organization_id"],
            name="fk_credit_sources_payment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["expense_bill_id", "organization_id"],
            ["expense_bills.id", "expense_bills.organization_id"],
            name="fk_credit_sources_bill_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["advance_settlement_id", "organization_id", "currency"],
            ["advance_settlements.id", "advance_settlements.organization_id", "advance_settlements.currency"],
            name="fk_credit_sources_advance_settlement_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["reverses_source_id", "organization_id"],
            ["credit_sources.id", "credit_sources.organization_id"],
            name="fk_credit_sources_reverses_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "payer_responsibility IN ('tenant', 'owner')",
            name="payer_responsibility",
        ),
        CheckConstraint("length(trim(payer_role)) > 0", name="required_payer_role"),
        CheckConstraint(
            "(payer_responsibility = 'tenant' AND lease_id IS NOT NULL AND lease_payer_id IS NOT NULL AND unit_owner_id IS NULL) OR "
            "(payer_responsibility = 'owner' AND unit_owner_id IS NOT NULL AND lease_id IS NULL AND lease_payer_id IS NULL) OR "
            "(silo = 'building' AND beneficiary_type = 'building' AND "
            "lease_id IS NULL AND lease_payer_id IS NULL AND unit_owner_id IS NULL)",
            name="relationship_payer_target",
        ),
        CheckConstraint(
            "silo IN ('building', 'ownership', 'tenancy')",
            name="silo",
        ),
        CheckConstraint(
            "beneficiary_type IN ('building', 'unit_owner')",
            name="beneficiary_type",
        ),
        CheckConstraint(
            "(beneficiary_type = 'building' AND beneficiary_unit_owner_id IS NULL) OR "
            "(beneficiary_type = 'unit_owner' AND beneficiary_unit_owner_id IS NOT NULL)",
            name="beneficiary_target",
        ),
        CheckConstraint(
            "source_type IN ("
            "'overpayment', 'prepayment', 'advance_settlement', "
            "'third_party_expense', 'correction', 'opening_balance'"
            ")",
            name="source_type",
        ),
        CheckConstraint("original_amount > 0", name="positive_original_amount"),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
        ),
        CheckConstraint(
            "reverses_source_id IS NULL OR reverses_source_id != id",
            name="no_self_reversal",
        ),
        CheckConstraint(
            "advance_settlement_id IS NULL OR source_type = 'advance_settlement'",
            name="advance_settlement_source",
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
    building_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    apartment_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    payer_responsibility: Mapped[str] = mapped_column(String(20), nullable=False)
    payer_role: Mapped[str] = mapped_column(String(32), nullable=False, default="primary_tenant")
    lease_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    lease_payer_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    silo: Mapped[str] = mapped_column(String(20), nullable=False)
    beneficiary_type: Mapped[str] = mapped_column(String(20), nullable=False, default="building")
    beneficiary_unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    source_type: Mapped[str] = mapped_column(String(32), nullable=False)
    original_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    effective_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    is_restricted: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    payment_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    expense_bill_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    reverses_source_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    recorded_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    advance_settlement_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    building: Mapped[Building] = relationship(
        foreign_keys=[building_id, organization_id],
    )
    apartment: Mapped[Apartment] = relationship(
        foreign_keys=[apartment_id, building_id, organization_id],
        overlaps="building",
    )
    lease: Mapped[Lease | None] = relationship(
        foreign_keys=[lease_id, organization_id],
        overlaps="apartment,building",
    )
    lease_payer: Mapped[LeasePayer | None] = relationship(
        foreign_keys=[lease_payer_id, organization_id],
        overlaps="apartment,building,lease",
    )
    unit_owner: Mapped[UnitOwner | None] = relationship(
        foreign_keys=[unit_owner_id, organization_id],
        overlaps="apartment,building,lease,lease_payer",
    )
    beneficiary_unit_owner: Mapped[UnitOwner | None] = relationship(
        foreign_keys=[beneficiary_unit_owner_id, organization_id],
        overlaps="apartment,building,lease,lease_payer,unit_owner",
    )
    payment: Mapped[Payment | None] = relationship(
        foreign_keys=[payment_id, organization_id],
        overlaps="apartment,beneficiary_unit_owner,building,lease,lease_payer,unit_owner",
    )
    expense_bill: Mapped[ExpenseBill | None] = relationship(
        foreign_keys=[expense_bill_id, organization_id],
        overlaps="apartment,beneficiary_unit_owner,building,lease,lease_payer,payment,unit_owner",
    )
    recorded_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[recorded_by_user_id])
    entries: Mapped[list[CreditEntry]] = relationship(
        back_populates="credit_source",
        foreign_keys="[CreditEntry.credit_source_id, CreditEntry.organization_id, CreditEntry.currency]",
        passive_deletes="all",
        overlaps="apartment,beneficiary_unit_owner,building,expense_bill,lease,lease_payer,payment,unit_owner",
    )
    advance_settlement: Mapped[AdvanceSettlement | None] = relationship(
        foreign_keys=[advance_settlement_id, organization_id, currency],
        overlaps="apartment,beneficiary_unit_owner,building,entries,expense_bill,lease,lease_payer,payment,unit_owner",
    )


class CreditEntry(Base):
    """Immutable credit application, refund, or reversal against a CreditSource."""

    __tablename__ = "credit_entries"
    __table_args__ = (
        Index("ux_credit_entries_org_scope", "id", "organization_id", unique=True),
        Index("ux_credit_entries_source_scope", "id", "credit_source_id", "organization_id", unique=True),
        Index("ux_credit_entries_currency_scope", "id", "organization_id", "currency", unique=True),
        Index(
            "ix_credit_entries_org_source_date",
            "organization_id",
            "credit_source_id",
            "effective_date",
        ),
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_credit_entries_org_idempotency_key",
        ),
        UniqueConstraint("reverses_entry_id", name="uq_credit_entries_reverses_entry_id"),
        ForeignKeyConstraint(
            ["credit_source_id", "organization_id", "currency"],
            ["credit_sources.id", "credit_sources.organization_id", "credit_sources.currency"],
            name="fk_credit_entries_source_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["common_charge_assessment_id", "organization_id"],
            ["common_charge_assessments.id", "common_charge_assessments.organization_id"],
            name="fk_credit_entries_assessment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["expense_allocation_id", "organization_id"],
            ["expense_allocations.id", "expense_allocations.organization_id"],
            name="fk_credit_entries_expense_allocation_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["rent_charge_payer_id", "organization_id"],
            ["rent_charge_payers.id", "rent_charge_payers.organization_id"],
            name="fk_credit_entries_rent_payer_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["advance_commitment_id", "organization_id"],
            ["advance_commitments.id", "advance_commitments.organization_id"],
            name="fk_credit_entries_advance_commitment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["reverses_entry_id", "credit_source_id", "organization_id"],
            ["credit_entries.id", "credit_entries.credit_source_id", "credit_entries.organization_id"],
            name="fk_credit_entries_reverses_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "entry_type IN ('application', 'refund', 'reversal')",
            name="entry_type",
        ),
        CheckConstraint("amount > 0", name="positive_amount"),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        CheckConstraint(
            "target_type IS NULL OR target_type IN ("
            "'common_charge_assessment', 'expense_allocation', "
            "'rent_charge_payer', 'advance_request_payer'"
            ")",
            name="target_type",
        ),
        CheckConstraint(
            "(entry_type = 'application' AND target_type IS NOT NULL AND "
            "(target_type = 'common_charge_assessment') = (common_charge_assessment_id IS NOT NULL) AND "
            "(target_type = 'expense_allocation') = (expense_allocation_id IS NOT NULL) AND "
            "(target_type = 'rent_charge_payer') = (rent_charge_payer_id IS NOT NULL) AND "
            "(target_type = 'advance_request_payer') = (advance_commitment_id IS NOT NULL)) OR "
            "(entry_type != 'application' AND target_type IS NULL AND "
            "common_charge_assessment_id IS NULL AND expense_allocation_id IS NULL AND "
            "rent_charge_payer_id IS NULL AND advance_commitment_id IS NULL)",
            name="application_target",
        ),
        CheckConstraint(
            "(entry_type = 'reversal' AND reverses_entry_id IS NOT NULL) OR "
            "(entry_type != 'reversal' AND reverses_entry_id IS NULL)",
            name="reversal_link",
        ),
        CheckConstraint(
            "reverses_entry_id IS NULL OR reverses_entry_id != id",
            name="no_self_reversal",
        ),
        CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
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
    credit_source_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    entry_type: Mapped[str] = mapped_column(String(24), nullable=False)
    amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    effective_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)

    target_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    common_charge_assessment_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    expense_allocation_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    rent_charge_payer_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    reverses_entry_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    counterpart_group_uuid: Mapped[str | None] = mapped_column(UUIDString(), index=True, nullable=True)
    recorded_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    advance_commitment_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    credit_source: Mapped[CreditSource] = relationship(
        back_populates="entries",
        foreign_keys=[credit_source_id, organization_id, currency],
    )
    common_charge_assessment: Mapped[CommonChargeAssessment | None] = relationship(
        foreign_keys=[common_charge_assessment_id, organization_id],
        overlaps="credit_source,entries",
    )
    expense_allocation: Mapped[ExpenseAllocation | None] = relationship(
        foreign_keys=[expense_allocation_id, organization_id],
        overlaps="common_charge_assessment,credit_source,entries",
    )
    rent_charge_payer: Mapped[RentChargePayer | None] = relationship(
        foreign_keys=[rent_charge_payer_id, organization_id],
        overlaps="common_charge_assessment,credit_source,entries,expense_allocation",
    )
    advance_commitment: Mapped[AdvanceCommitment | None] = relationship(
        foreign_keys=[advance_commitment_id, organization_id],
        overlaps="common_charge_assessment,credit_source,entries,expense_allocation,rent_charge_payer",
    )
    recorded_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[recorded_by_user_id])


class InterSiloSettlement(Base):
    """Paired compensating clearing record between BUILDING_SILO and OWNERSHIP_SILO with separate cash tracking."""

    __tablename__ = "inter_silo_settlements"
    __table_args__ = (
        Index("ux_inter_silo_settlements_org_scope", "id", "organization_id", unique=True),
        UniqueConstraint("credit_entry_id", name="uq_inter_silo_settlements_credit_entry_id"),
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_inter_silo_settlements_org_idempotency_key",
        ),
        UniqueConstraint("reverses_settlement_id", name="uq_inter_silo_settlements_reverses_id"),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_inter_silo_settlements_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_inter_silo_settlements_apartment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_inter_silo_settlements_lease_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_inter_silo_settlements_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_inter_silo_settlements_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["from_beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_inter_silo_settlements_from_beneficiary_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["to_beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_inter_silo_settlements_to_beneficiary_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["credit_entry_id", "organization_id", "currency"],
            ["credit_entries.id", "credit_entries.organization_id", "credit_entries.currency"],
            name="fk_inter_silo_settlements_credit_entry_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["reverses_settlement_id", "organization_id"],
            ["inter_silo_settlements.id", "inter_silo_settlements.organization_id"],
            name="fk_inter_silo_settlements_reverses_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint("from_silo IN ('building', 'ownership')", name="from_silo"),
        CheckConstraint("to_silo IN ('building', 'ownership')", name="to_silo"),
        CheckConstraint("from_silo != to_silo", name="distinct_silos"),
        CheckConstraint(
            "(from_silo = 'building' AND from_beneficiary_type = 'building' AND from_beneficiary_unit_owner_id IS NULL) OR "
            "(from_silo = 'ownership' AND from_beneficiary_type = 'unit_owner' AND from_beneficiary_unit_owner_id IS NOT NULL)",
            name="from_beneficiary_target",
        ),
        CheckConstraint(
            "(to_silo = 'building' AND to_beneficiary_type = 'building' AND to_beneficiary_unit_owner_id IS NULL) OR "
            "(to_silo = 'ownership' AND to_beneficiary_type = 'unit_owner' AND to_beneficiary_unit_owner_id IS NOT NULL)",
            name="to_beneficiary_target",
        ),
        CheckConstraint(
            "payer_responsibility IN ('tenant', 'owner')",
            name="payer_responsibility",
        ),
        CheckConstraint(
            "(payer_responsibility = 'tenant' AND lease_id IS NOT NULL AND lease_payer_id IS NOT NULL AND unit_owner_id IS NULL) OR "
            "(payer_responsibility = 'owner' AND unit_owner_id IS NOT NULL AND lease_id IS NULL AND lease_payer_id IS NULL)",
            name="relationship_payer_target",
        ),
        CheckConstraint("amount > 0", name="positive_amount"),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        CheckConstraint(
            "cash_status IN ('pending', 'settled', 'reversed')",
            name="cash_status",
        ),
        CheckConstraint(
            "(cash_status = 'settled' AND cash_settled_at IS NOT NULL) OR "
            "(cash_status != 'settled' AND cash_settled_at IS NULL)",
            name="cash_settlement_state",
        ),
        CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
        ),
        CheckConstraint(
            "reverses_settlement_id IS NULL OR reverses_settlement_id != id",
            name="no_self_reversal",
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
    counterpart_group_uuid: Mapped[str] = mapped_column(
        UUIDString(),
        index=True,
        nullable=False,
        default=new_uuid,
    )
    building_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    apartment_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    payer_responsibility: Mapped[str] = mapped_column(String(20), nullable=False)
    lease_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    lease_payer_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    from_silo: Mapped[str] = mapped_column(String(20), nullable=False)
    to_silo: Mapped[str] = mapped_column(String(20), nullable=False)
    from_beneficiary_type: Mapped[str] = mapped_column(String(20), nullable=False)
    from_beneficiary_unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    to_beneficiary_type: Mapped[str] = mapped_column(String(20), nullable=False)
    to_beneficiary_unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    credit_entry_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    effective_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    cash_status: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="pending",
        server_default="pending",
    )
    cash_settled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    cash_settlement_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    cash_settled_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    reverses_settlement_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    recorded_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)

    credit_entry: Mapped[CreditEntry] = relationship(
        foreign_keys=[credit_entry_id, organization_id, currency],
    )
    building: Mapped[Building] = relationship(
        foreign_keys=[building_id, organization_id],
        overlaps="credit_entry",
    )
    apartment: Mapped[Apartment] = relationship(
        foreign_keys=[apartment_id, building_id, organization_id],
        overlaps="building,credit_entry",
    )
    recorded_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[recorded_by_user_id])
    cash_settled_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[cash_settled_by_user_id])


class LedgerReversal(Base):
    """Append-only reversal ledger enforcing at-most-once reversal per entity and per-org idempotency."""

    __tablename__ = "ledger_reversals"
    __table_args__ = (
        UniqueConstraint(
            "organization_id",
            "original_entity_type",
            "original_entity_id",
            name="uq_ledger_reversals_org_entity",
        ),
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_ledger_reversals_org_idempotency_key",
        ),
        Index(
            "ix_ledger_reversals_org_entity_uuid",
            "organization_id",
            "original_entity_type",
            "original_entity_uuid",
        ),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_ledger_reversals_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_ledger_reversals_apartment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_ledger_reversals_lease_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_ledger_reversals_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_ledger_reversals_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "original_entity_type IN ("
            "'provider_payment', 'payment', 'payment_allocation', "
            "'credit_source', 'credit_entry', 'advance_settlement', "
            "'inter_silo_settlement', 'expense_bill'"
            ")",
            name="original_entity_type",
        ),
        CheckConstraint("original_entity_id > 0", name="positive_original_entity_id"),
        CheckConstraint("amount > 0", name="positive_amount"),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        CheckConstraint("length(trim(reason)) > 0", name="required_reason"),
        CheckConstraint(
            "NOT (lease_payer_id IS NOT NULL AND unit_owner_id IS NOT NULL)",
            name="single_payer_target",
        ),
        CheckConstraint(
            "apartment_id IS NULL OR building_id IS NOT NULL",
            name="apartment_requires_building",
        ),
        CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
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
    original_entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    original_entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    original_entity_uuid: Mapped[str] = mapped_column(UUIDString(), index=True, nullable=False)
    amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    effective_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True, nullable=False)

    building_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    apartment_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    lease_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    lease_payer_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    counterpart_group_uuid: Mapped[str | None] = mapped_column(UUIDString(), index=True, nullable=True)
    recorded_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)

    recorded_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[recorded_by_user_id])


class AdvanceRequest(Base):
    """Earmarked advance collection request for a specific purpose prior to actual purchase."""

    __tablename__ = "advance_requests"
    __table_args__ = (
        Index("ux_advance_requests_org_scope", "id", "organization_id", unique=True),
        Index(
            "ux_advance_requests_scope",
            "id",
            "building_id",
            "organization_id",
            "currency",
            unique=True,
        ),
        Index("ix_advance_requests_org_building_status", "organization_id", "building_id", "status"),
        UniqueConstraint("expense_bill_id", name="uq_advance_requests_expense_bill_id"),
        UniqueConstraint("oil_purchase_id", name="uq_advance_requests_oil_purchase_id"),
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_advance_requests_org_idempotency_key",
        ),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_advance_requests_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["allocation_profile_id", "building_id", "organization_id"],
            ["allocation_profiles.id", "allocation_profiles.building_id", "allocation_profiles.organization_id"],
            name="fk_advance_requests_profile_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["expense_bill_id", "building_id", "organization_id"],
            ["expense_bills.id", "expense_bills.building_id", "expense_bills.organization_id"],
            name="fk_advance_requests_bill_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["oil_purchase_id", "building_id", "organization_id"],
            ["oil_purchases.id", "oil_purchases.building_id", "oil_purchases.organization_id"],
            name="fk_advance_requests_oil_purchase_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint("length(trim(title)) > 0", name="required_title"),
        CheckConstraint(
            "purpose_type IN ('oil_purchase', 'repair', 'equipment', 'other')",
            name="purpose_type",
        ),
        CheckConstraint(
            "payer_responsibility IN ('tenant', 'owner', 'shared')",
            name="payer_responsibility",
        ),
        CheckConstraint("total_requested > 0", name="positive_total_requested"),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        CheckConstraint(
            "status IN ('draft', 'issued', 'settled', 'cancelled')",
            name="status",
        ),
        CheckConstraint(
            "(status = 'settled' AND settled_at IS NOT NULL AND "
            "(expense_bill_id IS NOT NULL OR oil_purchase_id IS NOT NULL)) OR "
            "(status != 'settled' AND settled_at IS NULL)",
            name="settled_state",
        ),
        CheckConstraint(
            "(status = 'cancelled' AND cancelled_at IS NOT NULL) OR "
            "(status != 'cancelled' AND cancelled_at IS NULL)",
            name="cancelled_state",
        ),
        CheckConstraint(
            "status != 'cancelled' OR (expense_bill_id IS NULL AND oil_purchase_id IS NULL)",
            name="cancelled_no_purchase",
        ),
        CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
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
    building_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    purpose_type: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="oil_purchase",
        server_default="oil_purchase",
    )
    payer_responsibility: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="tenant",
        server_default="tenant",
    )
    allocation_profile_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    total_requested: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR", server_default="EUR")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft", server_default="draft")
    issued_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    due_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    settled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    expense_bill_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    oil_purchase_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    building: Mapped[Building] = relationship(foreign_keys=[building_id, organization_id])
    allocation_profile: Mapped[AllocationProfile | None] = relationship(
        foreign_keys=[allocation_profile_id, building_id, organization_id],
        overlaps="building",
    )
    expense_bill: Mapped[ExpenseBill | None] = relationship(
        foreign_keys=[expense_bill_id, building_id, organization_id],
        overlaps="allocation_profile,building",
    )
    oil_purchase: Mapped[OilPurchase | None] = relationship(
        foreign_keys=[oil_purchase_id, building_id, organization_id],
        overlaps="allocation_profile,building,expense_bill",
    )
    created_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[created_by_user_id])
    commitments: Mapped[list[AdvanceCommitment]] = relationship(
        back_populates="advance_request",
        foreign_keys="[AdvanceCommitment.advance_request_id, AdvanceCommitment.building_id, AdvanceCommitment.organization_id, AdvanceCommitment.currency]",
        passive_deletes="all",
        overlaps="allocation_profile,building,expense_bill,oil_purchase",
    )
    settlement: Mapped[AdvanceSettlement | None] = relationship(
        back_populates="advance_request",
        foreign_keys="[AdvanceSettlement.advance_request_id, AdvanceSettlement.building_id, AdvanceSettlement.organization_id, AdvanceSettlement.currency]",
        uselist=False,
        passive_deletes="all",
        overlaps="allocation_profile,building,commitments,expense_bill,oil_purchase",
    )


class AdvanceSettlement(Base):
    """Single immutable settlement linking an AdvanceRequest to one actual purchase."""

    __tablename__ = "advance_settlements"
    __table_args__ = (
        Index("ux_advance_settlements_org_scope", "id", "organization_id", unique=True),
        Index(
            "ux_advance_settlements_currency_scope",
            "id",
            "organization_id",
            "currency",
            unique=True,
        ),
        UniqueConstraint("advance_request_id", name="uq_advance_settlements_advance_request_id"),
        UniqueConstraint("expense_bill_id", name="uq_advance_settlements_expense_bill_id"),
        UniqueConstraint("oil_purchase_id", name="uq_advance_settlements_oil_purchase_id"),
        UniqueConstraint(
            "organization_id",
            "idempotency_key",
            name="uq_advance_settlements_org_idempotency_key",
        ),
        ForeignKeyConstraint(
            ["advance_request_id", "building_id", "organization_id", "currency"],
            [
                "advance_requests.id",
                "advance_requests.building_id",
                "advance_requests.organization_id",
                "advance_requests.currency",
            ],
            name="fk_advance_settlements_request_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["expense_bill_id", "building_id", "organization_id"],
            ["expense_bills.id", "expense_bills.building_id", "expense_bills.organization_id"],
            name="fk_advance_settlements_bill_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["oil_purchase_id", "building_id", "organization_id"],
            ["oil_purchases.id", "oil_purchases.building_id", "oil_purchases.organization_id"],
            name="fk_advance_settlements_oil_purchase_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "expense_bill_id IS NOT NULL OR oil_purchase_id IS NOT NULL",
            name="required_actual_purchase",
        ),
        CheckConstraint("actual_total_amount > 0", name="positive_actual_total"),
        CheckConstraint("collected_total_amount >= 0", name="non_negative_collected_total"),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        CheckConstraint(
            "idempotency_key IS NULL OR length(trim(idempotency_key)) > 0",
            name="non_empty_idempotency_key",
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
    building_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    advance_request_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    expense_bill_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    oil_purchase_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    actual_total_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    collected_total_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR", server_default="EUR")
    settled_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True, nullable=False)
    recorded_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)

    advance_request: Mapped[AdvanceRequest] = relationship(
        back_populates="settlement",
        foreign_keys=[advance_request_id, building_id, organization_id, currency],
    )
    expense_bill: Mapped[ExpenseBill | None] = relationship(
        foreign_keys=[expense_bill_id, building_id, organization_id],
        overlaps="advance_request,settlement",
    )
    oil_purchase: Mapped[OilPurchase | None] = relationship(
        foreign_keys=[oil_purchase_id, building_id, organization_id],
        overlaps="advance_request,expense_bill,settlement",
    )
    recorded_by_user: Mapped[IamUser | None] = relationship(foreign_keys=[recorded_by_user_id])


class AdvanceCommitment(Base):
    """Per-relationship earmarked advance commitment and settlement outcome."""

    __tablename__ = "advance_commitments"
    __table_args__ = (
        Index("ux_advance_commitments_org_scope", "id", "organization_id", unique=True),
        Index(
            "ux_advance_commitments_req_scope",
            "id",
            "advance_request_id",
            "organization_id",
            unique=True,
        ),
        UniqueConstraint(
            "advance_request_id",
            "lease_payer_id",
            name="uq_advance_commitments_req_lease_payer",
        ),
        UniqueConstraint(
            "advance_request_id",
            "unit_owner_id",
            name="uq_advance_commitments_req_unit_owner",
        ),
        UniqueConstraint(
            "settled_credit_source_id",
            name="uq_advance_commitments_credit_source_id",
        ),
        UniqueConstraint(
            "settled_expense_allocation_id",
            name="uq_advance_commitments_expense_allocation_id",
        ),
        ForeignKeyConstraint(
            ["advance_request_id", "building_id", "organization_id", "currency"],
            [
                "advance_requests.id",
                "advance_requests.building_id",
                "advance_requests.organization_id",
                "advance_requests.currency",
            ],
            name="fk_advance_commitments_request_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_advance_commitments_apartment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_advance_commitments_lease_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_advance_commitments_lease_payer_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_advance_commitments_unit_owner_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["beneficiary_unit_owner_id", "organization_id"],
            ["unit_owners.id", "unit_owners.organization_id"],
            name="fk_advance_commitments_beneficiary_owner_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["settled_credit_source_id", "organization_id", "currency"],
            ["credit_sources.id", "credit_sources.organization_id", "credit_sources.currency"],
            name="fk_advance_commitments_credit_source_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["settled_expense_allocation_id", "organization_id"],
            ["expense_allocations.id", "expense_allocations.organization_id"],
            name="fk_advance_commitments_expense_allocation_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint("payer_responsibility IN ('tenant', 'owner')", name="payer_responsibility"),
        CheckConstraint("length(trim(payer_role)) > 0", name="required_payer_role"),
        CheckConstraint(
            "(payer_responsibility = 'tenant' AND lease_id IS NOT NULL AND lease_payer_id IS NOT NULL AND unit_owner_id IS NULL) OR "
            "(payer_responsibility = 'owner' AND unit_owner_id IS NOT NULL AND lease_id IS NULL AND lease_payer_id IS NULL)",
            name="relationship_payer_target",
        ),
        CheckConstraint("silo IN ('building', 'ownership', 'tenancy')", name="silo"),
        CheckConstraint("beneficiary_type IN ('building', 'unit_owner')", name="beneficiary_type"),
        CheckConstraint(
            "(beneficiary_type = 'building' AND beneficiary_unit_owner_id IS NULL) OR "
            "(beneficiary_type = 'unit_owner' AND beneficiary_unit_owner_id IS NOT NULL)",
            name="beneficiary_target",
        ),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        CheckConstraint("requested_amount >= 0", name="non_negative_requested_amount"),
        CheckConstraint("collected_amount >= 0", name="non_negative_collected_amount"),
        CheckConstraint(
            "actual_share_amount IS NULL OR actual_share_amount >= 0",
            name="non_negative_actual_share_amount",
        ),
        CheckConstraint(
            "NOT (settled_credit_source_id IS NOT NULL AND settled_expense_allocation_id IS NOT NULL)",
            name="exclusive_settlement_outcome",
        ),
        CheckConstraint(
            "(settled_credit_source_id IS NULL AND settled_expense_allocation_id IS NULL) OR "
            "actual_share_amount IS NOT NULL",
            name="settlement_requires_actual_share",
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
    advance_request_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    building_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    apartment_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    payer_responsibility: Mapped[str] = mapped_column(String(20), nullable=False)
    payer_role: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="primary_tenant",
        server_default="primary_tenant",
    )
    lease_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    lease_payer_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    silo: Mapped[str] = mapped_column(String(20), nullable=False, default="building", server_default="building")
    beneficiary_type: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="building",
        server_default="building",
    )
    beneficiary_unit_owner_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR", server_default="EUR")
    requested_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    collected_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    actual_share_amount: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    settled_credit_source_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    settled_expense_allocation_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    advance_request: Mapped[AdvanceRequest] = relationship(
        back_populates="commitments",
        foreign_keys=[advance_request_id, building_id, organization_id, currency],
    )
    apartment: Mapped[Apartment] = relationship(
        foreign_keys=[apartment_id, building_id, organization_id],
        overlaps="advance_request,commitments",
    )
    lease: Mapped[Lease | None] = relationship(
        foreign_keys=[lease_id, organization_id],
        overlaps="advance_request,apartment,commitments",
    )
    lease_payer: Mapped[LeasePayer | None] = relationship(
        foreign_keys=[lease_payer_id, organization_id],
        overlaps="advance_request,apartment,commitments,lease",
    )
    unit_owner: Mapped[UnitOwner | None] = relationship(
        foreign_keys=[unit_owner_id, organization_id],
        overlaps="advance_request,apartment,commitments,lease,lease_payer",
    )
    beneficiary_unit_owner: Mapped[UnitOwner | None] = relationship(
        foreign_keys=[beneficiary_unit_owner_id, organization_id],
        overlaps="advance_request,apartment,commitments,lease,lease_payer,unit_owner",
    )
    settled_credit_source: Mapped[CreditSource | None] = relationship(
        foreign_keys=[settled_credit_source_id, organization_id, currency],
        overlaps="advance_request,apartment,beneficiary_unit_owner,commitments,lease,lease_payer,unit_owner",
    )
    settled_expense_allocation: Mapped[ExpenseAllocation | None] = relationship(
        foreign_keys=[settled_expense_allocation_id, organization_id],
        overlaps="advance_request,apartment,beneficiary_unit_owner,commitments,lease,lease_payer,settled_credit_source,unit_owner",
    )
    payment_allocations: Mapped[list[PaymentAllocation]] = relationship(
        back_populates="advance_commitment",
        foreign_keys="[PaymentAllocation.advance_commitment_id, PaymentAllocation.organization_id]",
        passive_deletes="all",
        overlaps="advance_request,apartment,beneficiary_unit_owner,commitments,lease,lease_payer,settled_credit_source,settled_expense_allocation,unit_owner",
    )


class CommonChargeLineShare(Base):
    __tablename__ = "common_charge_line_shares"
    __table_args__ = (
        ForeignKeyConstraint(
            ["expense_allocation_id", "statement_revision", "apartment_id", "organization_id"],
            ["expense_allocations.id", "expense_allocations.statement_revision", "expense_allocations.apartment_id", "expense_allocations.organization_id"],
            name="fk_common_charge_line_shares_source", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_id", "apartment_id", "organization_id"],
            ["leases.id", "leases.apartment_id", "leases.organization_id"],
            name="fk_common_charge_line_shares_lease_scope", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["rule_id", "lease_payer_id", "lease_id", "organization_id"],
            ["lease_charge_rule_members.rule_id", "lease_charge_rule_members.lease_payer_id", "lease_charge_rule_members.lease_id", "lease_charge_rule_members.organization_id"],
            name="fk_common_charge_line_shares_member_scope", ondelete="RESTRICT",
        ),
        UniqueConstraint("expense_allocation_id", "statement_revision", "lease_payer_id", name="uq_common_charge_line_shares_issued_share"),
        CheckConstraint("statement_revision >= 1", name="revision"),
        CheckConstraint("amount >= 0", name="amount"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(Integer)
    apartment_id: Mapped[int] = mapped_column(Integer)
    lease_id: Mapped[int] = mapped_column(Integer)
    expense_allocation_id: Mapped[int] = mapped_column(Integer)
    statement_revision: Mapped[int] = mapped_column(Integer)
    rule_id: Mapped[int] = mapped_column(Integer)
    lease_payer_id: Mapped[int] = mapped_column(Integer)
    amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4))
