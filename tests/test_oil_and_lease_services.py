"""Unit, Silo security, business-rule, and AST purity tests for ``OilService`` & ``LeaseService``."""

from __future__ import annotations

import ast
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.countries import ModuleDisabledError
from app.db.models import IamOrganization
from app.domain.building import ApartmentRecord, BuildingRecord, UnitOwnerRecord
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam._auth_helpers import (
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
)
from app.iam import LocalBuiltInAuthProvider, SiloPolicyEngine
from app.iam.interfaces import ActorContext, InvalidTokenError, SiloAccessDeniedError
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository
from app.services import (
    LeaseConflictError,
    LeaseService,
    LeaseValidationError,
    OilService,
    OilValidationError,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SERVICES_DIR = PROJECT_ROOT / "app" / "services"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
FIXED_NOW = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)


def _make_services(
    db_session: Session,
) -> tuple[OilService, LeaseService, SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository, Argon2PasswordService]:
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    oil_svc = OilService(building_repo=building_repo, iam_repo=iam_repo, now_fn=lambda: FIXED_NOW)
    lease_svc = LeaseService(building_repo=building_repo, iam_repo=iam_repo, now_fn=lambda: FIXED_NOW)
    return oil_svc, lease_svc, building_repo, iam_repo, pwd_svc


def _create_actor(
    iam_repo: SQLAlchemyIAMRepository,
    pwd_svc: Argon2PasswordService,
    *,
    org: IamOrganization,
    email: str,
    role: str,
    scope_type: str = "organization",
    scope_id: int | None = None,
    is_read_only: bool = False,
) -> tuple[IamUserRecord, ActorContext]:
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            phone_e164="+306900000002",
            password_hash=pwd_svc.hash_password("SecretPass!123"),
            is_active=True,
        )
    )
    assert user.id is not None
    db_role = "building_admin" if role == "org_admin" else role
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=user.id,
            organization_id=org.id,
            role=db_role,
            scope_type=scope_type,
            scope_id=scope_id,
            is_read_only=is_read_only,
        )
    )
    actor = ActorContext(
        user_uuid=user.public_uuid,
        organization_uuid=org.public_uuid,
        active_role=role,
    )
    return user, actor


def _seed_building_and_apartments(
    building_repo: SQLAlchemyBuildingRepository,
    *,
    org_id: int,
    has_oil_tank: bool = True,
) -> tuple[BuildingRecord, ApartmentRecord, ApartmentRecord]:
    bld = building_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Ευδόξου 26",
            country_code="GR",
            module_overrides={"has_oil_tank": has_oil_tank},
            oil_tank_length_cm=Decimal("200"),
            oil_tank_width_cm=Decimal("100"),
            oil_tank_height_cm=Decimal("150"),
        )
    )
    assert bld.id is not None
    apt1 = building_repo.create_apartment(
        ApartmentRecord(organization_id=org_id, building_id=bld.id, name="Α1", floor="1", sqm=Decimal("75"))
    )
    apt2 = building_repo.create_apartment(
        ApartmentRecord(organization_id=org_id, building_id=bld.id, name="Β1", floor="2", sqm=Decimal("85"))
    )
    return bld, apt1, apt2


def test_oil_and_lease_services_ast_purity() -> None:
    """Services must have zero SQLAlchemy, FastAPI, or Starlette imports."""
    for filename in ("oil_service.py", "lease_service.py"):
        tree = ast.parse((SERVICES_DIR / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(FORBIDDEN_PREFIXES), f"{filename}: forbidden import {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(FORBIDDEN_PREFIXES), f"{filename}: forbidden import {node.module}"


def test_oil_service_module_disabled_guard_returns_400(
    db_session: Session, default_org: IamOrganization
) -> None:
    """When has_oil_tank is False, OilService raises ModuleDisabledError (HTTP 400)."""
    oil_svc, _, building_repo, iam_repo, pwd_svc = _make_services(db_session)
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="admin@oil.gr", role="org_admin")
    bld, _, _ = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=False)

    with pytest.raises(ModuleDisabledError) as exc_info:
        oil_svc.list_oil_purchases(admin, bld.public_uuid)
    assert exc_info.value.http_status == 400

    with pytest.raises(ModuleDisabledError):
        oil_svc.create_oil_purchase(
            admin,
            bld.public_uuid,
            purchase_date=date(2026, 12, 1),
            liters=Decimal("500"),
            price_per_liter=Decimal("1.20"),
        )

    with pytest.raises(ModuleDisabledError):
        oil_svc.record_oil_tank_balance(
            admin, bld.public_uuid, measurement_date=date(2026, 12, 1), height_cm=Decimal("50")
        )


