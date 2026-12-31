from __future__ import annotations

import inspect
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import Engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import ExpenseBill, IamOrganization, IamUser
from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingLinkRequestRecord,
    BuildingRecord,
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
from app.domain.ledger import CommonChargeStatementRecord
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.interfaces import BuildingRepositoryPort
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository


def test_building_repository_conforms_to_port(db_session: Session) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    assert isinstance(repo, BuildingRepositoryPort)


def test_building_repository_method_signatures_match_port() -> None:
    protocol_methods = {
        name
        for name, value in BuildingRepositoryPort.__dict__.items()
        if not name.startswith("_") and callable(value)
    }
    assert len(protocol_methods) == 91
    assert "count_buildings" in protocol_methods
    assert "find_discoverable_buildings_by_address_key" in protocol_methods
    assert "create_occupancy_period" in protocol_methods
    assert "list_occupancy_periods_for_building" in protocol_methods
    assert "create_unit_join_code" in protocol_methods
    assert "consume_unit_join_code" in protocol_methods
    assert "create_building_link_request" in protocol_methods
    assert "get_oil_purchase_by_expense_bill_id" in protocol_methods
    assert "update_oil_tank_balance" in protocol_methods
    assert "list_oil_tank_balances_for_purchase" in protocol_methods
    assert "list_oil_tank_balances_for_purchases" in protocol_methods
    assert "create_building_task" in protocol_methods
    assert "replace_oil_purchase_allocations" in protocol_methods
    assert "list_oil_purchase_allocations_for_purchases" in protocol_methods
    assert "create_oil_tank_settlement" in protocol_methods
    assert "replace_oil_tank_settlement_payers" in protocol_methods
    assert "create_reserve_fund_entry" in protocol_methods
    assert "list_reserve_fund_entries" in protocol_methods
    assert "on_date" in inspect.signature(
        BuildingRepositoryPort.list_unit_owners_for_apartment
    ).parameters
    for method_name in sorted(protocol_methods):
        port_sig = inspect.signature(getattr(BuildingRepositoryPort, method_name))
        impl_sig = inspect.signature(getattr(SQLAlchemyBuildingRepository, method_name))
        assert list(impl_sig.parameters.keys()) == list(port_sig.parameters.keys()), method_name
        for param_name, port_param in port_sig.parameters.items():
            impl_param = impl_sig.parameters[param_name]
            assert impl_param.kind == port_param.kind, f"{method_name}.{param_name}"
            assert impl_param.default == port_param.default, f"{method_name}.{param_name}"


def test_building_crud_immutability_and_tenant_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)

    created_10 = repo.create_building(
        BuildingRecord(
            name="Ευδόξου 26",
            organization_id=default_org.id,
            city="Αθήνα",
            address="Ευδόξου 26",
            module_overrides={"has_oil_tank": True},
            initial_reserve_fund=Decimal("500.0000"),
        )
    )
    created_20 = repo.create_building(
        BuildingRecord(
            name="Ποσειδώνος 65",
            organization_id=second_org.id,
            city="Αθήνα",
            includes_utilities=False,
            is_active=False,
        )
    )
    db_session.commit()

    assert created_10.id is not None
    assert created_10.created_at is not None
    assert created_10.has_oil_tank is True
    assert created_20.id is not None

    with pytest.raises(FrozenInstanceError):
        created_10.name = "Changed"  # type: ignore[misc]

    # Mutating returned dict copy must not leak into subsequent reads
    created_10.module_overrides["has_oil_tank"] = False
    refetched = repo.get_building_by_id(created_10.id, organization_id=default_org.id)
    assert refetched is not None
    assert refetched.has_oil_tank is True

    # Tenant isolation on reads
    assert repo.get_building_by_id(created_10.id, organization_id=second_org.id) is None
    assert repo.get_building_by_uuid(created_10.public_uuid, organization_id=second_org.id) is None
    assert (
        repo.get_building_by_uuid(created_10.public_uuid, organization_id=default_org.id)
        == refetched
    )

    # Active filter & tenant filter on list
    assert [b.name for b in repo.list_buildings(organization_id=default_org.id)] == ["Ευδόξου 26"]
    assert repo.list_buildings(organization_id=second_org.id, active_only=True) == []
    assert [
        b.name for b in repo.list_buildings(organization_id=second_org.id, active_only=False)
    ] == ["Ποσειδώνος 65"]

    # Tenant isolation on update & delete
    cross_tenant_update = repo.update_building(
        replace(refetched, city="Θεσσαλονίκη"),
        organization_id=second_org.id,
    )
    assert cross_tenant_update is None
    assert repo.delete_building(created_10.public_uuid, organization_id=second_org.id) is False

    updated = repo.update_building(
        replace(refetched, city="Πειραιάς", module_overrides={"has_oil_tank": False}),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert updated is not None
    assert updated.city == "Πειραιάς"
    assert updated.has_oil_tank is False

    assert repo.delete_building(created_20.public_uuid, organization_id=second_org.id) is True
    db_session.commit()
    assert repo.get_building_by_id(created_20.id) is None


def test_building_jurisdiction_round_trip_and_organization_defaults_do_not_mutate_it(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    first = repo.create_building(
        BuildingRecord(
            name="Κτήριο Κύπρου",
            organization_id=default_org.id,
            country_code="CY",
            subdivision="Nicosia",
            locality="Strovolos",
            time_zone="Asia/Nicosia",
            jurisdiction_source="override",
            jurisdiction_effective_from=date(2026, 1, 1),
            policy_version="cy-residential-v2",
        )
    )
    second = repo.create_building(
        BuildingRecord(
            name="Κτήριο Μάλτας",
            organization_id=second_org.id,
            country_code="MT",
            subdivision="Northern Harbour",
            locality="Sliema",
            time_zone="Europe/Malta",
            jurisdiction_source="address",
            jurisdiction_effective_from=date(2026, 2, 1),
            policy_version="mt-residential-v1",
        )
    )
    db_session.commit()

    default_org.property_country_code = "GR"
    default_org.property_subdivision = "Attica"
    default_org.property_time_zone = "Europe/Athens"
    second_org.property_country_code = "CY"
    second_org.property_subdivision = "Limassol"
    second_org.property_time_zone = "Asia/Nicosia"
    db_session.commit()

    first_read = repo.get_building_by_uuid(first.public_uuid, organization_id=default_org.id)
    second_read = repo.get_building_by_uuid(second.public_uuid, organization_id=second_org.id)
    assert first_read is not None and second_read is not None
    assert first_read.country_code == "CY"
    assert first_read.subdivision == "Nicosia"
    assert first_read.locality == "Strovolos"
    assert first_read.time_zone == "Asia/Nicosia"
    assert first_read.jurisdiction_source == "override"
    assert first_read.jurisdiction_effective_from == date(2026, 1, 1)
    assert first_read.policy_version == "cy-residential-v2"
    assert second_read.country_code == "MT"
    assert second_read.subdivision == "Northern Harbour"
    assert second_read.locality == "Sliema"
    assert second_read.time_zone == "Europe/Malta"
    assert second_read.jurisdiction_source == "address"
    assert second_read.policy_version == "mt-residential-v1"
    assert repo.get_building_by_uuid(first.public_uuid, organization_id=second_org.id) is None


def test_apartment_and_unit_owner_crud_and_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(BuildingRecord(name="Ευδόξου 26", organization_id=default_org.id))
    assert building.id is not None

    apt1 = repo.create_apartment(
        ApartmentRecord(
            building_id=building.id,
            organization_id=default_org.id,
            name="Ισόγειο",
            floor="0",
            sqm=Decimal("65.5000"),
        )
    )
    apt2 = repo.create_apartment(
        ApartmentRecord(
            building_id=building.id,
            organization_id=default_org.id,
            name="Γκαράζ 1",
            is_active=False,
        )
    )
    db_session.commit()
    assert apt1.id is not None and apt2.id is not None

    assert repo.get_apartment_by_id(apt1.id, organization_id=default_org.id) is not None
    assert repo.get_apartment_by_id(apt1.id, organization_id=second_org.id) is None
    assert repo.get_apartment_by_uuid(apt1.public_uuid, organization_id=second_org.id) is None
    assert [a.name for a in repo.list_apartments_for_building(building.id)] == ["Ισόγειο"]
    assert [
        a.name for a in repo.list_apartments_for_building(building.id, active_only=False)
    ] == ["Ισόγειο", "Γκαράζ 1"]

    updated_apt = repo.update_apartment(
        replace(apt1, occupant_count=3, unit_mode="hybrid"),
        organization_id=default_org.id,
    )
    assert updated_apt is not None
    assert updated_apt.occupant_count == 3
    assert updated_apt.unit_mode == "hybrid"

    owner1 = repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt1.id,
            organization_id=default_org.id,
            owner_name="Χατζηκωνσταντίνου Αντώνης",
            ownership_share_pct=Decimal("60.0000"),
        )
    )
    owner2 = repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt1.id,
            organization_id=default_org.id,
            owner_name="Χατζηκωνσταντίνου Αχιλλέας",
            ownership_share_pct=Decimal("40.0000"),
            is_active=False,
        )
    )
    db_session.commit()

    assert repo.get_unit_owner_by_uuid(owner1.public_uuid, organization_id=second_org.id) is None
    assert len(repo.list_unit_owners_for_apartment(apt1.id, active_only=True)) == 1
    assert len(repo.list_unit_owners_for_apartment(apt1.id, active_only=False)) == 2

    updated_owner = repo.update_unit_owner(
        replace(owner2, is_active=True, preferred_currency="EUR"),
        organization_id=default_org.id,
    )
    assert updated_owner is not None
    assert updated_owner.is_active is True
    assert repo.delete_unit_owner(owner2.public_uuid, organization_id=default_org.id) is True
    assert repo.delete_apartment(apt2.public_uuid, organization_id=default_org.id) is True
    db_session.commit()


