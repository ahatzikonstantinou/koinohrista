"""Unit, 3-Silo security, Zero Dead UI, and AST purity tests for BuildingPresenter, LeasesPresenter & context.py."""

from __future__ import annotations

import ast
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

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
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import (
    BuildingDetailViewModel,
    BuildingPresenter,
    LeasesPresenter,
    LeasesViewModel,
    UIContextPresenter,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository

ROOT_DIR = Path(__file__).resolve().parent.parent
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette", "app.db", "app.database")


@pytest.mark.parametrize(
    "rel_path",
    [
        "app/presenters/building_presenter.py",
        "app/presenters/leases_presenter.py",
        "app/presenters/context.py",
    ],
)
def test_new_presenters_have_no_forbidden_imports(rel_path: str) -> None:
    """Presenters must stay free of SQLAlchemy, FastAPI, Starlette, and DB modules."""
    py_file = ROOT_DIR / rel_path
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                for forbidden in FORBIDDEN_PREFIXES:
                    assert not (alias.name == forbidden or alias.name.startswith(f"{forbidden}."))
        elif isinstance(node, ast.ImportFrom) and node.module:
            for forbidden in FORBIDDEN_PREFIXES:
                assert not (node.module == forbidden or node.module.startswith(f"{forbidden}."))


def _setup(db_session: Session):
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    policy_engine = SiloPolicyEngine(iam_repo, building_repo)
    crypto = FieldCryptoService("test-presenter-secret-key")
    ctx_presenter = UIContextPresenter(
        iam_repo=iam_repo, building_repo=building_repo, policy_engine=policy_engine
    )
    bld_presenter = BuildingPresenter(
        iam_repo=iam_repo, building_repo=building_repo, policy_engine=policy_engine, crypto_service=crypto
    )
    leases_presenter = LeasesPresenter(
        iam_repo=iam_repo, building_repo=building_repo, policy_engine=policy_engine
    )
    return iam_repo, building_repo, crypto, ctx_presenter, bld_presenter, leases_presenter


def test_context_navigation_cleanup_and_can_create_building(
    db_session: Session, default_org
) -> None:
    iam_repo, building_repo, _, ctx_presenter, _, _ = _setup(db_session)
    org_id = default_org.id
    assert org_id is not None

    org_admin = iam_repo.create_user(IamUserRecord(email="org_admin@example.com"))
    org_owner = iam_repo.create_user(IamUserRecord(email="org_owner@example.com"))
    assert org_admin.id is not None and org_owner.id is not None

    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=org_admin.id, scope_type="organization", role="building_admin"
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=org_owner.id, scope_type="organization", role="unit_owner"
        )
    )

    admin_actor = ActorContext(
        user_uuid=org_admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="org_admin"
    )
    owner_actor = ActorContext(
        user_uuid=org_owner.public_uuid, organization_uuid=default_org.public_uuid, active_role="unit_owner"
    )

    # Empty DB: both org_admin and org-level unit_owner can create the 1st building
    admin_ctx_empty = ctx_presenter.present(admin_actor)
    owner_ctx_empty = ctx_presenter.present(owner_actor)
    assert admin_ctx_empty.can_create_building is True
    assert owner_ctx_empty.can_create_building is True
    assert any(i.id == "building" and i.route == "#building" for i in admin_ctx_empty.navigation_items)
    assert any(i.id == "building" and i.route == "#building" for i in owner_ctx_empty.navigation_items)
    assert not any(i.route == "#heating-oil" for i in admin_ctx_empty.navigation_items)
    assert not any(i.route == "#heating-oil" for i in owner_ctx_empty.navigation_items)

    # Once a building exists, org-level unit_owner can no longer create additional buildings
    b1 = building_repo.create_building(
        BuildingRecord(organization_id=org_id, name="First", module_overrides={"has_oil_tank": True})
    )
    assert b1.id is not None
    apt = building_repo.create_apartment(
        ApartmentRecord(organization_id=org_id, building_id=b1.id, name="A1")
    )
    assert apt.id is not None
    lease = building_repo.create_lease(
        LeaseRecord(organization_id=org_id, apartment_id=apt.id, tenant_name="T1", start_date=date(2026, 1, 1))
    )
    assert lease.id is not None
    tenant = iam_repo.create_user(IamUserRecord(email="tenant_nav@example.com"))
    assert tenant.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=tenant.id, scope_type="lease", scope_id=lease.id, role="tenant"
        )
    )

    assert ctx_presenter.present(admin_actor, building_uuid=b1.public_uuid).can_create_building is True
    assert ctx_presenter.present(owner_actor).can_create_building is False

    tenant_ctx = ctx_presenter.present(
        ActorContext(
            user_uuid=tenant.public_uuid, organization_uuid=default_org.public_uuid, active_role="tenant"
        ),
        building_uuid=b1.public_uuid,
    )
    assert not any(i.route == "#heating-oil" for i in tenant_ctx.navigation_items)
    assert not any(i.route == "#building" for i in tenant_ctx.navigation_items)