def test_oil_service_bidirectional_purchases_tank_balance_and_silo(
    db_session: Session, default_org: IamOrganization
) -> None:
    """OilService handles bidirectional math, cm->L + FIFO valuation, audits, and BUILDING_SILO guards."""
    oil_svc, _, building_repo, iam_repo, pwd_svc = _make_services(db_session)
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="admin2@oil.gr", role="org_admin")
    bld, apt1, _ = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=True)
    assert bld.id is not None and apt1.id is not None

    _, bld_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="ba@oil.gr", role="building_admin", scope_type="building", scope_id=bld.id
    )
    _, owner = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="owner@oil.gr", role="unit_owner", scope_type="unit", scope_id=apt1.id
    )

    # 1. Initial tank balance before any purchase -> cm -> L (200*100/1000 = 20 L/cm -> 40cm = 800 L), est value = 0
    bal0 = oil_svc.record_oil_tank_balance(
        bld_admin, bld.public_uuid, measurement_date=date(2026, 11, 30), height_cm=Decimal("40")
    )
    assert bal0.balance.liters == Decimal("800.00")
    assert bal0.balance.level_cm == Decimal("40.00")
    assert bal0.balance.estimated_value == Decimal("0.00")

    # 2. Bidirectional purchase creation (liters + price_per_liter -> total_cost)
    p1 = oil_svc.create_oil_purchase(
        bld_admin,
        bld.public_uuid,
        purchase_date=date(2026, 12, 5),
        liters=Decimal("1000"),
        price_per_liter=Decimal("1.25"),
        supplier_name="Shell GR",
    )
    assert p1.purchase.total_cost == Decimal("1250.00")
    assert p1.purchase.billing_year == 2026
    assert p1.purchase.billing_month == 12

    # 3. Bidirectional (price_per_liter + total_cost -> liters)
    p2 = oil_svc.create_oil_purchase(
        admin,
        bld.public_uuid,
        purchase_date=date(2026, 12, 10),
        price_per_liter=Decimal("1.30"),
        total_cost=Decimal("650.00"),
    )
    assert p2.purchase.liters == Decimal("500.00")

    # 4. Tank balance with FIFO valuation (30 cm = 600 L: 500L @ 1.30 + 100L @ 1.25 = 775.00)
    bal1 = oil_svc.record_oil_tank_balance(
        bld_admin, bld.public_uuid, measurement_date=date(2026, 12, 12), height_cm=Decimal("30"), notes="Mid-month"
    )
    assert bal1.balance.liters == Decimal("600.00")
    assert bal1.balance.estimated_value == Decimal("775.00")

    # 5. Update oil purchase (change liters only -> keeps price_per_liter and recomputes total_cost)
    updated_p2 = oil_svc.update_oil_purchase(
        admin, bld.public_uuid, p2.purchase.public_uuid, liters=Decimal("600")
    )
    assert updated_p2.purchase.total_cost == Decimal("780.00")

    # 6. Validation error when < 2 fields provided
    with pytest.raises(OilValidationError):
        oil_svc.create_oil_purchase(admin, bld.public_uuid, purchase_date=date(2026, 12, 12), liters=Decimal("100"))

    # 7. Silo guard: unit_owner cannot write oil purchases or tank balances
    with pytest.raises(SiloAccessDeniedError):
        oil_svc.create_oil_purchase(
            owner, bld.public_uuid, purchase_date=date(2026, 12, 12), liters=Decimal("100"), price_per_liter=Decimal("1.2")
        )

    # 8. Delete purchase & verify audit trail
    oil_svc.delete_oil_purchase(admin, bld.public_uuid, p1.purchase.public_uuid)
    remaining = oil_svc.list_oil_purchases(admin, bld.public_uuid)
    assert len(remaining) == 1
    audits = iam_repo.list_audit_logs(default_org.id)
    actions = {a.action for a in audits}
    assert {"oil_tank_balance.create", "oil_purchase.create", "oil_purchase.update", "oil_purchase.delete"} <= actions


