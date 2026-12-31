"""Pure ORM <-> domain record mapping helpers for ``SQLAlchemyBuildingRepository``."""

from __future__ import annotations

import copy
from collections.abc import Sequence
from typing import Any

from app.db.models.building import (
    AllocationProfile,
    AllocationProfileShare,
    Apartment,
    ApartmentOccupancyPeriod,
    Building,
    BuildingLinkRequest,
    BuildingTask,
    Lease,
    LeasePayer,
    MeterReadingSnapshot,
    OilPurchase,
    OilPurchaseAllocation,
    OilTankBalance,
    OilTankSettlement,
    OilTankSettlementPayer,
    ReserveFundEntry,
    Submeter,
    SubmeterParticipant,
    UnitJoinCode,
    UnitOwner,
)
from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingLinkRequestRecord,
    BuildingRecord,
    BuildingTaskRecord,
    LeasePayerRecord,
    LeaseRecord,
    MeterReadingSnapshotRecord,
    OilPurchaseAllocationRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    OilTankSettlementPayerRecord,
    OilTankSettlementRecord,
    ReserveFundEntryRecord,
    SubmeterParticipantRecord,
    SubmeterRecord,
    UnitJoinCodeRecord,
    UnitOwnerRecord,
)

from app.repositories.base import extract_fields

BUILDING_FIELDS = (
    "name",
    "city",
    "address",
    "country_code",
    "subdivision",
    "locality",
    "time_zone",
    "jurisdiction_source",
    "jurisdiction_effective_from",
    "policy_version",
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
    "post_issue_correction_mode",
    "normalized_address_key",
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
    "contact_email",
    "contact_phone",
    "postal_address",
    "preferred_delivery",
    "is_active",
)

ALLOCATION_PROFILE_FIELDS = (
    "building_id",
    "name",
    "code",
    "allocation_method",
    "default_collection_mode",
    "closed_unit_owner_pct",
    "is_default",
)

SUBMETER_FIELDS = (
    "building_id",
    "apartment_id",
    "profile_id",
    "replaces_meter_id",
    "meter_code",
    "unit",
    "initial_reading",
    "initial_reading_date",
    "rollover_max",
    "final_reading",
    "final_reading_date",
    "is_active",
    "notes",
)

METER_READING_SNAPSHOT_FIELDS = (
    "building_id",
    "apartment_id",
    "meter_id",
    "expense_bill_id",
    "base_reading_id",
    "reading_date",
    "current_reading",
    "reading_type",
    "previous_reading",
    "previous_reading_date",
    "rollover_max",
    "consumption_delta",
    "allocated_share_pct",
    "allocated_amount",
    "unit",
    "period_start",
    "period_end",
    "is_frozen",
    "notes",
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
    "contact_email",
    "contact_phone",
    "lease_id",
    "user_id",
    "payer_name",
    "payer_role",
    "charge_category",
    "split_type",
    "split_value",
    "grace_days",
    "preferred_currency",
    "valid_from",
    "valid_to",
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
    "source_purchase_id",
    "notes",
)

