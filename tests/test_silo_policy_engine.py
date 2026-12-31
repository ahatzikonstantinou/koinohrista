from __future__ import annotations

import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import (
    IamEmergencyDelegationRecord,
    IamUserRecord,
    IamUserRoleRecord,
)
from app.iam import (
    MANAGEMENT_ROLES,
    PORTAL_ROLES,
    AccessMode,
    ActorContext,
    BreakGlassService,
    DataSilo,
    InsuranceScopeTarget,
    InvalidCredentialsError,
    InvalidTokenError,
    LocalBuiltInAuthProvider,
    PolicyTarget,
    SiloAccessDeniedError,
    SiloPolicyEngine,
    resolve_insurance_silo,
    validate_active_roles_combination,
)
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository


def _build_fixture_world(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> dict:
    iam_repo = SQLAlchemyIAMRepository(db_session)
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(iam_repo)
    bg_service = BreakGlassService(iam_repo)
    engine = SiloPolicyEngine(iam_repo, bld_repo)

    bld1 = bld_repo.create_building(
        BuildingRecord(organization_id=default_org.id, name="Athens Tower", address="Solonos 10")
    )
    bld2 = bld_repo.create_building(
        BuildingRecord(organization_id=default_org.id, name="Patras Villa", address="Korinthou 5")
    )
    org2_bld = bld_repo.create_building(
        BuildingRecord(organization_id=second_org.id, name="Other Org Building", address="Ermou 1")
    )
    assert bld1.id is not None and bld2.id is not None and org2_bld.id is not None

    apt1 = bld_repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=bld1.id, name="A1")
    )
    apt2 = bld_repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=bld1.id, name="A2")
    )
    apt_bld2 = bld_repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=bld2.id, name="B1")
    )
    org2_apt = bld_repo.create_apartment(
        ApartmentRecord(organization_id=second_org.id, building_id=org2_bld.id, name="X1")
    )
    assert apt1.id is not None and apt2.id is not None and apt_bld2.id is not None and org2_apt.id is not None

    lease1 = bld_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            tenant_name="Tenant One",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("750.0000"),
        )
    )
    lease2 = bld_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt2.id,
            tenant_name="Tenant Two",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("650.0000"),
        )
    )
    org2_lease = bld_repo.create_lease(
        LeaseRecord(
            organization_id=second_org.id,
            apartment_id=org2_apt.id,
            tenant_name="Other Org Tenant",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("900.0000"),
        )
    )
    assert lease1.id is not None and lease2.id is not None and org2_lease.id is not None

    pw_hash = provider.hash_password("TestSecret#2026")
    t0 = datetime(2026, 1, 1, 10, 0, tzinfo=timezone.utc)

    admin_user = iam_repo.create_user(IamUserRecord(email="badmin@example.com", password_hash=pw_hash))
    owner_user = iam_repo.create_user(
        IamUserRecord(
            email="owner@example.com",
            password_hash=pw_hash,
            emergency_inactivity_days=30,
            last_active_at=t0,
        )
    )
    bare_user = iam_repo.create_user(IamUserRecord(email="bare@example.com", password_hash=pw_hash))
    pm_user = iam_repo.create_user(IamUserRecord(email="pm@example.com", password_hash=pw_hash))
    tenant_user = iam_repo.create_user(IamUserRecord(email="tenant@example.com", password_hash=pw_hash))
    other_tenant = iam_repo.create_user(IamUserRecord(email="tenant2@example.com", password_hash=pw_hash))
    staff_user = iam_repo.create_user(IamUserRecord(email="staff@example.com", password_hash=pw_hash))
    accountant_user = iam_repo.create_user(IamUserRecord(email="acct@example.com", password_hash=pw_hash))
    agent_user = iam_repo.create_user(IamUserRecord(email="agent@example.com", password_hash=pw_hash))
    heir_user = iam_repo.create_user(IamUserRecord(email="heir@example.com", password_hash=pw_hash))
    org2_admin = iam_repo.create_user(IamUserRecord(email="org2admin@example.com", password_hash=pw_hash))

    for u in (
        admin_user,
        owner_user,
        bare_user,
        pm_user,
        tenant_user,
        other_tenant,
        staff_user,
        accountant_user,
        agent_user,
        heir_user,
        org2_admin,
    ):
        assert u.id is not None

    # Ownership records (apt1: owner_user has usufruct, bare_user has bare_ownership; apt_bld2: full_ownership)
    bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            user_id=owner_user.id,
            owner_name="Usufruct Owner",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="usufruct",
            valid_from=date(2025, 1, 1),
        )
    )
    bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            user_id=bare_user.id,
            owner_name="Bare Owner",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="bare_ownership",
            valid_from=date(2025, 1, 1),
        )
    )
    bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt_bld2.id,
            user_id=owner_user.id,
            owner_name="Full Owner Bld2",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
        )
    )

    # Lease payers
    bld_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease1.id,
            user_id=tenant_user.id,
            payer_name="Tenant One",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("100.0000"),
        )
    )
    bld_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease2.id,
            user_id=other_tenant.id,
            payer_name="Tenant Two",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("100.0000"),
        )
    )

    # Scoped roles
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=admin_user.id,
            scope_type="building",
            scope_id=bld1.id,
            role="building_admin",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=owner_user.id,
            scope_type="organization",
            role="unit_owner",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=bare_user.id,
            scope_type="unit",
            scope_id=apt1.id,
            role="co_owner",
        )
    )
    pm_role = iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=pm_user.id,
            scope_type="unit",
            scope_id=apt1.id,
            role="property_manager",
            granted_by_user_id=owner_user.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=tenant_user.id,
            scope_type="lease",
            scope_id=lease1.id,
            role="tenant",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=staff_user.id,
            scope_type="unit",
            scope_id=apt1.id,
            role="field_staff",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=accountant_user.id,
            scope_type="building",
            scope_id=bld1.id,
            role="accountant",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=accountant_user.id,
            scope_type="unit",
            scope_id=apt1.id,
            role="accountant",
            granted_by_user_id=owner_user.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=agent_user.id,
            scope_type="unit",
            scope_id=apt1.id,
            role="agent",
            granted_by_user_id=owner_user.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=second_org.id,
            user_id=org2_admin.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    db_session.commit()

    return {
        "iam_repo": iam_repo,
        "bld_repo": bld_repo,
        "provider": provider,
        "bg_service": bg_service,
        "engine": engine,
        "t0": t0,
        "org1": default_org,
        "org2": second_org,
        "bld1": bld1,
        "bld2": bld2,
        "org2_bld": org2_bld,
        "apt1": apt1,
        "apt2": apt2,
        "apt_bld2": apt_bld2,
        "org2_apt": org2_apt,
        "lease1": lease1,
        "lease2": lease2,
        "org2_lease": org2_lease,
        "admin_user": admin_user,
        "owner_user": owner_user,
        "bare_user": bare_user,
        "pm_user": pm_user,
        "pm_role": pm_role,
        "tenant_user": tenant_user,
        "other_tenant": other_tenant,
        "staff_user": staff_user,
        "accountant_user": accountant_user,
        "agent_user": agent_user,
        "heir_user": heir_user,
        "org2_admin": org2_admin,
    }


def _actor(org: IamOrganization, user: IamUserRecord, role: str) -> ActorContext:
    return ActorContext(
        user_uuid=user.public_uuid,
        organization_uuid=org.public_uuid,
        active_role=role,
    )