def test_lease_service_lifecycle_payers_overlap_and_silos(
    db_session: Session, default_org: IamOrganization
) -> None:
    """LeaseService enforces OWNERSHIP_SILO/TENANCY_SILO, overlap guards, renew/terminate & LeasePayer CRUD."""
    _, lease_svc, building_repo, iam_repo, pwd_svc = _make_services(db_session)
    bld, apt1, apt2 = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=False)
    assert bld.id is not None and apt1.id is not None and apt2.id is not None

    owner1_user, owner1 = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="owner1@lease.gr", role="unit_owner", scope_type="unit", scope_id=apt1.id
    )
    assert owner1_user.id is not None
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            user_id=owner1_user.id,
            owner_name="Owner 1",
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    _, bld_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="ba@lease.gr", role="building_admin", scope_type="building", scope_id=bld.id
    )

    # 1. Create lease with primary_tenant + roommate
    created = lease_svc.create_lease(
        owner1,
        apartment_uuid=apt1.public_uuid,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        monthly_rent=Decimal("650.00"),
        deposit_amount=Decimal("1300.00"),
        payers=[
            {"full_name": "Νίκος Παπαδόπουλος", "payer_role": "primary_tenant", "split_type": "percentage", "split_value": Decimal("50"), "grace_days": 5},
            {"full_name": "Μαρία Κωνσταντίνου", "payer_role": "roommate", "split_type": "percentage", "split_value": Decimal("50"), "grace_days": 5},
        ],
    )
    assert created.status == "active"
    assert len(created.payers) == 2
    assert created.lease.tenant_name == "Νίκος Παπαδόπουλος"

    # 2. Silo guard: building_admin cannot write or read OWNERSHIP_SILO leases
    with pytest.raises(SiloAccessDeniedError):
        lease_svc.create_lease(
            bld_admin, apartment_uuid=apt1.public_uuid, start_date=date(2027, 1, 1), monthly_rent=Decimal("500")
        )
    with pytest.raises(SiloAccessDeniedError):
        lease_svc.get_lease(bld_admin, created.lease.public_uuid)

    # 3. Overlap guard on same apartment
    with pytest.raises(LeaseConflictError):
        lease_svc.create_lease(
            owner1,
            apartment_uuid=apt1.public_uuid,
            start_date=date(2026, 6, 1),
            end_date=date(2027, 5, 31),
            monthly_rent=Decimal("700.00"),
        )

    # 4. TENANCY_SILO read isolation for tenant
    assert created.lease.id is not None
    _, tenant_actor = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="tenant@lease.gr", role="tenant", scope_type="lease", scope_id=created.lease.id
    )
    tenant_leases = lease_svc.list_leases(tenant_actor, building_uuid=bld.public_uuid)
    assert len(tenant_leases) == 1
    assert tenant_leases[0].lease.public_uuid == created.lease.public_uuid
    with pytest.raises(SiloAccessDeniedError):
        lease_svc.create_lease_payer(tenant_actor, created.lease.public_uuid, full_name="Hacker")

    # 5. Renew lease
    renewed = lease_svc.renew_lease(
        owner1, created.lease.public_uuid, new_end_date=date(2027, 12, 31), new_monthly_rent=Decimal("700.00")
    )
    assert renewed.lease.end_date == date(2027, 12, 31)
    assert renewed.lease.monthly_rent == Decimal("700.00")

    with pytest.raises(LeaseValidationError):
        lease_svc.renew_lease(owner1, created.lease.public_uuid, new_end_date=date(2027, 6, 1))

    # 6. LeasePayer CRUD
    payer3 = lease_svc.create_lease_payer(
        owner1,
        created.lease.public_uuid,
        full_name="Γιάννης Εγγυητής",
        payer_role="guarantor",
        charge_category="rent",
        split_type="fixed_amount",
        split_value=Decimal("200.00"),
        grace_days=10,
    )
    updated_payer3 = lease_svc.update_lease_payer(
        owner1, created.lease.public_uuid, payer3.payer.public_uuid, grace_days=15
    )
    assert updated_payer3.payer.grace_days == 15
    lease_svc.delete_lease_payer(owner1, created.lease.public_uuid, payer3.payer.public_uuid)

    with pytest.raises(LeaseValidationError):
        lease_svc.create_lease_payer(
            owner1, created.lease.public_uuid, full_name="Invalid", split_type="percentage", split_value=Decimal("120")
        )

    # 7. Terminate lease -> cannot renew afterwards, but can create new lease after termination_date
    terminated = lease_svc.terminate_lease(
        owner1, created.lease.public_uuid, termination_date=date(2026, 12, 15)
    )
    assert terminated.status == "terminated"
    assert terminated.lease.is_active is False
    with pytest.raises(LeaseConflictError):
        lease_svc.renew_lease(owner1, created.lease.public_uuid, new_end_date=date(2028, 12, 31))

    next_lease = lease_svc.create_lease(
        owner1, apartment_uuid=apt1.public_uuid, start_date=date(2026, 12, 16), monthly_rent=Decimal("750.00")
    )
    assert next_lease.status == "active"

    # 8. Verify IamAuditLog entries
    actions = {a.action for a in iam_repo.list_audit_logs(default_org.id)}
    assert {
        "lease.create",
        "lease.renew",
        "lease.terminate",
        "lease_payer.create",
        "lease_payer.update",
        "lease_payer.delete",
    } <= actions