def test_apartment_country_agnostic_json_roundtrip_and_isolation(
    db_session: Session,
    default_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(
        BuildingRecord(name="Πολυκατοικία ΚΑΕΚ", organization_id=default_org.id)
    )
    assert building.id is not None

    input_identifiers = {"kaek": "050123456789/0/1", "atak": "12345678901"}
    created = repo.create_apartment(
        ApartmentRecord(
            building_id=building.id,
            organization_id=default_org.id,
            name="Α1",
            property_identifiers=input_identifiers,
        )
    )
    # Mutating caller dicts after creation must not affect persisted data
    input_identifiers["kaek"] = "CALLER_MUTATED"
    db_session.commit()
    assert created.id is not None

    # Mutating returned domain record dicts (including nested dicts) must not leak
    created.property_identifiers["kaek"] = "RETURNED_MUTATED"

    fetched = repo.get_apartment_by_id(created.id, organization_id=default_org.id)
    assert fetched is not None
    assert fetched.property_identifiers == {"kaek": "050123456789/0/1", "atak": "12345678901"}

    updated = repo.update_apartment(
        replace(
            fetched,
            property_identifiers={"kaek": "050123456789/0/2"},
        ),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert updated is not None
    refetched = repo.get_apartment_by_uuid(created.public_uuid, organization_id=default_org.id)
    assert refetched is not None
    assert refetched.property_identifiers == {"kaek": "050123456789/0/2"}

def test_unit_owner_temporal_queries_and_constraints(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(
        BuildingRecord(name="Ιστορικό Κτήριο", organization_id=default_org.id)
    )
    assert building.id is not None
    apt = repo.create_apartment(
        ApartmentRecord(building_id=building.id, organization_id=default_org.id, name="Β1")
    )
    db_session.commit()
    assert apt.id is not None

    # Open-ended initial co-owner (null valid_from/valid_to)
    open_owner = repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt.id,
            organization_id=default_org.id,
            owner_name="Διαρκής Ιδιοκτήτης",
            ownership_share_pct=Decimal("50.0000"),
            ownership_type="bare_ownership",
            acquisition_reason="initial",
        )
    )
    # Historical owner (inactive now, active between 2020-01-01 and 2025-12-31)
    past_owner = repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt.id,
            organization_id=default_org.id,
            owner_name="Παλιός Επικαρπωτής",
            ownership_share_pct=Decimal("50.0000"),
            ownership_type="usufruct",
            valid_from=date(2020, 1, 1),
            valid_to=date(2025, 12, 31),
            acquisition_reason="inheritance",
            deed_reference="Συμβ. 1024/2020",
            is_active=False,
        )
    )
    # Current successor starting 2026-01-01
    current_owner = repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt.id,
            organization_id=default_org.id,
            owner_name="Νέος Κληρονόμος",
            ownership_share_pct=Decimal("50.0000"),
            ownership_type="full_ownership",
            valid_from=date(2026, 1, 1),
            valid_to=None,
            acquisition_reason="purchase",
            deed_reference="Συμβ. 5500/2026",
            is_active=True,
        )
    )
    db_session.commit()

    assert open_owner.is_current is True
    assert past_owner.is_current is False
    assert past_owner.deed_reference == "Συμβ. 1024/2020"
    assert current_owner.valid_from == date(2026, 1, 1)
    assert current_owner.acquisition_reason == "purchase"

    # Without on_date: active_only=True returns open_owner + current_owner
    assert [
        o.owner_name
        for o in repo.list_unit_owners_for_apartment(apt.id, organization_id=default_org.id)
    ] == ["Διαρκής Ιδιοκτήτης", "Νέος Κληρονόμος"]

    # Temporal on 2025-12-31 (inclusive boundary) with active_only=False -> open + past
    assert [
        o.owner_name
        for o in repo.list_unit_owners_for_apartment(
            apt.id, organization_id=default_org.id, active_only=False, on_date=date(2025, 12, 31)
        )
    ] == ["Διαρκής Ιδιοκτήτης", "Παλιός Επικαρπωτής"]

    # Temporal on 2025-12-31 with active_only=True -> open only (past is inactive, current starts later)
    assert [
        o.owner_name
        for o in repo.list_unit_owners_for_apartment(
            apt.id, organization_id=default_org.id, active_only=True, on_date=date(2025, 12, 31)
        )
    ] == ["Διαρκής Ιδιοκτήτης"]

    # Temporal on 2026-01-01 (inclusive start boundary) -> open + current
    assert [
        o.owner_name
        for o in repo.list_unit_owners_for_apartment(
            apt.id, organization_id=default_org.id, active_only=False, on_date=date(2026, 1, 1)
        )
    ] == ["Διαρκής Ιδιοκτήτης", "Νέος Κληρονόμος"]

    # Tenant isolation with on_date
    assert (
        repo.list_unit_owners_for_apartment(
            apt.id, organization_id=second_org.id, active_only=False, on_date=date(2026, 1, 1)
        )
        == []
    )

    # DB constraint enforcement via repository
    invalid_cases = [
        UnitOwnerRecord(
            apartment_id=apt.id,
            organization_id=default_org.id,
            owner_name="Άκυρος Τύπος",
            ownership_type="co_owner",
        ),
        UnitOwnerRecord(
            apartment_id=apt.id,
            organization_id=default_org.id,
            owner_name="Άκυρη Αιτία",
            acquisition_reason="lottery",
        ),
        UnitOwnerRecord(
            apartment_id=apt.id,
            organization_id=default_org.id,
            owner_name="Άκυρες Ημερομηνίες",
            valid_from=date(2026, 5, 10),
            valid_to=date(2026, 5, 9),
        ),
    ]
    for bad_record in invalid_cases:
        with pytest.raises(IntegrityError):
            repo.create_unit_owner(bad_record)
        db_session.rollback()


