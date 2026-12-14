from __future__ import annotations

import inspect
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import Engine, event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    UnitOwnerRecord,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.interfaces import BuildingRepositoryPort


def test_building_repository_conforms_to_port(db_session: Session) -> None:
    repo = SQLAlchemyBuildingRepository(db_session)
    assert isinstance(repo, BuildingRepositoryPort)


def test_building_repository_method_signatures_match_port() -> None:
    protocol_methods = {
        name
        for name, value in BuildingRepositoryPort.__dict__.items()
        if not name.startswith("_") and callable(value)
    }
    assert len(protocol_methods) == 42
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
            general_mills=Decimal("8.0000"),
            heating_mills=Decimal("10.0000"),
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
    input_meters = {
        "electricity": {"meter_no": "EL-9001", "supply_no": "12345"},
        "water": {"meter_no": "EYDAP-42"},
    }
    created = repo.create_apartment(
        ApartmentRecord(
            building_id=building.id,
            organization_id=default_org.id,
            name="Α1",
            property_identifiers=input_identifiers,
            utility_meters=input_meters,
        )
    )
    # Mutating caller dicts after creation must not affect persisted data
    input_identifiers["kaek"] = "CALLER_MUTATED"
    input_meters["electricity"]["meter_no"] = "CALLER_MUTATED"
    db_session.commit()
    assert created.id is not None

    # Mutating returned domain record dicts (including nested dicts) must not leak
    created.property_identifiers["kaek"] = "RETURNED_MUTATED"
    created.utility_meters["electricity"]["meter_no"] = "RETURNED_MUTATED"

    fetched = repo.get_apartment_by_id(created.id, organization_id=default_org.id)
    assert fetched is not None
    assert fetched.property_identifiers == {"kaek": "050123456789/0/1", "atak": "12345678901"}
    assert fetched.utility_meters == {
        "electricity": {"meter_no": "EL-9001", "supply_no": "12345"},
        "water": {"meter_no": "EYDAP-42"},
    }

    updated = repo.update_apartment(
        replace(
            fetched,
            property_identifiers={"kaek": "050123456789/0/2"},
            utility_meters={"gas": {"meter_no": "EDA-77"}},
        ),
        organization_id=default_org.id,
    )
    db_session.commit()
    assert updated is not None
    refetched = repo.get_apartment_by_uuid(created.public_uuid, organization_id=default_org.id)
    assert refetched is not None
    assert refetched.property_identifiers == {"kaek": "050123456789/0/2"}
    assert refetched.utility_meters == {"gas": {"meter_no": "EDA-77"}}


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
    assert query_count == 2  # 1 query for profiles + 1 selectinload query for all shares (no N+1)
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
            is_active=False,
        )
    )
    db_session.commit()

    assert repo.get_lease_payer_by_uuid(p1.public_uuid, organization_id=second_org.id) is None
    assert len(repo.list_lease_payers(current_lease.id, active_only=True)) == 1
    assert len(repo.list_lease_payers(current_lease.id, active_only=False)) == 2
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