def test_lease_terminate_auto_revokes_lease_magic_links(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Terminating a lease auto-revokes all active lease-scoped magic links and writes audit logs."""
    _, lease_svc, building_repo, iam_repo, pwd_svc = _make_services(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(iam_repo)
    bld, apt1, apt2 = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=False)
    assert bld.id is not None and apt1.id is not None and apt2.id is not None

    owner_user, owner_actor = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="owner.ml@lease.gr", role="unit_owner", scope_type="organization"
    )
    assert owner_user.id is not None
    for apt in (apt1, apt2):
        assert apt.id is not None
        building_repo.create_unit_owner(
            UnitOwnerRecord(
                organization_id=default_org.id,
                apartment_id=apt.id,
                user_id=owner_user.id,
                owner_name="Owner ML",
                ownership_type="full_ownership",
                ownership_share_pct=Decimal("100.00"),
            )
        )

    lease1 = lease_svc.create_lease(
        owner_actor,
        apartment_uuid=apt1.public_uuid,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        monthly_rent=Decimal("600.00"),
    )
    lease2 = lease_svc.create_lease(
        owner_actor,
        apartment_uuid=apt2.public_uuid,
        start_date=date(2026, 1, 1),
        end_date=date(2026, 12, 31),
        monthly_rent=Decimal("700.00"),
    )
    assert lease1.lease.id is not None and lease2.lease.id is not None

    ml_lease1_a = provider.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=lease1.lease.id,
        permissions={"role": "tenant", "actions": ["view_balance"]},
        as_of=FIXED_NOW,
    )
    ml_lease1_b = provider.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=lease1.lease.id,
        permissions={"role": "tenant", "actions": ["submit_payment"]},
        as_of=FIXED_NOW,
    )
    ml_lease2 = provider.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=lease2.lease.id,
        permissions={"role": "tenant", "actions": ["view_balance"]},
        as_of=FIXED_NOW,
    )
    db_session.flush()

    # Terminate lease1 -> both lease1 magic links must be revoked; lease2 link remains active
    lease_svc.terminate_lease(owner_actor, lease1.lease.public_uuid, termination_date=date(2026, 12, 14))
    db_session.flush()

    with pytest.raises(InvalidTokenError):
        provider.resolve_magic_link(ml_lease1_a.raw_token, as_of=FIXED_NOW)
    with pytest.raises(InvalidTokenError):
        provider.resolve_magic_link(ml_lease1_b.raw_token, as_of=FIXED_NOW)

    resolved_l2 = provider.resolve_magic_link(ml_lease2.raw_token, as_of=FIXED_NOW)
    assert resolved_l2.magic_link_scope is not None
    assert resolved_l2.magic_link_scope["scope_id"] == lease2.lease.id

    term_logs = iam_repo.list_audit_logs(default_org.id, action="lease.terminate")
    assert len(term_logs) == 1
    assert term_logs[0].new_value_json is not None
    assert term_logs[0].new_value_json["auto_revoked_magic_links_count"] == 2

    auto_rev_logs = iam_repo.list_audit_logs(default_org.id, action="magic_links.auto_revoked_on_lease_termination")
    assert len(auto_rev_logs) == 1
    assert auto_rev_logs[0].new_value_json is not None
    assert auto_rev_logs[0].new_value_json["revoked_count"] == 2