def test_allocation_profiles_eager_loading_and_share_replacement(
    db_session: Session,
    db_engine: Engine,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(BuildingRecord(name="Κτήριο Α", organization_id=default_org.id))
    assert building.id is not None

    apts = [
        repo.create_apartment(
            ApartmentRecord(
                building_id=building.id,
                organization_id=default_org.id,
                name=f"Διαμ {i}",
            )
        )
        for i in range(1, 5)
    ]
    db_session.flush()
    apt_ids = [a.id for a in apts if a.id is not None]

    for idx in range(3):
        repo.create_allocation_profile(
            AllocationProfileRecord(
                building_id=building.id,
                organization_id=default_org.id,
                name=f"Προφίλ {idx}",
                code=f"p{idx}",
                is_default=(idx == 0),
                shares=tuple(
                    AllocationProfileShareRecord(
                        apartment_id=aid,
                        share_value=Decimal("25.0000"),
                    )
                    for aid in apt_ids
                ),
            )
        )
    db_session.commit()

    # Count SQL statements during list_allocation_profiles_for_building (must be <= 2: profiles + selectinload shares)
    query_count = 0

    def _count_queries(*_args: object) -> None:
        nonlocal query_count
        query_count += 1

    event.listen(db_engine, "before_cursor_execute", _count_queries)
    try:
        profiles = repo.list_allocation_profiles_for_building(
            building.id, organization_id=default_org.id
        )
    finally:
        event.remove(db_engine, "before_cursor_execute", _count_queries)

    assert len(profiles) == 3
    assert query_count == 3  # 1 profiles + 1 selectinload shares + 1 selectinload submeter_participants
    assert all(len(p.shares) == 4 for p in profiles)

    first = profiles[0]
    assert first.id is not None
    # Tenant isolation & share replacement (including overlapping apartment_ids)
    assert (
        repo.replace_allocation_profile_shares(
            first.id,
            [AllocationProfileShareRecord(apartment_id=apt_ids[0], share_value=Decimal("100.0000"))],
            organization_id=second_org.id,
        )
        is None
    )
    replaced = repo.replace_allocation_profile_shares(
        first.id,
        [
            AllocationProfileShareRecord(apartment_id=apt_ids[0], share_value=Decimal("60.0000")),
            AllocationProfileShareRecord(apartment_id=apt_ids[1], share_value=Decimal("40.0000")),
        ],
        organization_id=default_org.id,
    )
    db_session.commit()
    assert replaced is not None
    assert [(s.apartment_id, s.share_value) for s in replaced.shares] == [
        (apt_ids[0], Decimal("60.0000")),
        (apt_ids[1], Decimal("40.0000")),
    ]

    fetched = repo.get_allocation_profile_by_uuid(first.public_uuid, organization_id=default_org.id)
    db_session.close()
    # Immutable domain records work after session close with zero lazy-load dependency
    assert fetched is not None
    assert len(fetched.shares) == 2


def test_allocation_profile_delete(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(BuildingRecord(name="Κτήριο Β", organization_id=default_org.id))
    assert building.id is not None
    profile = repo.create_allocation_profile(
        AllocationProfileRecord(
            building_id=building.id,
            organization_id=default_org.id,
            name="Γενικά",
        )
    )
    db_session.commit()
    assert repo.delete_allocation_profile(profile.public_uuid, organization_id=second_org.id) is False
    assert repo.delete_allocation_profile(profile.public_uuid, organization_id=default_org.id) is True
    db_session.commit()
    assert repo.get_allocation_profile_by_uuid(profile.public_uuid) is None


def test_leases_active_date_filtering_and_lease_payers(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    b1 = repo.create_building(BuildingRecord(name="Κτήριο 1", organization_id=default_org.id))
    b2 = repo.create_building(BuildingRecord(name="Κτήριο 2", organization_id=default_org.id))
    assert b1.id is not None and b2.id is not None

    apt1 = repo.create_apartment(
        ApartmentRecord(building_id=b1.id, organization_id=default_org.id, name="1ος")
    )
    apt2 = repo.create_apartment(
        ApartmentRecord(building_id=b2.id, organization_id=default_org.id, name="2ος")
    )
    assert apt1.id is not None and apt2.id is not None

    past_lease = repo.create_lease(
        LeaseRecord(
            apartment_id=apt1.id,
            organization_id=default_org.id,
            tenant_name="Παλιός Ένοικος",
            start_date=date(2025, 1, 1),
            end_date=date(2025, 12, 31),
            monthly_rent=Decimal("400.0000"),
        )
    )
    current_lease = repo.create_lease(
        LeaseRecord(
            apartment_id=apt1.id,
            organization_id=default_org.id,
            tenant_name="Κοσσίδας Γιώργος",
            start_date=date(2026, 2, 1),
            end_date=None,
            monthly_rent=Decimal("450.0000"),
            salutation_gender="κύριος",
        )
    )
    inactive_lease = repo.create_lease(
        LeaseRecord(
            apartment_id=apt1.id,
            organization_id=default_org.id,
            tenant_name="Ακυρωμένο",
            start_date=date(2026, 1, 1),
            is_active=False,
        )
    )
    other_building_lease = repo.create_lease(
        LeaseRecord(
            apartment_id=apt2.id,
            organization_id=default_org.id,
            tenant_name="Άλλο Κτήριο",
            start_date=date(2026, 1, 1),
        )
    )
    db_session.commit()
    assert current_lease.id is not None and past_lease.id is not None

    assert repo.get_lease_by_id(current_lease.id, organization_id=second_org.id) is None
    assert repo.get_lease_by_uuid(current_lease.public_uuid, organization_id=default_org.id) is not None
    assert len(repo.list_leases_for_apartment(apt1.id, organization_id=default_org.id)) == 3

    # Active leases on 2025-06-01 -> past_lease only
    assert [
        l.tenant_name
        for l in repo.get_active_leases_for_building(
            b1.id, on_date=date(2025, 6, 1), organization_id=default_org.id
        )
    ] == ["Παλιός Ένοικος"]
    # Active leases on 2026-01-15 -> none (gap between past_lease and current_lease; inactive excluded)
    assert (
        repo.get_active_leases_for_building(
            b1.id, on_date=date(2026, 1, 15), organization_id=default_org.id
        )
        == []
    )
    # Active leases on 2026-02-01 -> current_lease only (boundary start_date == on_date)
    assert [
        l.tenant_name
        for l in repo.get_active_leases_for_building(
            b1.id, on_date=date(2026, 2, 1), organization_id=default_org.id
        )
    ] == ["Κοσσίδας Γιώργος"]
    # Without on_date -> all is_active=True leases in b1 (excludes other building and inactive)
    assert len(repo.get_active_leases_for_building(b1.id, organization_id=default_org.id)) == 2
    assert other_building_lease.id is not None and inactive_lease.id is not None

    updated_lease = repo.update_lease(
        replace(current_lease, monthly_rent=Decimal("475.0000")),
        organization_id=default_org.id,
    )
    assert updated_lease is not None
    assert updated_lease.monthly_rent == Decimal("475.0000")

    # Lease Payers
    p1 = repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=current_lease.id,
            organization_id=default_org.id,
            payer_name="Κοσσίδας Γιώργος",
            split_type="percentage",
            split_value=Decimal("70.0000"),
            valid_from=date(2026, 2, 1),
            valid_to=date(2026, 7, 1),
        )
    )
    p2 = repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=current_lease.id,
            organization_id=default_org.id,
            payer_name="Δήμος / Επίδομα",
            payer_role="third_party",
            split_type="percentage",
            split_value=Decimal("30.0000"),
            valid_from=date(2026, 7, 1),
            is_active=False,
        )
    )
    db_session.commit()

    assert repo.get_lease_payer_by_uuid(p1.public_uuid, organization_id=second_org.id) is None
    assert len(repo.list_lease_payers(current_lease.id, active_only=True)) == 1
    assert len(repo.list_lease_payers(current_lease.id, active_only=False)) == 2
    payers = repo.list_lease_payers(current_lease.id, active_only=False)
    assert [payer.payer_name for payer in payers if payer.is_valid_on(date(2026, 6, 30))] == [
        p1.payer_name
    ]
    assert [payer.payer_name for payer in payers if payer.is_valid_on(date(2026, 7, 1))] == [
        p2.payer_name
    ]
    assert p1.valid_to == date(2026, 7, 1)
    assert p2.valid_to is None
    updated_p2 = repo.update_lease_payer(
        replace(p2, is_active=True),
        organization_id=default_org.id,
    )
    assert updated_p2 is not None and updated_p2.is_active is True
    assert repo.delete_lease_payer(p2.public_uuid, organization_id=default_org.id) is True
    assert repo.delete_lease(past_lease.public_uuid, organization_id=default_org.id) is True
    db_session.commit()


def test_oil_tank_balances_and_oil_purchases(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(BuildingRecord(name="Ευδόξου 26", organization_id=default_org.id))
    assert building.id is not None

    purchase = repo.create_oil_purchase(
        OilPurchaseRecord(
            building_id=building.id,
            organization_id=default_org.id,
            purchase_date=date(2026, 1, 10),
            liters=Decimal("1000.0000"),
            price_per_liter=Decimal("1.2500"),
            total_cost=Decimal("1250.0000"),
            supplier_name="ΕΛΙΝ",
            billing_year=2026,
            billing_month=1,
            remaining_liters=Decimal("1000.0000"),
        )
    )
    db_session.flush()
    assert purchase.id is not None

    bal1 = repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            building_id=building.id,
            organization_id=default_org.id,
            measured_at=datetime(2026, 1, 10, 12, 0, tzinfo=timezone.utc),
            level_cm=Decimal("80.0000"),
            liters=Decimal("1200.0000"),
            unit_price=Decimal("1.2500"),
            estimated_value=Decimal("1500.0000"),
            measurement_type="periodic",
            reference_purchase_id=purchase.id,
        )
    )
    bal2 = repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            building_id=building.id,
            organization_id=default_org.id,
            measured_at=datetime(2026, 2, 1, 9, 0, tzinfo=timezone.utc),
            liters=Decimal("600.0000"),
            estimated_value=Decimal("750.0000"),
            measurement_type="move_out",
        )
    )
    db_session.commit()

    assert (
        repo.get_oil_tank_balance_by_uuid(bal1.public_uuid, organization_id=second_org.id) is None
    )
    assert len(repo.list_oil_tank_balances(building.id, organization_id=default_org.id)) == 2
    assert [
        b.public_uuid
        for b in repo.list_oil_tank_balances(
            building.id, measurement_type="move_out", organization_id=default_org.id
        )
    ] == [bal2.public_uuid]

    assert repo.get_oil_purchase_by_uuid(purchase.public_uuid, organization_id=second_org.id) is None
    assert (
        len(
            repo.list_oil_purchases(
                building.id, billing_year=2026, billing_month=1, organization_id=default_org.id
            )
        )
        == 1
    )
    assert (
        repo.list_oil_purchases(
            building.id, billing_year=2026, billing_month=2, organization_id=default_org.id
        )
        == []
    )

    updated_purchase = repo.update_oil_purchase(
        replace(purchase, remaining_liters=Decimal("400.0000"), invoice_number="INV-2026-01"),
        organization_id=default_org.id,
    )
    assert updated_purchase is not None
    assert updated_purchase.remaining_liters == Decimal("400.0000")
    assert updated_purchase.invoice_number == "INV-2026-01"
    assert repo.delete_oil_purchase(purchase.public_uuid, organization_id=default_org.id) is True
    db_session.commit()
    assert repo.get_oil_purchase_by_uuid(purchase.public_uuid) is None