def test_building_presenter_empty_db_oil_conditional_and_silo(
    db_session: Session, default_org, second_org
) -> None:
    iam_repo, building_repo, crypto, _, bld_presenter, _ = _setup(db_session)
    org_id = default_org.id
    assert org_id is not None and second_org.id is not None

    org_owner = iam_repo.create_user(IamUserRecord(email="b_owner@example.com"))
    org_admin = iam_repo.create_user(IamUserRecord(email="b_admin@example.com"))
    assert org_owner.id is not None and org_admin.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org_id, user_id=org_owner.id, scope_type="organization", role="unit_owner")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org_id, user_id=org_admin.id, scope_type="organization", role="building_admin")
    )

    owner_actor = ActorContext(
        user_uuid=org_owner.public_uuid, organization_uuid=default_org.public_uuid, active_role="unit_owner"
    )
    admin_actor = ActorContext(
        user_uuid=org_admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="org_admin"
    )

    # Empty DB bootstrap view
    empty_vm = bld_presenter.present(owner_actor, building_uuid=None)
    assert isinstance(empty_vm, BuildingDetailViewModel)
    assert empty_vm.is_empty is True
    assert empty_vm.can_create_building is True
    assert empty_vm.can_edit_building is False
    assert empty_vm.oil is None

    # Create building with IBAN and oil tank
    raw_iban = "GR1601101250000000012300695"
    b_oil = building_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Eudoxou 26",
            city="Athens",
            address="Eudoxou 26",
            country_code="GR",
            module_overrides={"has_oil_tank": True, "postal_code": "11743"},
            initial_reserve_fund=Decimal("500.00"),
            oil_tank_length_cm=Decimal("200"),
            oil_tank_width_cm=Decimal("100"),
            oil_tank_height_cm=Decimal("150"),
            iban_encrypted=crypto.encrypt_iban(raw_iban),
            iban_hmac=crypto.compute_iban_hmac(raw_iban),
        )
    )
    assert b_oil.id is not None
    a1 = building_repo.create_apartment(ApartmentRecord(organization_id=org_id, building_id=b_oil.id, name="A1"))
    a2 = building_repo.create_apartment(ApartmentRecord(organization_id=org_id, building_id=b_oil.id, name="A2"))
    assert a1.id is not None and a2.id is not None

    building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=b_oil.id,
            name="General",
            allocation_method="per_mill",
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=a1.id, share_value=Decimal("600.0000")),
                AllocationProfileShareRecord(apartment_id=a2.id, share_value=Decimal("400.0000")),
            ),
        )
    )
    building_repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=org_id,
            building_id=b_oil.id,
            purchase_date=date(2026, 2, 10),
            liters=Decimal("500.00"),
            price_per_liter=Decimal("1.3000"),
            total_cost=Decimal("650.00"),
            remaining_liters=Decimal("500.00"),
            billing_year=2026,
            billing_month=2,
        )
    )
    building_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=org_id,
            building_id=b_oil.id,
            measured_at=datetime(2026, 2, 15, 10, 0, tzinfo=timezone.utc),
            level_cm=Decimal("50.00"),
            liters=Decimal("1000.00"),
        )
    )

    vm_oil = bld_presenter.present(admin_actor, building_uuid=b_oil.public_uuid, year=2026, month=2)
    assert vm_oil.is_empty is False
    assert vm_oil.has_iban is True
    assert vm_oil.iban_masked is not None and raw_iban not in vm_oil.iban_masked
    assert vm_oil.postal_code == "11743"
    assert vm_oil.oil_tank_capacity_liters == Decimal("3000.00")
    assert vm_oil.can_edit_building is True
    assert vm_oil.can_edit_oil is True
    assert len(vm_oil.allocation_profiles) == 1
    assert vm_oil.allocation_profiles[0].total_shares == Decimal("1000.0000")
    assert len(vm_oil.allocation_profiles[0].shares) == 2
    assert vm_oil.oil is not None
    assert len(vm_oil.oil.purchases) == 1
    assert len(vm_oil.oil.balances) == 1
    assert vm_oil.oil.summary.period_purchases_liters == Decimal("500.00")

    # Unit owner scoped to A1 sees only A1 shares and cannot edit building
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org_id, user_id=org_owner.id, scope_type="unit", scope_id=a1.id, role="unit_owner")
    )
    building_repo.create_unit_owner(
        UnitOwnerRecord(organization_id=org_id, apartment_id=a1.id, owner_name="Owner A1", user_id=org_owner.id)
    )
    vm_owner = bld_presenter.present(owner_actor, building_uuid=b_oil.public_uuid, year=2026, month=2)
    assert vm_owner.can_edit_building is False
    assert vm_owner.can_edit_oil is False
    assert [s.apartment_uuid for s in vm_owner.allocation_profiles[0].shares] == [a1.public_uuid]

    # Building without oil tank hides oil section (Zero Dead UI)
    b_no_oil = building_repo.create_building(
        BuildingRecord(organization_id=org_id, name="No Oil", module_overrides={"has_oil_tank": False})
    )
    vm_no_oil = bld_presenter.present(admin_actor, building_uuid=b_no_oil.public_uuid)
    assert vm_no_oil.has_oil_tank is False
    assert vm_no_oil.oil is None

    # Cross-org building raises SiloAccessDeniedError
    b_other = building_repo.create_building(BuildingRecord(organization_id=second_org.id, name="Other Org"))
    with pytest.raises(SiloAccessDeniedError):
        bld_presenter.present(admin_actor, building_uuid=b_other.public_uuid)


