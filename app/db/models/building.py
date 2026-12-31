"""DB-agnostic SQLAlchemy 2.0 ORM models for buildings, units, ownership, allocation profiles, leases, and oil."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base
from app.db.types import MoneyDecimal, UTCDateTime, UUIDString

if TYPE_CHECKING:
    from app.db.models.ledger import ExpenseBill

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
        Index("ux_buildings_scope", "id", "organization_id", unique=True),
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
        CheckConstraint(
            "length(country_code) BETWEEN 2 AND 4 AND country_code = upper(trim(country_code))",
            name="country_code",
        ),
        CheckConstraint("subdivision IS NULL OR length(trim(subdivision)) > 0", name="subdivision"),
        CheckConstraint("locality IS NULL OR length(trim(locality)) > 0", name="locality"),
        CheckConstraint("length(trim(time_zone)) > 0", name="time_zone"),
        CheckConstraint(
            "jurisdiction_source IN ('organization', 'address', 'override')",
            name="jurisdiction_source",
        ),
        CheckConstraint("length(trim(policy_version)) > 0", name="policy_version"),
        CheckConstraint(
            "post_issue_correction_mode IN ('reissue', 'carryover_adjustment')",
            name="post_issue_correction_mode",
        ),
        CheckConstraint(
            "normalized_address_key IS NULL OR length(trim(normalized_address_key)) > 0",
            name="normalized_address_key",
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
    country_code: Mapped[str] = mapped_column(String(4), nullable=False)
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
    subdivision: Mapped[str | None] = mapped_column(String(64), nullable=True)
    locality: Mapped[str | None] = mapped_column(String(128), nullable=True)
    time_zone: Mapped[str] = mapped_column(String(128), nullable=False)
    jurisdiction_source: Mapped[str] = mapped_column(String(24), nullable=False)
    jurisdiction_effective_from: Mapped[date] = mapped_column(Date, nullable=False)
    policy_version: Mapped[str] = mapped_column(String(128), nullable=False)
    post_issue_correction_mode: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="reissue",
        server_default="reissue",
    )
    normalized_address_key: Mapped[str | None] = mapped_column(
        String(255),
        index=True,
        nullable=True,
    )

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
        Index("ux_apartments_scope", "id", "organization_id", unique=True),
        Index("ux_apartments_building_scope", "id", "building_id", "organization_id", unique=True),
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
        Index("ux_unit_owners_scope", "id", "organization_id", unique=True),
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
        CheckConstraint(
            "preferred_delivery IN ('email', 'print', 'messaging')",
            name="preferred_delivery",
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
    contact_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    postal_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    preferred_delivery: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="print",
        server_default="print",
    )

    apartment: Mapped[Apartment] = relationship(back_populates="owners")


class AllocationProfile(Base):
    """Named building expense-allocation profile with closed-unit owner split rule."""

    __tablename__ = "allocation_profiles"
    __table_args__ = (
        Index("ux_allocation_profiles_building_scope", "id", "building_id", "organization_id", unique=True),
        UniqueConstraint("building_id", "name", name="uq_allocation_profiles_building_id_name"),
        CheckConstraint(
            "allocation_method IN ('per_mill', 'per_occupant', 'per_sqm', 'per_sqft', 'equal', 'submeter', 'custom')",
            name="allocation_method",
        ),
        CheckConstraint(
            "default_collection_mode IN ('common_charges', 'standalone')",
            name="default_collection_mode",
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
    default_collection_mode: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="common_charges",
        server_default="common_charges",
    )

    building: Mapped[Building] = relationship(back_populates="allocation_profiles")
    shares: Mapped[list[AllocationProfileShare]] = relationship(
        back_populates="profile",
        cascade="all, delete-orphan",
    )
    submeter_participants: Mapped[list[SubmeterParticipant]] = relationship(
        back_populates="profile",
        cascade="all, delete-orphan",
        foreign_keys="[SubmeterParticipant.profile_id, SubmeterParticipant.building_id, SubmeterParticipant.organization_id]",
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
    profile: Mapped[AllocationProfile] = relationship(back_populates="shares")
    apartment: Mapped[Apartment] = relationship(back_populates="profile_shares")


class Submeter(Base):
    """Physical submeter identity, unit, initial baseline reading, and optional rollover/replacement link."""

    __tablename__ = "submeters"
    __table_args__ = (
        Index("ux_submeters_building_scope", "id", "building_id", "organization_id", unique=True),
        Index(
            "ux_submeters_apt_scope",
            "id",
            "apartment_id",
            "building_id",
            "organization_id",
            unique=True,
        ),
        UniqueConstraint("building_id", "meter_code", name="uq_submeters_building_meter_code"),
        UniqueConstraint("replaces_meter_id", name="uq_submeters_replaces_meter_id"),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_submeters_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_submeters_apartment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["profile_id", "building_id", "organization_id"],
            ["allocation_profiles.id", "allocation_profiles.building_id", "allocation_profiles.organization_id"],
            name="fk_submeters_profile_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["replaces_meter_id", "apartment_id", "building_id", "organization_id"],
            ["submeters.id", "submeters.apartment_id", "submeters.building_id", "submeters.organization_id"],
            name="fk_submeters_replaces_meter_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint("length(trim(meter_code)) > 0", name="required_meter_code"),
        CheckConstraint("length(trim(unit)) > 0", name="required_unit"),
        CheckConstraint("initial_reading >= 0", name="non_negative_initial_reading"),
        CheckConstraint("rollover_max IS NULL OR rollover_max > 0", name="positive_rollover_max"),
        CheckConstraint(
            "rollover_max IS NULL OR initial_reading <= rollover_max",
            name="initial_reading_within_rollover",
        ),
        CheckConstraint("final_reading IS NULL OR final_reading >= 0", name="non_negative_final_reading"),
        CheckConstraint(
            "final_reading IS NULL OR rollover_max IS NULL OR final_reading <= rollover_max",
            name="final_reading_within_rollover",
        ),
        CheckConstraint(
            "(final_reading IS NULL) = (final_reading_date IS NULL)",
            name="final_reading_pair",
        ),
        CheckConstraint(
            "final_reading_date IS NULL OR final_reading_date >= initial_reading_date",
            name="valid_final_reading_date",
        ),
        CheckConstraint(
            "replaces_meter_id IS NULL OR replaces_meter_id != id",
            name="no_self_replacement",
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
    profile_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    replaces_meter_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    meter_code: Mapped[str] = mapped_column(String(80), nullable=False)
    unit: Mapped[str] = mapped_column(String(32), nullable=False)
    initial_reading: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    initial_reading_date: Mapped[date] = mapped_column(Date, nullable=False)
    rollover_max: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    final_reading: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    final_reading_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    readings: Mapped[list[MeterReadingSnapshot]] = relationship(
        back_populates="meter",
        passive_deletes="all",
        foreign_keys="[MeterReadingSnapshot.meter_id, MeterReadingSnapshot.apartment_id, MeterReadingSnapshot.building_id, MeterReadingSnapshot.organization_id]",
    )


class SubmeterParticipant(Base):
    """Unique apartment participation in a submeter AllocationProfile within the same building."""

    __tablename__ = "submeter_participants"
    __table_args__ = (
        UniqueConstraint(
            "profile_id",
            "apartment_id",
            name="uq_submeter_participants_profile_apartment",
        ),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_submeter_participants_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["profile_id", "building_id", "organization_id"],
            ["allocation_profiles.id", "allocation_profiles.building_id", "allocation_profiles.organization_id"],
            name="fk_submeter_participants_profile_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_submeter_participants_apartment_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["meter_id", "apartment_id", "building_id", "organization_id"],
            ["submeters.id", "submeters.apartment_id", "submeters.building_id", "submeters.organization_id"],
            name="fk_submeter_participants_meter_scope",
            ondelete="RESTRICT",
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
    profile_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    apartment_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    meter_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    profile: Mapped[AllocationProfile] = relationship(
        back_populates="submeter_participants",
        foreign_keys=[profile_id, building_id, organization_id],
    )
    apartment: Mapped[Apartment] = relationship(
        foreign_keys=[apartment_id, building_id, organization_id],
        overlaps="profile,submeter_participants",
    )
    meter: Mapped[Submeter | None] = relationship(
        foreign_keys=[meter_id, apartment_id, building_id, organization_id],
        overlaps="apartment,profile,submeter_participants",
    )


class MeterReadingSnapshot(Base):
    """Immutable snapshot of a physical submeter reading and optional frozen bill allocation."""

    __tablename__ = "meter_reading_snapshots"
    __table_args__ = (
        Index(
            "ux_meter_reading_snapshots_apt_scope",
            "id",
            "apartment_id",
            "building_id",
            "organization_id",
            unique=True,
        ),
        Index(
            "ix_meter_reading_snapshots_org_meter_date",
            "organization_id",
            "meter_id",
            "reading_date",
        ),
        UniqueConstraint(
            "expense_bill_id",
            "meter_id",
            name="uq_meter_reading_snapshots_bill_meter",
        ),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_meter_reading_snapshots_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_meter_reading_snapshots_apartment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["meter_id", "apartment_id", "building_id", "organization_id"],
            ["submeters.id", "submeters.apartment_id", "submeters.building_id", "submeters.organization_id"],
            name="fk_meter_reading_snapshots_meter_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["expense_bill_id", "organization_id"],
            ["expense_bills.id", "expense_bills.organization_id"],
            name="fk_meter_reading_snapshots_bill_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["base_reading_id", "apartment_id", "building_id", "organization_id"],
            [
                "meter_reading_snapshots.id",
                "meter_reading_snapshots.apartment_id",
                "meter_reading_snapshots.building_id",
                "meter_reading_snapshots.organization_id",
            ],
            name="fk_meter_reading_snapshots_base_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "reading_type IN ('initial', 'estimate', 'settlement', 'replacement_final', 'replacement_initial')",
            name="reading_type",
        ),
        CheckConstraint("current_reading >= 0", name="non_negative_current_reading"),
        CheckConstraint(
            "previous_reading IS NULL OR previous_reading >= 0",
            name="non_negative_previous_reading",
        ),
        CheckConstraint("rollover_max IS NULL OR rollover_max > 0", name="positive_rollover_max"),
        CheckConstraint(
            "consumption_delta IS NULL OR consumption_delta >= 0",
            name="non_negative_consumption_delta",
        ),
        CheckConstraint(
            "allocated_share_pct IS NULL OR (allocated_share_pct >= 0 AND allocated_share_pct <= 100)",
            name="allocated_share_pct_range",
        ),
        CheckConstraint(
            "allocated_amount IS NULL OR allocated_amount >= 0",
            name="non_negative_allocated_amount",
        ),
        CheckConstraint(
            "period_start IS NULL OR period_end IS NULL OR period_start <= period_end",
            name="valid_period_dates",
        ),
        CheckConstraint(
            "reading_type NOT IN ('initial', 'replacement_initial') OR expense_bill_id IS NULL",
            name="baseline_without_expense",
        ),
        CheckConstraint(
            "base_reading_id IS NULL OR base_reading_id != id",
            name="no_self_base_reading",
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
    meter_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    expense_bill_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    base_reading_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    reading_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    current_reading: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    reading_type: Mapped[str] = mapped_column(String(24), nullable=False)
    previous_reading: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    previous_reading_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    rollover_max: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    consumption_delta: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    allocated_share_pct: Mapped[Decimal | None] = mapped_column(MoneyDecimal(7, 4), nullable=True)
    allocated_amount: Mapped[Decimal | None] = mapped_column(MoneyDecimal(14, 4), nullable=True)
    unit: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    is_frozen: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)

    meter: Mapped[Submeter] = relationship(
        back_populates="readings",
        foreign_keys=[meter_id, apartment_id, building_id, organization_id],
    )


class Lease(Base):
    """Tenancy or owner-occupancy period for an apartment."""

    __tablename__ = "leases"
    __table_args__ = (
        Index("ux_leases_apartment_scope", "id", "apartment_id", "organization_id", unique=True),
        Index("ux_leases_scope", "id", "organization_id", unique=True),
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
    monthly_rent: Mapped[Decimal] = mapped_column(
        MoneyDecimal(14, 4), nullable=False, default=_ZERO,
        doc="Current contract projection only. Historical amounts come from lease_rent_terms.",
    )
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
    """Payer split within a lease, valid on [valid_from, valid_to) with optional bounds."""

    __tablename__ = "lease_payers"
    __table_args__ = (
        Index("ux_lease_payers_lease_scope", "id", "lease_id", "organization_id", unique=True),
        Index("ux_lease_payers_scope", "id", "organization_id", unique=True),
        Index("ix_lease_payers_org_lease_valid_from", "organization_id", "lease_id", "valid_from"),
        CheckConstraint(
            "valid_to IS NULL OR valid_from IS NULL OR valid_from < valid_to",
            name="valid_interval",
        ),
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
    contact_email: Mapped[str | None] = mapped_column(String(254))
    contact_phone: Mapped[str | None] = mapped_column(String(64))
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

    valid_from: Mapped[date | None] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)

    lease: Mapped[Lease] = relationship(back_populates="payers")


class OilPurchase(Base):
    """Heating-oil fuel delivery invoice and remaining inventory batch."""

    __tablename__ = "oil_purchases"
    __table_args__ = (
        Index("ux_oil_purchases_scope", "id", "organization_id", unique=True),
        Index(
            "ux_oil_purchases_expense_bill",
            "expense_bill_id",
            unique=True,
            sqlite_where=text("expense_bill_id IS NOT NULL"),
            postgresql_where=text("expense_bill_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["expense_bill_id", "organization_id"],
            ["expense_bills.id", "expense_bills.organization_id"],
            name="fk_oil_purchases_expense_bill_scope",
            ondelete="RESTRICT",
        ),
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
    expense_bill_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    building: Mapped[Building] = relationship(back_populates="oil_purchases")
    expense_bill: Mapped[ExpenseBill | None] = relationship(
        foreign_keys=[expense_bill_id, organization_id],
    )
    allocations: Mapped[list[OilPurchaseAllocation]] = relationship(
        back_populates="oil_purchase",
        cascade="all, delete-orphan",
    )


class OilPurchaseAllocation(Base):
    """Historical per-apartment allocation snapshot recorded at the time of an oil purchase."""

    __tablename__ = "oil_purchase_allocations"
    __table_args__ = (
        UniqueConstraint(
            "oil_purchase_id",
            "apartment_id",
            name="uq_oil_purchase_allocations_purchase_apartment",
        ),
        Index(
            "ix_oil_purchase_allocations_org_apt_purchase",
            "organization_id",
            "apartment_id",
            "oil_purchase_id",
        ),
        ForeignKeyConstraint(
            ["oil_purchase_id", "organization_id"],
            ["oil_purchases.id", "oil_purchases.organization_id"],
            name="fk_oil_purchase_allocations_purchase_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "organization_id"],
            ["apartments.id", "apartments.organization_id"],
            name="fk_oil_purchase_allocations_apartment_scope",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "payer_responsibility IN ('tenant', 'owner', 'shared')",
            name="payer_responsibility",
        ),
        CheckConstraint(
            "share_pct >= 0 AND share_pct <= 100",
            name="share_pct_range",
        ),
        CheckConstraint("allocated_liters >= 0", name="non_negative_allocated_liters"),
        CheckConstraint("allocated_amount >= 0", name="non_negative_allocated_amount"),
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
    oil_purchase_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    apartment_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    lease_id: Mapped[int | None] = mapped_column(
        ForeignKey("leases.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    allocation_profile_id: Mapped[int | None] = mapped_column(
        ForeignKey("allocation_profiles.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    expense_bill_id: Mapped[int | None] = mapped_column(
        ForeignKey("expense_bills.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )

    payer_responsibility: Mapped[str] = mapped_column(String(20), nullable=False, default="tenant")
    share_pct: Mapped[Decimal] = mapped_column(MoneyDecimal(7, 4), nullable=False)
    allocated_liters: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    allocated_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    is_closed_unit: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    oil_purchase: Mapped[OilPurchase] = relationship(
        back_populates="allocations",
        foreign_keys=[oil_purchase_id, organization_id],
    )
    apartment: Mapped[Apartment] = relationship(
        foreign_keys=[apartment_id, organization_id],
        overlaps="allocations,oil_purchase",
    )
    lease: Mapped[Lease | None] = relationship()
    allocation_profile: Mapped[AllocationProfile | None] = relationship()


class OilTankBalance(Base):
    """Timestamped oil tank level / valuation snapshot (periodic, move-out, move-in, handover, purchase)."""

    __tablename__ = "oil_tank_balances"
    __table_args__ = (
        Index("ux_oil_tank_balances_scope", "id", "organization_id", unique=True),
        Index(
            "ux_oil_tank_balances_source_purchase_type",
            "source_purchase_id",
            "measurement_type",
            unique=True,
            sqlite_where=text("source_purchase_id IS NOT NULL"),
            postgresql_where=text("source_purchase_id IS NOT NULL"),
        ),
        ForeignKeyConstraint(
            ["source_purchase_id", "organization_id"],
            ["oil_purchases.id", "oil_purchases.organization_id"],
            name="fk_oil_tank_balances_source_purchase_scope",
            ondelete="CASCADE",
        ),
        CheckConstraint("level_cm IS NULL OR level_cm >= 0", name="non_negative_level_cm"),
        CheckConstraint("liters >= 0", name="non_negative_liters"),
        CheckConstraint("unit_price IS NULL OR unit_price >= 0", name="non_negative_unit_price"),
        CheckConstraint("estimated_value >= 0", name="non_negative_estimated_value"),
        CheckConstraint(
            "measurement_type IN ('periodic', 'move_out', 'move_in', 'handover', 'initial', 'purchase_before', 'purchase_after')",
            name="measurement_type",
        ),
        CheckConstraint(
            "(measurement_type IN ('purchase_before', 'purchase_after')) = (source_purchase_id IS NOT NULL)",
            name="source_purchase_measurement_type",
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
    source_purchase_id: Mapped[int | None] = mapped_column(
        Integer,
        index=True,
        nullable=True,
    )

    building: Mapped[Building] = relationship(back_populates="oil_tank_balances")
    apartment: Mapped[Apartment | None] = relationship()
    lease: Mapped[Lease | None] = relationship()
    reference_purchase: Mapped[OilPurchase | None] = relationship(
        foreign_keys=[reference_purchase_id],
    )
    source_purchase: Mapped[OilPurchase | None] = relationship(
        foreign_keys=[source_purchase_id, organization_id],
    )


class OilTankSettlement(Base):
    """Financial move-in or move-out oil tank settlement decoupled from physical measurement."""

    __tablename__ = "oil_tank_settlements"
    __table_args__ = (
        Index("ux_oil_tank_settlements_scope", "id", "organization_id", unique=True),
        Index("ix_oil_tank_settlements_org_lease_type", "organization_id", "lease_id", "settlement_type"),
        Index("ix_oil_tank_settlements_org_building_date", "organization_id", "building_id", "settlement_date"),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_oil_tank_settlements_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "organization_id"],
            ["apartments.id", "apartments.organization_id"],
            name="fk_oil_tank_settlements_apartment_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_oil_tank_settlements_lease_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["oil_tank_balance_id", "organization_id"],
            ["oil_tank_balances.id", "oil_tank_balances.organization_id"],
            name="fk_oil_tank_settlements_balance_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["expense_bill_id", "organization_id"],
            ["expense_bills.id", "expense_bills.organization_id"],
            name="fk_oil_tank_settlements_bill_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "settlement_type IN ('move_in', 'move_out')",
            name="settlement_type",
        ),
        CheckConstraint(
            "valuation_method IN ('fifo_layers', 'fifo', 'weighted_average', 'manual')",
            name="valuation_method",
        ),
        CheckConstraint(
            "status IN ('confirmed', 'settled', 'void')",
            name="status",
        ),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        CheckConstraint("remaining_liters >= 0", name="non_negative_remaining_liters"),
        CheckConstraint("effective_unit_price >= 0", name="non_negative_effective_unit_price"),
        CheckConstraint("tank_total_value >= 0", name="non_negative_tank_total_value"),
        CheckConstraint("share_pct >= 0 AND share_pct <= 100", name="share_pct_range"),
        CheckConstraint("gross_amount >= 0", name="non_negative_gross_amount"),
        CheckConstraint("offset_amount >= 0", name="non_negative_offset_amount"),
        CheckConstraint("net_amount >= 0", name="non_negative_net_amount"),
        CheckConstraint(
            "(settlement_type = 'move_in' AND offset_amount = 0) OR "
            "(settlement_type = 'move_out' AND offset_amount <= gross_amount)",
            name="offset_bounds",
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
    lease_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    oil_tank_balance_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    expense_bill_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    settlement_type: Mapped[str] = mapped_column(String(20), nullable=False)
    settlement_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    valuation_method: Mapped[str] = mapped_column(String(32), nullable=False, default="fifo_layers")
    remaining_liters: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    effective_unit_price: Mapped[Decimal] = mapped_column(MoneyDecimal(8, 4), nullable=False, default=_ZERO)
    tank_total_value: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    share_pct: Mapped[Decimal] = mapped_column(MoneyDecimal(7, 4), nullable=False)
    gross_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    offset_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    net_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="confirmed")
    manual_override: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    valuation_snapshot: Mapped[dict[str, Any]] = mapped_column(
        "valuation_snapshot_json",
        JSON,
        nullable=False,
        default=dict,
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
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

    payers: Mapped[list[OilTankSettlementPayer]] = relationship(
        back_populates="settlement",
        cascade="all, delete-orphan",
    )


class OilTankSettlementPayer(Base):
    """Per-payer split and BUILDING_SILO debt offset breakdown for an oil tank settlement."""

    __tablename__ = "oil_tank_settlement_payers"
    __table_args__ = (
        UniqueConstraint(
            "settlement_id",
            "lease_payer_id",
            name="uq_oil_tank_settlement_payers_settlement_payer",
        ),
        ForeignKeyConstraint(
            ["settlement_id", "organization_id"],
            ["oil_tank_settlements.id", "oil_tank_settlements.organization_id"],
            name="fk_oil_tank_settlement_payers_settlement_scope",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["lease_payer_id", "organization_id"],
            ["lease_payers.id", "lease_payers.organization_id"],
            name="fk_oil_tank_settlement_payers_payer_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint("length(trim(payer_name)) > 0", name="required_payer_name"),
        CheckConstraint("split_pct >= 0 AND split_pct <= 100", name="split_pct_range"),
        CheckConstraint("gross_amount >= 0", name="non_negative_gross_amount"),
        CheckConstraint("offset_amount >= 0", name="non_negative_offset_amount"),
        CheckConstraint("net_amount >= 0", name="non_negative_net_amount"),
        CheckConstraint("offset_amount <= gross_amount", name="offset_within_gross"),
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
    settlement_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    lease_payer_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)

    payer_name: Mapped[str] = mapped_column(String(200), nullable=False)
    split_pct: Mapped[Decimal] = mapped_column(MoneyDecimal(7, 4), nullable=False, default=_HUNDRED)
    gross_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    offset_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    net_amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False, default=_ZERO)
    offset_details: Mapped[list[dict[str, Any]]] = mapped_column(
        "offset_details_json",
        JSON,
        nullable=False,
        default=list,
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )

    settlement: Mapped[OilTankSettlement] = relationship(
        back_populates="payers",
        foreign_keys=[settlement_id, organization_id],
    )
    lease_payer: Mapped[LeasePayer] = relationship(
        foreign_keys=[lease_payer_id, organization_id],
        overlaps="payers,settlement",
    )


class ReserveFundEntry(Base):
    """Building reserve-fund ledger movement (contributions, withdrawals, replenishments, offset recoveries)."""

    __tablename__ = "reserve_fund_entries"
    __table_args__ = (
        Index("ix_reserve_fund_entries_org_building_date", "organization_id", "building_id", "entry_date"),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_reserve_fund_entries_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["oil_tank_settlement_id", "organization_id"],
            ["oil_tank_settlements.id", "oil_tank_settlements.organization_id"],
            name="fk_reserve_fund_entries_settlement_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["payment_id", "organization_id"],
            ["payments.id", "payments.organization_id"],
            name="fk_reserve_fund_entries_payment_scope",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "entry_type IN ('contribution', 'withdrawal', 'replenishment', 'offset_recovery')",
            name="entry_type",
        ),
        CheckConstraint(
            "party_type IN ('building', 'owner', 'tenant')",
            name="party_type",
        ),
        CheckConstraint(
            "source_type IN ('manual', 'oil_move_in', 'oil_move_out', 'oil_move_out_offset', 'common_charges')",
            name="source_type",
        ),
        CheckConstraint(
            "length(trim(currency)) = 3 AND currency = upper(currency)",
            name="currency",
        ),
        CheckConstraint("amount > 0", name="positive_amount"),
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
    lease_payer_id: Mapped[int | None] = mapped_column(
        ForeignKey("lease_payers.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    oil_tank_settlement_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    payment_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)

    entry_date: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    entry_type: Mapped[str] = mapped_column(String(24), nullable=False)
    party_type: Mapped[str] = mapped_column(String(20), nullable=False, default="building")
    source_type: Mapped[str] = mapped_column(String(32), nullable=False, default="manual")
    currency: Mapped[str] = mapped_column(String(3), nullable=False, default="EUR")
    amount: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4), nullable=False)
    manual_override: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default=false(),
    )
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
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


class ApartmentOccupancyPeriod(Base):
    """Building-silo apartment occupancy period (open/closed status and occupant contacts, decoupled from leases)."""

    __tablename__ = "apartment_occupancy_periods"
    __table_args__ = (
        Index(
            "ix_apartment_occupancy_periods_org_apt_dates",
            "organization_id",
            "apartment_id",
            "valid_from",
            "valid_to",
        ),
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_apartment_occupancy_periods_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_apartment_occupancy_periods_apartment_scope",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "status IN ('occupied', 'vacant', 'owner_occupied')",
            name="status",
        ),
        CheckConstraint(
            "valid_to IS NULL OR valid_to >= valid_from",
            name="valid_occupancy_dates",
        ),
        CheckConstraint(
            "preferred_delivery IN ('email', 'print', 'messaging')",
            name="preferred_delivery",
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
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="occupied",
        server_default="occupied",
    )
    valid_from: Mapped[date] = mapped_column(Date, index=True, nullable=False)
    valid_to: Mapped[date | None] = mapped_column(Date, index=True, nullable=True)
    occupant_display_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    contact_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(40), nullable=True)
    postal_address: Mapped[str | None] = mapped_column(String(255), nullable=True)
    preferred_delivery: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default="print",
        server_default="print",
    )
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )


class UnitJoinCode(Base):
    """Expiring single-use hashed join code issued by a building admin to link a unit owner."""

    __tablename__ = "unit_join_codes"
    __table_args__ = (
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_unit_join_codes_building_scope",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["apartment_id", "building_id", "organization_id"],
            ["apartments.id", "apartments.building_id", "apartments.organization_id"],
            name="fk_unit_join_codes_apartment_scope",
            ondelete="CASCADE",
        ),
        CheckConstraint("target_role IN ('unit_owner')", name="target_role"),
        CheckConstraint("length(trim(code_hash)) = 64", name="code_hash_length"),
        CheckConstraint(
            "NOT (used_at IS NOT NULL AND revoked_at IS NOT NULL)",
            name="used_or_revoked",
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
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    organization_id: Mapped[int] = mapped_column(
        ForeignKey("iam_organizations.id", ondelete="RESTRICT"),
        index=True,
        nullable=False,
    )
    building_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    apartment_id: Mapped[int] = mapped_column(Integer, index=True, nullable=False)
    target_role: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        default="unit_owner",
        server_default="unit_owner",
    )
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime(), index=True, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    used_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)


class BuildingLinkRequest(Base):
    """Owner request to link to an existing building discovered via opt-in address discovery."""

    __tablename__ = "building_link_requests"
    __table_args__ = (
        ForeignKeyConstraint(
            ["building_id", "organization_id"],
            ["buildings.id", "buildings.organization_id"],
            name="fk_building_link_requests_building_scope",
            ondelete="CASCADE",
        ),
        CheckConstraint("length(trim(apartment_label)) > 0", name="required_apartment_label"),
        CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'cancelled')",
            name="status",
        ),
        CheckConstraint(
            "(status = 'pending' AND decided_at IS NULL) OR "
            "(status IN ('approved', 'rejected') AND decided_at IS NOT NULL) OR "
            "(status = 'cancelled')",
            name="decision_timestamp_consistency",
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
    apartment_label: Mapped[str] = mapped_column(String(120), nullable=False)
    requester_user_id: Mapped[int] = mapped_column(
        ForeignKey("iam_users.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(20),
        index=True,
        nullable=False,
        default="pending",
        server_default="pending",
    )
    decided_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("iam_users.id", ondelete="SET NULL"),
        index=True,
        nullable=True,
    )
    decided_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime(), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime(),
        nullable=False,
        default=utcnow,
        onupdate=utcnow,
    )


class LeaseChargeRule(Base):
    __tablename__ = "lease_charge_rules"
    __table_args__ = (
        ForeignKeyConstraint(
            ["lease_id", "organization_id"],
            ["leases.id", "leases.organization_id"],
            name="fk_lease_charge_rules_lease_scope", ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["remainder_payer_id", "lease_id", "organization_id"],
            ["lease_payers.id", "lease_payers.lease_id", "lease_payers.organization_id"],
            name="fk_lease_charge_rules_remainder_scope", ondelete="RESTRICT",
        ),
        UniqueConstraint("id", "lease_id", "organization_id", name="uq_lease_charge_rules_scope"),
        UniqueConstraint("organization_id", "lease_id", "category_key", "valid_from", name="uq_lease_charge_rules_start"),
        CheckConstraint("category_key IN ('rent', 'common_charges', 'general', 'elevator', 'heating')", name="category"),
        CheckConstraint("split_type IN ('percentage', 'fixed_amount')", name="split_type"),
        CheckConstraint("remainder_payer_id IS NULL OR split_type = 'fixed_amount'", name="remainder"),
        CheckConstraint("valid_to IS NULL OR valid_from < valid_to", name="interval"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(Integer)
    lease_id: Mapped[int] = mapped_column(Integer)
    category_key: Mapped[str] = mapped_column(String(32))
    split_type: Mapped[str] = mapped_column(String(20))
    valid_from: Mapped[date] = mapped_column(Date)
    valid_to: Mapped[date | None] = mapped_column(Date)
    remainder_payer_id: Mapped[int | None] = mapped_column(Integer)


class LeaseChargeRuleMember(Base):
    __tablename__ = "lease_charge_rule_members"
    __table_args__ = (
        ForeignKeyConstraint(
            ["rule_id", "lease_id", "organization_id"],
            ["lease_charge_rules.id", "lease_charge_rules.lease_id", "lease_charge_rules.organization_id"],
            name="fk_lease_charge_rule_members_rule_scope", ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["lease_payer_id", "lease_id", "organization_id"],
            ["lease_payers.id", "lease_payers.lease_id", "lease_payers.organization_id"],
            name="fk_lease_charge_rule_members_payer_scope", ondelete="RESTRICT",
        ),
        UniqueConstraint("rule_id", "lease_payer_id", "lease_id", "organization_id", name="uq_lease_charge_rule_members_scope"),
        CheckConstraint("split_value >= 0", name="value"),
    )

    rule_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lease_payer_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[int] = mapped_column(Integer)
    lease_id: Mapped[int] = mapped_column(Integer)
    split_value: Mapped[Decimal] = mapped_column(MoneyDecimal(14, 4))