def test_policy_engine_and_break_glass_have_zero_sqlalchemy_or_fastapi_imports() -> None:
    code = (
        "import sys; "
        "import app.iam, app.iam.policy_engine, app.iam._policy_break_glass, "
        "app.iam._policy_magic_links, app.iam.break_glass, app.iam.subscription_guard; "
        "forbidden = [m for m in ('sqlalchemy', 'fastapi') if m in sys.modules]; "
        "assert not forbidden, f'Forbidden imports loaded: {forbidden}'; "
        "print('ZERO_FRAMEWORK_IMPORTS_OK')"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "ZERO_FRAMEWORK_IMPORTS_OK" in result.stdout


def test_three_silos_rbac_building_admin_owner_usufruct_bare_pm_and_tenant(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    w = _build_fixture_world(db_session, default_org, second_org)
    engine: SiloPolicyEngine = w["engine"]
    org1, org2 = w["org1"], w["org2"]
    bld1, bld2 = w["bld1"], w["bld2"]
    apt1, apt2 = w["apt1"], w["apt2"]
    lease1, lease2 = w["lease1"], w["lease2"]

    # 1. building_admin -> R/W in BUILDING_SILO for bld1; blocked in OWNERSHIP_SILO, TENANCY_SILO, and bld2
    admin_actor = _actor(org1, w["admin_user"], "building_admin")
    dec_admin_rw = engine.evaluate(admin_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.WRITE)
    assert dec_admin_rw.is_read_only is False
    assert dec_admin_rw.effective_role == "building_admin"
    assert dec_admin_rw.via_break_glass is False

    for bad_silo, bad_target in (
        (DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid)),
        (DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid)),
        (DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld2.public_uuid)),
    ):
        with pytest.raises(SiloAccessDeniedError):
            engine.evaluate(admin_actor, bad_silo, bad_target, AccessMode.READ)

    # Empty target WRITE denied for building-scoped building_admin, READ allowed
    assert engine.evaluate(admin_actor, DataSilo.BUILDING_SILO, None, AccessMode.READ).is_read_only is False
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(admin_actor, DataSilo.BUILDING_SILO, None, AccessMode.WRITE)

    # 2. unit_owner (usufruct on apt1) -> R/W in OWNERSHIP_SILO, Read-Only in BUILDING_SILO & TENANCY_SILO
    owner_actor = _actor(org1, w["owner_user"], "unit_owner")
    assert engine.evaluate(owner_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE).is_read_only is False
    assert engine.evaluate(owner_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ).is_read_only is True
    assert engine.evaluate(owner_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.READ).is_read_only is True
    assert engine.evaluate(owner_actor, DataSilo.TENANCY_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ).is_read_only is True

    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(owner_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.WRITE)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(owner_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.WRITE)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(owner_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt2.public_uuid), AccessMode.READ)

    # 3. bare_ownership (co_owner on apt1) -> strictly Read-Only in OWNERSHIP_SILO (WRITE blocked)
    bare_actor = _actor(org1, w["bare_user"], "co_owner")
    assert engine.evaluate(bare_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ).is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(bare_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE)

    # Temporal unit_owner boundary check (before valid_from -> denied)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(
            bare_actor,
            DataSilo.OWNERSHIP_SILO,
            PolicyTarget(apartment_uuid=apt1.public_uuid),
            AccessMode.READ,
            as_of=datetime(2024, 12, 31, tzinfo=timezone.utc),
        )

    # 4. unit-scoped property_manager: active vs wrong unit vs non-delegated vs revoked
    pm_actor = _actor(org1, w["pm_user"], "property_manager")
    assert engine.evaluate(pm_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE).is_read_only is False
    assert engine.evaluate(pm_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ).is_read_only is True
    assert engine.evaluate(pm_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.READ).is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(pm_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.WRITE)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(pm_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt2.public_uuid), AccessMode.READ)

    # Non-delegated organization-scoped property_manager must be rejected
    no_grant_pm = w["iam_repo"].create_user(IamUserRecord(email="rogue.pm@example.com"))
    assert no_grant_pm.id is not None
    w["iam_repo"].grant_user_role(
        IamUserRoleRecord(
            organization_id=org1.id,
            user_id=no_grant_pm.id,
            scope_type="unit",
            scope_id=apt1.id,
            role="property_manager",
            granted_by_user_id=None,
        )
    )
    db_session.commit()
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(_actor(org1, no_grant_pm, "property_manager"), DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ)

    # Revoking property_manager immediately blocks access
    w["iam_repo"].revoke_user_role(w["pm_role"].id, organization_id=org1.id, revocation_reason="ownership_transfer")
    db_session.commit()
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(pm_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ)

    # 5. tenant -> TENANCY_SILO on own lease only; blocked on sibling lease, BUILDING_SILO, OWNERSHIP_SILO
    tenant_actor = _actor(org1, w["tenant_user"], "tenant")
    assert engine.evaluate(tenant_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.WRITE).is_read_only is False
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(tenant_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease2.public_uuid), AccessMode.READ)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(tenant_actor, DataSilo.TENANCY_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(tenant_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(tenant_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ)

    # 6. field_staff, accountant, agent + cross-org isolation
    staff_actor = _actor(org1, w["staff_user"], "field_staff")
    assert engine.evaluate(staff_actor, DataSilo.BUILDING_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE).is_read_only is False
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(staff_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ)

    acct_actor = _actor(org1, w["accountant_user"], "accountant")
    assert engine.evaluate(acct_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ).is_read_only is True
    assert engine.evaluate(acct_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ).is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(acct_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(acct_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.READ)

    agent_actor = _actor(org1, w["agent_user"], "agent")
    assert engine.evaluate(agent_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ).is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(agent_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ)

    # Cross-org isolation: org1 admin cannot see org2 building; org2 admin cannot see org1 building
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(admin_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=w["org2_bld"].public_uuid), AccessMode.READ)
    org2_actor = _actor(org2, w["org2_admin"], "building_admin")
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(org2_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ)


def test_magic_link_policy_bounding_revocation_and_actions(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    w = _build_fixture_world(db_session, default_org, second_org)
    engine: SiloPolicyEngine = w["engine"]
    provider: LocalBuiltInAuthProvider = w["provider"]
    org1 = w["org1"]
    t0 = datetime(2026, 6, 1, 9, 0, tzinfo=timezone.utc)

    # 1. Lease magic link -> read-only default + explicit action check + write link
    ro_lease_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="lease",
        scope_id=w["lease1"].id,
        permissions={"role": "tenant", "actions": ["view_balance", "copy_iban"]},
        as_of=t0,
    )
    rw_lease_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="lease",
        scope_id=w["lease1"].id,
        permissions={"role": "tenant", "actions": ["submit_payment"]},
        as_of=t0,
    )
    db_session.commit()

    ro_actor = provider.resolve_magic_link(ro_lease_ml.raw_token, as_of=t0 + timedelta(hours=1))
    assert engine.evaluate(ro_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=w["lease1"].public_uuid), AccessMode.READ, as_of=t0 + timedelta(hours=1), required_action="view_balance").is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(ro_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=w["lease1"].public_uuid), AccessMode.READ, as_of=t0 + timedelta(hours=1), required_action="submit_payment")
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(ro_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=w["lease1"].public_uuid), AccessMode.WRITE, as_of=t0 + timedelta(hours=1))
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(ro_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=w["lease2"].public_uuid), AccessMode.READ, as_of=t0 + timedelta(hours=1))
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(ro_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=w["apt1"].public_uuid), AccessMode.READ, as_of=t0 + timedelta(hours=1))

    rw_actor = provider.resolve_magic_link(rw_lease_ml.raw_token, as_of=t0 + timedelta(hours=1))
    assert engine.evaluate(rw_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=w["lease1"].public_uuid), AccessMode.WRITE, as_of=t0 + timedelta(hours=1), required_action="submit_payment").is_read_only is False

    # Revoked magic link is immediately blocked even from cached ActorContext
    assert provider.revoke_magic_link(rw_lease_ml.magic_link_uuid, organization_uuid=org1.public_uuid, as_of=t0 + timedelta(hours=2)) is True
    db_session.commit()
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(rw_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=w["lease1"].public_uuid), AccessMode.READ, as_of=t0 + timedelta(hours=3))

    # 2. Unit-linked magic link for bare_owner vs usufruct owner
    bare_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="unit",
        scope_id=w["apt1"].id,
        user_uuid=w["bare_user"].public_uuid,
        permissions={"role": "co_owner", "allow_write": True},
        as_of=t0,
    )
    bare_ml_actor = provider.resolve_magic_link(bare_ml.raw_token, as_of=t0)
    assert engine.evaluate(bare_ml_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=w["apt1"].public_uuid), AccessMode.READ, as_of=t0).is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(bare_ml_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=w["apt1"].public_uuid), AccessMode.WRITE, as_of=t0)

    # 3. Magic link cannot masquerade as emergency_delegate
    forged_bg_ml = ActorContext(
        user_uuid=w["heir_user"].public_uuid,
        organization_uuid=org1.public_uuid,
        active_role="emergency_delegate",
        is_magic_link=True,
        magic_link_scope={"scope_type": "organization", "scope_id": None, "permissions": {}},
    )
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(forged_bg_ml, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=w["apt1"].public_uuid), AccessMode.READ, as_of=t0)


