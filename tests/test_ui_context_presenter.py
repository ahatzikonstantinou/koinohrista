"""Targeted tests for Step 6: Multi-Role Union & Role-Centric Presenters (§10.4, §10.5)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy.orm import Session

from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam.interfaces import ActorContext
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import DashboardPresenter, UIContextPresenter, UnitsPresenter
from app.presenters._context_navigation import build_navigation_items, resolve_enabled_modules
from app.presenters._context_types import resolve_effective_config
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository

AS_OF = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)


def _setup_repos_and_presenters(db_session: Session):
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    rent_repo = SQLAlchemyRentRepository(db_session)
    policy_engine = SiloPolicyEngine(iam_repo, building_repo)
    ctx_presenter = UIContextPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
    )
    units_presenter = UnitsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
        rent_repo=rent_repo,
    )
    dashboard_presenter = DashboardPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
        rent_repo=rent_repo,
    )
    return iam_repo, building_repo, ctx_presenter, units_presenter, dashboard_presenter


def _create_building_scenario(db_session: Session, default_org):
    iam_repo, building_repo, ctx_presenter, units_presenter, dashboard_presenter = (
        _setup_repos_and_presenters(db_session)
    )
    org_id = default_org.id
    assert org_id is not None

    building = building_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Eudoxou 26",
            city="Athens",
            address="Eudoxou 26",
            country_code="GR",
        )
    )
    assert building.id is not None

    apt_own = building_repo.create_apartment(
        ApartmentRecord(organization_id=org_id, building_id=building.id, name="A1")
    )
    apt_other = building_repo.create_apartment(
        ApartmentRecord(organization_id=org_id, building_id=building.id, name="A2")
    )
    assert apt_own.id is not None and apt_other.id is not None

    # Create a lease on A2 WITHOUT an occupancy period -> BUILDING_SILO must still see A2 as vacant!
    lease_other = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apt_other.id,
            tenant_name="Hidden Tenant",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("700.0000"),
        )
    )
    assert lease_other.id is not None

    # Occupancy period on A1 (occupied) with contact info
    building_repo.create_occupancy_period(
        ApartmentOccupancyPeriodRecord(
            organization_id=org_id,
            building_id=building.id,
            apartment_id=apt_own.id,
            status="occupied",
            valid_from=date(2026, 3, 1),
            occupant_display_name="Maria Occupant",
            contact_email="maria@example.com",
            contact_phone="+306900000001",
            postal_address="Eudoxou 26, A1",
            preferred_delivery="email",
        )
    )

    dual_user = iam_repo.create_user(IamUserRecord(email="dual@example.com"))
    assert dual_user.id is not None

    # Grant building_admin on building, unit_owner on A1, and tenant on A2 (portal role)
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=dual_user.id,
            scope_type="building",
            scope_id=building.id,
            role="building_admin",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=dual_user.id,
            scope_type="unit",
            scope_id=apt_own.id,
            role="unit_owner",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=dual_user.id,
            scope_type="lease",
            scope_id=lease_other.id,
            role="tenant",
        )
    )

    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apt_own.id,
            owner_name="Dual Owner",
            user_id=dual_user.id,
            contact_email="owner@example.com",
            contact_phone="+306900000002",
            postal_address="Athens",
            preferred_delivery="email",
        )
    )

    return {
        "building": building,
        "apt_own": apt_own,
        "apt_other": apt_other,
        "dual_user": dual_user,
        "ctx_presenter": ctx_presenter,
        "units_presenter": units_presenter,
        "dashboard_presenter": dashboard_presenter,
        "building_repo": building_repo,
    }


def test_multirole_workspace_switcher_splits_management_and_portal_options(
    db_session: Session, default_org
) -> None:
    sc = _create_building_scenario(db_session, default_org)
    actor = ActorContext(
        user_uuid=sc["dual_user"].public_uuid,
        organization_uuid=default_org.public_uuid,
        active_roles=("building_admin", "unit_owner"),
    )
    vm = sc["ctx_presenter"].present(actor, building_uuid=sc["building"].public_uuid, as_of=AS_OF)

    assert vm.active_roles == ("building_admin", "unit_owner")
    assert vm.active_role == "building_admin"
    assert vm.workspace_switcher.show is True
    assert vm.workspace_switcher.active_roles == ("building_admin", "unit_owner")
    assert [opt.role for opt in vm.workspace_switcher.management_role_options] == [
        "building_admin",
        "unit_owner",
    ]
    assert all(opt.is_active for opt in vm.workspace_switcher.management_role_options)
    assert [opt.role for opt in vm.workspace_switcher.portal_options] == ["tenant"]
    assert all(not opt.is_active for opt in vm.workspace_switcher.portal_options)
    assert vm.workspace_switcher.return_to_management_url is None


def test_navigation_union_merges_roles_and_uses_unified_common_charges(
    db_session: Session, default_org
) -> None:
    sc = _create_building_scenario(db_session, default_org)
    eff = resolve_effective_config(
        building=sc["building"], user=sc["dual_user"], user_locale_input={"ui_language": "el"}
    )

    # building_admin alone: NO leases, NO separate expenses/payments, writable common_charges
    admin_modules = resolve_enabled_modules(roles=("building_admin",), effective_config=eff)
    admin_nav = build_navigation_items(roles=("building_admin",), enabled_modules=admin_modules)
    admin_ids = [item.id for item in admin_nav]
    assert "common_charges" in admin_ids
    assert "expenses" not in admin_ids
    assert "payments" not in admin_ids
    assert "leases" not in admin_ids
    assert next(i for i in admin_nav if i.id == "common_charges").is_read_only is False

    # building_admin + unit_owner: INCLUDES leases AND keeps common_charges writable
    dual_modules = resolve_enabled_modules(
        roles=("building_admin", "unit_owner"), effective_config=eff
    )
    dual_nav = build_navigation_items(
        roles=("building_admin", "unit_owner"), enabled_modules=dual_modules
    )
    dual_ids = [item.id for item in dual_nav]
    assert "common_charges" in dual_ids
    assert "expenses" not in dual_ids
    assert "payments" not in dual_ids
    assert "leases" in dual_ids
    assert next(i for i in dual_nav if i.id == "common_charges").is_read_only is False


def test_units_presenter_role_centric_tabs_and_occupancy_contacts(
    db_session: Session, default_org
) -> None:
    sc = _create_building_scenario(db_session, default_org)
    actor = ActorContext(
        user_uuid=sc["dual_user"].public_uuid,
        organization_uuid=default_org.public_uuid,
        active_roles=("building_admin", "unit_owner"),
    )
    own_lease = sc["building_repo"].create_lease(LeaseRecord(
        organization_id=default_org.id, apartment_id=sc["apt_own"].id,
        tenant_name="Private renter", start_date=date(2026, 6, 1), monthly_rent=Decimal("480"),
    ))

    units_vm = sc["units_presenter"].present_units_list(
        actor, building_uuid=sc["building"].public_uuid, year=2026, month=6, as_of=AS_OF
    )
    by_uuid = {item.apartment_uuid: item for item in units_vm.items}

    # A1 has active occupancy period (occupied) and actor owns it -> both manager & owner tabs
    a1 = by_uuid[sc["apt_own"].public_uuid]
    assert a1.occupancy_status == "Α"
    assert a1.occupancy_kind == "occupied"
    assert a1.occupancy_valid_from == date(2026, 3, 1)
    assert a1.show_manager_tabs is True
    assert a1.show_owner_tabs is True

    # A2 has a LeaseRecord but NO occupancy period -> vacant ("Κ") and manager-only tabs
    a2 = by_uuid[sc["apt_other"].public_uuid]
    assert a2.occupancy_status == "Κ"
    assert a2.occupancy_kind == "vacant"
    assert a2.occupancy_valid_from is None
    assert a2.show_manager_tabs is True
    assert a2.show_owner_tabs is False

    # Unit Card for A1 exposes occupant_contact & owner_contacts
    card_own = sc["units_presenter"].present_unit_card(
        actor, apartment_uuid=sc["apt_own"].public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert card_own.show_manager_tabs is True
    assert card_own.show_owner_tabs is True
    assert card_own.occupant_contact is not None
    assert card_own.occupant_contact.contact_email == "maria@example.com"
    assert card_own.occupant_contact.preferred_delivery == "email"
    assert len(card_own.owner_contacts) == 1
    assert card_own.owner_contacts[0].contact_email == "owner@example.com"
    assert card_own.can_manage_occupancy is True
    assert card_own.can_offset_tenant_expense is True
    assert card_own.active_lease.lease_uuid == own_lease.public_uuid
    assert card_own.active_lease.monthly_rent == Decimal("480")
    assert card_own.rent_summary is None

    # Unit Card for A2 hides owner tabs (Zero Enumeration) and has no occupant contact
    card_other = sc["units_presenter"].present_unit_card(
        actor, apartment_uuid=sc["apt_other"].public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert card_other.show_manager_tabs is True
    assert card_other.show_owner_tabs is False
    assert card_other.occupant_contact is None
    assert card_other.owners == ()
    assert card_other.active_lease is None
    assert card_other.can_offset_tenant_expense is False


def test_dashboard_presenter_counts_occupancy_periods_and_unions_silos(
    db_session: Session, default_org
) -> None:
    sc = _create_building_scenario(db_session, default_org)
    actor = ActorContext(
        user_uuid=sc["dual_user"].public_uuid,
        organization_uuid=default_org.public_uuid,
        active_roles=("building_admin", "unit_owner"),
    )
    vm = sc["dashboard_presenter"].present(
        actor, building_uuid=sc["building"].public_uuid, year=2026, month=6, as_of=AS_OF
    )
    # Only A1 has an active occupancy period (A2 lease alone does NOT count as occupied)
    assert vm.apartment_count == 2
    assert vm.occupied_apartment_count == 1
    assert "BUILDING_SILO" in vm.visible_silos
    assert "OWNERSHIP_SILO" in vm.visible_silos
