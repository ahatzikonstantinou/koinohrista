"""Pure ORM <-> domain record mapping helpers for ``SQLAlchemyBuildingRepository``."""

from __future__ import annotations

import copy
from typing import Any

from app.db.models.building import (
    AllocationProfile,
    AllocationProfileShare,
    Apartment,
    Building,
    BuildingTask,
    Lease,
    LeasePayer,
    OilPurchase,
    OilTankBalance,
    UnitOwner,
)
from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    BuildingTaskRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    UnitOwnerRecord,
)

from app.repositories.base import extract_fields

BUILDING_FIELDS = (
    "name",
    "city",
    "address",
    "country_code",
    "base_currency",
    "billing_model",
    "rent_period_type",
    "includes_utilities",
    "initial_reserve_fund",
    "oil_tank_length_cm",
    "oil_tank_width_cm",
    "oil_tank_height_cm",
    "oil_cm_to_liters",
    "beneficiary_name",
    "iban_encrypted",
    "iban_hmac",
    "is_active",
)

APARTMENT_FIELDS = (
    "building_id",
    "name",
    "floor",
    "sqm",
    "unit_mode",
    "occupant_count",
    "str_night_cap",
    "str_license_number",
    "ical_import_url",
    "is_active",
)

UNIT_OWNER_FIELDS = (
    "apartment_id",
    "user_id",
    "owner_name",
    "ownership_share_pct",
    "ownership_type",
    "valid_from",
    "valid_to",
    "acquisition_reason",
    "deed_reference",
    "preferred_currency",
    "payout_iban_encrypted",
    "payout_iban_hmac",
    "is_active",
)

ALLOCATION_PROFILE_FIELDS = (
    "building_id",
    "name",
    "code",
    "allocation_method",
    "closed_unit_owner_pct",
    "is_default",
)

LEASE_FIELDS = (
    "apartment_id",
    "tenant_name",
    "start_date",
    "end_date",
    "monthly_rent",
    "currency",
    "opening_balance",
    "deposit_amount",
    "salutation_gender",
    "extra_doorbell_name",
    "is_owner_occupied",
    "is_active",
    "notes",
)

LEASE_PAYER_FIELDS = (
    "lease_id",
    "user_id",
    "payer_name",
    "payer_role",
    "charge_category",
    "split_type",
    "split_value",
    "grace_days",
    "preferred_currency",
    "is_active",
)

OIL_TANK_BALANCE_FIELDS = (
    "building_id",
    "measured_at",
    "level_cm",
    "liters",
    "unit_price",
    "estimated_value",
    "measurement_type",
    "apartment_id",
    "lease_id",
    "reference_purchase_id",
    "notes",
)

OIL_PURCHASE_FIELDS = (
    "building_id",
    "purchase_date",
    "liters",
    "price_per_liter",
    "total_cost",
    "supplier_name",
    "invoice_number",
    "billing_year",
    "billing_month",
    "remaining_liters",
    "provider_paid_date",
    "receipt_document_path",
    "notes",
)


def copy_json_dict(value: dict[str, Any] | None) -> dict[str, Any]:
    """Return a deep copy of a JSON mapping to isolate immutable domain records from ORM state."""
    return copy.deepcopy(dict(value or {}))


def to_building_record(orm: Building) -> BuildingRecord:
    return BuildingRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        module_overrides=copy_json_dict(orm.module_overrides),
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, BUILDING_FIELDS),
    )


def to_apartment_record(orm: Apartment) -> ApartmentRecord:
    return ApartmentRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        property_identifiers=copy_json_dict(orm.property_identifiers),
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, APARTMENT_FIELDS),
    )


def to_unit_owner_record(orm: UnitOwner) -> UnitOwnerRecord:
    return UnitOwnerRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, UNIT_OWNER_FIELDS),
    )


def to_share_record(orm: AllocationProfileShare) -> AllocationProfileShareRecord:
    return AllocationProfileShareRecord(
        id=orm.id,
        profile_id=orm.profile_id,
        apartment_id=orm.apartment_id,
        share_value=orm.share_value,
        previous_reading=orm.previous_reading,
        current_reading=orm.current_reading,
        rollover_max=orm.rollover_max,
    )


def to_allocation_profile_record(orm: AllocationProfile) -> AllocationProfileRecord:
    shares = tuple(
        to_share_record(share)
        for share in sorted(orm.shares, key=lambda item: (item.apartment_id, item.id or 0))
    )
    return AllocationProfileRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        shares=shares,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, ALLOCATION_PROFILE_FIELDS),
    )


def to_lease_record(orm: Lease) -> LeaseRecord:
    return LeaseRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, LEASE_FIELDS),
    )


def to_lease_payer_record(orm: LeasePayer) -> LeasePayerRecord:
    return LeasePayerRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, LEASE_PAYER_FIELDS),
    )


def to_oil_tank_balance_record(orm: OilTankBalance) -> OilTankBalanceRecord:
    return OilTankBalanceRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        **extract_fields(orm, OIL_TANK_BALANCE_FIELDS),
    )


BUILDING_TASK_FIELDS = (
    "building_id",
    "created_by_user_id",
    "title",
    "description",
    "category",
    "priority",
    "status",
    "due_date",
    "completed_at",
    "assignee_name",
    "estimated_cost",
    "notes",
)


def to_oil_purchase_record(orm: OilPurchase) -> OilPurchaseRecord:
    return OilPurchaseRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, OIL_PURCHASE_FIELDS),
    )


def to_building_task_record(orm: BuildingTask) -> BuildingTaskRecord:
    return BuildingTaskRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, BUILDING_TASK_FIELDS),
    )