def test_building_and_unit_owner_iban_crypto_roundtrip(
    db_session: Session,
    default_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)

    building = repo.create_building(
        BuildingRecord(
            name="Ευδόξου Crypto",
            organization_id=default_org.id,
            iban_encrypted="gAAAAAB_building_cipher_v1",
            iban_hmac="a" * 64,
        )
    )
    db_session.flush()
    assert building.id is not None
    assert building.iban_encrypted == "gAAAAAB_building_cipher_v1"
    assert building.iban_hmac == "a" * 64

    fetched_building = repo.get_building_by_id(building.id, organization_id=default_org.id)
    assert fetched_building is not None
    assert fetched_building.iban_encrypted == "gAAAAAB_building_cipher_v1"
    assert fetched_building.iban_hmac == "a" * 64

    updated_building = repo.update_building(
        replace(
            fetched_building,
            iban_encrypted="gAAAAAB_building_cipher_v2",
            iban_hmac="b" * 64,
        ),
        organization_id=default_org.id,
    )
    assert updated_building is not None
    assert updated_building.iban_encrypted == "gAAAAAB_building_cipher_v2"
    assert updated_building.iban_hmac == "b" * 64

    apt = repo.create_apartment(
        ApartmentRecord(
            building_id=building.id,
            organization_id=default_org.id,
            name="Β1",
        )
    )
    db_session.flush()
    assert apt.id is not None

    owner = repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt.id,
            organization_id=default_org.id,
            owner_name="Παπαδόπουλος Νίκος",
            payout_iban_encrypted="gAAAAAB_owner_cipher_v1",
            payout_iban_hmac="c" * 64,
        )
    )
    db_session.commit()

    fetched_owner = repo.get_unit_owner_by_uuid(owner.public_uuid, organization_id=default_org.id)
    assert fetched_owner is not None
    assert fetched_owner.payout_iban_encrypted == "gAAAAAB_owner_cipher_v1"
    assert fetched_owner.payout_iban_hmac == "c" * 64

    listed_owners = repo.list_unit_owners_for_apartment(apt.id, organization_id=default_org.id)
    assert len(listed_owners) == 1
    assert listed_owners[0].payout_iban_encrypted == "gAAAAAB_owner_cipher_v1"
    assert listed_owners[0].payout_iban_hmac == "c" * 64

    updated_owner = repo.update_unit_owner(
        replace(
            fetched_owner,
            payout_iban_encrypted="gAAAAAB_owner_cipher_v2",
            payout_iban_hmac="d" * 64,
        ),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert updated_owner is not None
    assert updated_owner.payout_iban_encrypted == "gAAAAAB_owner_cipher_v2"
    assert updated_owner.payout_iban_hmac == "d" * 64

    cleared_owner = repo.update_unit_owner(
        replace(updated_owner, payout_iban_encrypted=None, payout_iban_hmac=None),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert cleared_owner is not None
    assert cleared_owner.payout_iban_encrypted is None
    assert cleared_owner.payout_iban_hmac is None


def test_oil_purchase_allocations_crud_batch_and_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(BuildingRecord(name="Πετρέλαιο 1", organization_id=default_org.id))
    assert building.id is not None
    apt1 = repo.create_apartment(
        ApartmentRecord(building_id=building.id, organization_id=default_org.id, name="Α1")
    )
    apt2 = repo.create_apartment(
        ApartmentRecord(building_id=building.id, organization_id=default_org.id, name="Α2")
    )
    assert apt1.id is not None and apt2.id is not None

    p1 = repo.create_oil_purchase(
        OilPurchaseRecord(
            building_id=building.id,
            organization_id=default_org.id,
            purchase_date=date(2026, 1, 5),
            liters=Decimal("500.0000"),
            price_per_liter=Decimal("1.2000"),
            total_cost=Decimal("600.0000"),
        )
    )
    p2 = repo.create_oil_purchase(
        OilPurchaseRecord(
            building_id=building.id,
            organization_id=default_org.id,
            purchase_date=date(2026, 2, 5),
            liters=Decimal("400.0000"),
            price_per_liter=Decimal("1.2500"),
            total_cost=Decimal("500.0000"),
        )
    )
    db_session.commit()
    assert p1.id is not None and p2.id is not None

    a1 = repo.create_oil_purchase_allocation(
        OilPurchaseAllocationRecord(
            organization_id=default_org.id,
            oil_purchase_id=p1.id,
            apartment_id=apt1.id,
            share_pct=Decimal("60.0000"),
            allocated_liters=Decimal("300.0000"),
            allocated_amount=Decimal("360.0000"),
        )
    )
    assert a1.id is not None

    # Cross-tenant create rejected
    with pytest.raises(ValueError, match="outside the organization scope"):
        repo.create_oil_purchase_allocation(
            OilPurchaseAllocationRecord(
                organization_id=second_org.id,
                oil_purchase_id=p1.id,
                apartment_id=apt2.id,
                share_pct=Decimal("40.0000"),
            )
        )

    # Cross-tenant replace returns None; mismatched child org raises ValueError
    assert (
        repo.replace_oil_purchase_allocations(
            p1.id,
            [],
            organization_id=second_org.id,
        )
        is None
    )
    with pytest.raises(ValueError, match="does not match purchase scope"):
        repo.replace_oil_purchase_allocations(
            p1.id,
            [
                OilPurchaseAllocationRecord(
                    organization_id=second_org.id,
                    oil_purchase_id=p1.id,
                    apartment_id=apt1.id,
                    share_pct=Decimal("100.0000"),
                )
            ],
            organization_id=default_org.id,
        )

    replaced_p1 = repo.replace_oil_purchase_allocations(
        p1.id,
        [
            OilPurchaseAllocationRecord(
                organization_id=default_org.id,
                oil_purchase_id=p1.id,
                apartment_id=apt1.id,
                share_pct=Decimal("55.0000"),
                allocated_liters=Decimal("275.0000"),
                allocated_amount=Decimal("330.0000"),
            ),
            OilPurchaseAllocationRecord(
                organization_id=default_org.id,
                oil_purchase_id=p1.id,
                apartment_id=apt2.id,
                share_pct=Decimal("45.0000"),
                allocated_liters=Decimal("225.0000"),
                allocated_amount=Decimal("270.0000"),
                is_closed_unit=True,
                payer_responsibility="owner",
            ),
        ],
        organization_id=default_org.id,
    )
    repo.create_oil_purchase_allocation(
        OilPurchaseAllocationRecord(
            organization_id=default_org.id,
            oil_purchase_id=p2.id,
            apartment_id=apt1.id,
            share_pct=Decimal("70.0000"),
            allocated_liters=Decimal("280.0000"),
            allocated_amount=Decimal("350.0000"),
        )
    )
    db_session.commit()

    assert replaced_p1 is not None
    assert [row.apartment_id for row in replaced_p1] == [apt1.id, apt2.id]
    assert repo.list_oil_purchase_allocations(p1.id, organization_id=second_org.id) == []
    assert repo.list_oil_purchase_allocations_for_purchases([], organization_id=default_org.id) == []

    batch = repo.list_oil_purchase_allocations_for_purchases(
        [p1.id, p2.id, p1.id],
        organization_id=default_org.id,
    )
    assert [(row.oil_purchase_id, row.apartment_id, row.share_pct) for row in batch] == [
        (p1.id, apt1.id, Decimal("55.0000")),
        (p1.id, apt2.id, Decimal("45.0000")),
        (p2.id, apt1.id, Decimal("70.0000")),
    ]
    apt1_only = repo.list_oil_purchase_allocations_for_purchases(
        [p1.id, p2.id],
        organization_id=default_org.id,
        apartment_id=apt1.id,
    )
    assert [row.share_pct for row in apt1_only] == [Decimal("55.0000"), Decimal("70.0000")]
    assert (
        repo.list_oil_purchase_allocations_for_purchases(
            [p1.id, p2.id], organization_id=second_org.id
        )
        == []
    )

    assert repo.delete_oil_purchase_allocations(p1.id, organization_id=second_org.id) == 0
    assert repo.delete_oil_purchase_allocations(p1.id, organization_id=default_org.id) == 2
    db_session.commit()
    assert repo.list_oil_purchase_allocations(p1.id, organization_id=default_org.id) == []


def test_oil_tank_settlements_payers_batch_and_isolation(
    db_session: Session,
    db_engine: Engine,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(BuildingRecord(name="Διακανονισμός 1", organization_id=default_org.id))
    assert building.id is not None
    apt = repo.create_apartment(
        ApartmentRecord(building_id=building.id, organization_id=default_org.id, name="Β1")
    )
    assert apt.id is not None
    lease = repo.create_lease(
        LeaseRecord(
            apartment_id=apt.id,
            organization_id=default_org.id,
            tenant_name="Μαρία Δοκιμή",
            start_date=date(2025, 10, 1),
        )
    )
    assert lease.id is not None
    payer1 = repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=lease.id,
            organization_id=default_org.id,
            payer_name="Συγκάτοικος Α",
            split_type="percentage",
            split_value=Decimal("60.0000"),
        )
    )
    payer2 = repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=lease.id,
            organization_id=default_org.id,
            payer_name="Συγκάτοικος Β",
            split_type="percentage",
            split_value=Decimal("40.0000"),
        )
    )
    bal_in = repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            building_id=building.id,
            organization_id=default_org.id,
            measured_at=datetime(2025, 10, 1, 10, 0, tzinfo=timezone.utc),
            liters=Decimal("1000.0000"),
            estimated_value=Decimal("1200.0000"),
            measurement_type="move_in",
            apartment_id=apt.id,
            lease_id=lease.id,
        )
    )
    bal_out = repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            building_id=building.id,
            organization_id=default_org.id,
            measured_at=datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc),
            liters=Decimal("800.0000"),
            estimated_value=Decimal("1000.0000"),
            measurement_type="move_out",
            apartment_id=apt.id,
            lease_id=lease.id,
        )
    )
    db_session.commit()
    assert payer1.id is not None and payer2.id is not None
    assert bal_in.id is not None and bal_out.id is not None

    snapshot_input = {"layers": [{"purchase_id": 1, "liters": "800.0000"}]}
    offset_input = [{"kind": "oil_purchase", "amount": "50.0000"}]

    with pytest.raises(ValueError, match="outside the organization scope"):
        repo.create_oil_tank_settlement(
            OilTankSettlementRecord(
                organization_id=second_org.id,
                building_id=building.id,
                apartment_id=apt.id,
                lease_id=lease.id,
                oil_tank_balance_id=bal_in.id,
                settlement_type="move_in",
                settlement_date=date(2025, 10, 1),
                remaining_liters=Decimal("1000.0000"),
                share_pct=Decimal("25.0000"),
            )
        )

    s_in = repo.create_oil_tank_settlement(
        OilTankSettlementRecord(
            organization_id=default_org.id,
            building_id=building.id,
            apartment_id=apt.id,
            lease_id=lease.id,
            oil_tank_balance_id=bal_in.id,
            settlement_type="move_in",
            settlement_date=date(2025, 10, 1),
            remaining_liters=Decimal("1000.0000"),
            effective_unit_price=Decimal("1.2000"),
            tank_total_value=Decimal("1200.0000"),
            share_pct=Decimal("25.0000"),
            gross_amount=Decimal("300.0000"),
            offset_amount=Decimal("0.0000"),
            net_amount=Decimal("300.0000"),
            valuation_snapshot=snapshot_input,
        )
    )
    s_out = repo.create_oil_tank_settlement(
        OilTankSettlementRecord(
            organization_id=default_org.id,
            building_id=building.id,
            apartment_id=apt.id,
            lease_id=lease.id,
            oil_tank_balance_id=bal_out.id,
            settlement_type="move_out",
            settlement_date=date(2026, 6, 1),
            remaining_liters=Decimal("800.0000"),
            effective_unit_price=Decimal("1.2500"),
            tank_total_value=Decimal("1000.0000"),
            share_pct=Decimal("25.0000"),
            gross_amount=Decimal("250.0000"),
            offset_amount=Decimal("50.0000"),
            net_amount=Decimal("200.0000"),
            valuation_snapshot=snapshot_input,
            payers=(
                OilTankSettlementPayerRecord(
                    organization_id=default_org.id,
                    settlement_id=0,
                    lease_payer_id=payer1.id,
                    payer_name="Συγκάτοικος Α",
                    split_pct=Decimal("60.0000"),
                    gross_amount=Decimal("150.0000"),
                    offset_amount=Decimal("50.0000"),
                    net_amount=Decimal("100.0000"),
                    offset_details=offset_input,
                ),
                OilTankSettlementPayerRecord(
                    organization_id=default_org.id,
                    settlement_id=0,
                    lease_payer_id=payer2.id,
                    payer_name="Συγκάτοικος Β",
                    split_pct=Decimal("40.0000"),
                    gross_amount=Decimal("100.0000"),
                    offset_amount=Decimal("0.0000"),
                    net_amount=Decimal("100.0000"),
                ),
            ),
        )
    )
    # Mutating caller JSON inputs must not affect persisted records
    snapshot_input["layers"][0]["liters"] = "MUTATED"
    offset_input[0]["amount"] = "MUTATED"
    db_session.commit()
    assert s_in.id is not None and s_out.id is not None

    # Tenant isolation on reads
    assert repo.get_oil_tank_settlement_by_id(s_out.id, organization_id=second_org.id) is None
    assert repo.get_oil_tank_settlement_by_uuid(s_out.public_uuid, organization_id=second_org.id) is None
    assert repo.list_oil_tank_settlements(organization_id=second_org.id, building_id=building.id) == []
    assert repo.list_oil_tank_settlements(organization_id=default_org.id, lease_ids=[]) == []
    assert repo.list_oil_tank_settlements(organization_id=default_org.id, expense_bill_ids=[]) == []

    # Verify batch read executes exactly 2 SQL queries (settlements + selectinload payers, no N+1)
    query_count = 0

    def _count_queries(*_args: object) -> None:
        nonlocal query_count
        query_count += 1

    event.listen(db_engine, "before_cursor_execute", _count_queries)
    try:
        listed = repo.list_oil_tank_settlements(
            organization_id=default_org.id,
            lease_ids=[lease.id],
        )
    finally:
        event.remove(db_engine, "before_cursor_execute", _count_queries)

    assert len(listed) == 2
    assert query_count == 2
    assert listed[1].valuation_snapshot == {"layers": [{"purchase_id": 1, "liters": "800.0000"}]}
    assert len(listed[1].payers) == 2
    assert listed[1].payers[0].offset_details == [{"kind": "oil_purchase", "amount": "50.0000"}]

    # Update scalar fields without losing payers
    assert (
        repo.update_oil_tank_settlement(
            replace(listed[1], manual_override=True),
            organization_id=second_org.id,
        )
        is None
    )
    updated = repo.update_oil_tank_settlement(
        replace(listed[1], manual_override=True, notes="Manual adjustment"),
        organization_id=default_org.id,
    )
    assert updated is not None
    assert updated.manual_override is True
    assert updated.notes == "Manual adjustment"
    assert len(updated.payers) == 2

    # Replace payers & org mismatch guard
    assert (
        repo.replace_oil_tank_settlement_payers(
            s_out.id, [], organization_id=second_org.id
        )
        is None
    )
    with pytest.raises(ValueError, match="does not match settlement scope"):
        repo.replace_oil_tank_settlement_payers(
            s_out.id,
            [
                OilTankSettlementPayerRecord(
                    organization_id=second_org.id,
                    settlement_id=s_out.id,
                    lease_payer_id=payer1.id,
                    payer_name="Wrong Org",
                )
            ],
            organization_id=default_org.id,
        )
    replaced = repo.replace_oil_tank_settlement_payers(
        s_out.id,
        [
            OilTankSettlementPayerRecord(
                organization_id=default_org.id,
                settlement_id=s_out.id,
                lease_payer_id=payer1.id,
                payer_name="Συγκάτοικος Α",
                split_pct=Decimal("100.0000"),
                gross_amount=Decimal("250.0000"),
                offset_amount=Decimal("50.0000"),
                net_amount=Decimal("200.0000"),
            )
        ],
        organization_id=default_org.id,
    )
    db_session.commit()
    assert replaced is not None
    assert len(replaced.payers) == 1
    assert replaced.payers[0].split_pct == Decimal("100.0000")

    # Delete isolation and cascade
    assert repo.delete_oil_tank_settlement(s_out.public_uuid, organization_id=second_org.id) is False
    assert repo.delete_oil_tank_settlement(s_out.public_uuid, organization_id=default_org.id) is True
    db_session.commit()
    assert repo.get_oil_tank_settlement_by_id(s_out.id, organization_id=default_org.id) is None