def test_break_glass_state_transitions_audit_and_policy_enforcement(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    w = _build_fixture_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    bg_service: BreakGlassService = w["bg_service"]
    engine: SiloPolicyEngine = w["engine"]
    t0: datetime = w["t0"]
    org1, org2 = w["org1"], w["org2"]
    bld1, bld2 = w["bld1"], w["bld2"]
    apt1, apt2, apt_bld2 = w["apt1"], w["apt2"], w["apt_bld2"]
    lease1 = w["lease1"]

    heir_actor = _actor(org1, w["heir_user"], "emergency_delegate")

    # 1. Create delegation (inactive) -> trigger -> activate -> verify audit log trail
    delegation = bg_service.create_delegation(
        organization_uuid=org1.public_uuid,
        grantor_user_uuid=w["owner_user"].public_uuid,
        delegate_email="heir@example.com",
        scope_type="organization",
        inactivity_threshold_days=30,
    )
    db_session.commit()
    assert iam_repo.list_audit_logs(org1.id) == []

    # Inactive delegation must be blocked (and must NOT create break_glass_access audit log)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(heir_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ, as_of=t0)
    assert iam_repo.list_audit_logs(org1.id, action="break_glass_access") == []

    # Failed trigger (before 30d) must NOT create transition audit log
    with pytest.raises(Exception):
        bg_service.trigger_delegation(delegation.public_uuid, organization_uuid=org1.public_uuid, as_of=t0 + timedelta(days=10))
    assert iam_repo.list_audit_logs(org1.id) == []

    # Trigger at day 30 -> pending_grace (+ audit log)
    t_trig = t0 + timedelta(days=30)
    bg_service.trigger_delegation(
        delegation.public_uuid,
        organization_uuid=org1.public_uuid,
        grace_period_days=7,
        as_of=t_trig,
        actor_user_uuid=w["heir_user"].public_uuid,
        ip_address="198.51.100.10",
    )
    db_session.commit()
    trig_logs = iam_repo.list_audit_logs(org1.id, action="break_glass_triggered")
    assert len(trig_logs) == 1
    assert trig_logs[0].entity_type == "emergency_delegation"
    assert trig_logs[0].entity_uuid == delegation.public_uuid
    assert trig_logs[0].actor_user_id == w["heir_user"].id
    assert trig_logs[0].ip_address == "198.51.100.10"
    assert trig_logs[0].old_value_json is not None and trig_logs[0].old_value_json["status"] == "inactive"
    assert trig_logs[0].new_value_json is not None and trig_logs[0].new_value_json["status"] == "pending_grace"

    # pending_grace must still be BLOCKED by SiloPolicyEngine
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(heir_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ, as_of=t_trig + timedelta(days=3))
    assert iam_repo.list_audit_logs(org1.id, action="break_glass_access") == []

    # Activate after 7-day grace period -> active (+ audit log)
    t_act = t_trig + timedelta(days=7)
    bg_service.activate_delegation(delegation.public_uuid, organization_uuid=org1.public_uuid, as_of=t_act)
    db_session.commit()
    act_logs = iam_repo.list_audit_logs(org1.id, action="break_glass_activated")
    assert len(act_logs) == 1
    assert act_logs[0].old_value_json is not None and act_logs[0].old_value_json["status"] == "pending_grace"
    assert act_logs[0].new_value_json is not None and act_logs[0].new_value_json["status"] == "active"

    # Active Break-Glass inherits owner_user's access:
    # - OWNERSHIP_SILO on apt1 & apt_bld2 -> R/W
    dec_own = engine.evaluate(
        heir_actor,
        DataSilo.OWNERSHIP_SILO,
        PolicyTarget(apartment_uuid=apt1.public_uuid),
        AccessMode.WRITE,
        as_of=t_act + timedelta(hours=1),
        ip_address="203.0.113.42",
    )
    assert dec_own.via_break_glass is True
    assert dec_own.delegation_uuid == delegation.public_uuid
    assert dec_own.effective_role == "unit_owner"
    assert dec_own.is_read_only is False

    # - BUILDING_SILO on bld1 & TENANCY_SILO on lease1 -> Read-Only (WRITE blocked)
    dec_bld = engine.evaluate(
        heir_actor,
        DataSilo.BUILDING_SILO,
        PolicyTarget(building_uuid=bld1.public_uuid),
        AccessMode.READ,
        as_of=t_act + timedelta(hours=2),
        ip_address="203.0.113.43",
    )
    assert dec_bld.via_break_glass is True
    assert dec_bld.is_read_only is True

    dec_ten = engine.evaluate(
        heir_actor,
        DataSilo.TENANCY_SILO,
        PolicyTarget(lease_uuid=lease1.public_uuid),
        AccessMode.READ,
        as_of=t_act + timedelta(hours=3),
        ip_address="203.0.113.44",
    )
    assert dec_ten.via_break_glass is True
    assert dec_ten.is_read_only is True

    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(heir_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.WRITE, as_of=t_act + timedelta(hours=4))
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(heir_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.WRITE, as_of=t_act + timedelta(hours=4))
    # Unowned unit apt2 blocked even under Break-Glass
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(heir_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt2.public_uuid), AccessMode.READ, as_of=t_act + timedelta(hours=4))
    # Cross-org target blocked
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(heir_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=w["org2_apt"].public_uuid), AccessMode.READ, as_of=t_act + timedelta(hours=4))

    db_session.commit()
    access_logs = iam_repo.list_audit_logs(org1.id, action="break_glass_access")
    assert len(access_logs) == 3  # Only the 3 authorized accesses above
    newest_log = access_logs[0]  # newest-first: lease1 check
    assert newest_log.actor_user_id == w["heir_user"].id
    assert newest_log.ip_address == "203.0.113.44"
    assert newest_log.entity_type == "lease"
    assert newest_log.entity_uuid == lease1.public_uuid
    assert newest_log.new_value_json is not None
    assert newest_log.new_value_json["silo"] == "TENANCY_SILO"
    assert newest_log.new_value_json["delegation_uuid"] == delegation.public_uuid
    assert newest_log.new_value_json["grantor_user_uuid"] == w["owner_user"].public_uuid
    assert newest_log.new_value_json["target"] == {
        "building_uuid": bld1.public_uuid,
        "apartment_uuid": apt1.public_uuid,
        "lease_uuid": lease1.public_uuid,
    }
    assert iam_repo.list_audit_logs(org2.id) == []

    # Revoke active delegation -> immediately blocks subsequent evaluations & logs break_glass_revoked
    bg_service.revoke_delegation(
        delegation.public_uuid,
        organization_uuid=org1.public_uuid,
        reason="owner_recovered",
        as_of=t_act + timedelta(hours=5),
        actor_user_uuid=w["owner_user"].public_uuid,
        ip_address="198.51.100.99",
    )
    db_session.commit()
    rev_logs = iam_repo.list_audit_logs(org1.id, action="break_glass_revoked")
    assert len(rev_logs) == 1
    assert rev_logs[0].actor_user_id == w["owner_user"].id
    assert rev_logs[0].new_value_json is not None and rev_logs[0].new_value_json["revocation_reason"] == "owner_recovered"

    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(heir_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ, as_of=t_act + timedelta(hours=6))

    # Expire transition logs break_glass_expired and blocks Break-Glass access
    d_exp = bg_service.create_delegation(
        organization_uuid=org1.public_uuid,
        grantor_user_uuid=w["owner_user"].public_uuid,
        delegate_email="heir@example.com",
        scope_type="unit",
        scope_id=apt_bld2.id,
        inactivity_threshold_days=30,
    )
    bg_service.expire_delegation(d_exp.public_uuid, organization_uuid=org1.public_uuid, as_of=t_act + timedelta(days=1))
    db_session.commit()
    exp_logs = iam_repo.list_audit_logs(org1.id, action="break_glass_expired")
    assert len(exp_logs) == 1
    assert exp_logs[0].entity_uuid == d_exp.public_uuid
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(heir_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt_bld2.public_uuid), AccessMode.READ)


