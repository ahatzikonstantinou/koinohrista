"""Helper persistence operations for occupancy periods, unit join codes, link requests, and address discovery."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import Session

from app.db.models.building import (
    ApartmentOccupancyPeriod,
    Building,
    BuildingLinkRequest,
    UnitJoinCode,
    utcnow,
)
from app.db.models.iam import IamOrganization
from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
    BuildingLinkRequestRecord,
    BuildingRecord,
    UnitJoinCodeRecord,
)
from app.repositories._building_mappers import (
    APARTMENT_OCCUPANCY_PERIOD_FIELDS,
    BUILDING_LINK_REQUEST_FIELDS,
    UNIT_JOIN_CODE_FIELDS,
    to_building_link_request_record,
    to_building_record,
    to_occupancy_period_record,
    to_unit_join_code_record,
)
from app.repositories.base import apply_fields, extract_fields


def find_discoverable_buildings_by_address_key_impl(
    session: Session,
    normalized_address_key: str,
    *,
    country_code: str | None = None,
    exclude_organization_id: int | None = None,
) -> list[BuildingRecord]:
    key = normalized_address_key.strip()
    if not key:
        return []
    stmt = (
        select(Building)
        .join(IamOrganization, Building.organization_id == IamOrganization.id)
        .where(
            Building.normalized_address_key == key,
            Building.is_active.is_(True),
            IamOrganization.is_active.is_(True),
            IamOrganization.allow_address_discovery.is_(True),
        )
    )
    if country_code is not None:
        normalized_country = country_code.strip().upper()
        if not normalized_country:
            return []
        stmt = stmt.where(Building.country_code == normalized_country)
    if exclude_organization_id is not None:
        stmt = stmt.where(Building.organization_id != exclude_organization_id)
    stmt = stmt.order_by(Building.id.asc())
    return [to_building_record(orm) for orm in session.scalars(stmt).all()]


def create_occupancy_period_impl(
    session: Session,
    record: ApartmentOccupancyPeriodRecord,
) -> ApartmentOccupancyPeriodRecord:
    kwargs = extract_fields(record, APARTMENT_OCCUPANCY_PERIOD_FIELDS)
    kwargs["public_uuid"] = record.public_uuid
    kwargs["organization_id"] = record.organization_id
    orm = ApartmentOccupancyPeriod(**kwargs)
    session.add(orm)
    session.flush()
    return to_occupancy_period_record(orm)


def get_occupancy_period_by_uuid_impl(
    session: Session,
    public_uuid: str,
    *,
    organization_id: int,
    building_id: int | None = None,
    apartment_id: int | None = None,
) -> ApartmentOccupancyPeriodRecord | None:
    stmt = select(ApartmentOccupancyPeriod).where(
        ApartmentOccupancyPeriod.public_uuid == public_uuid,
        ApartmentOccupancyPeriod.organization_id == organization_id,
    )
    if building_id is not None:
        stmt = stmt.where(ApartmentOccupancyPeriod.building_id == building_id)
    if apartment_id is not None:
        stmt = stmt.where(ApartmentOccupancyPeriod.apartment_id == apartment_id)
    orm = session.scalar(stmt)
    return None if orm is None else to_occupancy_period_record(orm)


def list_occupancy_periods_for_apartment_impl(
    session: Session,
    apartment_id: int,
    *,
    organization_id: int,
    building_id: int | None = None,
    on_date: date | None = None,
) -> list[ApartmentOccupancyPeriodRecord]:
    stmt = select(ApartmentOccupancyPeriod).where(
        ApartmentOccupancyPeriod.organization_id == organization_id,
        ApartmentOccupancyPeriod.apartment_id == apartment_id,
    )
    if building_id is not None:
        stmt = stmt.where(ApartmentOccupancyPeriod.building_id == building_id)
    if on_date is not None:
        stmt = stmt.where(
            ApartmentOccupancyPeriod.valid_from <= on_date,
            or_(
                ApartmentOccupancyPeriod.valid_to.is_(None),
                ApartmentOccupancyPeriod.valid_to >= on_date,
            ),
        )
    stmt = stmt.order_by(
        ApartmentOccupancyPeriod.valid_from.asc(),
        ApartmentOccupancyPeriod.id.asc(),
    )
    return [to_occupancy_period_record(orm) for orm in session.scalars(stmt).all()]


def list_occupancy_periods_for_building_impl(
    session: Session,
    building_id: int,
    *,
    organization_id: int,
    on_date: date | None = None,
) -> list[ApartmentOccupancyPeriodRecord]:
    stmt = select(ApartmentOccupancyPeriod).where(
        ApartmentOccupancyPeriod.organization_id == organization_id,
        ApartmentOccupancyPeriod.building_id == building_id,
    )
    if on_date is not None:
        stmt = stmt.where(
            ApartmentOccupancyPeriod.valid_from <= on_date,
            or_(
                ApartmentOccupancyPeriod.valid_to.is_(None),
                ApartmentOccupancyPeriod.valid_to >= on_date,
            ),
        )
    stmt = stmt.order_by(
        ApartmentOccupancyPeriod.apartment_id.asc(),
        ApartmentOccupancyPeriod.valid_from.asc(),
        ApartmentOccupancyPeriod.id.asc(),
    )
    return [to_occupancy_period_record(orm) for orm in session.scalars(stmt).all()]


def update_occupancy_period_impl(
    session: Session,
    record: ApartmentOccupancyPeriodRecord,
    *,
    organization_id: int,
) -> ApartmentOccupancyPeriodRecord | None:
    stmt = select(ApartmentOccupancyPeriod).where(
        ApartmentOccupancyPeriod.organization_id == organization_id
    )
    if record.id is not None:
        stmt = stmt.where(ApartmentOccupancyPeriod.id == record.id)
    else:
        stmt = stmt.where(ApartmentOccupancyPeriod.public_uuid == record.public_uuid)
    orm = session.scalar(stmt)
    if orm is None:
        return None
    apply_fields(orm, record, APARTMENT_OCCUPANCY_PERIOD_FIELDS)
    session.flush()
    return to_occupancy_period_record(orm)


def delete_occupancy_period_impl(
    session: Session,
    public_uuid: str,
    *,
    organization_id: int,
) -> bool:
    result = session.execute(
        delete(ApartmentOccupancyPeriod).where(
            ApartmentOccupancyPeriod.public_uuid == public_uuid,
            ApartmentOccupancyPeriod.organization_id == organization_id,
        )
    )
    session.flush()
    return int(result.rowcount or 0) == 1


def create_unit_join_code_impl(
    session: Session,
    record: UnitJoinCodeRecord,
) -> UnitJoinCodeRecord:
    kwargs = extract_fields(record, UNIT_JOIN_CODE_FIELDS)
    kwargs["public_uuid"] = record.public_uuid
    kwargs["organization_id"] = record.organization_id
    orm = UnitJoinCode(**kwargs)
    session.add(orm)
    session.flush()
    return to_unit_join_code_record(orm)


def get_unit_join_code_by_uuid_impl(
    session: Session,
    public_uuid: str,
    *,
    organization_id: int,
    building_id: int | None = None,
) -> UnitJoinCodeRecord | None:
    stmt = select(UnitJoinCode).where(
        UnitJoinCode.public_uuid == public_uuid,
        UnitJoinCode.organization_id == organization_id,
    )
    if building_id is not None:
        stmt = stmt.where(UnitJoinCode.building_id == building_id)
    orm = session.scalar(stmt)
    return None if orm is None else to_unit_join_code_record(orm)


def get_unit_join_code_by_hash_impl(
    session: Session,
    code_hash: str,
    *,
    organization_id: int | None = None,
) -> UnitJoinCodeRecord | None:
    normalized_hash = code_hash.strip().lower()
    if len(normalized_hash) != 64:
        return None
    stmt = select(UnitJoinCode).where(UnitJoinCode.code_hash == normalized_hash)
    if organization_id is not None:
        stmt = stmt.where(UnitJoinCode.organization_id == organization_id)
    orm = session.scalar(stmt)
    return None if orm is None else to_unit_join_code_record(orm)


def list_unit_join_codes_for_apartment_impl(
    session: Session,
    apartment_id: int,
    *,
    organization_id: int,
    building_id: int | None = None,
    active_only: bool = False,
    as_of: datetime | None = None,
) -> list[UnitJoinCodeRecord]:
    stmt = select(UnitJoinCode).where(
        UnitJoinCode.organization_id == organization_id,
        UnitJoinCode.apartment_id == apartment_id,
    )
    if building_id is not None:
        stmt = stmt.where(UnitJoinCode.building_id == building_id)
    if active_only:
        ref_time = utcnow() if as_of is None else as_of
        stmt = stmt.where(
            UnitJoinCode.used_at.is_(None),
            UnitJoinCode.revoked_at.is_(None),
            UnitJoinCode.expires_at > ref_time,
        )
    stmt = stmt.order_by(UnitJoinCode.created_at.desc(), UnitJoinCode.id.desc())
    return [to_unit_join_code_record(orm) for orm in session.scalars(stmt).all()]


def consume_unit_join_code_impl(
    session: Session,
    public_uuid: str,
    *,
    used_by_user_id: int,
    used_at: datetime | None = None,
    organization_id: int | None = None,
) -> UnitJoinCodeRecord | None:
    ref_time = utcnow() if used_at is None else used_at
    criteria: list[Any] = [
        UnitJoinCode.public_uuid == public_uuid,
        UnitJoinCode.used_at.is_(None),
        UnitJoinCode.revoked_at.is_(None),
        UnitJoinCode.expires_at > ref_time,
    ]
    if organization_id is not None:
        criteria.append(UnitJoinCode.organization_id == organization_id)
    session.flush()
    result = session.execute(
        update(UnitJoinCode)
        .where(*criteria)
        .values(used_at=ref_time, used_by_user_id=used_by_user_id)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        return None
    orm = session.scalars(
        select(UnitJoinCode)
        .where(UnitJoinCode.public_uuid == public_uuid)
        .execution_options(populate_existing=True)
    ).one()
    return to_unit_join_code_record(orm)


def revoke_unit_join_code_impl(
    session: Session,
    public_uuid: str,
    *,
    organization_id: int,
    revoked_at: datetime | None = None,
) -> UnitJoinCodeRecord | None:
    ref_time = utcnow() if revoked_at is None else revoked_at
    stmt = select(UnitJoinCode).where(
        UnitJoinCode.public_uuid == public_uuid,
        UnitJoinCode.organization_id == organization_id,
    )
    orm = session.scalar(stmt)
    if orm is None or orm.used_at is not None:
        return None
    if orm.revoked_at is None:
        orm.revoked_at = ref_time
        session.flush()
    return to_unit_join_code_record(orm)


def create_building_link_request_impl(
    session: Session,
    record: BuildingLinkRequestRecord,
) -> BuildingLinkRequestRecord:
    kwargs = extract_fields(record, BUILDING_LINK_REQUEST_FIELDS)
    kwargs["public_uuid"] = record.public_uuid
    kwargs["organization_id"] = record.organization_id
    orm = BuildingLinkRequest(**kwargs)
    session.add(orm)
    session.flush()
    return to_building_link_request_record(orm)


def get_building_link_request_by_uuid_impl(
    session: Session,
    public_uuid: str,
    *,
    organization_id: int | None = None,
    building_id: int | None = None,
) -> BuildingLinkRequestRecord | None:
    stmt = select(BuildingLinkRequest).where(BuildingLinkRequest.public_uuid == public_uuid)
    if organization_id is not None:
        stmt = stmt.where(BuildingLinkRequest.organization_id == organization_id)
    if building_id is not None:
        stmt = stmt.where(BuildingLinkRequest.building_id == building_id)
    orm = session.scalar(stmt)
    return None if orm is None else to_building_link_request_record(orm)


def list_building_link_requests_impl(
    session: Session,
    building_id: int,
    *,
    organization_id: int,
    status: str | None = None,
) -> list[BuildingLinkRequestRecord]:
    stmt = select(BuildingLinkRequest).where(
        BuildingLinkRequest.organization_id == organization_id,
        BuildingLinkRequest.building_id == building_id,
    )
    if status is not None:
        stmt = stmt.where(BuildingLinkRequest.status == status)
    stmt = stmt.order_by(BuildingLinkRequest.created_at.desc(), BuildingLinkRequest.id.desc())
    return [to_building_link_request_record(orm) for orm in session.scalars(stmt).all()]


def list_building_link_requests_by_requester_impl(
    session: Session,
    requester_user_id: int,
    *,
    status: str | None = None,
) -> list[BuildingLinkRequestRecord]:
    stmt = select(BuildingLinkRequest).where(
        BuildingLinkRequest.requester_user_id == requester_user_id
    )
    if status is not None:
        stmt = stmt.where(BuildingLinkRequest.status == status)
    stmt = stmt.order_by(BuildingLinkRequest.created_at.desc(), BuildingLinkRequest.id.desc())
    return [to_building_link_request_record(orm) for orm in session.scalars(stmt).all()]


def update_building_link_request_impl(
    session: Session,
    record: BuildingLinkRequestRecord,
    *,
    organization_id: int | None = None,
) -> BuildingLinkRequestRecord | None:
    stmt = select(BuildingLinkRequest)
    if record.id is not None:
        stmt = stmt.where(BuildingLinkRequest.id == record.id)
    else:
        stmt = stmt.where(BuildingLinkRequest.public_uuid == record.public_uuid)
    if organization_id is not None:
        stmt = stmt.where(BuildingLinkRequest.organization_id == organization_id)
    orm = session.scalar(stmt)
    if orm is None:
        return None
    apply_fields(orm, record, BUILDING_LINK_REQUEST_FIELDS)
    session.flush()
    return to_building_link_request_record(orm)