def test_reserve_fund_entries_crud_filters_and_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    b1 = repo.create_building(BuildingRecord(name="Αποθεματικό 1", organization_id=default_org.id))
    b2 = repo.create_building(BuildingRecord(name="Αποθεματικό 2", organization_id=default_org.id))
    assert b1.id is not None and b2.id is not None

    with pytest.raises(ValueError, match="outside the organization scope"):
        repo.create_reserve_fund_entry(
            ReserveFundEntryRecord(
                organization_id=second_org.id,
                building_id=b1.id,
                entry_date=date(2026, 1, 1),
                entry_type="contribution",
                amount=Decimal("100.0000"),
            )
        )

    e1 = repo.create_reserve_fund_entry(
        ReserveFundEntryRecord(
            organization_id=default_org.id,
            building_id=b1.id,
            entry_date=date(2026, 1, 10),
            entry_type="contribution",
            party_type="tenant",
            source_type="oil_move_in",
            currency="EUR",
            amount=Decimal("300.0000"),
            description="Είσοδος πετρελαίου",
        )
    )
    e2 = repo.create_reserve_fund_entry(
        ReserveFundEntryRecord(
            organization_id=default_org.id,
            building_id=b2.id,
            entry_date=date(2026, 2, 10),
            entry_type="withdrawal",
            party_type="tenant",
            source_type="oil_move_out",
            currency="EUR",
            amount=Decimal("200.0000"),
            description="Επιστροφή πετρελαίου",
        )
    )
    db_session.commit()

    assert repo.get_reserve_fund_entry_by_uuid(e1.public_uuid, organization_id=second_org.id) is None
    assert repo.list_reserve_fund_entries(organization_id=default_org.id, building_ids=[]) == []
    assert [
        e.public_uuid
        for e in repo.list_reserve_fund_entries(
            organization_id=default_org.id, building_ids=[b1.id, b2.id]
        )
    ] == [e1.public_uuid, e2.public_uuid]
    assert [
        e.public_uuid
        for e in repo.list_reserve_fund_entries(
            organization_id=default_org.id,
            building_id=b1.id,
            entry_type="contribution",
            source_type="oil_move_in",
            currency="EUR",
        )
    ] == [e1.public_uuid]
    assert repo.list_reserve_fund_entries(organization_id=second_org.id, building_id=b1.id) == []

    assert (
        repo.update_reserve_fund_entry(
            replace(e1, amount=Decimal("350.0000")), organization_id=second_org.id
        )
        is None
    )
    updated = repo.update_reserve_fund_entry(
        replace(e1, amount=Decimal("350.0000"), manual_override=True),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert updated is not None
    assert updated.amount == Decimal("350.0000")
    assert updated.manual_override is True

    assert repo.delete_reserve_fund_entry(e2.public_uuid, organization_id=second_org.id) is False
    assert repo.delete_reserve_fund_entry(e2.public_uuid, organization_id=default_org.id) is True
    db_session.commit()
    assert repo.get_reserve_fund_entry_by_uuid(e2.public_uuid, organization_id=default_org.id) is None


def test_submeter_participants_and_default_collection_mode(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    b1 = repo.create_building(BuildingRecord(name="Κτήριο Μετρητών Α", organization_id=default_org.id))
    b2 = repo.create_building(BuildingRecord(name="Κτήριο Μετρητών Β", organization_id=default_org.id))
    assert b1.id is not None and b2.id is not None

    apt1 = repo.create_apartment(
        ApartmentRecord(building_id=b1.id, organization_id=default_org.id, name="4ος")
    )
    apt2 = repo.create_apartment(
        ApartmentRecord(building_id=b1.id, organization_id=default_org.id, name="Γκαρσονιέρα")
    )
    apt3 = repo.create_apartment(
        ApartmentRecord(building_id=b1.id, organization_id=default_org.id, name="Ισόγειο")
    )
    db_session.flush()
    assert apt1.id is not None and apt2.id is not None and apt3.id is not None

    profile = repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id,
            building_id=b1.id,
            name="Φυσικό Αέριο",
            code="gas",
            allocation_method="submeter",
            default_collection_mode="standalone",
            participants=(
                SubmeterParticipantRecord(apartment_id=apt1.id),
                SubmeterParticipantRecord(apartment_id=apt2.id),
            ),
        )
    )
    db_session.commit()

    assert profile.id is not None
    assert profile.default_collection_mode == "standalone"
    assert [p.apartment_id for p in profile.participants] == [apt1.id, apt2.id]
    assert all(p.profile_id == profile.id for p in profile.participants)

    # Reading back from another org or replacing from another building/org returns None
    assert repo.get_allocation_profile_by_uuid(profile.public_uuid, organization_id=second_org.id) is None
    assert (
        repo.replace_submeter_participants(
            profile.id,
            [SubmeterParticipantRecord(apartment_id=apt3.id)],
            organization_id=second_org.id,
        )
        is None
    )
    assert (
        repo.replace_submeter_participants(
            profile.id,
            [SubmeterParticipantRecord(apartment_id=apt3.id)],
            organization_id=default_org.id,
            building_id=b2.id,
        )
        is None
    )

    updated_mode = repo.update_allocation_profile(
        replace(profile, default_collection_mode="common_charges"),
        organization_id=default_org.id,
    )
    assert updated_mode is not None
    assert updated_mode.default_collection_mode == "common_charges"

    replaced = repo.replace_submeter_participants(
        profile.id,
        [
            SubmeterParticipantRecord(apartment_id=apt2.id, is_active=True),
            SubmeterParticipantRecord(apartment_id=apt3.id, is_active=False),
        ],
        organization_id=default_org.id,
        building_id=b1.id,
    )
    db_session.commit()
    assert replaced is not None
    assert [(p.apartment_id, p.is_active) for p in replaced.participants] == [
        (apt2.id, True),
        (apt3.id, False),
    ]

    fetched = repo.get_allocation_profile_by_uuid(profile.public_uuid, organization_id=default_org.id)
    assert fetched is not None
    assert fetched.default_collection_mode == "common_charges"
    assert [p.apartment_id for p in fetched.participants] == [apt2.id, apt3.id]