def test_break_glass_scoped_delegations_and_inheritance_boundaries(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    w = _build_fixture_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    engine: SiloPolicyEngine = w["engine"]
    org1 = w["org1"]
    bld1, bld2 = w["bld1"], w["bld2"]
    apt1, apt_bld2 = w["apt1"], w["apt_bld2"]
    lease1 = w["lease1"]

    # Case A: building-scoped active delegation for owner_user on bld1
    # Even though owner_user owns apt_bld2 in bld2, bld1-scoped delegation must block bld2/apt_bld2!
    delegate_a = iam_repo.create_user(IamUserRecord(email="delegate.a@example.com"))
    assert delegate_a.id is not None
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org1.id,
            grantor_user_id=w["owner_user"].id,
            delegate_email="delegate.a@example.com",
            delegate_user_id=delegate_a.id,
            scope_type="building",
            scope_id=bld1.id,
            status="active",
        )
    )
    db_session.commit()
    actor_a = _actor(org1, delegate_a, "emergency_delegate")
    assert engine.evaluate(actor_a, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE).is_read_only is False
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(actor_a, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt_bld2.public_uuid), AccessMode.READ)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(actor_a, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld2.public_uuid), AccessMode.READ)

    # Case B: unit-scoped active delegation (by email with delegate_user_id=None) for building_admin on apt1
    # building_admin has NO OWNERSHIP_SILO access, and unit-scoped delegation caps BUILDING_SILO to Read-Only!
    delegate_b = iam_repo.create_user(IamUserRecord(email="delegate.b@example.com"))
    assert delegate_b.id is not None
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org1.id,
            grantor_user_id=w["admin_user"].id,
            delegate_email="DELEGATE.B@example.com",
            delegate_user_id=None,
            scope_type="unit",
            scope_id=apt1.id,
            status="active",
        )
    )
    db_session.commit()
    actor_b = _actor(org1, delegate_b, "emergency_delegate")
    assert engine.evaluate(actor_b, DataSilo.BUILDING_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ).is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(actor_b, DataSilo.BUILDING_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(actor_b, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ)

    # Case C: bare_ownership grantor -> Break-Glass delegate inherits Read-Only only in OWNERSHIP_SILO
    delegate_c = iam_repo.create_user(IamUserRecord(email="delegate.c@example.com"))
    assert delegate_c.id is not None
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org1.id,
            grantor_user_id=w["bare_user"].id,
            delegate_email="delegate.c@example.com",
            delegate_user_id=delegate_c.id,
            scope_type="unit",
            scope_id=apt1.id,
            status="active",
        )
    )
    db_session.commit()
    actor_c = _actor(org1, delegate_c, "emergency_delegate")
    assert engine.evaluate(actor_c, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ).is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(actor_c, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE)

    # Case D: lease-scoped delegation for tenant -> TENANCY_SILO only (R/W on lease1; blocked on other silos)
    delegate_d = iam_repo.create_user(IamUserRecord(email="delegate.d@example.com"))
    assert delegate_d.id is not None
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org1.id,
            grantor_user_id=w["tenant_user"].id,
            delegate_email="delegate.d@example.com",
            delegate_user_id=delegate_d.id,
            scope_type="lease",
            scope_id=lease1.id,
            status="active",
        )
    )
    db_session.commit()
    actor_d = _actor(org1, delegate_d, "emergency_delegate")
    assert engine.evaluate(actor_d, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.WRITE).effective_role == "tenant"
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(actor_d, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(actor_d, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ)


def test_three_silo_insurance_policies_xor_and_break_glass_audit(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    w = _build_fixture_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    engine: SiloPolicyEngine = w["engine"]
    org1 = w["org1"]
    bld1, apt1, lease1 = w["bld1"], w["apt1"], w["lease1"]

    # Pure XOR resolution checks
    assert resolve_insurance_silo(building_id=10) == DataSilo.BUILDING_SILO
    assert resolve_insurance_silo(apartment_id=20) == DataSilo.OWNERSHIP_SILO
    assert resolve_insurance_silo(lease_id=30) == DataSilo.TENANCY_SILO

    for bad_kwargs in (
        {},
        {"building_id": 1, "apartment_id": 2},
        {"building_id": 1, "lease_id": 3},
        {"apartment_id": 2, "lease_id": 3},
        {"building_id": 1, "apartment_id": 2, "lease_id": 3},
        {"building_id": 0},
        {"apartment_id": -5},
        {"lease_id": True},
    ):
        with pytest.raises(SiloAccessDeniedError):
            resolve_insurance_silo(**bad_kwargs)

    admin_actor = _actor(org1, w["admin_user"], "building_admin")
    owner_actor = _actor(org1, w["owner_user"], "unit_owner")
    tenant_actor = _actor(org1, w["tenant_user"], "tenant")

    # building_admin: allowed on building_id, blocked on apartment_id / lease_id / expected_silo mismatch
    assert engine.evaluate_insurance(admin_actor, InsuranceScopeTarget(building_id=bld1.id), AccessMode.WRITE).silo == DataSilo.BUILDING_SILO
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_insurance(admin_actor, InsuranceScopeTarget(apartment_id=apt1.id), AccessMode.READ)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_insurance(admin_actor, InsuranceScopeTarget(lease_id=lease1.id), AccessMode.READ)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_insurance(admin_actor, InsuranceScopeTarget(building_id=bld1.id), AccessMode.READ, expected_silo=DataSilo.OWNERSHIP_SILO)

    # unit_owner: R/W on apartment_id, Read-Only on building_id & lease_id
    assert engine.evaluate_insurance(owner_actor, InsuranceScopeTarget(apartment_id=apt1.id), AccessMode.WRITE).is_read_only is False
    assert engine.evaluate_insurance(owner_actor, InsuranceScopeTarget(building_id=bld1.id), AccessMode.READ).is_read_only is True
    assert engine.evaluate_insurance(owner_actor, InsuranceScopeTarget(lease_id=lease1.id), AccessMode.READ).is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_insurance(owner_actor, InsuranceScopeTarget(lease_id=lease1.id), AccessMode.WRITE)

    # tenant: allowed on own lease_id, blocked on building_id / apartment_id
    assert engine.evaluate_insurance(tenant_actor, InsuranceScopeTarget(lease_id=lease1.id), AccessMode.WRITE).silo == DataSilo.TENANCY_SILO
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_insurance(tenant_actor, InsuranceScopeTarget(apartment_id=apt1.id), AccessMode.READ)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_insurance(tenant_actor, InsuranceScopeTarget(building_id=bld1.id), AccessMode.READ)

    # Cross-org insurance ID rejected
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_insurance(admin_actor, InsuranceScopeTarget(building_id=w["org2_bld"].id), AccessMode.READ)

    # Break-Glass insurance access logs break_glass_access audit event
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org1.id,
            grantor_user_id=w["owner_user"].id,
            delegate_email="heir@example.com",
            delegate_user_id=w["heir_user"].id,
            scope_type="organization",
            status="active",
        )
    )
    db_session.commit()
    heir_actor = _actor(org1, w["heir_user"], "emergency_delegate")
    ins_dec = engine.evaluate_insurance(
        heir_actor,
        InsuranceScopeTarget(apartment_id=apt1.id),
        AccessMode.WRITE,
        ip_address="192.0.2.77",
    )
    db_session.commit()
    assert ins_dec.via_break_glass is True
    assert ins_dec.silo == DataSilo.OWNERSHIP_SILO
    ins_logs = iam_repo.list_audit_logs(org1.id, action="break_glass_access")
    assert len(ins_logs) == 1
    assert ins_logs[0].entity_type == "unit"
    assert ins_logs[0].entity_uuid == apt1.public_uuid
    assert ins_logs[0].ip_address == "192.0.2.77"


def test_org_admin_three_silos_read_only_scope_and_cross_org_zero_enumeration(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    w = _build_fixture_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    engine: SiloPolicyEngine = w["engine"]
    provider: LocalBuiltInAuthProvider = w["provider"]
    pw_hash = provider.hash_password("OrgAdminSecret#2026")
    org1, org2 = w["org1"], w["org2"]
    bld1, apt1, lease1 = w["bld1"], w["apt1"], w["lease1"]

    org_admin_rw = iam_repo.create_user(IamUserRecord(email="orgadmin.rw@example.com", password_hash=pw_hash))
    org_admin_ro = iam_repo.create_user(IamUserRecord(email="orgadmin.ro@example.com", password_hash=pw_hash))
    bad_scope_admin = iam_repo.create_user(IamUserRecord(email="orgadmin.bad@example.com", password_hash=pw_hash))
    org2_org_admin = iam_repo.create_user(IamUserRecord(email="org2.orgadmin@example.com", password_hash=pw_hash))
    for u in (org_admin_rw, org_admin_ro, bad_scope_admin, org2_org_admin):
        assert u.id is not None

    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1.id,
            user_id=org_admin_rw.id,
            scope_type="organization",
            role="org_admin",
            is_read_only=False,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1.id,
            user_id=org_admin_ro.id,
            scope_type="organization",
            role="org_admin",
            is_read_only=True,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1.id,
            user_id=bad_scope_admin.id,
            scope_type="building",
            scope_id=bld1.id,
            role="org_admin",
            is_read_only=False,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org2.id,
            user_id=org2_org_admin.id,
            scope_type="organization",
            role="org_admin",
            is_read_only=False,
        )
    )
    db_session.commit()

    rw_actor = _actor(org1, org_admin_rw, "org_admin")
    ro_actor = _actor(org1, org_admin_ro, "org_admin")
    bad_actor = _actor(org1, bad_scope_admin, "org_admin")
    org2_actor = _actor(org2, org2_org_admin, "org_admin")

    # 1. R/W org_admin has READ & WRITE across all 3 silos (with concrete targets & empty target)
    for silo, target in (
        (DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid)),
        (DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid)),
        (DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid)),
        (DataSilo.BUILDING_SILO, None),
        (DataSilo.OWNERSHIP_SILO, None),
        (DataSilo.TENANCY_SILO, None),
    ):
        dec_r = engine.evaluate(rw_actor, silo, target, AccessMode.READ)
        assert dec_r.effective_role == "org_admin"
        assert dec_r.is_read_only is False
        dec_w = engine.evaluate(rw_actor, silo, target, AccessMode.WRITE)
        assert dec_w.effective_role == "org_admin"
        assert dec_w.is_read_only is False

    # Insurance XOR across all 3 silos in org1
    assert engine.evaluate_insurance(rw_actor, InsuranceScopeTarget(building_id=bld1.id), AccessMode.WRITE).silo == DataSilo.BUILDING_SILO
    assert engine.evaluate_insurance(rw_actor, InsuranceScopeTarget(apartment_id=apt1.id), AccessMode.WRITE).silo == DataSilo.OWNERSHIP_SILO
    assert engine.evaluate_insurance(rw_actor, InsuranceScopeTarget(lease_id=lease1.id), AccessMode.WRITE).silo == DataSilo.TENANCY_SILO

    # 2. Read-Only org_admin can READ all 3 silos, but WRITE is denied everywhere
    for silo, target in (
        (DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid)),
        (DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid)),
        (DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid)),
        (DataSilo.OWNERSHIP_SILO, None),
    ):
        assert engine.evaluate(ro_actor, silo, target, AccessMode.READ).is_read_only is True
        with pytest.raises(SiloAccessDeniedError):
            engine.evaluate(ro_actor, silo, target, AccessMode.WRITE)

    # 3. org_admin with non-organization scope_type is denied
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(bad_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ)

    # 4. Cross-org Zero Enumeration (404 SiloAccessDeniedError)
    for silo, target in (
        (DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=w["org2_bld"].public_uuid)),
        (DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=w["org2_apt"].public_uuid)),
        (DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=w["org2_lease"].public_uuid)),
    ):
        with pytest.raises(SiloAccessDeniedError):
            engine.evaluate(rw_actor, silo, target, AccessMode.READ)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_insurance(rw_actor, InsuranceScopeTarget(building_id=w["org2_bld"].id), AccessMode.READ)
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(org2_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ)

    # 5. Linked organization-scoped magic link for org_admin & Break-Glass inheritance
    t0 = datetime(2026, 7, 1, 10, 0, tzinfo=timezone.utc)
    org_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="organization",
        scope_id=None,
        user_uuid=org_admin_rw.public_uuid,
        permissions={"role": "org_admin", "mode": "read"},
        as_of=t0,
    )
    ml_actor = provider.resolve_magic_link(org_ml.raw_token, as_of=t0)
    assert engine.evaluate(ml_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ, as_of=t0).is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(ml_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE, as_of=t0)

    delegate = iam_repo.create_user(IamUserRecord(email="orgadmin.heir@example.com"))
    assert delegate.id is not None
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org1.id,
            grantor_user_id=org_admin_rw.id,
            delegate_email="orgadmin.heir@example.com",
            delegate_user_id=delegate.id,
            scope_type="organization",
            status="active",
        )
    )
    db_session.commit()
    bg_actor = _actor(org1, delegate, "emergency_delegate")
    bg_dec = engine.evaluate(bg_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.WRITE, as_of=t0)
    assert bg_dec.via_break_glass is True
    assert bg_dec.effective_role == "org_admin"
    assert bg_dec.is_read_only is False


