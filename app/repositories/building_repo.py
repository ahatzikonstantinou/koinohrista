"""SQLAlchemy 2.0 repository adapter implementing ``BuildingRepositoryPort``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

from sqlalchemy import delete, func, or_, select, union_all, update
from sqlalchemy.orm import Session, selectinload

from app.db.models.building import (
    AllocationProfile,
    AllocationProfileShare,
    Apartment,
    Building,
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
from app.repositories._building_mappers import (
    ALLOCATION_PROFILE_FIELDS,
    APARTMENT_FIELDS,
    BUILDING_FIELDS,
    BUILDING_TASK_FIELDS,
    LEASE_FIELDS,
    LEASE_PAYER_FIELDS,
    METER_READING_SNAPSHOT_FIELDS,
    OIL_PURCHASE_ALLOCATION_FIELDS,
    OIL_PURCHASE_FIELDS,
    OIL_TANK_BALANCE_FIELDS,
    OIL_TANK_SETTLEMENT_FIELDS,
    RESERVE_FUND_ENTRY_FIELDS,
    SUBMETER_FIELDS,
    UNIT_OWNER_FIELDS,
    copy_json_dict,
    copy_json_list,
    to_allocation_profile_record,
    to_apartment_record,
    to_building_record,
    to_building_task_record,
    to_lease_payer_record,
    to_lease_record,
    to_meter_reading_snapshot_record,
    to_oil_purchase_allocation_record,
    to_oil_purchase_record,
    to_oil_tank_balance_record,
    to_oil_tank_settlement_record,
    to_reserve_fund_entry_record,
    to_submeter_record,
    to_unit_owner_record,
)

from app.repositories._building_occupancy_linking import (
    consume_unit_join_code_impl,
    create_building_link_request_impl,
    create_occupancy_period_impl,
    create_unit_join_code_impl,
    delete_occupancy_period_impl,
    find_discoverable_buildings_by_address_key_impl,
    get_building_link_request_by_uuid_impl,
    get_occupancy_period_by_uuid_impl,
    get_unit_join_code_by_hash_impl,
    get_unit_join_code_by_uuid_impl,
    list_building_link_requests_by_requester_impl,
    list_building_link_requests_impl,
    list_occupancy_periods_for_apartment_impl,
    list_occupancy_periods_for_building_impl,
    list_unit_join_codes_for_apartment_impl,
    revoke_unit_join_code_impl,
    update_building_link_request_impl,
    update_occupancy_period_impl,
)
from app.repositories.base import BaseRepository, apply_fields


def _assign_apartment_json(orm: Apartment, record: ApartmentRecord) -> None:
    orm.property_identifiers = copy_json_dict(record.property_identifiers)


def _build_settlement_payer_orm(
    payer: OilTankSettlementPayerRecord,
    *,
    organization_id: int,
) -> OilTankSettlementPayer:
    if payer.organization_id != organization_id:
        raise ValueError("Settlement payer organization does not match settlement scope.")
    return OilTankSettlementPayer(
        public_uuid=payer.public_uuid,
        organization_id=organization_id,
        lease_payer_id=payer.lease_payer_id,
        payer_name=payer.payer_name,
        split_pct=payer.split_pct,
        gross_amount=payer.gross_amount,
        offset_amount=payer.offset_amount,
        net_amount=payer.net_amount,
        offset_details=copy_json_list(payer.offset_details),
    )


def _build_oil_purchase_allocation_orm(
    allocation: OilPurchaseAllocationRecord,
    *,
    organization_id: int,
    oil_purchase_id: int,
) -> OilPurchaseAllocation:
    if allocation.organization_id != organization_id:
        raise ValueError("Oil purchase allocation organization does not match purchase scope.")
    return OilPurchaseAllocation(
        public_uuid=allocation.public_uuid,
        organization_id=organization_id,
        oil_purchase_id=oil_purchase_id,
        apartment_id=allocation.apartment_id,
        lease_id=allocation.lease_id,
        allocation_profile_id=allocation.allocation_profile_id,
        expense_bill_id=allocation.expense_bill_id,
        payer_responsibility=allocation.payer_responsibility,
        share_pct=allocation.share_pct,
        allocated_liters=allocation.allocated_liters,
        allocated_amount=allocation.allocated_amount,
        is_closed_unit=allocation.is_closed_unit,
        notes=allocation.notes,
    )


class SQLAlchemyBuildingRepository(BaseRepository[Building]):
    """SQLAlchemy 2.0 adapter satisfying ``BuildingRepositoryPort`` with immutable domain outputs."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, Building)

    def _lock_scoped_row(
        self,
        model: type[Building | OilPurchase | OilTankSettlement],
        *,
        organization_id: int,
        entity_id: int,
    ) -> bool:
        self.session.flush()
        stmt = (
            update(model)
            .where(model.organization_id == organization_id, model.id == entity_id)
            .values(updated_at=model.updated_at)
            .execution_options(synchronize_session=False)
        )
        return self.session.execute(stmt).rowcount == 1

    # --- Buildings ---

    def create_building(self, record: BuildingRecord) -> BuildingRecord:
        return self._create_entity(
            Building,
            record,
            BUILDING_FIELDS,
            to_building_record,
            extra_kwargs={"module_overrides": copy_json_dict(record.module_overrides)},
        )

    def get_building_by_id(
        self, building_id: int, *, organization_id: int | None = None
    ) -> BuildingRecord | None:
        return self._get_record(
            Building, to_building_record, entity_id=building_id, organization_id=organization_id
        )

    def get_building_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> BuildingRecord | None:
        return self._get_record(
            Building, to_building_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_buildings(
        self, *, organization_id: int | None = None, active_only: bool = True
    ) -> list[BuildingRecord]:
        criteria = (Building.is_active.is_(True),) if active_only else ()
        return self._list_records(
            Building, to_building_record, *criteria, organization_id=organization_id
        )

    def count_buildings(
        self,
        organization_id: int,
        *,
        active_only: bool = False,
    ) -> int:
        stmt = select(func.count()).select_from(Building).where(
            Building.organization_id == organization_id
        )
        if active_only:
            stmt = stmt.where(Building.is_active.is_(True))
        return int(self.session.scalar(stmt) or 0)

    def update_building(
        self, record: BuildingRecord, *, organization_id: int | None = None,
        expected_updated_at: datetime | None = None,
    ) -> BuildingRecord | None:
        if expected_updated_at is not None:
            org_id = record.organization_id if organization_id is None else organization_id
            target = (Building.public_uuid == record.public_uuid, Building.organization_id == org_id)
            statement = update(Building).where(
                *target, Building.is_active.is_(True), Building.updated_at == expected_updated_at,
            ).values(
                **{field: getattr(record, field) for field in BUILDING_FIELDS},
                module_overrides=copy_json_dict(record.module_overrides),
            )
            if self.session.execute(statement.execution_options(synchronize_session=False)).rowcount != 1:
                return None
            updated = self.session.scalars(
                select(Building).where(*target).execution_options(populate_existing=True)
            ).one()
            return to_building_record(updated)
        return self._update_entity(
            Building,
            record,
            BUILDING_FIELDS,
            to_building_record,
            organization_id=organization_id,
            extra_assign=lambda orm, rec: setattr(
                orm, "module_overrides", copy_json_dict(rec.module_overrides)
            ),
        )

    def delete_building(self, public_uuid: str, *, organization_id: int | None = None) -> bool:
        return self._delete_by_uuid(Building, public_uuid, organization_id=organization_id)

    # --- Apartments ---

    def create_apartment(self, record: ApartmentRecord) -> ApartmentRecord:
        return self._create_entity(
            Apartment,
            record,
            APARTMENT_FIELDS,
            to_apartment_record,
            extra_kwargs={
                "property_identifiers": copy_json_dict(record.property_identifiers),
            },
        )

    def get_apartment_by_id(
        self, apartment_id: int, *, organization_id: int | None = None
    ) -> ApartmentRecord | None:
        return self._get_record(
            Apartment, to_apartment_record, entity_id=apartment_id, organization_id=organization_id
        )

    def get_apartment_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> ApartmentRecord | None:
        return self._get_record(
            Apartment, to_apartment_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_apartments_for_building(
        self, building_id: int, *, organization_id: int | None = None, active_only: bool = True
    ) -> list[ApartmentRecord]:
        criteria: list[Any] = [Apartment.building_id == building_id]
        if active_only:
            criteria.append(Apartment.is_active.is_(True))
        return self._list_records(
            Apartment, to_apartment_record, *criteria, organization_id=organization_id
        )

    def update_apartment(
        self, record: ApartmentRecord, *, organization_id: int | None = None
    ) -> ApartmentRecord | None:
        return self._update_entity(
            Apartment,
            record,
            APARTMENT_FIELDS,
            to_apartment_record,
            organization_id=organization_id,
            extra_assign=_assign_apartment_json,
        )

    def delete_apartment(self, public_uuid: str, *, organization_id: int | None = None) -> bool:
        return self._delete_by_uuid(Apartment, public_uuid, organization_id=organization_id)

    # --- Unit Owners ---

    def create_unit_owner(self, record: UnitOwnerRecord) -> UnitOwnerRecord:
        return self._create_entity(UnitOwner, record, UNIT_OWNER_FIELDS, to_unit_owner_record)

    def get_unit_owner_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> UnitOwnerRecord | None:
        return self._get_record(
            UnitOwner, to_unit_owner_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_unit_owners_for_apartment(
        self,
        apartment_id: int,
        *,
        organization_id: int | None = None,
        active_only: bool = True,
        on_date: date | None = None,
    ) -> list[UnitOwnerRecord]:
        criteria: list[Any] = [UnitOwner.apartment_id == apartment_id]
        if active_only:
            criteria.append(UnitOwner.is_active.is_(True))
        if on_date is not None:
            criteria.append(or_(UnitOwner.valid_from.is_(None), UnitOwner.valid_from <= on_date))
            criteria.append(or_(UnitOwner.valid_to.is_(None), UnitOwner.valid_to >= on_date))
        return self._list_records(
            UnitOwner, to_unit_owner_record, *criteria, organization_id=organization_id
        )

    def update_unit_owner(
        self, record: UnitOwnerRecord, *, organization_id: int | None = None
    ) -> UnitOwnerRecord | None:
        return self._update_entity(
            UnitOwner, record, UNIT_OWNER_FIELDS, to_unit_owner_record, organization_id=organization_id
        )

    def delete_unit_owner(self, public_uuid: str, *, organization_id: int | None = None) -> bool:
        return self._delete_by_uuid(UnitOwner, public_uuid, organization_id=organization_id)

    # --- Allocation Profiles & Shares ---

    def create_allocation_profile(
        self, record: AllocationProfileRecord
    ) -> AllocationProfileRecord:
        shares = [
            AllocationProfileShare(
                apartment_id=share.apartment_id,
                share_value=share.share_value,
            )
            for share in record.shares
        ]
        submeter_participants = [
            SubmeterParticipant(
                public_uuid=participant.public_uuid,
                organization_id=record.organization_id,
                building_id=record.building_id,
                apartment_id=participant.apartment_id,
                meter_id=participant.meter_id,
                is_active=participant.is_active,
            )
            for participant in record.participants
        ]
        return self._create_entity(
            AllocationProfile,
            record,
            ALLOCATION_PROFILE_FIELDS,
            to_allocation_profile_record,
            extra_kwargs={
                "shares": shares,
                "submeter_participants": submeter_participants,
            },
        )

    def get_allocation_profile_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> AllocationProfileRecord | None:
        return self._get_record(
            AllocationProfile,
            to_allocation_profile_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
            options=(
                selectinload(AllocationProfile.shares),
                selectinload(AllocationProfile.submeter_participants),
            ),
        )

    def list_allocation_profiles_for_building(
        self, building_id: int, *, organization_id: int | None = None
    ) -> list[AllocationProfileRecord]:
        return self._list_records(
            AllocationProfile,
            to_allocation_profile_record,
            AllocationProfile.building_id == building_id,
            organization_id=organization_id,
            options=(
                selectinload(AllocationProfile.shares),
                selectinload(AllocationProfile.submeter_participants),
            ),
        )

    def replace_allocation_profile_shares(
        self,
        profile_id: int,
        shares: Sequence[AllocationProfileShareRecord],
        *,
        organization_id: int | None = None,
    ) -> AllocationProfileRecord | None:
        orm = self._get_orm(
            AllocationProfile,
            entity_id=profile_id,
            organization_id=organization_id,
            options=(
                selectinload(AllocationProfile.shares),
                selectinload(AllocationProfile.submeter_participants),
            ),
        )
        if orm is None:
            return None
        orm.shares.clear()
        self.session.flush()
        orm.shares.extend(
            AllocationProfileShare(
                apartment_id=share.apartment_id,
                share_value=share.share_value,
            )
            for share in shares
        )

        self.session.flush()
        return to_allocation_profile_record(orm)

    def replace_submeter_participants(
        self,
        profile_id: int,
        participants: Sequence[SubmeterParticipantRecord],
        *,
        organization_id: int,
        building_id: int | None = None,
    ) -> AllocationProfileRecord | None:
        orm = self._get_orm(
            AllocationProfile,
            entity_id=profile_id,
            organization_id=organization_id,
            options=(
                selectinload(AllocationProfile.shares),
                selectinload(AllocationProfile.submeter_participants),
            ),
        )
        if orm is None:
            return None
        if building_id is not None and orm.building_id != building_id:
            return None
        orm.submeter_participants.clear()
        self.session.flush()
        orm.submeter_participants.extend(
            SubmeterParticipant(
                public_uuid=participant.public_uuid,
                organization_id=orm.organization_id,
                building_id=orm.building_id,
                apartment_id=participant.apartment_id,
                meter_id=participant.meter_id,
                is_active=participant.is_active,
            )
            for participant in participants
        )
        self.session.flush()
        return to_allocation_profile_record(orm)

    def update_allocation_profile(
        self,
        record: AllocationProfileRecord,
        *,
        organization_id: int | None = None,
    ) -> AllocationProfileRecord | None:
        orm = self._get_orm(
            AllocationProfile,
            entity_id=record.id,
            public_uuid=record.public_uuid,
            organization_id=organization_id,
            options=(
                selectinload(AllocationProfile.shares),
                selectinload(AllocationProfile.submeter_participants),
            ),
        )
        if orm is None:
            return None
        apply_fields(orm, record, ALLOCATION_PROFILE_FIELDS)
        self.session.flush()
        return to_allocation_profile_record(orm)

    def delete_allocation_profile(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> bool:
        return self._delete_by_uuid(
            AllocationProfile, public_uuid, organization_id=organization_id
        )

    # --- Submeters & Meter Reading Snapshots ---

    def create_submeter(self, record: SubmeterRecord) -> SubmeterRecord:
        return self._create_entity(
            Submeter,
            record,
            SUBMETER_FIELDS,
            to_submeter_record,
        )

    def get_submeter_by_id(
        self,
        meter_id: int,
        *,
        organization_id: int,
        building_id: int | None = None,
    ) -> SubmeterRecord | None:
        stmt = select(Submeter).where(
            Submeter.id == meter_id,
            Submeter.organization_id == organization_id,
        )
        if building_id is not None:
            stmt = stmt.where(Submeter.building_id == building_id)
        orm = self.session.scalars(stmt).first()
        return to_submeter_record(orm) if orm is not None else None

    def get_submeter_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
        building_id: int | None = None,
    ) -> SubmeterRecord | None:
        stmt = select(Submeter).where(
            Submeter.public_uuid == public_uuid,
            Submeter.organization_id == organization_id,
        )
        if building_id is not None:
            stmt = stmt.where(Submeter.building_id == building_id)
        orm = self.session.scalars(stmt).first()
        return to_submeter_record(orm) if orm is not None else None

    def list_submeters_for_building(
        self,
        building_id: int,
        *,
        organization_id: int,
        profile_id: int | None = None,
        apartment_id: int | None = None,
        active_only: bool = True,
    ) -> list[SubmeterRecord]:
        criteria: list[Any] = [Submeter.building_id == building_id]
        if profile_id is not None:
            criteria.append(Submeter.profile_id == profile_id)
        if apartment_id is not None:
            criteria.append(Submeter.apartment_id == apartment_id)
        if active_only:
            criteria.append(Submeter.is_active.is_(True))
        return self._list_records(
            Submeter,
            to_submeter_record,
            *criteria,
            organization_id=organization_id,
            order_by=(Submeter.apartment_id, Submeter.meter_code, Submeter.id),
        )

    def update_submeter(
        self,
        record: SubmeterRecord,
        *,
        organization_id: int,
    ) -> SubmeterRecord | None:
        return self._update_entity(
            Submeter,
            record,
            SUBMETER_FIELDS,
            to_submeter_record,
            organization_id=organization_id,
        )

    def create_meter_reading_snapshot(
        self, record: MeterReadingSnapshotRecord
    ) -> MeterReadingSnapshotRecord:
        return self._create_entity(
            MeterReadingSnapshot,
            record,
            METER_READING_SNAPSHOT_FIELDS,
            to_meter_reading_snapshot_record,
        )

    def update_meter_reading_snapshot(
        self,
        record: MeterReadingSnapshotRecord,
        *,
        organization_id: int,
    ) -> MeterReadingSnapshotRecord | None:
        return self._update_entity(
            MeterReadingSnapshot,
            record,
            METER_READING_SNAPSHOT_FIELDS,
            to_meter_reading_snapshot_record,
            organization_id=organization_id,
        )

    def get_meter_reading_snapshot_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
        building_id: int | None = None,
    ) -> MeterReadingSnapshotRecord | None:
        stmt = select(MeterReadingSnapshot).where(
            MeterReadingSnapshot.public_uuid == public_uuid,
            MeterReadingSnapshot.organization_id == organization_id,
        )
        if building_id is not None:
            stmt = stmt.where(MeterReadingSnapshot.building_id == building_id)
        orm = self.session.scalars(stmt).first()
        return to_meter_reading_snapshot_record(orm) if orm is not None else None

    def list_meter_reading_snapshots(
        self,
        meter_id: int,
        *,
        organization_id: int,
        building_id: int,
        on_or_before: date | None = None,
        on_or_after: date | None = None,
        reading_types: Sequence[str] | None = None,
        expense_bill_id: int | None = None,
    ) -> list[MeterReadingSnapshotRecord]:
        criteria: list[Any] = [
            MeterReadingSnapshot.building_id == building_id,
            MeterReadingSnapshot.meter_id == meter_id,
        ]
        if on_or_before is not None:
            criteria.append(MeterReadingSnapshot.reading_date <= on_or_before)
        if on_or_after is not None:
            criteria.append(MeterReadingSnapshot.reading_date >= on_or_after)
        if reading_types is not None:
            unique_types = tuple(dict.fromkeys(reading_types))
            if not unique_types:
                return []
            criteria.append(MeterReadingSnapshot.reading_type.in_(unique_types))
        if expense_bill_id is not None:
            criteria.append(MeterReadingSnapshot.expense_bill_id == expense_bill_id)
        return self._list_records(
            MeterReadingSnapshot,
            to_meter_reading_snapshot_record,
            *criteria,
            organization_id=organization_id,
            order_by=(
                MeterReadingSnapshot.reading_date.asc(),
                MeterReadingSnapshot.id.asc(),
            ),
        )

    def list_meter_readings_for_building(
        self,
        building_id: int,
        *,
        organization_id: int,
        meter_ids: Sequence[int] | None = None,
        expense_bill_id: int | None = None,
        on_or_before: date | None = None,
        on_or_after: date | None = None,
    ) -> list[MeterReadingSnapshotRecord]:
        criteria: list[Any] = [MeterReadingSnapshot.building_id == building_id]
        if meter_ids is not None:
            unique_meter_ids = tuple(dict.fromkeys(meter_ids))
            if not unique_meter_ids:
                return []
            criteria.append(MeterReadingSnapshot.meter_id.in_(unique_meter_ids))
        if expense_bill_id is not None:
            criteria.append(MeterReadingSnapshot.expense_bill_id == expense_bill_id)
        if on_or_before is not None:
            criteria.append(MeterReadingSnapshot.reading_date <= on_or_before)
        if on_or_after is not None:
            criteria.append(MeterReadingSnapshot.reading_date >= on_or_after)
        return self._list_records(
            MeterReadingSnapshot,
            to_meter_reading_snapshot_record,
            *criteria,
            organization_id=organization_id,
            order_by=(
                MeterReadingSnapshot.meter_id.asc(),
                MeterReadingSnapshot.reading_date.asc(),
                MeterReadingSnapshot.id.asc(),
            ),
        )

    # --- Leases & Lease Payers ---

    def create_lease(self, record: LeaseRecord) -> LeaseRecord:
        return self._create_entity(Lease, record, LEASE_FIELDS, to_lease_record)

    def get_lease_by_id(
        self, lease_id: int, *, organization_id: int | None = None
    ) -> LeaseRecord | None:
        return self._get_record(
            Lease, to_lease_record, entity_id=lease_id, organization_id=organization_id
        )

    def get_lease_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> LeaseRecord | None:
        return self._get_record(
            Lease, to_lease_record, public_uuid=public_uuid, organization_id=organization_id
        )

    def list_leases_for_apartment(
        self, apartment_id: int, *, organization_id: int | None = None
    ) -> list[LeaseRecord]:
        return self._list_records(
            Lease,
            to_lease_record,
            Lease.apartment_id == apartment_id,
            organization_id=organization_id,
            order_by=(Lease.start_date.desc(), Lease.id.desc()),
        )

    def get_active_leases_for_building(
        self,
        building_id: int,
        *,
        on_date: date | None = None,
        organization_id: int | None = None,
    ) -> list[LeaseRecord]:
        stmt = (
            self.select(Lease, organization_id=organization_id)
            .join(Apartment, Lease.apartment_id == Apartment.id)
            .where(Apartment.building_id == building_id, Lease.is_active.is_(True))
        )
        if on_date is not None:
            stmt = stmt.where(
                Lease.start_date <= on_date,
                or_(Lease.end_date.is_(None), Lease.end_date >= on_date),
            )
        stmt = stmt.order_by(Lease.apartment_id, Lease.start_date.desc(), Lease.id.desc())
        return [to_lease_record(orm) for orm in self.session.scalars(stmt).all()]

    def update_lease(
        self, record: LeaseRecord, *, organization_id: int | None = None
    ) -> LeaseRecord | None:
        return self._update_entity(
            Lease, record, LEASE_FIELDS, to_lease_record, organization_id=organization_id
        )

    def delete_lease(self, public_uuid: str, *, organization_id: int | None = None) -> bool:
        return self._delete_by_uuid(Lease, public_uuid, organization_id=organization_id)

    def create_lease_payer(self, record: LeasePayerRecord) -> LeasePayerRecord:
        return self._create_entity(LeasePayer, record, LEASE_PAYER_FIELDS, to_lease_payer_record)

    def get_lease_payer_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> LeasePayerRecord | None:
        return self._get_record(
            LeasePayer,
            to_lease_payer_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_lease_payers(
        self, lease_id: int, *, organization_id: int | None = None, active_only: bool = True
    ) -> list[LeasePayerRecord]:
        criteria: list[Any] = [LeasePayer.lease_id == lease_id]
        if active_only:
            criteria.append(LeasePayer.is_active.is_(True))
        return self._list_records(
            LeasePayer, to_lease_payer_record, *criteria, organization_id=organization_id
        )

    def list_lease_payers_by_lease_ids(
        self,
        lease_ids: Sequence[int],
        *,
        organization_id: int | None = None,
        active_only: bool = False,
    ) -> list[LeasePayerRecord]:
        unique_ids = tuple(dict.fromkeys(lease_ids))
        if not unique_ids:
            return []
        criteria: list[Any] = [LeasePayer.lease_id.in_(unique_ids)]
        if active_only:
            criteria.append(LeasePayer.is_active.is_(True))
        return self._list_records(
            LeasePayer, to_lease_payer_record, *criteria, organization_id=organization_id
        )

    def update_lease_payer(
        self, record: LeasePayerRecord, *, organization_id: int | None = None
    ) -> LeasePayerRecord | None:
        return self._update_entity(
            LeasePayer, record, LEASE_PAYER_FIELDS, to_lease_payer_record, organization_id=organization_id
        )

    def referenced_lease_payer_ids(self, payers: Sequence[LeasePayerRecord]) -> set[int]:
        linked = {payer.id for payer in payers if payer.id is not None and payer.user_id is not None}
        ids = {payer.id for payer in payers if payer.id is not None} - linked
        if not ids:
            return linked
        table = LeasePayer.__table__
        columns = {
            foreign_key.parent
            for related in table.metadata.tables.values()
            for foreign_key in related.foreign_keys
            if foreign_key.column is table.c.id
        }
        statements = [select(column).where(column.in_(ids)) for column in columns]
        return linked | set(self.session.scalars(union_all(*statements)))

    def delete_lease_payer(self, public_uuid: str, *, organization_id: int | None = None) -> bool:
        query = select(LeasePayer).where(LeasePayer.public_uuid == public_uuid)
        if organization_id is not None:
            query = query.where(LeasePayer.organization_id == organization_id)
        payer = self.session.scalar(query.with_for_update())
        if payer is None or self.referenced_lease_payer_ids([to_lease_payer_record(payer)]):
            return False
        return self._delete_by_uuid(LeasePayer, public_uuid, organization_id=organization_id)

    # --- Oil Tank Balances & Oil Purchases ---

    def record_oil_tank_balance(self, record: OilTankBalanceRecord) -> OilTankBalanceRecord:
        return self._create_entity(
            OilTankBalance, record, OIL_TANK_BALANCE_FIELDS, to_oil_tank_balance_record
        )

    def get_oil_tank_balance_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> OilTankBalanceRecord | None:
        return self._get_record(
            OilTankBalance,
            to_oil_tank_balance_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_oil_tank_balances(
        self,
        building_id: int,
        *,
        measurement_type: str | None = None,
        organization_id: int | None = None,
    ) -> list[OilTankBalanceRecord]:
        criteria: list[Any] = [OilTankBalance.building_id == building_id]
        if measurement_type is not None:
            criteria.append(OilTankBalance.measurement_type == measurement_type)
        return self._list_records(
            OilTankBalance,
            to_oil_tank_balance_record,
            *criteria,
            organization_id=organization_id,
            order_by=(OilTankBalance.measured_at, OilTankBalance.id),
        )

    def list_oil_tank_balances_for_purchase(
        self,
        purchase_id: int,
        *,
        organization_id: int,
    ) -> list[OilTankBalanceRecord]:
        return self._list_records(
            OilTankBalance,
            to_oil_tank_balance_record,
            OilTankBalance.source_purchase_id == purchase_id,
            organization_id=organization_id,
            order_by=(OilTankBalance.measured_at, OilTankBalance.id),
        )

    def list_oil_tank_balances_for_purchases(
        self,
        purchase_ids: Sequence[int],
        *,
        organization_id: int,
    ) -> list[OilTankBalanceRecord]:
        unique_ids = tuple(dict.fromkeys(purchase_ids))
        if not unique_ids:
            return []
        return self._list_records(
            OilTankBalance,
            to_oil_tank_balance_record,
            OilTankBalance.source_purchase_id.in_(unique_ids),
            organization_id=organization_id,
            order_by=(
                OilTankBalance.source_purchase_id,
                OilTankBalance.measured_at,
                OilTankBalance.id,
            ),
        )

    def update_oil_tank_balance(
        self, record: OilTankBalanceRecord, *, organization_id: int | None = None
    ) -> OilTankBalanceRecord | None:
        return self._update_entity(
            OilTankBalance,
            record,
            OIL_TANK_BALANCE_FIELDS,
            to_oil_tank_balance_record,
            organization_id=organization_id,
        )

    def delete_oil_tank_balance(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> bool:
        return self._delete_by_uuid(OilTankBalance, public_uuid, organization_id=organization_id)

    def create_oil_purchase(self, record: OilPurchaseRecord) -> OilPurchaseRecord:
        return self._create_entity(
            OilPurchase, record, OIL_PURCHASE_FIELDS, to_oil_purchase_record
        )

    def get_oil_purchase_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> OilPurchaseRecord | None:
        return self._get_record(
            OilPurchase,
            to_oil_purchase_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def get_oil_purchase_by_expense_bill_id(
        self,
        expense_bill_id: int,
        *,
        organization_id: int,
    ) -> OilPurchaseRecord | None:
        stmt = select(OilPurchase).where(
            OilPurchase.expense_bill_id == expense_bill_id,
            OilPurchase.organization_id == organization_id,
        )
        orm = self.session.scalars(stmt).first()
        return to_oil_purchase_record(orm) if orm is not None else None

    def list_oil_purchases(
        self,
        building_id: int,
        *,
        billing_year: int | None = None,
        billing_month: int | None = None,
        organization_id: int | None = None,
    ) -> list[OilPurchaseRecord]:
        criteria: list[Any] = [OilPurchase.building_id == building_id]
        if billing_year is not None:
            criteria.append(OilPurchase.billing_year == billing_year)
        if billing_month is not None:
            criteria.append(OilPurchase.billing_month == billing_month)
        return self._list_records(
            OilPurchase,
            to_oil_purchase_record,
            *criteria,
            organization_id=organization_id,
            order_by=(OilPurchase.purchase_date, OilPurchase.id),
        )

    def update_oil_purchase(
        self, record: OilPurchaseRecord, *, organization_id: int | None = None
    ) -> OilPurchaseRecord | None:
        return self._update_entity(
            OilPurchase,
            record,
            OIL_PURCHASE_FIELDS,
            to_oil_purchase_record,
            organization_id=organization_id,
        )

    def delete_oil_purchase(self, public_uuid: str, *, organization_id: int | None = None) -> bool:
        return self._delete_by_uuid(OilPurchase, public_uuid, organization_id=organization_id)

    # --- Oil Purchase Allocations ---

    def create_oil_purchase_allocation(
        self, record: OilPurchaseAllocationRecord
    ) -> OilPurchaseAllocationRecord:
        if not self._lock_scoped_row(
            OilPurchase,
            organization_id=record.organization_id,
            entity_id=record.oil_purchase_id,
        ):
            raise ValueError("Oil purchase is outside the organization scope.")
        return self._create_entity(
            OilPurchaseAllocation,
            record,
            OIL_PURCHASE_ALLOCATION_FIELDS,
            to_oil_purchase_allocation_record,
        )

    def replace_oil_purchase_allocations(
        self,
        oil_purchase_id: int,
        allocations: Sequence[OilPurchaseAllocationRecord],
        *,
        organization_id: int,
    ) -> list[OilPurchaseAllocationRecord] | None:
        if not self._lock_scoped_row(
            OilPurchase,
            organization_id=organization_id,
            entity_id=oil_purchase_id,
        ):
            return None
        new_rows = [
            _build_oil_purchase_allocation_orm(
                allocation,
                organization_id=organization_id,
                oil_purchase_id=oil_purchase_id,
            )
            for allocation in allocations
        ]
        self.session.execute(
            delete(OilPurchaseAllocation).where(
                OilPurchaseAllocation.organization_id == organization_id,
                OilPurchaseAllocation.oil_purchase_id == oil_purchase_id,
            )
        )
        self.session.flush()
        if new_rows:
            self.session.add_all(new_rows)
            self.session.flush()
        return self.list_oil_purchase_allocations(
            oil_purchase_id,
            organization_id=organization_id,
        )

    def list_oil_purchase_allocations(
        self,
        oil_purchase_id: int,
        *,
        organization_id: int,
    ) -> list[OilPurchaseAllocationRecord]:
        return self._list_records(
            OilPurchaseAllocation,
            to_oil_purchase_allocation_record,
            OilPurchaseAllocation.oil_purchase_id == oil_purchase_id,
            organization_id=organization_id,
            order_by=(OilPurchaseAllocation.apartment_id, OilPurchaseAllocation.id),
        )

    def list_oil_purchase_allocations_for_purchases(
        self,
        oil_purchase_ids: Sequence[int],
        *,
        organization_id: int,
        apartment_id: int | None = None,
    ) -> list[OilPurchaseAllocationRecord]:
        unique_ids = tuple(dict.fromkeys(oil_purchase_ids))
        if not unique_ids:
            return []
        criteria: list[Any] = [OilPurchaseAllocation.oil_purchase_id.in_(unique_ids)]
        if apartment_id is not None:
            criteria.append(OilPurchaseAllocation.apartment_id == apartment_id)
        return self._list_records(
            OilPurchaseAllocation,
            to_oil_purchase_allocation_record,
            *criteria,
            organization_id=organization_id,
            order_by=(
                OilPurchaseAllocation.oil_purchase_id,
                OilPurchaseAllocation.apartment_id,
                OilPurchaseAllocation.id,
            ),
        )

    def delete_oil_purchase_allocations(
        self,
        oil_purchase_id: int,
        *,
        organization_id: int,
    ) -> int:
        if not self._lock_scoped_row(
            OilPurchase,
            organization_id=organization_id,
            entity_id=oil_purchase_id,
        ):
            return 0
        result = self.session.execute(
            delete(OilPurchaseAllocation).where(
                OilPurchaseAllocation.organization_id == organization_id,
                OilPurchaseAllocation.oil_purchase_id == oil_purchase_id,
            )
        )
        self.session.flush()
        return int(result.rowcount or 0)

    # --- Oil Tank Settlements & Payers ---

    def create_oil_tank_settlement(
        self, record: OilTankSettlementRecord
    ) -> OilTankSettlementRecord:
        if not self._lock_scoped_row(
            Building,
            organization_id=record.organization_id,
            entity_id=record.building_id,
        ):
            raise ValueError("Building is outside the organization scope.")
        payers = [
            _build_settlement_payer_orm(payer, organization_id=record.organization_id)
            for payer in record.payers
        ]
        return self._create_entity(
            OilTankSettlement,
            record,
            OIL_TANK_SETTLEMENT_FIELDS,
            to_oil_tank_settlement_record,
            extra_kwargs={
                "valuation_snapshot": copy_json_dict(record.valuation_snapshot),
                "payers": payers,
            },
        )

    def get_oil_tank_settlement_by_id(
        self, settlement_id: int, *, organization_id: int
    ) -> OilTankSettlementRecord | None:
        return self._get_record(
            OilTankSettlement,
            to_oil_tank_settlement_record,
            entity_id=settlement_id,
            organization_id=organization_id,
            options=(selectinload(OilTankSettlement.payers),),
        )

    def get_oil_tank_settlement_by_uuid(
        self, public_uuid: str, *, organization_id: int
    ) -> OilTankSettlementRecord | None:
        return self._get_record(
            OilTankSettlement,
            to_oil_tank_settlement_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
            options=(selectinload(OilTankSettlement.payers),),
        )

    def list_oil_tank_settlements(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        lease_id: int | None = None,
        lease_ids: Sequence[int] | None = None,
        apartment_id: int | None = None,
        expense_bill_ids: Sequence[int] | None = None,
        settlement_type: str | None = None,
        status: str | None = None,
    ) -> list[OilTankSettlementRecord]:
        criteria: list[Any] = []
        if building_id is not None:
            criteria.append(OilTankSettlement.building_id == building_id)
        if lease_id is not None:
            criteria.append(OilTankSettlement.lease_id == lease_id)
        if lease_ids is not None:
            unique_lease_ids = tuple(dict.fromkeys(lease_ids))
            if not unique_lease_ids:
                return []
            criteria.append(OilTankSettlement.lease_id.in_(unique_lease_ids))
        if apartment_id is not None:
            criteria.append(OilTankSettlement.apartment_id == apartment_id)
        if expense_bill_ids is not None:
            unique_bill_ids = tuple(dict.fromkeys(expense_bill_ids))
            if not unique_bill_ids:
                return []
            criteria.append(OilTankSettlement.expense_bill_id.in_(unique_bill_ids))
        if settlement_type is not None:
            criteria.append(OilTankSettlement.settlement_type == settlement_type)
        if status is not None:
            criteria.append(OilTankSettlement.status == status)
        return self._list_records(
            OilTankSettlement,
            to_oil_tank_settlement_record,
            *criteria,
            organization_id=organization_id,
            order_by=(OilTankSettlement.settlement_date, OilTankSettlement.id),
            options=(selectinload(OilTankSettlement.payers),),
        )

    def update_oil_tank_settlement(
        self,
        record: OilTankSettlementRecord,
        *,
        organization_id: int,
    ) -> OilTankSettlementRecord | None:
        orm = self._get_orm(
            OilTankSettlement,
            entity_id=record.id,
            public_uuid=record.public_uuid,
            organization_id=organization_id,
            options=(selectinload(OilTankSettlement.payers),),
        )
        if orm is None:
            return None
        self._lock_scoped_row(
            OilTankSettlement,
            organization_id=organization_id,
            entity_id=orm.id,
        )
        apply_fields(orm, record, OIL_TANK_SETTLEMENT_FIELDS)
        orm.valuation_snapshot = copy_json_dict(record.valuation_snapshot)
        self.session.flush()
        return to_oil_tank_settlement_record(orm)

    def replace_oil_tank_settlement_payers(
        self,
        settlement_id: int,
        payers: Sequence[OilTankSettlementPayerRecord],
        *,
        organization_id: int,
    ) -> OilTankSettlementRecord | None:
        if not self._lock_scoped_row(
            OilTankSettlement,
            organization_id=organization_id,
            entity_id=settlement_id,
        ):
            return None
        orm = self._get_orm(
            OilTankSettlement,
            entity_id=settlement_id,
            organization_id=organization_id,
            options=(selectinload(OilTankSettlement.payers),),
        )
        if orm is None:
            return None
        new_payers = [
            _build_settlement_payer_orm(payer, organization_id=organization_id)
            for payer in payers
        ]
        orm.payers.clear()
        self.session.flush()
        orm.payers.extend(new_payers)
        self.session.flush()
        return to_oil_tank_settlement_record(orm)

    def delete_oil_tank_settlement(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> bool:
        return self._delete_by_uuid(
            OilTankSettlement, public_uuid, organization_id=organization_id
        )

    # --- Reserve Fund Entries ---

    def create_reserve_fund_entry(
        self, record: ReserveFundEntryRecord
    ) -> ReserveFundEntryRecord:
        if not self._lock_scoped_row(
            Building,
            organization_id=record.organization_id,
            entity_id=record.building_id,
        ):
            raise ValueError("Building is outside the organization scope.")
        return self._create_entity(
            ReserveFundEntry,
            record,
            RESERVE_FUND_ENTRY_FIELDS,
            to_reserve_fund_entry_record,
        )

    def get_reserve_fund_entry_by_uuid(
        self, public_uuid: str, *, organization_id: int
    ) -> ReserveFundEntryRecord | None:
        return self._get_record(
            ReserveFundEntry,
            to_reserve_fund_entry_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_reserve_fund_entries(
        self,
        *,
        organization_id: int,
        building_id: int | None = None,
        building_ids: Sequence[int] | None = None,
        oil_tank_settlement_id: int | None = None,
        payment_id: int | None = None,
        lease_id: int | None = None,
        source_type: str | None = None,
        entry_type: str | None = None,
        currency: str | None = None,
    ) -> list[ReserveFundEntryRecord]:
        criteria: list[Any] = []
        if building_id is not None:
            criteria.append(ReserveFundEntry.building_id == building_id)
        if building_ids is not None:
            unique_building_ids = tuple(dict.fromkeys(building_ids))
            if not unique_building_ids:
                return []
            criteria.append(ReserveFundEntry.building_id.in_(unique_building_ids))
        if oil_tank_settlement_id is not None:
            criteria.append(ReserveFundEntry.oil_tank_settlement_id == oil_tank_settlement_id)
        if payment_id is not None:
            criteria.append(ReserveFundEntry.payment_id == payment_id)
        if lease_id is not None:
            criteria.append(ReserveFundEntry.lease_id == lease_id)
        if source_type is not None:
            criteria.append(ReserveFundEntry.source_type == source_type)
        if entry_type is not None:
            criteria.append(ReserveFundEntry.entry_type == entry_type)
        if currency is not None:
            criteria.append(ReserveFundEntry.currency == currency)
        return self._list_records(
            ReserveFundEntry,
            to_reserve_fund_entry_record,
            *criteria,
            organization_id=organization_id,
            order_by=(ReserveFundEntry.entry_date, ReserveFundEntry.id),
        )

    def update_reserve_fund_entry(
        self,
        record: ReserveFundEntryRecord,
        *,
        organization_id: int,
    ) -> ReserveFundEntryRecord | None:
        orm = self._get_orm(
            ReserveFundEntry,
            entity_id=record.id,
            public_uuid=record.public_uuid,
            organization_id=organization_id,
        )
        if orm is None:
            return None
        self._lock_scoped_row(
            Building,
            organization_id=organization_id,
            entity_id=orm.building_id,
        )
        apply_fields(orm, record, RESERVE_FUND_ENTRY_FIELDS)
        self.session.flush()
        return to_reserve_fund_entry_record(orm)

    def delete_reserve_fund_entry(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> bool:
        orm = self._get_orm(
            ReserveFundEntry, public_uuid=public_uuid, organization_id=organization_id
        )
        if orm is None:
            return False
        self._lock_scoped_row(
            Building,
            organization_id=organization_id,
            entity_id=orm.building_id,
        )
        self.session.delete(orm)
        self.session.flush()
        return True

    # --- Building Tasks ---

    def create_building_task(self, record: BuildingTaskRecord) -> BuildingTaskRecord:
        return self._create_entity(
            BuildingTask, record, BUILDING_TASK_FIELDS, to_building_task_record
        )

    def get_building_task_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> BuildingTaskRecord | None:
        return self._get_record(
            BuildingTask,
            to_building_task_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
        )

    def list_building_tasks(
        self,
        building_id: int,
        *,
        status: str | None = None,
        organization_id: int | None = None,
    ) -> list[BuildingTaskRecord]:
        criteria: list[Any] = [BuildingTask.building_id == building_id]
        if status is not None:
            criteria.append(BuildingTask.status == status)
        return self._list_records(
            BuildingTask,
            to_building_task_record,
            *criteria,
            organization_id=organization_id,
            order_by=(BuildingTask.created_at.desc(), BuildingTask.id.desc()),
        )

    def update_building_task(
        self, record: BuildingTaskRecord, *, organization_id: int | None = None
    ) -> BuildingTaskRecord | None:
        return self._update_entity(
            BuildingTask,
            record,
            BUILDING_TASK_FIELDS,
            to_building_task_record,
            organization_id=organization_id,
        )

    def delete_building_task(self, public_uuid: str, *, organization_id: int | None = None) -> bool:
        return self._delete_by_uuid(BuildingTask, public_uuid, organization_id=organization_id)

    # --- Opt-in Address Discovery, Occupancy Periods, Unit Join Codes & Link Requests ---

    def find_discoverable_buildings_by_address_key(
        self,
        normalized_address_key: str,
        *,
        country_code: str | None = None,
        exclude_organization_id: int | None = None,
    ) -> list[BuildingRecord]:
        return find_discoverable_buildings_by_address_key_impl(
            self.session,
            normalized_address_key,
            country_code=country_code,
            exclude_organization_id=exclude_organization_id,
        )

    def create_occupancy_period(
        self,
        record: ApartmentOccupancyPeriodRecord,
    ) -> ApartmentOccupancyPeriodRecord:
        return create_occupancy_period_impl(self.session, record)

    def get_occupancy_period_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
        building_id: int | None = None,
        apartment_id: int | None = None,
    ) -> ApartmentOccupancyPeriodRecord | None:
        return get_occupancy_period_by_uuid_impl(
            self.session,
            public_uuid,
            organization_id=organization_id,
            building_id=building_id,
            apartment_id=apartment_id,
        )

    def list_occupancy_periods_for_apartment(
        self,
        apartment_id: int,
        *,
        organization_id: int,
        building_id: int | None = None,
        on_date: date | None = None,
    ) -> list[ApartmentOccupancyPeriodRecord]:
        return list_occupancy_periods_for_apartment_impl(
            self.session,
            apartment_id,
            organization_id=organization_id,
            building_id=building_id,
            on_date=on_date,
        )

    def list_occupancy_periods_for_building(
        self,
        building_id: int,
        *,
        organization_id: int,
        on_date: date | None = None,
    ) -> list[ApartmentOccupancyPeriodRecord]:
        return list_occupancy_periods_for_building_impl(
            self.session,
            building_id,
            organization_id=organization_id,
            on_date=on_date,
        )

    def update_occupancy_period(
        self,
        record: ApartmentOccupancyPeriodRecord,
        *,
        organization_id: int,
    ) -> ApartmentOccupancyPeriodRecord | None:
        return update_occupancy_period_impl(self.session, record, organization_id=organization_id)

    def delete_occupancy_period(
        self,
        public_uuid: str,
        *,
        organization_id: int,
    ) -> bool:
        return delete_occupancy_period_impl(self.session, public_uuid, organization_id=organization_id)

    def create_unit_join_code(
        self,
        record: UnitJoinCodeRecord,
    ) -> UnitJoinCodeRecord:
        return create_unit_join_code_impl(self.session, record)

    def get_unit_join_code_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int,
        building_id: int | None = None,
    ) -> UnitJoinCodeRecord | None:
        return get_unit_join_code_by_uuid_impl(
            self.session,
            public_uuid,
            organization_id=organization_id,
            building_id=building_id,
        )

    def get_unit_join_code_by_hash(
        self,
        code_hash: str,
        *,
        organization_id: int | None = None,
    ) -> UnitJoinCodeRecord | None:
        return get_unit_join_code_by_hash_impl(
            self.session,
            code_hash,
            organization_id=organization_id,
        )

    def list_unit_join_codes_for_apartment(
        self,
        apartment_id: int,
        *,
        organization_id: int,
        building_id: int | None = None,
        active_only: bool = False,
        as_of: datetime | None = None,
    ) -> list[UnitJoinCodeRecord]:
        return list_unit_join_codes_for_apartment_impl(
            self.session,
            apartment_id,
            organization_id=organization_id,
            building_id=building_id,
            active_only=active_only,
            as_of=as_of,
        )

    def consume_unit_join_code(
        self,
        public_uuid: str,
        *,
        used_by_user_id: int,
        used_at: datetime | None = None,
        organization_id: int | None = None,
    ) -> UnitJoinCodeRecord | None:
        return consume_unit_join_code_impl(
            self.session,
            public_uuid,
            used_by_user_id=used_by_user_id,
            used_at=used_at,
            organization_id=organization_id,
        )

    def revoke_unit_join_code(
        self,
        public_uuid: str,
        *,
        organization_id: int,
        revoked_at: datetime | None = None,
    ) -> UnitJoinCodeRecord | None:
        return revoke_unit_join_code_impl(
            self.session,
            public_uuid,
            organization_id=organization_id,
            revoked_at=revoked_at,
        )

    def create_building_link_request(
        self,
        record: BuildingLinkRequestRecord,
    ) -> BuildingLinkRequestRecord:
        return create_building_link_request_impl(self.session, record)

    def get_building_link_request_by_uuid(
        self,
        public_uuid: str,
        *,
        organization_id: int | None = None,
        building_id: int | None = None,
    ) -> BuildingLinkRequestRecord | None:
        return get_building_link_request_by_uuid_impl(
            self.session,
            public_uuid,
            organization_id=organization_id,
            building_id=building_id,
        )

    def list_building_link_requests(
        self,
        building_id: int,
        *,
        organization_id: int,
        status: str | None = None,
    ) -> list[BuildingLinkRequestRecord]:
        return list_building_link_requests_impl(
            self.session,
            building_id,
            organization_id=organization_id,
            status=status,
        )

    def list_building_link_requests_by_requester(
        self,
        requester_user_id: int,
        *,
        status: str | None = None,
    ) -> list[BuildingLinkRequestRecord]:
        return list_building_link_requests_by_requester_impl(
            self.session,
            requester_user_id,
            status=status,
        )

    def update_building_link_request(
        self,
        record: BuildingLinkRequestRecord,
        *,
        organization_id: int | None = None,
    ) -> BuildingLinkRequestRecord | None:
        return update_building_link_request_impl(
            self.session,
            record,
            organization_id=organization_id,
        )