def test_submeter_and_meter_reading_history_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    b1 = repo.create_building(BuildingRecord(name="Κτήριο 1", organization_id=default_org.id))
    b2 = repo.create_building(BuildingRecord(name="Κτήριο 2", organization_id=default_org.id))
    assert b1.id is not None and b2.id is not None

    apt_b1 = repo.create_apartment(
        ApartmentRecord(building_id=b1.id, organization_id=default_org.id, name="4ος")
    )
    apt_b2 = repo.create_apartment(
        ApartmentRecord(building_id=b2.id, organization_id=default_org.id, name="1ος")
    )
    db_session.flush()
    assert apt_b1.id is not None and apt_b2.id is not None

    profile_b1 = repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id,
            building_id=b1.id,
            name="Αέριο Κτηρίου 1",
            code="gas",
            allocation_method="submeter",
            default_collection_mode="standalone",
        )
    )
    db_session.flush()
    assert profile_b1.id is not None

    meter_b1 = repo.create_submeter(
        SubmeterRecord(
            organization_id=default_org.id,
            building_id=b1.id,
            apartment_id=apt_b1.id,
            profile_id=profile_b1.id,
            meter_code="GAS-4",
            unit="m3",
            initial_reading=Decimal("100.0000"),
            initial_reading_date=date(2026, 1, 1),
            rollover_max=Decimal("9999.0000"),
        )
    )
    meter_b2 = repo.create_submeter(
        SubmeterRecord(
            organization_id=default_org.id,
            building_id=b2.id,
            apartment_id=apt_b2.id,
            meter_code="GAS-1",
            unit="m3",
            initial_reading=Decimal("50.0000"),
            initial_reading_date=date(2026, 1, 1),
        )
    )
    db_session.flush()
    assert meter_b1.id is not None and meter_b2.id is not None

    # Submeter building & org isolation
    assert repo.get_submeter_by_id(meter_b1.id, organization_id=second_org.id) is None
    assert (
        repo.get_submeter_by_uuid(
            meter_b1.public_uuid, organization_id=default_org.id, building_id=b2.id
        )
        is None
    )
    assert [
        m.meter_code
        for m in repo.list_submeters_for_building(
            b1.id, organization_id=default_org.id, profile_id=profile_b1.id
        )
    ] == ["GAS-4"]
    assert (
        repo.list_submeters_for_building(
            b2.id, organization_id=default_org.id, profile_id=profile_b1.id
        )
        == []
    )

    updated_meter = repo.update_submeter(
        replace(meter_b1, notes="Ελέγχθηκε"),
        organization_id=default_org.id,
    )
    assert updated_meter is not None and updated_meter.notes == "Ελέγχθηκε"

    # Insert readings out of chronological order
    r_mar = repo.create_meter_reading_snapshot(
        MeterReadingSnapshotRecord(
            organization_id=default_org.id,
            building_id=b1.id,
            apartment_id=apt_b1.id,
            meter_id=meter_b1.id,
            reading_date=date(2026, 3, 1),
            current_reading=Decimal("160.0000"),
            previous_reading=Decimal("125.0000"),
            consumption_delta=Decimal("35.0000"),
            reading_type="settlement",
            unit="m3",
        )
    )
    r_init = repo.create_meter_reading_snapshot(
        MeterReadingSnapshotRecord(
            organization_id=default_org.id,
            building_id=b1.id,
            apartment_id=apt_b1.id,
            meter_id=meter_b1.id,
            reading_date=date(2026, 1, 1),
            current_reading=Decimal("100.0000"),
            reading_type="initial",
            unit="m3",
        )
    )
    r_feb = repo.create_meter_reading_snapshot(
        MeterReadingSnapshotRecord(
            organization_id=default_org.id,
            building_id=b1.id,
            apartment_id=apt_b1.id,
            meter_id=meter_b1.id,
            reading_date=date(2026, 2, 1),
            current_reading=Decimal("125.0000"),
            previous_reading=Decimal("100.0000"),
            consumption_delta=Decimal("25.0000"),
            reading_type="estimate",
            unit="m3",
        )
    )
    r_other_building = repo.create_meter_reading_snapshot(
        MeterReadingSnapshotRecord(
            organization_id=default_org.id,
            building_id=b2.id,
            apartment_id=apt_b2.id,
            meter_id=meter_b2.id,
            reading_date=date(2026, 2, 15),
            current_reading=Decimal("80.0000"),
            reading_type="initial",
            unit="m3",
        )
    )
    db_session.commit()

    # Chronological history for meter_b1 in b1
    history = repo.list_meter_reading_snapshots(
        meter_b1.id, organization_id=default_org.id, building_id=b1.id
    )
    assert [r.public_uuid for r in history] == [
        r_init.public_uuid,
        r_feb.public_uuid,
        r_mar.public_uuid,
    ]

    # Date window and reading_type filters
    window = repo.list_meter_reading_snapshots(
        meter_b1.id,
        organization_id=default_org.id,
        building_id=b1.id,
        on_or_after=date(2026, 2, 1),
        on_or_before=date(2026, 3, 1),
        reading_types=["estimate"],
    )
    assert [r.public_uuid for r in window] == [r_feb.public_uuid]
    assert (
        repo.list_meter_reading_snapshots(
            meter_b1.id,
            organization_id=default_org.id,
            building_id=b1.id,
            reading_types=[],
        )
        == []
    )

    # Zero cross-building & cross-org leakage
    assert (
        repo.list_meter_reading_snapshots(
            meter_b1.id, organization_id=default_org.id, building_id=b2.id
        )
        == []
    )
    assert (
        repo.list_meter_reading_snapshots(
            meter_b1.id, organization_id=second_org.id, building_id=b1.id
        )
        == []
    )
    assert (
        repo.get_meter_reading_snapshot_by_uuid(
            r_init.public_uuid, organization_id=default_org.id, building_id=b2.id
        )
        is None
    )
    assert [
        r.public_uuid
        for r in repo.list_meter_readings_for_building(
            b2.id, organization_id=default_org.id
        )
    ] == [r_other_building.public_uuid]
    assert (
        repo.list_meter_readings_for_building(
            b1.id, organization_id=default_org.id, meter_ids=[meter_b2.id]
        )
        == []
    )
    assert (
        repo.list_meter_readings_for_building(
            b1.id, organization_id=default_org.id, meter_ids=[]
        )
        == []
    )


