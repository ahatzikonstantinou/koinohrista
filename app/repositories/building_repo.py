"""SQLAlchemy 2.0 repository adapter implementing ``BuildingRepositoryPort``."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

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
from app.repositories._building_mappers import (
    ALLOCATION_PROFILE_FIELDS,
    APARTMENT_FIELDS,
    BUILDING_FIELDS,
    BUILDING_TASK_FIELDS,
    LEASE_FIELDS,
    LEASE_PAYER_FIELDS,
    OIL_PURCHASE_FIELDS,
    OIL_TANK_BALANCE_FIELDS,
    UNIT_OWNER_FIELDS,
    copy_json_dict,
    to_allocation_profile_record,
    to_apartment_record,
    to_building_record,
    to_building_task_record,
    to_lease_payer_record,
    to_lease_record,
    to_oil_purchase_record,
    to_oil_tank_balance_record,
    to_unit_owner_record,
)

from app.repositories.base import BaseRepository, apply_fields


def _assign_apartment_json(orm: Apartment, record: ApartmentRecord) -> None:
    orm.property_identifiers = copy_json_dict(record.property_identifiers)


class SQLAlchemyBuildingRepository(BaseRepository[Building]):
    """SQLAlchemy 2.0 adapter satisfying ``BuildingRepositoryPort`` with immutable domain outputs."""

    def __init__(self, session: Session) -> None:
        super().__init__(session, Building)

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
        self, record: BuildingRecord, *, organization_id: int | None = None
    ) -> BuildingRecord | None:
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
                previous_reading=share.previous_reading,
                current_reading=share.current_reading,
                rollover_max=share.rollover_max,
            )
            for share in record.shares
        ]
        return self._create_entity(
            AllocationProfile,
            record,
            ALLOCATION_PROFILE_FIELDS,
            to_allocation_profile_record,
            extra_kwargs={"shares": shares},
        )

    def get_allocation_profile_by_uuid(
        self, public_uuid: str, *, organization_id: int | None = None
    ) -> AllocationProfileRecord | None:
        return self._get_record(
            AllocationProfile,
            to_allocation_profile_record,
            public_uuid=public_uuid,
            organization_id=organization_id,
            options=(selectinload(AllocationProfile.shares),),
        )

    def list_allocation_profiles_for_building(
        self, building_id: int, *, organization_id: int | None = None
    ) -> list[AllocationProfileRecord]:
        return self._list_records(
            AllocationProfile,
            to_allocation_profile_record,
            AllocationProfile.building_id == building_id,
            organization_id=organization_id,
            options=(selectinload(AllocationProfile.shares),),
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
            options=(selectinload(AllocationProfile.shares),),
        )
        if orm is None:
            return None
        orm.shares.clear()
        self.session.flush()
        orm.shares.extend(
            AllocationProfileShare(
                apartment_id=share.apartment_id,
                share_value=share.share_value,
                previous_reading=share.previous_reading,
                current_reading=share.current_reading,
                rollover_max=share.rollover_max,
            )
            for share in shares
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
            options=(selectinload(AllocationProfile.shares),),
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

    def update_lease_payer(
        self, record: LeasePayerRecord, *, organization_id: int | None = None
    ) -> LeasePayerRecord | None:
        return self._update_entity(
            LeasePayer, record, LEASE_PAYER_FIELDS, to_lease_payer_record, organization_id=organization_id
        )

    def delete_lease_payer(self, public_uuid: str, *, organization_id: int | None = None) -> bool:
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
