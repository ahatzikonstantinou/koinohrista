"""DB-agnostic SQLAlchemy 2.0 ORM models for buildings, units, ownership, allocation profiles, leases, and oil."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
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
from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

_ZERO = Decimal("0.0000")
_THIRTY = Decimal("30.0000")
_HUNDRED = Decimal("100.0000")


def new_uuid() -> str:
    """Return a fresh lowercase UUIDv4 string for public_uuid defaults."""
    return str(uuid.uuid4())


def utcnow() -> datetime:
    """Return the current timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class Building(Base):
    """Managed building/property with country, billing model, utility overrides, and oil tank geometry."""

    __tablename__ = "buildings"
    __table_args__ = (
        CheckConstraint(
            "billing_model IN ('monthly_actual', 'annual_budget_advance')",
            name="billing_model",
        ),
        CheckConstraint("initial_reserve_fund >= 0", name="non_negative_initial_reserve_fund"),
        CheckConstraint(
            "oil_tank_length_cm IS NULL OR oil_tank_length_cm > 0",
            name="positive_oil_tank_length_cm",
        ),
        CheckConstraint(
            "oil_tank_width_cm IS NULL OR oil_tank_width_cm > 0",
            name="positive_oil_tank_width_cm",
        ),
        CheckConstraint(
            "oil_tank_height_cm IS NULL OR oil_tank_height_cm > 0",
            name="positive_oil_tank_height_cm",
        ),
        CheckConstraint(
            "oil_cm_to_liters IS NULL OR oil_cm_to_liters > 0",
            name="positive_oil_cm_to_liters",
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

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    city: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    address: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    country_code: Mapped[str] = mapped_column(String(4), nullable=False, default="GR")
    base_currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    billing_model: Mapped[str] = mapped_column(String(32), nullable=False, default="monthly_actual")
    rent_period_type: Mapped[str] = mapped_column(String(32), nullable=False, default="calendar_month")
    includes_utilities: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    module_overrides: Mapped[dict[str, Any]] = mapped_column(
        "module_overrides_json",
        JSON,
        nullable=False,
        default=dict,
    )
    initial_reserve_fund: Mapped[Decimal] = mapped_column(
        MoneyDecimal(14, 4),
        nullable=False,
        default=_ZERO,
    )
    oil_tank_length_cm: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    oil_tank_width_cm: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    oil_tank_height_cm: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    oil_cm_to_liters: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    beneficiary_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )
    iban_encrypted: Mapped[str | None] = mapped_column(String(512), nullable=True)
    iban_hmac: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)

    apartments: Mapped[list[Apartment]] = relationship(
        back_populates="building",
        cascade="all, delete-orphan",
    )
    allocation_profiles: Mapped[list[AllocationProfile]] = relationship(
        back_populates="building",
        cascade="all, delete-orphan",
    )
    oil_tank_balances: Mapped[list[OilTankBalance]] = relationship(
        back_populates="building",
        cascade="all, delete-orphan",
    )
    oil_purchases: Mapped[list[OilPurchase]] = relationship(
        back_populates="building",
        cascade="all, delete-orphan",
    )
    tasks: Mapped[list[BuildingTask]] = relationship(
        back_populates="building",
        cascade="all, delete-orphan",
    )