def test_payment_write_policy_resolves_scope_by_role_and_payer(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    w = _build_fixture_world(db_session, default_org, second_org)
    engine: SiloPolicyEngine = w["engine"]
    org1, org2 = w["org1"], w["org2"]
    bld1, apt1, apt2 = w["bld1"], w["apt1"], w["apt2"]
    lease1, lease2 = w["lease1"], w["lease2"]
    bld_repo = w["bld_repo"]

    own_payer = bld_repo.list_lease_payers(lease1.id, organization_id=org1.id, active_only=False)[0]
    other_payer = bld_repo.list_lease_payers(lease2.id, organization_id=org1.id, active_only=False)[0]
    apt1_target = PolicyTarget(bld1.public_uuid, apt1.public_uuid)

    # Property side: owner and property manager are allowed in OWNERSHIP_SILO for their unit only.
    for user_key, role in (("owner_user", "unit_owner"), ("pm_user", "property_manager")):
        actor = _actor(org1, w[user_key], role)
        decision = engine.evaluate_payment_write(actor, DataSilo.OWNERSHIP_SILO, apt1_target)
        assert decision.is_read_only is False
        with pytest.raises(SiloAccessDeniedError):
            engine.evaluate_payment_write(actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(bld1.public_uuid, apt2.public_uuid))

    # building_admin never writes in the ownership (rent/private bill) silo; it manages building charges only.
    admin_actor = _actor(org1, w["admin_user"], "building_admin")
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_payment_write(admin_actor, DataSilo.OWNERSHIP_SILO, apt1_target)
    assert engine.evaluate_payment_write(admin_actor, DataSilo.BUILDING_SILO, apt1_target).effective_role == "building_admin"

    # Bare owner is read-only, so a payment write is denied.
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_payment_write(_actor(org1, w["bare_user"], "co_owner"), DataSilo.OWNERSHIP_SILO, apt1_target)

    # Tenant: only an explicit self-submission for the actor's own payer share.
    tenant_actor = _actor(org1, w["tenant_user"], "tenant")
    own_target = PolicyTarget(bld1.public_uuid, apt1.public_uuid, lease1.public_uuid, own_payer.id)
    for kwargs in ({}, {"tenant_submission": False}):
        with pytest.raises(SiloAccessDeniedError):
            engine.evaluate_payment_write(tenant_actor, DataSilo.OWNERSHIP_SILO, own_target, **kwargs)
    with pytest.raises(SiloAccessDeniedError):  # no payer share resolved
        engine.evaluate_payment_write(
            tenant_actor, DataSilo.OWNERSHIP_SILO, apt1_target, tenant_submission=True,
        )
    with pytest.raises(SiloAccessDeniedError):  # someone else's payer share
        engine.evaluate_payment_write(
            tenant_actor, DataSilo.OWNERSHIP_SILO,
            PolicyTarget(bld1.public_uuid, apt1.public_uuid, lease1.public_uuid, other_payer.id),
            tenant_submission=True,
        )

    # Cross-organization and magic-link actors never resolve a target.
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_payment_write(
            _actor(org2, w["org2_admin"], "building_admin"), DataSilo.BUILDING_SILO, apt1_target,
        )
    magic = ActorContext(
        user_uuid=w["tenant_user"].public_uuid, organization_uuid=org1.public_uuid,
        active_role="tenant", is_magic_link=True,
    )
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_payment_write(magic, DataSilo.OWNERSHIP_SILO, own_target, tenant_submission=True)


def test_building_admin_without_ownership_silo_blocked_from_rent_and_ownership(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    w = _build_fixture_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    engine: SiloPolicyEngine = w["engine"]
    org1 = w["org1"]
    bld1, apt1, lease1 = w["bld1"], w["apt1"], w["lease1"]

    org_scoped_badmin = iam_repo.create_user(IamUserRecord(email="org.badmin@example.com"))
    assert org_scoped_badmin.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1.id,
            user_id=org_scoped_badmin.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    db_session.commit()

    bld_actor = _actor(org1, w["admin_user"], "building_admin")
    org_badmin_actor = _actor(org1, org_scoped_badmin, "building_admin")

    for actor in (bld_actor, org_badmin_actor):
        # Allowed in BUILDING_SILO (even for a lease target when inspecting building-level oil/common charges)
        assert engine.evaluate(actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.WRITE).is_read_only is False
        assert engine.evaluate(actor, DataSilo.BUILDING_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.READ).effective_role == "building_admin"

        # Strictly denied in OWNERSHIP_SILO & TENANCY_SILO across all targets & modes
        for silo in (DataSilo.OWNERSHIP_SILO, DataSilo.TENANCY_SILO):
            for target in (
                None,
                PolicyTarget(building_uuid=bld1.public_uuid),
                PolicyTarget(apartment_uuid=apt1.public_uuid),
                PolicyTarget(lease_uuid=lease1.public_uuid),
            ):
                for mode in (AccessMode.READ, AccessMode.WRITE):
                    with pytest.raises(SiloAccessDeniedError):
                        engine.evaluate(actor, silo, target, mode)

        # Denied on ownership/tenancy insurance & payment writes
        for scope in (InsuranceScopeTarget(apartment_id=apt1.id), InsuranceScopeTarget(lease_id=lease1.id)):
            with pytest.raises(SiloAccessDeniedError):
                engine.evaluate_insurance(actor, scope, AccessMode.READ)
        with pytest.raises(SiloAccessDeniedError):
            engine.evaluate_payment_write(actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(bld1.public_uuid, apt1.public_uuid))

    # Cannot escalate to org_admin without holding an org_admin role
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(_actor(org1, org_scoped_badmin, "org_admin"), DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ)


def test_dual_silo_authorization_roles_scopes_beneficiaries_and_lifecycle(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    w = _build_fixture_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    bld_repo: SQLAlchemyBuildingRepository = w["bld_repo"]
    engine: SiloPolicyEngine = w["engine"]
    org1, org2 = w["org1"], w["org2"]
    bld1, bld2 = w["bld1"], w["bld2"]
    apt1, apt2, apt_bld2 = w["apt1"], w["apt2"], w["apt_bld2"]
    lease1 = w["lease1"]

    t_active = datetime(2026, 6, 15, 10, 0, tzinfo=timezone.utc)

    # Dual-role user: building_admin on bld1 + unit_owner (full_ownership) on apt1 (valid_from..valid_to)
    dual_user = iam_repo.create_user(IamUserRecord(email="dual.owner@example.com"))
    co_user = iam_repo.create_user(IamUserRecord(email="co.dual@example.com"))
    org_admin_only = iam_repo.create_user(IamUserRecord(email="orgonly@example.com"))
    org_admin_plus_badmin = iam_repo.create_user(IamUserRecord(email="orgplusb@example.com"))
    org_admin_plus_owner = iam_repo.create_user(IamUserRecord(email="orgpluso@example.com"))
    bare_dual = iam_repo.create_user(IamUserRecord(email="bare.dual@example.com"))
    ro_badmin_dual = iam_repo.create_user(IamUserRecord(email="ro.badmin@example.com"))
    ro_owner_dual = iam_repo.create_user(IamUserRecord(email="ro.owner@example.com"))
    for u in (
        dual_user, co_user, org_admin_only, org_admin_plus_badmin,
        org_admin_plus_owner, bare_dual, ro_badmin_dual, ro_owner_dual,
    ):
        assert u.id is not None

    dual_owner_rec = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id, apartment_id=apt1.id, user_id=dual_user.id,
            owner_name="Dual Owner", ownership_share_pct=Decimal("50.00"),
            ownership_type="full_ownership", valid_from=date(2026, 1, 1), valid_to=date(2026, 12, 31),
        )
    )
    co_owner_rec = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id, apartment_id=apt1.id, user_id=co_user.id,
            owner_name="Co Usufruct Owner", ownership_share_pct=Decimal("50.00"),
            ownership_type="usufruct", valid_from=date(2026, 1, 1),
        )
    )
    dual_owner_bld2 = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id, apartment_id=apt_bld2.id, user_id=dual_user.id,
            owner_name="Dual Owner Bld2", ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
        )
    )
    org_owner_rec = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id, apartment_id=apt1.id, user_id=org_admin_plus_owner.id,
            owner_name="Org Plus Owner", ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
        )
    )
    bare_rec = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id, apartment_id=apt1.id, user_id=bare_dual.id,
            owner_name="Bare Dual", ownership_share_pct=Decimal("100.00"),
            ownership_type="bare_ownership",
        )
    )
    bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id, apartment_id=apt1.id, user_id=ro_badmin_dual.id,
            owner_name="RO Badmin Owner", ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
        )
    )
    bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id, apartment_id=apt1.id, user_id=ro_owner_dual.id,
            owner_name="RO Owner Badmin", ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
        )
    )
    assert dual_owner_rec.id is not None and co_owner_rec.id is not None and org_owner_rec.id is not None and bare_rec.id is not None

    dual_badmin_role = iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=dual_user.id, scope_type="building", scope_id=bld1.id, role="building_admin")
    )
    dual_owner_role = iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=dual_user.id, scope_type="unit", scope_id=apt1.id, role="unit_owner")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=dual_user.id, scope_type="unit", scope_id=apt_bld2.id, role="unit_owner")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=dual_user.id, scope_type="organization", role="org_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=co_user.id, scope_type="building", scope_id=bld1.id, role="building_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=co_user.id, scope_type="unit", scope_id=apt1.id, role="co_owner")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=org_admin_only.id, scope_type="organization", role="org_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=org_admin_plus_badmin.id, scope_type="organization", role="org_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=org_admin_plus_badmin.id, scope_type="building", scope_id=bld1.id, role="building_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=org_admin_plus_owner.id, scope_type="organization", role="org_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=org_admin_plus_owner.id, scope_type="unit", scope_id=apt1.id, role="unit_owner")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=bare_dual.id, scope_type="building", scope_id=bld1.id, role="building_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=bare_dual.id, scope_type="unit", scope_id=apt1.id, role="unit_owner")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=ro_badmin_dual.id, scope_type="building", scope_id=bld1.id, role="building_admin", is_read_only=True)
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=ro_badmin_dual.id, scope_type="unit", scope_id=apt1.id, role="unit_owner")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=ro_owner_dual.id, scope_type="building", scope_id=bld1.id, role="building_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=ro_owner_dual.id, scope_type="unit", scope_id=apt1.id, role="unit_owner", is_read_only=True)
    )
    db_session.commit()

    apt1_target = PolicyTarget(building_uuid=bld1.public_uuid, apartment_uuid=apt1.public_uuid)

    # 1. Valid READ & WRITE across active_role choices and valid beneficiaries
    for role in ("building_admin", "unit_owner", "org_admin"):
        actor = _actor(org1, dual_user, role)
        dec_bld_ben = engine.evaluate_dual_silo(actor, apt1_target, AccessMode.WRITE, beneficiary_uuid=bld1.public_uuid, as_of=t_active)
        assert dec_bld_ben.is_read_only is False
        assert dec_bld_ben.building_uuid == bld1.public_uuid
        assert dec_bld_ben.apartment_uuid == apt1.public_uuid
        assert dec_bld_ben.beneficiary_kind == "building"
        assert dec_bld_ben.building_decision.effective_role == "building_admin"
        assert dec_bld_ben.ownership_decision.effective_role == "unit_owner"

        dec_own_ben = engine.evaluate_dual_silo(actor, apt1_target, AccessMode.READ, beneficiary_uuid=dual_owner_rec.public_uuid, as_of=t_active)
        assert dec_own_ben.beneficiary_kind == "unit_owner"
        assert dec_own_ben.beneficiary_uuid == dual_owner_rec.public_uuid

    # Lease target resolves building & apartment cleanly; co_owner + usufruct also allowed
    dec_lease = engine.evaluate_dual_silo(
        _actor(org1, co_user, "co_owner"),
        PolicyTarget(lease_uuid=lease1.public_uuid),
        AccessMode.WRITE,
        beneficiary_uuid=co_owner_rec.public_uuid,
        as_of=t_active,
    )
    assert dec_lease.ownership_decision.effective_role == "co_owner"
    assert dec_lease.beneficiary_kind == "unit_owner"

    # 2. Read-only on either side permits READ (is_read_only=True) but denies WRITE
    for ro_user, ro_role in ((ro_badmin_dual, "building_admin"), (ro_owner_dual, "unit_owner")):
        ro_actor = _actor(org1, ro_user, ro_role)
        dec_ro = engine.evaluate_dual_silo(ro_actor, apt1_target, AccessMode.READ, as_of=t_active)
        assert dec_ro.is_read_only is True
        with pytest.raises(SiloAccessDeniedError):
            engine.evaluate_dual_silo(ro_actor, apt1_target, AccessMode.WRITE, as_of=t_active)

    # 3. org_admin alone (or missing either concrete role) is denied
    for insufficient_actor in (
        _actor(org1, org_admin_only, "org_admin"),
        _actor(org1, org_admin_plus_badmin, "org_admin"),
        _actor(org1, org_admin_plus_badmin, "building_admin"),
        _actor(org1, org_admin_plus_owner, "org_admin"),
        _actor(org1, org_admin_plus_owner, "unit_owner"),
        _actor(org1, w["pm_user"], "property_manager"),
        _actor(org1, w["tenant_user"], "tenant"),
        ActorContext(user_uuid=dual_user.public_uuid, organization_uuid=org1.public_uuid, active_role="unit_owner", is_magic_link=True),
    ):
        for mode in (AccessMode.READ, AccessMode.WRITE):
            with pytest.raises(SiloAccessDeniedError):
                engine.evaluate_dual_silo(insufficient_actor, apt1_target, mode, as_of=t_active)

    # 4. bare_ownership denied even on READ
    for mode in (AccessMode.READ, AccessMode.WRITE):
        with pytest.raises(SiloAccessDeniedError):
            engine.evaluate_dual_silo(_actor(org1, bare_dual, "unit_owner"), apt1_target, mode, as_of=t_active)

    # 5. Wrong property / missing apartment / mismatched hierarchy / cross-org denied
    dual_actor = _actor(org1, dual_user, "building_admin")
    for bad_target in (
        PolicyTarget(),
        PolicyTarget(building_uuid=bld1.public_uuid),
        PolicyTarget(building_uuid=bld1.public_uuid, apartment_uuid=apt2.public_uuid),
        PolicyTarget(building_uuid=bld2.public_uuid, apartment_uuid=apt_bld2.public_uuid),
        PolicyTarget(building_uuid=bld2.public_uuid, apartment_uuid=apt1.public_uuid),
        PolicyTarget(building_uuid=w["org2_bld"].public_uuid, apartment_uuid=w["org2_apt"].public_uuid),
    ):
        with pytest.raises(SiloAccessDeniedError):
            engine.evaluate_dual_silo(dual_actor, bad_target, AccessMode.READ, as_of=t_active)

    # 6. Wrong / foreign / co-owner / blank beneficiary denied
    for bad_ben in (
        "",
        "   ",
        bld2.public_uuid,
        w["org2_bld"].public_uuid,
        co_owner_rec.public_uuid,
        dual_owner_bld2.public_uuid,
        bare_rec.public_uuid,
        dual_user.public_uuid,
    ):
        with pytest.raises(SiloAccessDeniedError):
            engine.evaluate_dual_silo(dual_actor, apt1_target, AccessMode.READ, beneficiary_uuid=bad_ben, as_of=t_active)

    # 7. Cross-org actor denied
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_dual_silo(_actor(org2, w["org2_admin"], "building_admin"), apt1_target, AccessMode.READ, as_of=t_active)

    # 8. Ownership temporal bounds: before valid_from & after valid_to denied
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_dual_silo(dual_actor, apt1_target, AccessMode.READ, as_of=datetime(2025, 12, 31, 12, 0, tzinfo=timezone.utc))
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_dual_silo(dual_actor, apt1_target, AccessMode.READ, as_of=datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc))

    # 9. Role expiration denied (on building_admin role)
    exp_badmin_user = iam_repo.create_user(IamUserRecord(email="exp.badmin@example.com"))
    assert exp_badmin_user.id is not None
    bld_repo.create_unit_owner(
        UnitOwnerRecord(organization_id=org1.id, apartment_id=apt1.id, user_id=exp_badmin_user.id, owner_name="Exp Badmin", ownership_type="full_ownership")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1.id, user_id=exp_badmin_user.id, scope_type="building", scope_id=bld1.id,
            role="building_admin", expires_at=datetime(2026, 6, 1, 0, 0, tzinfo=timezone.utc),
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=exp_badmin_user.id, scope_type="unit", scope_id=apt1.id, role="unit_owner")
    )
    db_session.commit()
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_dual_silo(_actor(org1, exp_badmin_user, "unit_owner"), apt1_target, AccessMode.READ, as_of=t_active)

    # 10. Inactive ownership record denied
    bld_repo.update_unit_owner(replace(dual_owner_rec, is_active=False), organization_id=org1.id)
    db_session.commit()
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_dual_silo(dual_actor, apt1_target, AccessMode.READ, as_of=t_active)

    # Restore ownership, then revoke unit_owner role -> denied; restore scenario via fresh check on revoked building_admin
    bld_repo.update_unit_owner(replace(dual_owner_rec, is_active=True), organization_id=org1.id)
    iam_repo.revoke_user_role(dual_owner_role.id, organization_id=org1.id, revocation_reason="ownership_transfer")
    db_session.commit()
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_dual_silo(dual_actor, apt1_target, AccessMode.READ, as_of=t_active)

    iam_repo.revoke_user_role(dual_badmin_role.id, organization_id=org1.id, revocation_reason="admin_change")
    db_session.commit()
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_dual_silo(_actor(org1, dual_user, "org_admin"), apt1_target, AccessMode.READ, as_of=t_active)


