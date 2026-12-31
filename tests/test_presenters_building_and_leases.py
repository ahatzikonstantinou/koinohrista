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
    OilTankSettlementPayerRecord,
    OilTankSettlementRecord,
    ReserveFundEntryRecord,
    SubmeterParticipantRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import ExpenseAllocationRecord, ExpenseBillRecord
from app.domain.rent import LeaseRentTermRecord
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
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.schemas.leases import (
    LeaseCreateRequest,
    LeaseTerminateRequest,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette", "app.db", "app.database")


def test_lease_lifecycle_schemas_validate_term_fields_and_intervals() -> None:
    request = LeaseCreateRequest(
        apartment_uuid=str(uuid.uuid4()),
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        monthly_rent=Decimal("700"),
        billing_cycle="monthly",
        due_day=31,
        proration_strategy="actual_days",
        tenants=[{"full_name": "Tenant", "percentage": "100"}],
    )
    assert request.due_day == 31
    with pytest.raises(ValueError, match="end_date"):
        LeaseCreateRequest(
            apartment_uuid=str(uuid.uuid4()),
            start_date=date(2026, 2, 1),
            end_date=date(2026, 1, 31),
            monthly_rent=Decimal("700"),
            tenants=[{"full_name": "Tenant", "percentage": "100"}],
        )
    with pytest.raises(ValueError, match="effective_from"):
        LeaseTerminateRequest(termination_date=date(2026, 6, 1), effective_from=date(2026, 6, 2))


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
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=policy_engine,
        rent_repo=SQLAlchemyRentRepository(db_session),
        ledger_repo=SQLAlchemyLedgerRepository(db_session),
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
            post_issue_correction_mode="carryover_adjustment",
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
            default_collection_mode="common_charges",
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=a1.id, share_value=Decimal("600.0000")),
                AllocationProfileShareRecord(apartment_id=a2.id, share_value=Decimal("400.0000")),
            ),
        )
    )
    building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=b_oil.id,
            name="Natural Gas",
            allocation_method="submeter",
            default_collection_mode="standalone",
            closed_unit_owner_pct=Decimal("30.00"),
            is_default=False,
            participants=(
                SubmeterParticipantRecord(apartment_id=a1.id, is_active=True),
                SubmeterParticipantRecord(apartment_id=a2.id, is_active=True),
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
            measurement_type="move_in",
            apartment_id=a2.id,
            estimated_value=Decimal("1250.00"),
        )
    )

    vm_oil = bld_presenter.present(admin_actor, building_uuid=b_oil.public_uuid, year=2026, month=2)
    assert vm_oil.is_empty is False
    assert vm_oil.has_iban is True
    assert vm_oil.iban_masked is not None and raw_iban not in vm_oil.iban_masked
    assert vm_oil.postal_code == "11743"
    assert vm_oil.oil_tank_capacity_liters == Decimal("3000.00")
    assert vm_oil.can_edit_building is True
    assert vm_oil.post_issue_correction_mode == "carryover_adjustment"
    assert vm_oil.can_edit_oil is True
    assert "submeter" in vm_oil.supported_allocation_methods
    assert "metered" not in vm_oil.supported_allocation_methods
    assert len(vm_oil.allocation_profiles) == 2
    general_prof = next(p for p in vm_oil.allocation_profiles if p.name == "General")
    assert general_prof.default_collection_mode == "common_charges"
    assert general_prof.total_shares == Decimal("1000.0000")
    assert len(general_prof.shares) == 2
    assert general_prof.participants == ()
    assert not hasattr(general_prof.shares[0], "previous_reading")
    assert not hasattr(general_prof.shares[0], "current_reading")
    assert not hasattr(general_prof.shares[0], "rollover_max")

    gas_prof = next(p for p in vm_oil.allocation_profiles if p.name == "Natural Gas")
    assert gas_prof.allocation_method == "submeter"
    assert gas_prof.default_collection_mode == "standalone"
    assert gas_prof.closed_unit_owner_pct == Decimal("0.00")
    assert gas_prof.total_shares == Decimal("0.00")
    assert gas_prof.shares == ()
    assert [p.apartment_uuid for p in gas_prof.participants] == [a1.public_uuid, a2.public_uuid]
    assert vm_oil.oil is not None
    assert len(vm_oil.oil.purchases) == 1
    assert len(vm_oil.oil.balances) == 1
    assert vm_oil.oil.balances[0].apartment_name == a2.name
    assert vm_oil.oil.balances[0].estimated_value == Decimal("1250.00")
    assert vm_oil.oil.summary.period_purchases_liters == Decimal("500.00")

    # Unit owner scoped to A1 sees only A1 shares & participants and cannot edit building
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org_id, user_id=org_owner.id, scope_type="unit", scope_id=a1.id, role="unit_owner")
    )
    building_repo.create_unit_owner(
        UnitOwnerRecord(organization_id=org_id, apartment_id=a1.id, owner_name="Owner A1", user_id=org_owner.id)
    )
    vm_owner = bld_presenter.present(owner_actor, building_uuid=b_oil.public_uuid, year=2026, month=2)
    assert vm_owner.can_edit_building is False
    assert vm_owner.can_edit_oil is False
    assert vm_owner.oil.balances[0].apartment_name is None
    assert vm_owner.oil.balances[0].estimated_value is None
    owner_general = next(p for p in vm_owner.allocation_profiles if p.name == "General")
    owner_gas = next(p for p in vm_owner.allocation_profiles if p.name == "Natural Gas")
    assert [s.apartment_uuid for s in owner_general.shares] == [a1.public_uuid]
    assert [p.apartment_uuid for p in owner_gas.participants] == [a1.public_uuid]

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
    SQLAlchemyRentRepository(db_session).create_rent_term(
        LeaseRentTermRecord(
            organization_id=org_id,
            lease_id=ls1_active.id,
            monthly_amount=Decimal("700.00"),
            valid_from=date(2026, 1, 1),
            billing_cycle="monthly",
            due_day=1,
            proration_strategy="actual_days",
        )
    )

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
        IamUserRoleRecord(organization_id=org_id, user_id=org_admin.id, scope_type="organization", role="org_admin")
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
    assert owner_vm.active_leases[0].payers[0].valid_from is None
    assert owner_vm.active_leases[0].write_capabilities.can_manage_terms is True
    assert owner_vm.active_leases[0].active_term.monthly_amount == Decimal("700.00")
    assert owner_vm.active_leases[0].rent_terms[0].public_uuid
    assert owner_vm.active_leases[0].allowed_strategies["proration"].allowed == (
        "actual_days",
        "full_period",
    )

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