class Apartment(Base):
    """Apartment/unit inside a building with tenancy/STR settings."""

    __tablename__ = "apartments"
    __table_args__ = (
        UniqueConstraint("building_id", "name", name="uq_apartments_building_id_name"),
        CheckConstraint(
            "unit_mode IN ('long_term', 'short_term', 'hybrid')",
            name="unit_mode",
        ),
        CheckConstraint("occupant_count >= 0", name="non_negative_occupant_count"),
        CheckConstraint("sqm IS NULL OR sqm >= 0", name="non_negative_sqm"),
        CheckConstraint("str_night_cap IS NULL OR str_night_cap > 0", name="positive_str_night_cap"),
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

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    floor: Mapped[str | None] = mapped_column(String(40), nullable=True)
    sqm: Mapped[Decimal | None] = mapped_column(MoneyDecimal(10, 4), nullable=True)
    unit_mode: Mapped[str] = mapped_column(String(20), nullable=False, default="long_term")
    occupant_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    str_night_cap: Mapped[int | None] = mapped_column(Integer, nullable=True)
    str_license_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    ical_import_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    property_identifiers: Mapped[dict[str, Any]] = mapped_column(
        "property_identifiers_json",
        JSON,
        nullable=False,
        default=dict,
    )

    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    building: Mapped[Building] = relationship(back_populates="apartments")
    owners: Mapped[list[UnitOwner]] = relationship(
        back_populates="apartment",
        cascade="all, delete-orphan",
    )
    leases: Mapped[list[Lease]] = relationship(
        back_populates="apartment",
        cascade="all, delete-orphan",
    )
    profile_shares: Mapped[list[AllocationProfileShare]] = relationship(
        back_populates="apartment",
        cascade="all, delete-orphan",
    )


class UnitOwner(Base):
    """Owner or co-owner share attached to an apartment (used for revenue & owner-charge splits)."""

    __tablename__ = "unit_owners"
    __table_args__ = (
        CheckConstraint(
            "ownership_share_pct > 0 AND ownership_share_pct <= 100",
            name="ownership_share_pct_range",
        ),
        CheckConstraint(
            "ownership_type IN ('full_ownership', 'bare_ownership', 'usufruct')",
            name="ownership_type",
        ),
        CheckConstraint(
            "acquisition_reason IN ('initial', 'purchase', 'inheritance', 'gift_grant', 'other')",
            name="acquisition_reason",
        ),
        CheckConstraint(
            "valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from",
            name="valid_ownership_dates",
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
    apartment_id: Mapped[int] = mapped_column(
        ForeignKey("apartments.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    owner_name: Mapped[str] = mapped_column(String(200), nullable=False)
    ownership_share_pct: Mapped[Decimal] = mapped_column(
        MoneyDecimal(7, 4),
        nullable=False,
        default=_HUNDRED,
    )
    ownership_type: Mapped[str] = mapped_column(String(32), nullable=False, default="full_ownership")
    valid_from: Mapped[date | None] = mapped_column(Date, index=True, nullable=True)
    valid_to: Mapped[date | None] = mapped_column(Date, index=True, nullable=True)
    acquisition_reason: Mapped[str] = mapped_column(String(32), nullable=False, default="initial")
    deed_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    preferred_currency: Mapped[str | None] = mapped_column(String(3), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )
    payout_iban_encrypted: Mapped[str | None] = mapped_column(String(512), nullable=True)
    payout_iban_hmac: Mapped[str | None] = mapped_column(String(64), index=True, nullable=True)

    apartment: Mapped[Apartment] = relationship(back_populates="owners")


class AllocationProfile(Base):
    """Named building expense-allocation profile with closed-unit owner split rule."""

    __tablename__ = "allocation_profiles"
    __table_args__ = (
        UniqueConstraint("building_id", "name", name="uq_allocation_profiles_building_id_name"),
        CheckConstraint(
            "allocation_method IN ('per_mill', 'per_occupant', 'per_sqm', 'per_sqft', 'equal', 'submeter', 'custom')",
            name="allocation_method",
        ),
        CheckConstraint(
            "closed_unit_owner_pct >= 0 AND closed_unit_owner_pct <= 100",
            name="closed_unit_owner_pct_range",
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

    name: Mapped[str] = mapped_column(String(120), nullable=False)
    code: Mapped[str] = mapped_column(String(40), nullable=False, default="custom")
    allocation_method: Mapped[str] = mapped_column(String(32), nullable=False, default="per_mill")
    closed_unit_owner_pct: Mapped[Decimal] = mapped_column(
        MoneyDecimal(7, 4),
        nullable=False,
        default=_THIRTY,
    )
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    building: Mapped[Building] = relationship(back_populates="allocation_profiles")
    shares: Mapped[list[AllocationProfileShare]] = relationship(
        back_populates="profile",
        cascade="all, delete-orphan",
    )


class AllocationProfileShare(Base):
    """Per-apartment weight within an AllocationProfile."""

    __tablename__ = "allocation_profile_shares"
    __table_args__ = (
        UniqueConstraint(
            "profile_id",
            "apartment_id",
            name="uq_allocation_profile_shares_profile_id_apartment_id",
        ),
        CheckConstraint("share_value >= 0", name="non_negative_share_value"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    profile_id: Mapped[int] = mapped_column(
        ForeignKey("allocation_profiles.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    apartment_id: Mapped[int] = mapped_column(
        ForeignKey("apartments.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    share_value: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    previous_reading: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    current_reading: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    rollover_max: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    profile: Mapped[AllocationProfile] = relationship(back_populates="shares")
    apartment: Mapped[Apartment] = relationship(back_populates="profile_shares")


class Lease(Base):
    """Tenancy or owner-occupancy period for an apartment."""

    __tablename__ = "leases"
    __table_args__ = (
        CheckConstraint("end_date IS NULL OR end_date >= start_date", name="valid_lease_dates"),
        CheckConstraint("monthly_rent >= 0", name="non_negative_monthly_rent"),
        CheckConstraint("deposit_amount >= 0", name="non_negative_deposit_amount"),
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
    apartment_id: Mapped[int] = mapped_column(
        ForeignKey("apartments.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )

    tenant_name: Mapped[str] = mapped_column(String(200), nullable=False)
    start_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    end_date: Mapped[date | None] = mapped_column(Date, index=True, nullable=True)
    monthly_rent: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    opening_balance: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    deposit_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    salutation_gender: Mapped[str | None] = mapped_column(String(20), nullable=True)
    extra_doorbell_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    is_owner_occupied: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    apartment: Mapped[Apartment] = relationship(back_populates="leases")
    payers: Mapped[list[LeasePayer]] = relationship(
        back_populates="lease",
        cascade="all, delete-orphan",
    )


class LeasePayer(Base):
    """Responsible payer split within a lease (primary tenant, co-tenant, or third-party subsidy)."""

    __tablename__ = "lease_payers"
    __table_args__ = (
        CheckConstraint("split_type IN ('percentage', 'fixed_amount')", name="split_type"),
        CheckConstraint("split_value >= 0", name="non_negative_split_value"),
        CheckConstraint("grace_days >= 0", name="non_negative_grace_days"),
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
    lease_id: Mapped[int] = mapped_column(
        ForeignKey("leases.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    payer_name: Mapped[str] = mapped_column(String(200), nullable=False)
    payer_role: Mapped[str] = mapped_column(String(32), nullable=False, default="primary_tenant")
    charge_category: Mapped[str] = mapped_column(String(32), nullable=False, default="all")
    split_type: Mapped[str] = mapped_column(String(20), nullable=False, default="percentage")
    split_value: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_HUNDRED)
    grace_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    preferred_currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    lease: Mapped[Lease] = relationship(back_populates="payers")


class OilPurchase(Base):
    """Heating-oil fuel delivery invoice and remaining inventory batch."""

    __tablename__ = "oil_purchases"
    __table_args__ = (
        CheckConstraint("liters > 0", name="positive_liters"),
        CheckConstraint("price_per_liter >= 0", name="non_negative_price_per_liter"),
        CheckConstraint("total_cost >= 0", name="non_negative_total_cost"),
        CheckConstraint(
            "remaining_liters IS NULL OR remaining_liters >= 0",
            name="non_negative_remaining_liters",
        ),
        CheckConstraint(
            "billing_month IS NULL OR (billing_month >= 1 AND billing_month <= 12)",
            name="valid_billing_month",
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

    purchase_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    liters: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    price_per_liter: Mapped[Decimal] = mapped_column(MoneyDecimal(8, 4), nullable=False)
    total_cost: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    supplier_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    invoice_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    billing_year: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    billing_month: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    remaining_liters: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    provider_paid_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    receipt_document_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    building: Mapped[Building] = relationship(back_populates="oil_purchases")


class OilTankBalance(Base):
    """Timestamped oil tank level / valuation snapshot (periodic, move-out, move-in, handover)."""

    __tablename__ = "oil_tank_balances"
    __table_args__ = (
        CheckConstraint("level_cm IS NULL OR level_cm >= 0", name="non_negative_level_cm"),
        CheckConstraint("liters >= 0", name="non_negative_liters"),
        CheckConstraint("unit_price IS NULL OR unit_price >= 0", name="non_negative_unit_price"),
        CheckConstraint("estimated_value >= 0", name="non_negative_estimated_value"),
        CheckConstraint(
            "measurement_type IN ('periodic', 'move_out', 'move_in', 'handover', 'initial')",
            name="measurement_type",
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

    measured_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True, nullable=False)
    level_cm: Mapped[Decimal | None] = mapped_column(MoneyDecimal(10, 4), nullable=True)
    liters: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    unit_price: Mapped[Decimal | None] = mapped_column(MoneyDecimal(8, 4), nullable=True)
    estimated_value: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    measurement_type: Mapped[str] = mapped_column(String(32), nullable=False, default="periodic")
    apartment_id: Mapped[int | None] = mapped_column(
        ForeignKey("apartments.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    lease_id: Mapped[int | None] = mapped_column(
        ForeignKey("leases.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    reference_purchase_id: Mapped[int | None] = mapped_column(
        ForeignKey("oil_purchases.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)

    building: Mapped[Building] = relationship(back_populates="oil_tank_balances")
    apartment: Mapped[Apartment | None] = relationship()
    lease: Mapped[Lease | None] = relationship()
    reference_purchase: Mapped[OilPurchase | None] = relationship()


class BuildingTask(Base):
    """Building-level maintenance, repair, inspection, or administrative task."""

    __tablename__ = "building_tasks"
    __table_args__ = (
        CheckConstraint(
            "category IN ('maintenance', 'repair', 'inspection', 'cleaning', 'legal', 'other')",
            name="category",
        ),
        CheckConstraint(
            "priority IN ('low', 'normal', 'high', 'urgent')",
            name="priority",
        ),
        CheckConstraint(
            "status IN ('open', 'in_progress', 'completed', 'cancelled')",
            name="status",
        ),
        CheckConstraint(
            "estimated_cost IS NULL OR estimated_cost >= 0",
            name="non_negative_estimated_cost",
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
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str] = mapped_column(String(32), nullable=False, default="maintenance")
    priority: Mapped[str] = mapped_column(String(20), nullable=False, default="normal")
    status: Mapped[str] = mapped_column(String(20), index=True, nullable=False, default="open")
    due_date: Mapped[date | None] = mapped_column(Date, index=True, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    assignee_name: Mapped[str | None] = mapped_column(String(150), nullable=True)
    estimated_cost: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    building: Mapped[Building] = relationship(back_populates="tasks")