def test_actor_context_multi_role_and_portal_isolation_invariants() -> None:
    """ActorContext enforces multi-role management unions and strict portal isolation."""
    assert {"org_admin", "building_admin", "unit_owner", "co_owner", "property_manager", "accountant"} <= MANAGEMENT_ROLES
    assert {"tenant", "co_tenant", "field_staff", "agent", "emergency_delegate"} <= PORTAL_ROLES

    # Multi-role management actor: deduplicated, stripped, active_role is read-only primary
    multi = ActorContext(
        user_uuid="user-1",
        organization_uuid="org-1",
        active_roles=(" building_admin ", "unit_owner", "building_admin"),
    )
    assert multi.active_roles == ("building_admin", "unit_owner")
    assert multi.active_role == "building_admin"
    assert multi.has_role("building_admin") is True
    assert multi.has_role("unit_owner") is True
    assert multi.has_role("org_admin") is False
    assert multi.has_any_role({"org_admin", "unit_owner"}) is True

    with pytest.raises(ValidationError):
        multi.active_role = "unit_owner"  # type: ignore[misc]
    with pytest.raises(ValidationError):
        multi.active_roles = ("unit_owner",)  # type: ignore[misc]

    # Single portal roles are valid
    for portal_role in ("tenant", "co_tenant", "field_staff", "agent", "emergency_delegate"):
        portal_actor = ActorContext(
            user_uuid="user-1",
            organization_uuid="org-1",
            active_roles=(portal_role,),
        )
        assert portal_actor.active_roles == (portal_role,)
        assert portal_actor.active_role == portal_role

    # Mixing portal roles with management roles or with another portal role is strictly forbidden
    for invalid_roles in (
        ("building_admin", "tenant"),
        ("unit_owner", "co_tenant"),
        ("building_admin", "field_staff"),
        ("org_admin", "agent"),
        ("unit_owner", "emergency_delegate"),
        ("tenant", "field_staff"),
        ("agent", "emergency_delegate"),
        ("tenant", "co_tenant"),
        (),
        ("   ",),
        ("building_admin", "   "),
    ):
        with pytest.raises(ValidationError):
            ActorContext(
                user_uuid="user-1",
                organization_uuid="org-1",
                active_roles=invalid_roles,
            )

    # Bare string must not be unpacked into characters
    with pytest.raises(ValidationError):
        ActorContext(
            user_uuid="user-1",
            organization_uuid="org-1",
            active_roles="building_admin",  # type: ignore[arg-type]
        )

    # Magic-link actors can only hold a single role
    with pytest.raises(ValidationError):
        ActorContext(
            user_uuid="user-1",
            organization_uuid="org-1",
            active_roles=("building_admin", "unit_owner"),
            is_magic_link=True,
        )

    # Mismatched active_role + active_roles rejected
    with pytest.raises(ValidationError):
        ActorContext(
            user_uuid="user-1",
            organization_uuid="org-1",
            active_role="org_admin",
            active_roles=("building_admin", "unit_owner"),
        )

    assert validate_active_roles_combination(["unit_owner", "building_admin"]) == (
        "unit_owner",
        "building_admin",
    )