def test_building_presenter_live_reserve_fund_and_leases_oil_settlements(
    db_session: Session, default_org
) -> None:
    iam_repo, building_repo, _, _, bld_presenter, leases_presenter = _setup(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    org_id = default_org.id
    assert org_id is not None

    org_admin = iam_repo.create_user(IamUserRecord(email="rf_admin@example.com"))
    assert org_admin.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=org_admin.id, scope_type="organization", role="org_admin"
        )
    )
    admin_actor = ActorContext(
        user_uuid=org_admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="org_admin"
    )

    bld = building_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Reserve Bldg",
            initial_reserve_fund=Decimal("500.00"),
            module_overrides={"has_oil_tank": True},
        )
    )
    assert bld.id is not None
    building_repo.create_reserve_fund_entry(
        ReserveFundEntryRecord(
            organization_id=org_id,
            building_id=bld.id,
            entry_date=date(2026, 2, 1),
            entry_type="contribution",
            party_type="tenant",
            amount=Decimal("200.00"),
            currency="EUR",
            source_type="oil_move_in",
        )
    )
    building_repo.create_reserve_fund_entry(
        ReserveFundEntryRecord(
            organization_id=org_id,
            building_id=bld.id,
            entry_date=date(2026, 2, 15),
            entry_type="withdrawal",
            party_type="tenant",
            amount=Decimal("150.00"),
            currency="EUR",
            source_type="oil_move_out",
        )
    )
    building_repo.create_reserve_fund_entry(
        ReserveFundEntryRecord(
            organization_id=org_id,
            building_id=bld.id,
            entry_date=date(2026, 2, 15),
            entry_type="offset_recovery",
            party_type="tenant",
            amount=Decimal("50.00"),
            currency="EUR",
            source_type="oil_move_out",
        )
    )

    bld_vm = bld_presenter.present(
        admin_actor, building_uuid=bld.public_uuid, year=2026, month=2,
        as_of=datetime(2026, 2, 20, tzinfo=timezone.utc),
    )
    assert bld_vm.reserve_fund is not None
    assert bld_vm.reserve_fund.initial_reserve_fund == Decimal("500.00")
    assert bld_vm.reserve_fund.total_contributions == Decimal("250.00")
    assert bld_vm.reserve_fund.total_withdrawals == Decimal("150.00")
    assert bld_vm.reserve_fund.closing_balance == Decimal("600.00")
    assert bld_vm.reserve_fund.entries_processed == 3

    a1 = building_repo.create_apartment(ApartmentRecord(organization_id=org_id, building_id=bld.id, name="A1"))
    assert a1.id is not None
    lease = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=a1.id,
            tenant_name="Oil Tenant",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("600.00"),
            is_active=True,
        )
    )
    assert lease.id is not None
    lp = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=lease.id,
            payer_name="Oil Tenant",
            payer_role="primary_tenant",
            charge_category="oil",
            split_type="percentage",
            split_value=Decimal("100.00"),
        )
    )
    assert lp.id is not None

    bill = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=a1.id,
            lease_id=lease.id,
            title="Oil Purchase Feb",
            collection_mode="standalone",
            status="issued",
            payer_responsibility="tenant",
            entry_direction="charge",
            origin_type="oil_purchase",
            billing_year=2026,
            billing_month=2,
            bill_date=date(2026, 2, 5),
            amount_original=Decimal("120.00"),
            amount_base=Decimal("120.00"),
        )
    )
    assert bill.id is not None
    ledger_repo.replace_expense_allocations_for_bill(
        bill.id,
        [
            ExpenseAllocationRecord(
                organization_id=org_id,
                building_id=bld.id,
                expense_bill_id=bill.id,
                apartment_id=a1.id,
                lease_id=lease.id,
                lease_payer_id=lp.id,
                collection_mode="standalone",
                payer_responsibility="tenant",
                payer_name="Oil Tenant",
                share_pct=Decimal("100.00"),
                currency="EUR",
                amount_due=Decimal("120.00"),
                amount_paid=Decimal("20.00"),
                status="partially_paid",
            )
        ],
        organization_id=org_id,
    )

    tank_bal = building_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=org_id,
            building_id=bld.id,
            measured_at=datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc),
            level_cm=Decimal("40.00"),
            liters=Decimal("400.00"),
        )
    )
    assert tank_bal.id is not None

    settlement = building_repo.create_oil_tank_settlement(
        OilTankSettlementRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=a1.id,
            lease_id=lease.id,
            oil_tank_balance_id=tank_bal.id,
            expense_bill_id=bill.id,
            settlement_type="move_in",
            settlement_date=date(2026, 1, 1),
            remaining_liters=Decimal("400.00"),
            share_pct=Decimal("100.00"),
            gross_amount=Decimal("480.00"),
            offset_amount=Decimal("0.00"),
            net_amount=Decimal("480.00"),
            currency="EUR",
            status="confirmed",
            manual_override=True,
        )
    )
    assert settlement.id is not None
    building_repo.replace_oil_tank_settlement_payers(
        settlement.id,
        [
            OilTankSettlementPayerRecord(
                organization_id=org_id,
                settlement_id=settlement.id,
                lease_payer_id=lp.id,
                payer_name="Oil Tenant",
                split_pct=Decimal("100.00"),
                gross_amount=Decimal("480.00"),
                offset_amount=Decimal("0.00"),
                net_amount=Decimal("480.00"),
            ),
        ],
        organization_id=org_id,
    )

    lease_vm = leases_presenter.present(
        admin_actor, building_uuid=bld.public_uuid, as_of=datetime(2026, 2, 20, tzinfo=timezone.utc)
    )
    assert len(lease_vm.active_leases) == 1
    item = lease_vm.active_leases[0]
    assert len(item.oil_settlements) == 1
    st = item.oil_settlements[0]
    assert st.settlement_type == "move_in"
    assert st.net_amount == Decimal("480.00")
    assert st.manual_override is True
    assert st.desync_warning == "manual_override_desynced"
    assert st.expense_bill_uuid == bill.public_uuid
    assert len(st.payers) == 1
    assert st.payers[0].lease_payer_uuid == lp.public_uuid
    assert st.payers[0].net_amount == Decimal("480.00")
    assert len(item.open_oil_expenses) == 1
    exp = item.open_oil_expenses[0]
    assert exp.public_uuid == bill.public_uuid
    assert exp.balance_due == Decimal("100.00")
    assert exp.lease_payer_uuid == lp.public_uuid