OIL_PURCHASE_FIELDS = (
    "building_id",
    "expense_bill_id",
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

OIL_PURCHASE_ALLOCATION_FIELDS = (
    "oil_purchase_id",
    "apartment_id",
    "lease_id",
    "allocation_profile_id",
    "expense_bill_id",
    "payer_responsibility",
    "share_pct",
    "allocated_liters",
    "allocated_amount",
    "is_closed_unit",
    "notes",
)

OIL_TANK_SETTLEMENT_FIELDS = (
    "building_id",
    "apartment_id",
    "lease_id",
    "oil_tank_balance_id",
    "expense_bill_id",
    "settlement_type",
    "settlement_date",
    "currency",
    "valuation_method",
    "remaining_liters",
    "effective_unit_price",
    "tank_total_value",
    "share_pct",
    "gross_amount",
    "offset_amount",
    "net_amount",
    "status",
    "manual_override",
    "notes",
    "created_by_user_id",
)

OIL_TANK_SETTLEMENT_PAYER_FIELDS = (
    "settlement_id",
    "lease_payer_id",
    "payer_name",
    "split_pct",
    "gross_amount",
    "offset_amount",
    "net_amount",
)

RESERVE_FUND_ENTRY_FIELDS = (
    "building_id",
    "apartment_id",
    "lease_id",
    "lease_payer_id",
    "oil_tank_settlement_id",
    "payment_id",
    "entry_date",
    "entry_type",
    "party_type",
    "source_type",
    "currency",
    "amount",
    "manual_override",
    "description",
    "notes",
    "created_by_user_id",
)


def copy_json_dict(value: dict[str, Any] | None) -> dict[str, Any]:
    """Return a deep copy of a JSON mapping to isolate immutable domain records from ORM state."""
    return copy.deepcopy(dict(value or {}))


def copy_json_list(value: Sequence[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return a deep copy of a JSON list to isolate immutable domain records from ORM state."""
    return copy.deepcopy(list(value or []))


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
    )


def to_submeter_participant_record(orm: SubmeterParticipant) -> SubmeterParticipantRecord:
    return SubmeterParticipantRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        profile_id=orm.profile_id,
        apartment_id=orm.apartment_id,
        meter_id=orm.meter_id,
        is_active=orm.is_active,
    )


def to_submeter_record(orm: Submeter) -> SubmeterRecord:
    return SubmeterRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, SUBMETER_FIELDS),
    )


def to_meter_reading_snapshot_record(
    orm: MeterReadingSnapshot,
) -> MeterReadingSnapshotRecord:
    return MeterReadingSnapshotRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        **extract_fields(orm, METER_READING_SNAPSHOT_FIELDS),
    )


def to_allocation_profile_record(orm: AllocationProfile) -> AllocationProfileRecord:
    shares = tuple(
        to_share_record(share)
        for share in sorted(orm.shares, key=lambda item: (item.apartment_id, item.id or 0))
    )
    participants = tuple(
        to_submeter_participant_record(participant)
        for participant in sorted(
            orm.submeter_participants,
            key=lambda item: (item.apartment_id, item.id or 0),
        )
    )
    return AllocationProfileRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        shares=shares,
        participants=participants,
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


def to_oil_purchase_allocation_record(orm: OilPurchaseAllocation) -> OilPurchaseAllocationRecord:
    return OilPurchaseAllocationRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, OIL_PURCHASE_ALLOCATION_FIELDS),
    )


def to_oil_tank_settlement_payer_record(
    orm: OilTankSettlementPayer,
) -> OilTankSettlementPayerRecord:
    return OilTankSettlementPayerRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        offset_details=copy_json_list(orm.offset_details),
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, OIL_TANK_SETTLEMENT_PAYER_FIELDS),
    )


def to_oil_tank_settlement_record(orm: OilTankSettlement) -> OilTankSettlementRecord:
    payers = tuple(
        to_oil_tank_settlement_payer_record(payer)
        for payer in sorted(orm.payers, key=lambda item: (item.lease_payer_id, item.id or 0))
    )
    return OilTankSettlementRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        valuation_snapshot=copy_json_dict(orm.valuation_snapshot),
        payers=payers,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, OIL_TANK_SETTLEMENT_FIELDS),
    )


def to_reserve_fund_entry_record(orm: ReserveFundEntry) -> ReserveFundEntryRecord:
    return ReserveFundEntryRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, RESERVE_FUND_ENTRY_FIELDS),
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


APARTMENT_OCCUPANCY_PERIOD_FIELDS = (
    "building_id",
    "apartment_id",
    "status",
    "valid_from",
    "valid_to",
    "occupant_display_name",
    "contact_email",
    "contact_phone",
    "postal_address",
    "preferred_delivery",
    "notes",
)

UNIT_JOIN_CODE_FIELDS = (
    "building_id",
    "apartment_id",
    "code_hash",
    "target_role",
    "expires_at",
    "used_at",
    "used_by_user_id",
    "revoked_at",
    "created_by_user_id",
)

BUILDING_LINK_REQUEST_FIELDS = (
    "building_id",
    "apartment_label",
    "requester_user_id",
    "status",
    "decided_by_user_id",
    "decided_at",
    "notes",
)


def to_occupancy_period_record(orm: ApartmentOccupancyPeriod) -> ApartmentOccupancyPeriodRecord:
    return ApartmentOccupancyPeriodRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, APARTMENT_OCCUPANCY_PERIOD_FIELDS),
    )


def to_unit_join_code_record(orm: UnitJoinCode) -> UnitJoinCodeRecord:
    return UnitJoinCodeRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        **extract_fields(orm, UNIT_JOIN_CODE_FIELDS),
    )


def to_building_link_request_record(orm: BuildingLinkRequest) -> BuildingLinkRequestRecord:
    return BuildingLinkRequestRecord(
        id=orm.id,
        public_uuid=orm.public_uuid,
        organization_id=orm.organization_id,
        created_at=orm.created_at,
        updated_at=orm.updated_at,
        **extract_fields(orm, BUILDING_LINK_REQUEST_FIELDS),
    )