def test_leases_presenter_silo_isolation_and_payers(
    db_session: Session, default_org
) -> None:
    iam_repo, building_repo, _, _, _, leases_presenter = _setup(db_session)
    org_id = default_org.id
    assert org_id is not None

    bld = building_repo.create_building(BuildingRecord(organization_id=org_id, name="Leases Bldg"))
    assert bld.id is not None
    a1 = building_repo.create_apartment(ApartmentRecord(organization_id=org_id, building_id=bld.id, name="A1"))
    a2 = building_repo.create_apartment(ApartmentRecord(organization_id=org_id, building_id=bld.id, name="A2"))
    assert a1.id is not None and a2.id is not None

    ls1_active = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=a1.id,
            tenant_name="Alice",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("700.00"),
            is_active=True,
        )
    )
    ls1_past = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=a1.id,
            tenant_name="Old Alice",
            start_date=date(2024, 1, 1),
            end_date=date(2025, 12, 31),
            monthly_rent=Decimal("650.00"),
            is_active=False,
        )
    )
    ls2_active = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=a2.id,
            tenant_name="Bob",
            start_date=date(2026, 2, 1),
            monthly_rent=Decimal("800.00"),
            is_active=True,
        )
    )
    assert ls1_active.id is not None and ls1_past.id is not None and ls2_active.id is not None

    building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=ls1_active.id,
            payer_name="Alice",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("60.00"),
            grace_days=5,
        )
    )

    owner_a1 = iam_repo.create_user(IamUserRecord(email="owner_a1@example.com"))
    bld_admin = iam_repo.create_user(IamUserRecord(email="bld_admin_leases@example.com"))
    org_admin = iam_repo.create_user(IamUserRecord(email="org_admin_leases@example.com"))
    assert owner_a1.id is not None and bld_admin.id is not None and org_admin.id is not None

    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org_id, user_id=owner_a1.id, scope_type="unit", scope_id=a1.id, role="unit_owner")
    )
    building_repo.create_unit_owner(
        UnitOwnerRecord(organization_id=org_id, apartment_id=a1.id, owner_name="Owner A1", user_id=owner_a1.id)
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org_id, user_id=bld_admin.id, scope_type="building", scope_id=bld.id, role="building_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org_id, user_id=org_admin.id, scope_type="organization", role="building_admin")
    )

    # unit_owner sees ONLY A1 leases (active + past) and payer grace_days
    owner_vm = leases_presenter.present(
        ActorContext(user_uuid=owner_a1.public_uuid, organization_uuid=default_org.public_uuid, active_role="unit_owner"),
        building_uuid=bld.public_uuid,
        as_of=datetime(2026, 3, 1, tzinfo=timezone.utc),
    )
    assert isinstance(owner_vm, LeasesViewModel)
    assert owner_vm.can_write is True
    assert [a.public_uuid for a in owner_vm.apartments] == [a1.public_uuid]
    assert [ls.public_uuid for ls in owner_vm.active_leases] == [ls1_active.public_uuid]
    assert [ls.public_uuid for ls in owner_vm.past_leases] == [ls1_past.public_uuid]
    assert owner_vm.active_leases[0].payers[0].grace_days == 5

    # Filtering by another owner's apartment raises Zero Enumeration
    with pytest.raises(SiloAccessDeniedError):
        leases_presenter.present(
            ActorContext(user_uuid=owner_a1.public_uuid, organization_uuid=default_org.public_uuid, active_role="unit_owner"),
            building_uuid=bld.public_uuid,
            apartment_uuid=a2.public_uuid,
        )

    # building_admin is strictly blocked from OWNERSHIP/TENANCY leases
    with pytest.raises(SiloAccessDeniedError):
        leases_presenter.present(
            ActorContext(user_uuid=bld_admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="building_admin"),
            building_uuid=bld.public_uuid,
        )

    # org_admin sees all apartments and leases
    admin_vm = leases_presenter.present(
        ActorContext(user_uuid=org_admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="org_admin"),
        building_uuid=bld.public_uuid,
    )
    assert len(admin_vm.active_leases) == 2
    assert len(admin_vm.past_leases) == 1