def test_oil_tank_balances_linked_to_purchase_and_cascade_delete(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(BuildingRecord(name="Κτήριο Πετρελαίου", organization_id=default_org.id))
    assert building.id is not None

    purchase_1 = repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=default_org.id,
            building_id=building.id,
            purchase_date=date(2026, 2, 10),
            liters=Decimal("1000.0000"),
            price_per_liter=Decimal("1.2500"),
            total_cost=Decimal("1250.0000"),
        )
    )
    purchase_2 = repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=default_org.id,
            building_id=building.id,
            purchase_date=date(2026, 3, 15),
            liters=Decimal("500.0000"),
            price_per_liter=Decimal("1.3000"),
            total_cost=Decimal("650.0000"),
        )
    )
    assert purchase_1.id is not None and purchase_2.id is not None

    before_1 = repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=default_org.id,
            building_id=building.id,
            measured_at=datetime(2026, 2, 10, 0, 0, 0, tzinfo=timezone.utc),
            level_cm=Decimal("20.0000"),
            liters=Decimal("300.0000"),
            measurement_type="purchase_before",
            source_purchase_id=purchase_1.id,
            notes="Πριν την αγορά",
        )
    )
    after_1 = repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=default_org.id,
            building_id=building.id,
            measured_at=datetime(2026, 2, 10, 0, 1, 0, tzinfo=timezone.utc),
            level_cm=Decimal("85.0000"),
            liters=Decimal("1300.0000"),
            measurement_type="purchase_after",
            source_purchase_id=purchase_1.id,
            notes="Μετά την αγορά",
        )
    )
    before_2 = repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=default_org.id,
            building_id=building.id,
            measured_at=datetime(2026, 3, 15, 0, 0, 0, tzinfo=timezone.utc),
            level_cm=Decimal("40.0000"),
            liters=Decimal("600.0000"),
            measurement_type="purchase_before",
            source_purchase_id=purchase_2.id,
        )
    )
    periodic = repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=default_org.id,
            building_id=building.id,
            measured_at=datetime(2026, 2, 20, 12, 0, 0, tzinfo=timezone.utc),
            level_cm=Decimal("70.0000"),
            liters=Decimal("1050.0000"),
            measurement_type="periodic",
        )
    )
    db_session.commit()

    # Read back source_purchase_id
    fetched_before = repo.get_oil_tank_balance_by_uuid(
        before_1.public_uuid, organization_id=default_org.id
    )
    assert fetched_before is not None
    assert fetched_before.source_purchase_id == purchase_1.id
    assert fetched_before.measurement_type == "purchase_before"

    # Update preserves source_purchase_id
    updated_before = repo.update_oil_tank_balance(
        replace(fetched_before, notes="Ενημερωμένη σημείωση"),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert updated_before is not None
    assert updated_before.source_purchase_id == purchase_1.id
    assert updated_before.notes == "Ενημερωμένη σημείωση"

    # List by single purchase (chronological)
    linked_1 = repo.list_oil_tank_balances_for_purchase(
        purchase_1.id, organization_id=default_org.id
    )
    assert [b.public_uuid for b in linked_1] == [before_1.public_uuid, after_1.public_uuid]

    # Batch list (deduplicated & ordered by purchase_id, measured_at)
    batch = repo.list_oil_tank_balances_for_purchases(
        [purchase_1.id, purchase_2.id, purchase_1.id], organization_id=default_org.id
    )
    assert [b.public_uuid for b in batch] == [
        before_1.public_uuid,
        after_1.public_uuid,
        before_2.public_uuid,
    ]
    assert repo.list_oil_tank_balances_for_purchases([], organization_id=default_org.id) == []

    # Org-scope isolation
    assert (
        repo.list_oil_tank_balances_for_purchase(purchase_1.id, organization_id=second_org.id)
        == []
    )
    assert (
        repo.list_oil_tank_balances_for_purchases(
            [purchase_1.id, purchase_2.id], organization_id=second_org.id
        )
        == []
    )

    # Cascade delete when purchase_1 is deleted
    assert repo.delete_oil_purchase(purchase_1.public_uuid, organization_id=default_org.id) is True
    db_session.commit()

    assert (
        repo.list_oil_tank_balances_for_purchase(purchase_1.id, organization_id=default_org.id)
        == []
    )
    assert (
        repo.get_oil_tank_balance_by_uuid(before_1.public_uuid, organization_id=default_org.id)
        is None
    )
    assert (
        repo.get_oil_tank_balance_by_uuid(after_1.public_uuid, organization_id=default_org.id)
        is None
    )
    # Other purchase and periodic balance remain intact
    assert [
        b.public_uuid
        for b in repo.list_oil_tank_balances_for_purchase(
            purchase_2.id, organization_id=default_org.id
        )
    ] == [before_2.public_uuid]
    assert (
        repo.get_oil_tank_balance_by_uuid(periodic.public_uuid, organization_id=default_org.id)
        is not None
    )


def test_oil_purchase_expense_bill_id_persistence_lookup_and_org_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(
        BuildingRecord(name="Ευδόξου 26 Πετρέλαιο", organization_id=default_org.id)
    )
    second_building = repo.create_building(
        BuildingRecord(name="Κτήριο 2ου Οργανισμού", organization_id=second_org.id)
    )
    assert building.id is not None and second_building.id is not None

    bill_1 = ExpenseBill(
        organization_id=default_org.id,
        building_id=building.id,
        title="Αγορά Πετρελαίου Ιανουαρίου",
        billing_year=2026,
        billing_month=1,
        amount_base=Decimal("1250.0000"),
        collection_mode="standalone",
        status="issued",
        silo="building",
        beneficiary_type="building",
        origin_type="oil_purchase",
        issued_at=datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc),
    )
    bill_2 = ExpenseBill(
        organization_id=default_org.id,
        building_id=building.id,
        title="Αγορά Πετρελαίου Φεβρουαρίου",
        billing_year=2026,
        billing_month=2,
        amount_base=Decimal("900.0000"),
        collection_mode="standalone",
        status="issued",
        silo="building",
        beneficiary_type="building",
        origin_type="oil_purchase",
        issued_at=datetime(2026, 2, 10, 10, 0, tzinfo=timezone.utc),
    )
    other_org_bill = ExpenseBill(
        organization_id=second_org.id,
        building_id=second_building.id,
        title="Δαπάνη Άλλου Οργανισμού",
        billing_year=2026,
        billing_month=1,
        amount_base=Decimal("500.0000"),
        collection_mode="standalone",
        status="issued",
        silo="building",
        beneficiary_type="building",
        origin_type="oil_purchase",
        issued_at=datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc),
    )
    db_session.add_all([bill_1, bill_2, other_org_bill])
    db_session.flush()

    # Create purchase directly linked to bill_1, plus two unlinked purchases (NULL allowed multiple times)
    linked_purchase = repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=default_org.id,
            building_id=building.id,
            purchase_date=date(2026, 1, 10),
            liters=Decimal("1000.0000"),
            price_per_liter=Decimal("1.2500"),
            total_cost=Decimal("1250.0000"),
            expense_bill_id=bill_1.id,
        )
    )
    unlinked_purchase_a = repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=default_org.id,
            building_id=building.id,
            purchase_date=date(2026, 2, 10),
            liters=Decimal("750.0000"),
            price_per_liter=Decimal("1.2000"),
            total_cost=Decimal("900.0000"),
        )
    )
    unlinked_purchase_b = repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=default_org.id,
            building_id=building.id,
            purchase_date=date(2026, 3, 10),
            liters=Decimal("500.0000"),
            price_per_liter=Decimal("1.2000"),
            total_cost=Decimal("600.0000"),
        )
    )
    db_session.commit()

    assert linked_purchase.expense_bill_id == bill_1.id
    assert unlinked_purchase_a.expense_bill_id is None
    assert unlinked_purchase_b.expense_bill_id is None

    # Lookup by expense_bill_id & org-scope isolation
    found = repo.get_oil_purchase_by_expense_bill_id(
        bill_1.id, organization_id=default_org.id
    )
    assert found is not None
    assert found.public_uuid == linked_purchase.public_uuid
    assert found.expense_bill_id == bill_1.id

    assert (
        repo.get_oil_purchase_by_expense_bill_id(bill_1.id, organization_id=second_org.id)
        is None
    )
    assert (
        repo.get_oil_purchase_by_expense_bill_id(bill_2.id, organization_id=default_org.id)
        is None
    )

    # Update purchase to link bill_2, then clear expense_bill_id back to None
    updated_to_bill_2 = repo.update_oil_purchase(
        replace(unlinked_purchase_a, expense_bill_id=bill_2.id),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert updated_to_bill_2 is not None
    assert updated_to_bill_2.expense_bill_id == bill_2.id
    found_2 = repo.get_oil_purchase_by_expense_bill_id(
        bill_2.id, organization_id=default_org.id
    )
    assert found_2 is not None
    assert found_2.public_uuid == unlinked_purchase_a.public_uuid

    cleared = repo.update_oil_purchase(
        replace(updated_to_bill_2, expense_bill_id=None),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert cleared is not None
    assert cleared.expense_bill_id is None
    assert (
        repo.get_oil_purchase_by_expense_bill_id(bill_2.id, organization_id=default_org.id)
        is None
    )

    # Cross-organization link rejected by composite FK
    with pytest.raises(IntegrityError):
        repo.update_oil_purchase(
            replace(unlinked_purchase_b, expense_bill_id=other_org_bill.id),
            organization_id=default_org.id,
        )
    db_session.rollback()


def test_v2_0022_occupancy_contacts_statement_revision_and_discovery_linking(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)

    admin_user = IamUser(email="bldg.admin@example.com")
    owner_user = IamUser(email="unit.owner@example.com")
    db_session.add_all([admin_user, owner_user])
    db_session.flush()
    assert admin_user.id is not None and owner_user.id is not None

    # 1. Building post_issue_correction_mode & normalized_address_key + Opt-in Address Discovery
    b_hidden = repo.create_building(
        BuildingRecord(
            organization_id=default_org.id,
            name="Ευδόξου 26 (White-Label)",
            country_code="GR",
            post_issue_correction_mode="carryover_adjustment",
            normalized_address_key="  gr|attica|athens|evdoxou|26  ",
        )
    )
    second_org.allow_address_discovery = True
    db_session.flush()
    b_discoverable = repo.create_building(
        BuildingRecord(
            organization_id=second_org.id,
            name="Ευδόξου 26 (Opt-In)",
            country_code="GR",
            post_issue_correction_mode="reissue",
            normalized_address_key="gr|attica|athens|evdoxou|26",
        )
    )
    b_inactive = repo.create_building(
        BuildingRecord(
            organization_id=second_org.id,
            name="Ανενεργό",
            country_code="GR",
            is_active=False,
            normalized_address_key="gr|attica|athens|evdoxou|26",
        )
    )
    db_session.commit()
    assert b_hidden.id is not None and b_discoverable.id is not None and b_inactive.id is not None
    assert b_hidden.post_issue_correction_mode == "carryover_adjustment"
    assert b_hidden.normalized_address_key == "gr|attica|athens|evdoxou|26"
    assert b_discoverable.post_issue_correction_mode == "reissue"

    # Discovery MUST only return active buildings in active orgs with allow_address_discovery=True
    matches = repo.find_discoverable_buildings_by_address_key("gr|attica|athens|evdoxou|26")
    assert [m.public_uuid for m in matches] == [b_discoverable.public_uuid]
    assert (
        repo.find_discoverable_buildings_by_address_key(
            "gr|attica|athens|evdoxou|26", country_code="CY"
        )
        == []
    )
    assert (
        repo.find_discoverable_buildings_by_address_key(
            "gr|attica|athens|evdoxou|26", exclude_organization_id=second_org.id
        )
        == []
    )
    assert repo.find_discoverable_buildings_by_address_key("   ") == []

    second_org.is_active = False
    db_session.flush()
    assert repo.find_discoverable_buildings_by_address_key("gr|attica|athens|evdoxou|26") == []
    second_org.is_active = True
    db_session.flush()

    updated_b = repo.update_building(
        replace(b_hidden, post_issue_correction_mode="reissue", normalized_address_key="   "),
        organization_id=default_org.id,
    )
    assert updated_b is not None
    assert updated_b.post_issue_correction_mode == "reissue"
    assert updated_b.normalized_address_key is None

    # 2. UnitOwner contact fields & CommonChargeStatement revision_number
    apt_1 = repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=b_hidden.id, name="Α1")
    )
    apt_2 = repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=b_hidden.id, name="Β1")
    )
    assert apt_1.id is not None and apt_2.id is not None

    owner = repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt_1.id,
            owner_name="Νίκος Παπαδόπουλος",
            contact_email="nikos@example.com",
            contact_phone="+306900000001",
            postal_address="Ευδόξου 26, 11743 Αθήνα",
            preferred_delivery="email",
        )
    )
    assert owner.contact_email == "nikos@example.com"
    assert owner.contact_phone == "+306900000001"
    assert owner.postal_address == "Ευδόξου 26, 11743 Αθήνα"
    assert owner.preferred_delivery == "email"

    updated_owner = repo.update_unit_owner(
        replace(owner, preferred_delivery="messaging", contact_phone="+306900000099"),
        organization_id=default_org.id,
    )
    assert updated_owner is not None
    assert updated_owner.preferred_delivery == "messaging"
    assert updated_owner.contact_phone == "+306900000099"

    stmt_rec = ledger_repo.get_or_create_statement(
        b_hidden.id, 2026, 10, organization_id=default_org.id
    )
    assert isinstance(stmt_rec, CommonChargeStatementRecord)
    assert stmt_rec.revision_number == 1
    reissued_stmt = ledger_repo.update_statement_status(
        stmt_rec.public_uuid,
        "issued",
        revision_number=2,
        issued_at=datetime(2026, 10, 5, 10, 0, tzinfo=timezone.utc),
        organization_id=default_org.id,
    )
    assert reissued_stmt is not None
    assert reissued_stmt.revision_number == 2

    # 3. ApartmentOccupancyPeriod CRUD, date lookup & isolation
    p_vacant = repo.create_occupancy_period(
        ApartmentOccupancyPeriodRecord(
            organization_id=default_org.id,
            building_id=b_hidden.id,
            apartment_id=apt_1.id,
            status="vacant",
            valid_from=date(2026, 1, 1),
            valid_to=date(2026, 3, 31),
            notes="Κενό τρίμηνο",
        )
    )
    p_occupied = repo.create_occupancy_period(
        ApartmentOccupancyPeriodRecord(
            organization_id=default_org.id,
            building_id=b_hidden.id,
            apartment_id=apt_1.id,
            status="occupied",
            valid_from=date(2026, 4, 1),
            valid_to=None,
            occupant_display_name="Μαρία Κ.",
            contact_email="maria@example.com",
            contact_phone="+306911111111",
            preferred_delivery="email",
        )
    )
    p_apt2 = repo.create_occupancy_period(
        ApartmentOccupancyPeriodRecord(
            organization_id=default_org.id,
            building_id=b_hidden.id,
            apartment_id=apt_2.id,
            status="owner_occupied",
            valid_from=date(2026, 1, 1),
        )
    )
    db_session.commit()

    assert p_vacant.is_active_on(date(2026, 2, 1)) is True
    assert p_vacant.is_active_on(date(2026, 4, 1)) is False
    assert (
        repo.get_occupancy_period_by_uuid(p_occupied.public_uuid, organization_id=second_org.id)
        is None
    )
    assert (
        repo.get_occupancy_period_by_uuid(
            p_occupied.public_uuid, organization_id=default_org.id, apartment_id=apt_2.id
        )
        is None
    )
    assert [
        p.status
        for p in repo.list_occupancy_periods_for_apartment(
            apt_1.id, organization_id=default_org.id
        )
    ] == ["vacant", "occupied"]
    assert [
        p.status
        for p in repo.list_occupancy_periods_for_apartment(
            apt_1.id, organization_id=default_org.id, on_date=date(2026, 3, 1)
        )
    ] == ["vacant"]
    assert [
        (p.apartment_id, p.status)
        for p in repo.list_occupancy_periods_for_building(
            b_hidden.id, organization_id=default_org.id, on_date=date(2026, 5, 1)
        )
    ] == [(apt_1.id, "occupied"), (apt_2.id, "owner_occupied")]

    updated_occ = repo.update_occupancy_period(
        replace(p_occupied, occupant_display_name="Μαρία Κωνσταντίνου"),
        organization_id=default_org.id,
    )
    assert updated_occ is not None and updated_occ.occupant_display_name == "Μαρία Κωνσταντίνου"
    assert repo.update_occupancy_period(updated_occ, organization_id=second_org.id) is None
    assert repo.delete_occupancy_period(p_apt2.public_uuid, organization_id=second_org.id) is False
    assert repo.delete_occupancy_period(p_apt2.public_uuid, organization_id=default_org.id) is True

    # 4. UnitJoinCode single-use consumption, revocation, expiry & hash lookup
    now = datetime(2026, 10, 1, 12, 0, tzinfo=timezone.utc)
    code_1 = repo.create_unit_join_code(
        UnitJoinCodeRecord(
            organization_id=default_org.id,
            building_id=b_hidden.id,
            apartment_id=apt_1.id,
            code_hash="A" * 64,
            expires_at=now + timedelta(days=7),
            created_by_user_id=admin_user.id,
        )
    )
    code_2 = repo.create_unit_join_code(
        UnitJoinCodeRecord(
            organization_id=default_org.id,
            building_id=b_hidden.id,
            apartment_id=apt_1.id,
            code_hash="b" * 64,
            expires_at=now + timedelta(days=7),
            created_by_user_id=admin_user.id,
        )
    )
    code_expired = repo.create_unit_join_code(
        UnitJoinCodeRecord(
            organization_id=default_org.id,
            building_id=b_hidden.id,
            apartment_id=apt_1.id,
            code_hash="c" * 64,
            expires_at=now - timedelta(minutes=1),
            created_by_user_id=admin_user.id,
        )
    )
    db_session.commit()

    assert code_1.code_hash == "a" * 64
    assert repo.get_unit_join_code_by_hash("  " + "A" * 64 + " ") == code_1
    assert repo.get_unit_join_code_by_uuid(code_1.public_uuid, organization_id=second_org.id) is None
    assert len(
        repo.list_unit_join_codes_for_apartment(
            apt_1.id, organization_id=default_org.id, active_only=True, as_of=now
        )
    ) == 2

    # Expired code cannot be consumed
    assert (
        repo.consume_unit_join_code(
            code_expired.public_uuid, used_by_user_id=owner_user.id, used_at=now
        )
        is None
    )
    # Valid single-use consumption succeeds once and rejects replay or revocation
    consumed = repo.consume_unit_join_code(
        code_1.public_uuid, used_by_user_id=owner_user.id, used_at=now
    )
    assert consumed is not None
    assert consumed.used_at == now
    assert consumed.used_by_user_id == owner_user.id
    assert (
        repo.consume_unit_join_code(
            code_1.public_uuid, used_by_user_id=owner_user.id, used_at=now
        )
        is None
    )
    assert (
        repo.revoke_unit_join_code(
            code_1.public_uuid, organization_id=default_org.id, revoked_at=now
        )
        is None
    )

    # Revoked code cannot be consumed
    revoked = repo.revoke_unit_join_code(
        code_2.public_uuid, organization_id=default_org.id, revoked_at=now
    )
    assert revoked is not None and revoked.revoked_at == now
    assert (
        repo.consume_unit_join_code(
            code_2.public_uuid, used_by_user_id=owner_user.id, used_at=now
        )
        is None
    )
    assert (
        repo.list_unit_join_codes_for_apartment(
            apt_1.id, organization_id=default_org.id, active_only=True, as_of=now
        )
        == []
    )

    # 5. BuildingLinkRequest lifecycle & org isolation
    req = repo.create_building_link_request(
        BuildingLinkRequestRecord(
            organization_id=second_org.id,
            building_id=b_discoverable.id,
            apartment_label="  Διαμ. 3ου (Α2)  ",
            requester_user_id=owner_user.id,
            notes="Είμαι ιδιοκτήτης του Α2",
        )
    )
    db_session.commit()
    assert req.apartment_label == "Διαμ. 3ου (Α2)"
    assert req.status == "pending"
    assert (
        repo.get_building_link_request_by_uuid(req.public_uuid, organization_id=default_org.id)
        is None
    )
    assert [
        r.public_uuid
        for r in repo.list_building_link_requests(
            b_discoverable.id, organization_id=second_org.id, status="pending"
        )
    ] == [req.public_uuid]
    assert [
        r.public_uuid
        for r in repo.list_building_link_requests_by_requester(owner_user.id, status="pending")
    ] == [req.public_uuid]

    decided_at = now + timedelta(hours=2)
    approved = repo.update_building_link_request(
        replace(
            req,
            status="approved",
            decided_by_user_id=admin_user.id,
            decided_at=decided_at,
        ),
        organization_id=second_org.id,
    )
    assert approved is not None
    assert approved.status == "approved"
    assert approved.decided_at == decided_at
    assert approved.decided_by_user_id == admin_user.id
    assert (
        repo.update_building_link_request(approved, organization_id=default_org.id)
        is None
    )