def test_multi_role_policy_engine_union_and_resource_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    """Dual building_admin + unit_owner evaluates union per target with Zero Enumeration on foreign units."""
    w = _build_fixture_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    bld_repo: SQLAlchemyBuildingRepository = w["bld_repo"]
    engine: SiloPolicyEngine = w["engine"]
    org1 = w["org1"]
    bld1, bld2 = w["bld1"], w["bld2"]
    apt1, apt2, apt_bld2 = w["apt1"], w["apt2"], w["apt_bld2"]
    lease1, lease2 = w["lease1"], w["lease2"]

    dual_user = iam_repo.create_user(IamUserRecord(email="multirole.policy@example.com"))
    assert dual_user.id is not None

    # User administers bld1 (BUILDING_SILO) and owns apt1 in bld1 + apt_bld2 in bld2 (OWNERSHIP_SILO)
    dual_owner_apt1 = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id,
            apartment_id=apt1.id,
            user_id=dual_user.id,
            owner_name="Dual Admin Owner",
            ownership_share_pct=Decimal("50.00"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
        )
    )
    bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id,
            apartment_id=apt_bld2.id,
            user_id=dual_user.id,
            owner_name="Dual Admin Owner Bld2",
            ownership_share_pct=Decimal("50.00"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1.id,
            user_id=dual_user.id,
            scope_type="building",
            scope_id=bld1.id,
            role="building_admin",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1.id,
            user_id=dual_user.id,
            scope_type="organization",
            role="unit_owner",
        )
    )
    db_session.commit()

    multi_actor = ActorContext(
        user_uuid=dual_user.public_uuid,
        organization_uuid=org1.public_uuid,
        active_roles=("building_admin", "unit_owner"),
    )
    reversed_actor = ActorContext(
        user_uuid=dual_user.public_uuid,
        organization_uuid=org1.public_uuid,
        active_roles=("unit_owner", "building_admin"),
    )

    # 1. Own apartment apt1: R/W in BOTH BUILDING_SILO and OWNERSHIP_SILO; R/O in TENANCY_SILO
    dec_bld_w = engine.evaluate(multi_actor, DataSilo.BUILDING_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE)
    assert dec_bld_w.effective_role == "building_admin"
    assert dec_bld_w.is_read_only is False

    dec_own_w = engine.evaluate(multi_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.WRITE)
    assert dec_own_w.effective_role == "unit_owner"
    assert dec_own_w.is_read_only is False

    dec_ten_r = engine.evaluate(multi_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.READ)
    assert dec_ten_r.effective_role == "unit_owner"
    assert dec_ten_r.is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(multi_actor, DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease1.public_uuid), AccessMode.WRITE)

    # 2. Reversed active_roles order still resolves writable decision on BUILDING_SILO (not read-only unit_owner)
    dec_rev_r = engine.evaluate(reversed_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ)
    assert dec_rev_r.effective_role == "building_admin"
    assert dec_rev_r.is_read_only is False

    # 3. Neighbor's apartment apt2 in bld1: BUILDING_SILO allowed, OWNERSHIP_SILO & TENANCY_SILO strictly denied!
    assert engine.evaluate(multi_actor, DataSilo.BUILDING_SILO, PolicyTarget(apartment_uuid=apt2.public_uuid), AccessMode.WRITE).effective_role == "building_admin"
    for denied_silo, denied_target in (
        (DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt2.public_uuid)),
        (DataSilo.TENANCY_SILO, PolicyTarget(apartment_uuid=apt2.public_uuid)),
        (DataSilo.TENANCY_SILO, PolicyTarget(lease_uuid=lease2.public_uuid)),
        (DataSilo.OWNERSHIP_SILO, PolicyTarget(building_uuid=bld1.public_uuid)),
    ):
        for mode in (AccessMode.READ, AccessMode.WRITE):
            with pytest.raises(SiloAccessDeniedError):
                engine.evaluate(multi_actor, denied_silo, denied_target, mode)

    # 4. bld2 (user owns apt_bld2 but is NOT building_admin): BUILDING_SILO READ-ONLY, OWNERSHIP_SILO R/W on apt_bld2
    dec_bld2_r = engine.evaluate(multi_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld2.public_uuid), AccessMode.READ)
    assert dec_bld2_r.effective_role == "unit_owner"
    assert dec_bld2_r.is_read_only is True
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(multi_actor, DataSilo.BUILDING_SILO, PolicyTarget(building_uuid=bld2.public_uuid), AccessMode.WRITE)
    assert engine.evaluate(multi_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt_bld2.public_uuid), AccessMode.WRITE).effective_role == "unit_owner"

    # 5. evaluate_payment_write & evaluate_dual_silo honor multi-role actor per apartment
    apt1_target = PolicyTarget(building_uuid=bld1.public_uuid, apartment_uuid=apt1.public_uuid)
    apt2_target = PolicyTarget(building_uuid=bld1.public_uuid, apartment_uuid=apt2.public_uuid)
    assert engine.evaluate_payment_write(multi_actor, DataSilo.BUILDING_SILO, apt2_target).effective_role == "building_admin"
    assert engine.evaluate_payment_write(multi_actor, DataSilo.OWNERSHIP_SILO, apt1_target).effective_role == "unit_owner"
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_payment_write(multi_actor, DataSilo.OWNERSHIP_SILO, apt2_target)

    dual_dec = engine.evaluate_dual_silo(
        multi_actor, apt1_target, AccessMode.WRITE, beneficiary_uuid=dual_owner_apt1.public_uuid
    )
    assert dual_dec.is_read_only is False
    assert dual_dec.building_decision.effective_role == "building_admin"
    assert dual_dec.ownership_decision.effective_role == "unit_owner"
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate_dual_silo(multi_actor, apt2_target, AccessMode.READ)

    # 6. Unchecking unit_owner removes OWNERSHIP_SILO even on own apartment
    admin_only_actor = ActorContext(
        user_uuid=dual_user.public_uuid,
        organization_uuid=org1.public_uuid,
        active_roles=("building_admin",),
    )
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(admin_only_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(apartment_uuid=apt1.public_uuid), AccessMode.READ)

    # 7. Spoofed org_admin in active_roles cannot bypass apartment requirement via unit_owner
    spoofed_actor = ActorContext(
        user_uuid=dual_user.public_uuid,
        organization_uuid=org1.public_uuid,
        active_roles=("org_admin", "unit_owner"),
    )
    with pytest.raises(SiloAccessDeniedError):
        engine.evaluate(spoofed_actor, DataSilo.OWNERSHIP_SILO, PolicyTarget(building_uuid=bld1.public_uuid), AccessMode.READ)