def test_building_presenter_links_purchase_before_after_balances(
    db_session: Session, default_org
) -> None:
    """BuildingPresenter exposes source_purchase_uuid on balances and before/after refs on purchases."""
    iam_repo, building_repo, _, _, bld_presenter, _ = _setup(db_session)
    org_id = default_org.id
    assert org_id is not None

    admin = iam_repo.create_user(IamUserRecord(email="oil_link_admin@example.com"))
    assert admin.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=admin.id, scope_type="organization", role="building_admin"
        )
    )
    actor = ActorContext(
        user_uuid=admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="org_admin"
    )
    bld = building_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Oil Links Bldg",
            country_code="GR",
            module_overrides={"has_oil_tank": True},
            oil_tank_length_cm=Decimal("200"),
            oil_tank_width_cm=Decimal("100"),
            oil_tank_height_cm=Decimal("150"),
        )
    )
    assert bld.id is not None
    purchase = building_repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=org_id,
            building_id=bld.id,
            purchase_date=date(2026, 2, 10),
            liters=Decimal("500.00"),
            price_per_liter=Decimal("1.4000"),
            total_cost=Decimal("700.00"),
            remaining_liters=Decimal("500.00"),
            billing_year=2026,
            billing_month=2,
        )
    )
    assert purchase.id is not None
    b_before = building_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=org_id,
            building_id=bld.id,
            measured_at=datetime(2026, 2, 10, 0, 0, tzinfo=timezone.utc),
            level_cm=Decimal("20.00"),
            liters=Decimal("400.00"),
            estimated_value=Decimal("400.00"),
            measurement_type="purchase_before",
            source_purchase_id=purchase.id,
        )
    )
    b_after = building_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=org_id,
            building_id=bld.id,
            measured_at=datetime(2026, 2, 10, 0, 1, tzinfo=timezone.utc),
            level_cm=Decimal("45.00"),
            liters=Decimal("900.00"),
            estimated_value=Decimal("1100.00"),
            measurement_type="purchase_after",
            source_purchase_id=purchase.id,
        )
    )
    b_periodic = building_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=org_id,
            building_id=bld.id,
            measured_at=datetime(2026, 2, 15, 0, 0, tzinfo=timezone.utc),
            level_cm=Decimal("30.00"),
            liters=Decimal("600.00"),
            measurement_type="periodic",
        )
    )

    vm = bld_presenter.present(actor, building_uuid=bld.public_uuid, year=2026, month=2)
    assert vm.oil is not None
    assert len(vm.oil.purchases) == 1
    p_item = vm.oil.purchases[0]
    assert p_item.before_balance is not None
    assert p_item.before_balance.public_uuid == b_before.public_uuid
    assert p_item.before_balance.level_cm == Decimal("20.00")
    assert p_item.before_balance.liters == Decimal("400.00")
    assert p_item.before_balance.estimated_value == Decimal("400.00")
    assert p_item.before_balance.measurement_type == "purchase_before"
    assert p_item.after_balance is not None
    assert p_item.after_balance.public_uuid == b_after.public_uuid
    assert p_item.after_balance.level_cm == Decimal("45.00")
    assert p_item.after_balance.liters == Decimal("900.00")
    assert p_item.after_balance.estimated_value == Decimal("1100.00")
    assert p_item.after_balance.measurement_type == "purchase_after"

    bal_by_uuid = {b.public_uuid: b for b in vm.oil.balances}
    assert bal_by_uuid[b_before.public_uuid].source_purchase_uuid == purchase.public_uuid
    assert bal_by_uuid[b_after.public_uuid].source_purchase_uuid == purchase.public_uuid
    assert bal_by_uuid[b_periodic.public_uuid].source_purchase_uuid is None