def test_smart_default_multi_role_login_and_update_session_active_roles(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    """Login smart-defaults to all management roles (excluding portal roles) and supports active-role updates."""
    w = _build_fixture_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    provider: LocalBuiltInAuthProvider = w["provider"]
    org1 = w["org1"]
    t0 = datetime(2026, 11, 5, 10, 0, tzinfo=timezone.utc)

    pw_hash = provider.hash_password("SmartDefault#2026")
    multi_user = iam_repo.create_user(IamUserRecord(email="smart.multi@example.com", password_hash=pw_hash))
    portal_user = iam_repo.create_user(IamUserRecord(email="smart.portal@example.com", password_hash=pw_hash))
    assert multi_user.id is not None and portal_user.id is not None

    # Grant tenant first, then unit_owner, then building_admin — smart default must pick management roles in priority order
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=multi_user.id, scope_type="lease", scope_id=w["lease1"].id, role="tenant")
    )
    owner_role = iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=multi_user.id, scope_type="unit", scope_id=w["apt1"].id, role="unit_owner")
    )
    badmin_role = iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=multi_user.id, scope_type="building", scope_id=w["bld1"].id, role="building_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=portal_user.id, scope_type="lease", scope_id=w["lease2"].id, role="tenant")
    )
    db_session.commit()

    # 1. Smart default login activates all management roles and excludes portal role 'tenant'
    issued = provider.authenticate_with_password(
        email="smart.multi@example.com",
        password="SmartDefault#2026",
        ip_address="10.0.0.12",
        as_of=t0,
    )
    db_session.commit()
    assert issued.actor.active_roles == ("building_admin", "unit_owner")
    assert issued.actor.active_role == "building_admin"

    resolved = provider.resolve_session(issued.raw_token, as_of=t0 + timedelta(minutes=1))
    assert resolved.active_roles == ("building_admin", "unit_owner")

    # 2. Portal-only user smart-defaults to its portal role
    portal_issued = provider.authenticate_with_password(
        email="smart.portal@example.com",
        password="SmartDefault#2026",
        as_of=t0,
    )
    assert portal_issued.actor.active_roles == ("tenant",)
    assert portal_issued.actor.active_role == "tenant"

    # 3. update_session_active_roles narrows to single management role & audits change
    t1 = t0 + timedelta(minutes=5)
    updated_owner = provider.update_session_active_roles(
        issued.session_uuid,
        ["unit_owner"],
        organization_uuid=org1.public_uuid,
        as_of=t1,
    )
    db_session.commit()
    assert updated_owner.active_roles == ("unit_owner",)
    assert updated_owner.active_role == "unit_owner"
    logs = iam_repo.list_audit_logs(
        org1.id, entity_type="session", entity_uuid=issued.session_uuid, action="session_active_roles_updated"
    )
    assert len(logs) == 1
    assert logs[0].old_value_json == {"active_role": "building_admin", "active_roles": ["building_admin", "unit_owner"]}
    assert logs[0].new_value_json == {"active_role": "unit_owner", "active_roles": ["unit_owner"]}

    # 4. Exclusive switch to portal role 'tenant' succeeds; mixing management + portal raises ValueError
    updated_portal = provider.update_session_active_roles(
        issued.session_uuid,
        ["tenant"],
        organization_uuid=org1.public_uuid,
        as_of=t1 + timedelta(minutes=1),
    )
    assert updated_portal.active_roles == ("tenant",)

    with pytest.raises(ValueError):
        provider.update_session_active_roles(
            issued.session_uuid,
            ["building_admin", "tenant"],
            organization_uuid=org1.public_uuid,
            as_of=t1 + timedelta(minutes=2),
        )
    with pytest.raises(InvalidCredentialsError):
        provider.update_session_active_roles(
            issued.session_uuid,
            ["building_admin", "org_admin"],
            organization_uuid=org1.public_uuid,
            as_of=t1 + timedelta(minutes=2),
        )

    # 5. Restoring both management roles then revoking one drops the revoked role on resolve_session
    provider.update_session_active_roles(
        issued.session_uuid,
        ["building_admin", "unit_owner"],
        organization_uuid=org1.public_uuid,
        as_of=t1 + timedelta(minutes=3),
    )
    assert owner_role.id is not None and badmin_role.id is not None
    iam_repo.revoke_user_role(owner_role.id, organization_id=org1.id, revocation_reason="sold")
    db_session.commit()

    after_partial_revoke = provider.resolve_session(issued.raw_token, as_of=t1 + timedelta(minutes=4))
    assert after_partial_revoke.active_roles == ("building_admin",)

    iam_repo.revoke_user_role(badmin_role.id, organization_id=org1.id, revocation_reason="ended")
    db_session.commit()
    with pytest.raises(InvalidTokenError):
        provider.resolve_session(issued.raw_token, as_of=t1 + timedelta(minutes=5))


def test_put_active_roles_api_and_zero_enumeration(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    """PUT /api/v2/auth/active-roles updates multi-role checkboxes, blocks portal mixing, and preserves 404 isolation."""
    w = _build_fixture_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    bld_repo: SQLAlchemyBuildingRepository = w["bld_repo"]
    provider: LocalBuiltInAuthProvider = w["provider"]
    org1 = w["org1"]
    bld1, apt1, apt2 = w["bld1"], w["apt1"], w["apt2"]
    lease1, lease2 = w["lease1"], w["lease2"]

    dual_user = iam_repo.create_user(
        IamUserRecord(
            email="api.multirole@example.com",
            password_hash=provider.hash_password("ApiMulti#2026"),
        )
    )
    assert dual_user.id is not None
    bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1.id,
            apartment_id=apt1.id,
            user_id=dual_user.id,
            owner_name="API Dual Owner",
            ownership_share_pct=Decimal("50.00"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=dual_user.id, scope_type="building", scope_id=bld1.id, role="building_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=dual_user.id, scope_type="unit", scope_id=apt1.id, role="unit_owner")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=org1.id, user_id=dual_user.id, scope_type="lease", scope_id=lease1.id, role="tenant")
    )
    db_session.commit()

    # Unauthenticated -> 401
    assert client.put("/api/v2/auth/active-roles", json={"active_roles": ["building_admin"]}).status_code == 401

    # Login smart-defaults to both management roles (excluding tenant)
    login_resp = client.post(
        "/api/v2/auth/login",
        json={"email": "api.multirole@example.com", "password": "ApiMulti#2026"},
    )
    assert login_resp.status_code == 200
    assert login_resp.json()["active_role"] == "building_admin"
    assert login_resp.json()["active_roles"] == ["building_admin", "unit_owner"]

    # While both building_admin + unit_owner are active:
    # - BUILDING_SILO building detail -> 200
    assert client.get(f"/api/v2/buildings/{bld1.public_uuid}").status_code == 200
    # - OWNERSHIP_SILO own apartment owners -> 200
    own_owners = client.get(f"/api/v2/buildings/{bld1.public_uuid}/apartments/{apt1.public_uuid}/owners")
    assert own_owners.status_code == 200
    # - OWNERSHIP_SILO neighbor's apartment owners -> HTTP 404 Zero Enumeration!
    foreign_owners = client.get(f"/api/v2/buildings/{bld1.public_uuid}/apartments/{apt2.public_uuid}/owners")
    assert foreign_owners.status_code == 404

    # Mixing management + portal role -> 422; empty list -> 422; ungranted role -> 403
    assert client.put("/api/v2/auth/active-roles", json={"active_roles": ["building_admin", "tenant"]}).status_code == 422
    assert client.put("/api/v2/auth/active-roles", json={"active_roles": []}).status_code == 422
    assert client.put("/api/v2/auth/active-roles", json={"active_roles": ["org_admin"]}).status_code == 403

    # Narrow to building_admin only -> own apartment OWNERSHIP_SILO now returns 404!
    narrow_resp = client.put("/api/v2/auth/active-roles", json={"active_roles": ["building_admin"]})
    assert narrow_resp.status_code == 200
    assert "no-store" in narrow_resp.headers.get("cache-control", "")
    assert narrow_resp.json() == {
        "organization_uuid": org1.public_uuid,
        "active_role": "building_admin",
        "active_roles": ["building_admin"],
        "shell_type": "main_workspace",
        "shell_url": "/",
    }
    assert client.get(f"/api/v2/buildings/{bld1.public_uuid}/apartments/{apt1.public_uuid}/owners").status_code == 404

    # Exclusive switch to tenant portal -> 200 with tenant_portal shell metadata
    portal_resp = client.put("/api/v2/auth/active-roles", json={"active_roles": ["tenant"]})
    assert portal_resp.status_code == 200
    assert portal_resp.json() == {
        "organization_uuid": org1.public_uuid,
        "active_role": "tenant",
        "active_roles": ["tenant"],
        "shell_type": "tenant_portal",
        "shell_url": "/portal/tenant",
    }

    # Re-enable both management checkboxes -> own apartment OWNERSHIP_SILO returns 200 again, neighbor still 404
    restore_resp = client.put("/api/v2/auth/active-roles", json={"active_roles": ["building_admin", "unit_owner"]})
    assert restore_resp.status_code == 200
    assert restore_resp.json()["active_roles"] == ["building_admin", "unit_owner"]
    assert client.get(f"/api/v2/buildings/{bld1.public_uuid}/apartments/{apt1.public_uuid}/owners").status_code == 200
    assert client.get(f"/api/v2/buildings/{bld1.public_uuid}/apartments/{apt2.public_uuid}/owners").status_code == 404

    # Magic link cannot call PUT /api/v2/auth/active-roles -> 403
    ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="lease",
        scope_id=lease1.id,
        permissions={"role": "tenant", "actions": ["view_balance"]},
    )
    db_session.commit()
    ml_resp = client.put(
        "/api/v2/auth/active-roles",
        json={"active_roles": ["tenant"]},
        headers={"X-Magic-Link-Token": ml.raw_token},
    )
    assert ml_resp.status_code == 403



