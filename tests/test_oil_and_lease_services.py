"""Unit, Silo security, business-rule, and AST purity tests for ``OilService`` & ``LeaseService``."""

from __future__ import annotations

import ast
import struct
import zoneinfo
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.countries import CountryRegistry, ModuleDisabledError
from app.db.models import IamOrganization
from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.domain.building import ReserveFundEntryRecord
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam._auth_helpers import (
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
)
from app.iam import LocalBuiltInAuthProvider, SiloPolicyEngine
from app.iam.interfaces import ActorContext, InvalidTokenError, SiloAccessDeniedError
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyLedgerRepository,
    SQLAlchemyRentRepository,
)
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.services.advance_service import AdvanceService
from app.services.rent_billing_service import RentBillingService
from app.services import (
    LeaseConflictError,
    LeaseService,
    LeaseValidationError,
    OilConflictError,
    OilService,
    OilSettlementService,
    OilValidationError,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SERVICES_DIR = PROJECT_ROOT / "app" / "services"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
FIXED_NOW = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)


@pytest.fixture(scope="module", autouse=True)
def local_zone(tmp_path_factory):
    root = tmp_path_factory.mktemp("lease_zones")
    path = root / "Test" / "Lease"
    path.parent.mkdir()
    path.write_bytes(
        struct.pack(">4sc15x6I", b"TZif", b"\0", 0, 0, 0, 0, 1, 4)
        + struct.pack(">lBB4s", 7200, 0, 0, b"EET\0")
    )
    previous = zoneinfo.TZPATH
    zoneinfo.reset_tzpath([str(root), *previous])
    try:
        yield
    finally:
        zoneinfo.ZoneInfo.clear_cache(only_keys=["Test/Lease"])
        zoneinfo.reset_tzpath(previous)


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
    lease_svc = LeaseService(
        building_repo=building_repo, iam_repo=iam_repo,
        rent_repo=SQLAlchemyRentRepository(db_session), now_fn=lambda: FIXED_NOW,
    )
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
            time_zone="Test/Lease",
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
    for filename in (
        "oil_service.py",
        "_oil_helpers.py",
        "_oil_purchase_allocations.py",
        "_oil_tank_balances.py",
        "oil_settlement_service.py",
        "_oil_settlement_helpers.py",
        "_oil_settlement_debts.py",
        "_oil_settlement_reserve.py",
        "lease_service.py",
        "_lease_helpers.py",
    ):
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
    """LeaseService enforces silo boundaries, lease overlap guards, and payer lifecycle rules."""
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

    # 5. Extend the lease and change the rent from the next term.
    renewed = lease_svc.update_lease(
        owner1, created.lease.public_uuid, end_date=date(2027, 12, 31),
        monthly_rent=Decimal("700.00"), effective_from=date(2027, 1, 1),
    )
    assert renewed.lease.end_date == date(2027, 12, 31)
    assert renewed.lease.monthly_rent == Decimal("650.00")  # New rent starts in January.

    with pytest.raises(LeaseValidationError):
        lease_svc.update_lease(owner1, created.lease.public_uuid, end_date=date(2027, 6, 1), change_intent="extension")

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

    # 7. Termination prevents extension and allows a subsequent lease.
    terminated = lease_svc.terminate_lease(
        owner1, created.lease.public_uuid, termination_date=date(2026, 12, 15)
    )
    assert terminated.status == "terminated"
    assert terminated.lease.is_active is False
    with pytest.raises(LeaseConflictError):
        lease_svc.update_lease(owner1, created.lease.public_uuid, end_date=date(2028, 12, 31), change_intent="extension")

    next_lease = lease_svc.create_lease(
        owner1, apartment_uuid=apt1.public_uuid, start_date=date(2026, 12, 16), monthly_rent=Decimal("750.00")
    )
    assert next_lease.status == "active"

    # 8. Verify IamAuditLog entries
    actions = {a.action for a in iam_repo.list_audit_logs(default_org.id)}
    assert {
        "lease.create",
        "lease.update",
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

@pytest.fixture
def contract(db_session, default_org):
    _, service, buildings, iam, passwords = _make_services(db_session)
    _, apt, _ = _seed_building_and_apartments(buildings, org_id=default_org.id)
    owner, actor = _create_actor(
        iam, passwords, org=default_org, email="owner@contract.gr", role="unit_owner",
        scope_type="unit", scope_id=apt.id,
    )
    buildings.create_unit_owner(UnitOwnerRecord(
        organization_id=default_org.id, apartment_id=apt.id, user_id=owner.id, owner_name="Owner",
    ))
    return service, actor, apt.public_uuid, SQLAlchemyRentRepository(db_session), buildings


def test_initial_coverage_uses_property_day_and_currency(contract):
    service, actor, apt, rent, _ = contract
    service._now_fn = lambda: datetime(2026, 12, 13, 23, tzinfo=timezone.utc)
    lease = service.create_lease(
        actor, apartment_uuid=apt, start_date=date(2026, 12, 13), currency="kwd",
        monthly_rent="120.123", due_day=15, clause_code="index", proration_strategy="full_period",
    ).lease
    term, = rent.list_rent_terms(lease.organization_id, lease_id=lease.id)
    assert term.coverage_from is None
    assert term.monthly_amount == lease.monthly_rent == Decimal("120.123")
    assert (term.due_day, term.currency, term.clause_code) == (15, "KWD", "index")
    assert term.proration_strategy == "full_period"
    service.update_lease(actor, lease.public_uuid, monthly_rent="140.125")
    old, current = rent.list_rent_terms(lease.organization_id, lease_id=lease.id)
    assert old.valid_to == current.valid_from == date(2026, 12, 14)
    assert current.coverage_from is None
    assert current.clause_code == "index"


def test_extension_and_dated_amendment_keep_the_correct_projection(contract):
    service, actor, apt, rent, buildings = contract
    start = date(2026, 12, 14)
    lease = service.create_lease(
        actor, apartment_uuid=apt, start_date=start, end_date=date(2026, 12, 31), monthly_rent=500,
    ).lease
    org = lease.organization_id
    original, = rent.list_rent_terms(org, lease_id=lease.id)
    assert original.coverage_from == start
    service.update_lease(actor, lease.public_uuid, end_date=date(2027, 1, 31), monthly_rent=500, effective_from=date(2027, 1, 1))
    assert rent.list_rent_terms(org, lease_id=lease.id) == [original]
    service.update_lease(actor, lease.public_uuid, end_date=date(2027, 4, 30), monthly_rent=700, effective_from=date(2027, 2, 1))
    assert buildings.get_lease_by_uuid(lease.public_uuid, organization_id=org).monthly_rent == 500
    before, after = rent.list_rent_terms(org, lease_id=lease.id)
    assert before.valid_to == after.valid_from == after.coverage_from == date(2027, 2, 1)
    assert before.monthly_amount == 500 and after.monthly_amount == 700
    service._now_fn = lambda: datetime(2027, 2, 1, tzinfo=timezone.utc)
    assert service.get_lease(actor, lease.public_uuid).lease.monthly_rent == 700
    service.update_lease(actor, lease.public_uuid, notes="Current")
    assert buildings.get_lease_by_uuid(lease.public_uuid, organization_id=org).monthly_rent == 700


def test_payer_history_and_terminal_coverage(contract):
    service, actor, apt, rent, buildings = contract
    start = date(2026, 12, 1)
    view = service.create_lease(
        actor, apartment_uuid=apt, start_date=start, coverage_from=start, monthly_rent=620,
        payers=[{"full_name": "A"}],
    )
    lease = view.lease
    first = view.payers[0].payer
    changed = service.update_lease_payer(
        actor, lease.public_uuid, first.public_uuid, grace_days=5, effective_from=date(2026, 12, 8),
    ).payer
    assert changed.public_uuid != first.public_uuid
    service.delete_lease_payer(actor, lease.public_uuid, changed.public_uuid, effective_from=date(2026, 12, 12))
    service.create_lease_payer(actor, lease.public_uuid, full_name="B", effective_from=date(2026, 12, 12))
    final = service.terminate_lease(actor, lease.public_uuid, termination_date=date(2026, 12, 14))
    assert not final.payers
    history = buildings.list_lease_payers(lease.id, organization_id=lease.organization_id, active_only=False)
    assert sorted((p.valid_from.day, p.valid_to.day, p.grace_days) for p in history) == [
        (1, 8, 0), (8, 12, 5), (12, 15, 0),
    ]
    assert all(not p.is_active for p in history)
    term, = rent.list_rent_terms(lease.organization_id, lease_id=lease.id)
    assert term.valid_to == term.coverage_to == date(2026, 12, 15)
    with pytest.raises(LeaseConflictError):
        service.update_lease(actor, lease.public_uuid, monthly_rent=400)
    with pytest.raises(LeaseConflictError):
        service.create_lease_payer(actor, lease.public_uuid, full_name="Late")


@pytest.fixture
def issued(contract):
    service, actor, apt, rent, buildings = contract
    start = date(2026, 12, 1)
    lease = service.create_lease(
        actor, apartment_uuid=apt, start_date=start, coverage_from=start, monthly_rent=620,
        payers=[{"full_name": "A", "split_value": 60},
                {"full_name": "B", "payer_role": "roommate", "split_value": 40}],
    ).lease
    config = CountryRegistry.resolve("GR", contract_category="residential", reference_date=start)
    charge, = RentBillingService(rent, buildings).generate_missing(
        lease.organization_id, lease.public_uuid, config=config, now=FIXED_NOW,
    ).created
    return lease, charge


def test_retroactive_change_and_termination_correct_each_target(contract, issued):
    service, actor, _, rent, buildings = contract
    lease, charge = issued
    org = lease.organization_id
    change = dict(monthly_rent=930, effective_from=date(2026, 12, 11))
    with pytest.raises(LeaseConflictError):
        service.update_lease(actor, lease.public_uuid, **change)
    preview = service.update_lease(actor, lease.public_uuid, **change, dry_run=True)
    assert sorted(d.amount for d in preview.corrections) == [-126, -84]
    assert buildings.get_lease_by_uuid(lease.public_uuid, organization_id=org).monthly_rent == 620
    assert len(rent.list_rent_terms(org, lease_id=lease.id)) == 1
    assert not rent.list_settlements_by_charge_ids([charge.id], organization_id=org)
    with pytest.raises(LeaseConflictError):
        service.update_lease(actor, lease.public_uuid, **dict(change, monthly_rent=1000), confirmed_preview=preview)
    service.update_lease(actor, lease.public_uuid, **change, confirmed_preview=preview)
    assert buildings.get_lease_by_uuid(lease.public_uuid, organization_id=org).monthly_rent == 930
    stop = dict(termination_date=date(2026, 12, 14))
    with pytest.raises(LeaseConflictError):
        service.terminate_lease(actor, lease.public_uuid, **stop)
    finish = service.terminate_lease(actor, lease.public_uuid, **stop, dry_run=True)
    assert sorted(d.amount for d in finish.corrections) == [204, 306]
    service.terminate_lease(actor, lease.public_uuid, **stop, confirmed_preview=finish)
    assert rent.get_rent_charge_by_uuid(charge.public_uuid, organization_id=org) == charge
    adjustments = rent.list_settlements_by_charge_ids([charge.id], organization_id=org)
    assert len(adjustments) == 4
    assert all(a.target_uuid == charge.public_uuid and a.settlement_type == "correction" for a in adjustments)
    assert sorted(rent.list_open_payer_balances([charge.id], organization_id=org).values()) == [128, 192]


def test_change_preview_is_read_only_and_refuses_issued_payer_edits(contract, issued, db_session):
    service, actor, _, rent, buildings = contract
    lease, charge = issued
    org = lease.organization_id
    first = buildings.list_lease_payers(lease.id, organization_id=org)[0]
    with pytest.raises(LeaseConflictError):
        service.delete_lease_payer(actor, lease.public_uuid, first.public_uuid)
    with pytest.raises(LeaseConflictError):
        service.update_lease_payer(actor, lease.public_uuid, first.public_uuid, split_value=70)
    before = rent.list_rent_terms(org, lease_id=lease.id)
    preview = service.terminate_lease(actor, lease.public_uuid, termination_date=date(2026, 12, 14), dry_run=True)
    assert preview.charge_uuids == (charge.public_uuid,)
    assert sum(d.amount for d in preview.corrections) == 340
    assert not db_session.new and not db_session.dirty and not db_session.deleted
    assert rent.list_rent_terms(org, lease_id=lease.id) == before
    assert service.get_lease(actor, lease.public_uuid).lease.is_active
    assert not rent.list_settlements_by_charge_ids([charge.id], organization_id=org)


@pytest.mark.parametrize("invalid", [
    {"due_day": 32}, {"proration_strategy": "unknown"}, {"currency": "XYZ"},
    {"coverage_from": date(2026, 11, 30)}, {"billing_cycle": "weekly"},
    {"payers": [{"full_name": "A", "valid_from": date(2026, 11, 30)}]},
])
def test_invalid_contract_is_rejected_before_insert(contract, invalid):
    service, actor, apt, _, _ = contract
    with pytest.raises(LeaseValidationError):
        service.create_lease(actor, apartment_uuid=apt, start_date=date(2026, 12, 1), **invalid)
    assert not service.list_leases(actor, apartment_uuid=apt)


def test_payer_change_preserves_historical_billing(contract):
    service, actor, apt, rent, buildings = contract
    start = date(2026, 12, 1)
    view = service.create_lease(
        actor, apartment_uuid=apt, start_date=start, coverage_from=start, monthly_rent=620,
        payers=[{"full_name": "A"}],
    )
    payer = view.payers[0].payer
    service.update_lease_payer(
        actor, view.lease.public_uuid, payer.public_uuid, full_name="B", effective_from=date(2026, 12, 11),
    )
    preview = RentBillingService(rent, buildings).generate_missing(
        view.lease.organization_id, view.lease.public_uuid, now=FIXED_NOW, dry_run=True,
        config=CountryRegistry.resolve("GR", contract_category="residential", reference_date=start),
    )
    assert [(row.payer.payer_name, row.amount_responsible)
            for row in preview.drafts[0].allocations.payers] == [("A", 200), ("B", 420)]


def test_revision_is_scoped_and_cannot_move_or_overlap_a_term(contract, second_org):
    service, actor, apt, rent, _ = contract
    lease = service.create_lease(
        actor, apartment_uuid=apt, start_date=date(2026, 12, 1), monthly_rent=500,
    ).lease
    service.update_lease(actor, lease.public_uuid, effective_from=date(2026, 12, 14), monthly_rent=600)
    org = lease.organization_id
    first, second = rent.list_rent_terms(org, lease_id=lease.id)
    for invalid in (
        replace(first, organization_id=second_org.id),
        replace(first, lease_id=lease.id + 1),
        replace(first, public_uuid=second.public_uuid),
        replace(first, valid_from=date(2026, 12, 2)),
        replace(first, valid_to=first.valid_from),
        replace(first, valid_to=date(2026, 12, 15)),
    ):
        with pytest.raises(ValueError):
            rent.revise_rent_term(invalid)
    assert rent.list_rent_terms(org, lease_id=lease.id) == [first, second]


def test_creation_rolls_back_first_term_and_payers_on_audit_failure(contract, default_org, monkeypatch):
    service, actor, apt, rent, _ = contract

    def fail_audit(**kwargs):
        raise RuntimeError("audit failed")

    monkeypatch.setattr(service, "_audit", fail_audit)
    with pytest.raises(RuntimeError, match="audit failed"):
        service.create_lease(
            actor, apartment_uuid=apt, start_date=date(2026, 12, 14), monthly_rent=600,
            payers=[{"full_name": "A"}],
        )
    assert not service.list_leases(actor, apartment_uuid=apt)
    assert not rent.list_rent_terms(default_org.id)


def test_failed_termination_rolls_back_payers_term_and_corrections(contract, issued, monkeypatch):
    service, actor, _, rent, buildings = contract
    lease, charge = issued
    org = lease.organization_id
    before = rent.list_rent_terms(org, lease_id=lease.id)
    payers = buildings.list_lease_payers(lease.id, organization_id=org)
    stop = date(2026, 12, 14)
    preview = service.terminate_lease(actor, lease.public_uuid, termination_date=stop, dry_run=True)

    def fail_audit(**kwargs):
        assert rent.list_settlements_by_charge_ids([charge.id], organization_id=org)
        raise RuntimeError("audit failed")

    monkeypatch.setattr(service, "_audit", fail_audit)
    with pytest.raises(RuntimeError, match="audit failed"):
        service.terminate_lease(actor, lease.public_uuid, termination_date=stop, confirmed_preview=preview)
    assert buildings.get_lease_by_uuid(lease.public_uuid, organization_id=org) == lease
    assert buildings.list_lease_payers(lease.id, organization_id=org) == payers
    assert rent.list_rent_terms(org, lease_id=lease.id) == before
    assert not rent.list_settlements_by_charge_ids([charge.id], organization_id=org)


def test_oil_purchase_creates_allocations_expense_bills_and_payer_splits(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Oil purchase snapshots oil_purchase_allocations, creates ExpenseBill(origin_type='oil_purchase') & roommate splits."""
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    oil_svc = OilService(
        building_repo=building_repo, iam_repo=iam_repo, ledger_repo=ledger_repo, now_fn=lambda: FIXED_NOW
    )
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="oilalloc@oil.gr", role="org_admin")
    bld, apt1, apt2 = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=True)
    assert bld.id is not None and apt1.id is not None and apt2.id is not None

    # Heating profile: apt1=600, apt2=400, closed_unit_owner_pct=30 -> apt1 open gets 88%, apt2 closed gets 12%
    heating_prof = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            name="Θέρμανση",
            code="heating",
            allocation_method="per_mill",
            closed_unit_owner_pct=Decimal("30.0000"),
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("600")),
                AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("400")),
            ),
        )
    )
    # apt1 has an active lease with 2 roommates (60% / 40%)
    building_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
        valid_from=date(2026, 1, 1),
    ))
    lease1 = building_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            tenant_name="Συγκάτοικος Α",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("600.00"),
        )
    )
    assert lease1.id is not None
    p_a = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease1.id,
            payer_name="Συγκάτοικος Α",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("60"),
        )
    )
    p_b = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease1.id,
            payer_name="Συγκάτοικος Β",
            payer_role="roommate",
            charge_category="oil",
            split_type="percentage",
            split_value=Decimal("40"),
        )
    )
    # apt2 is closed and has an operational unit owner
    owner2 = building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt2.id,
            owner_name="Ιδιοκτήτης Β1",
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )

    view = oil_svc.create_oil_purchase(
        admin,
        bld.public_uuid,
        purchase_date=date(2026, 12, 5),
        liters=Decimal("1000"),
        price_per_liter=Decimal("1.00"),
    )
    assert len(view.allocations) == 2
    by_apt = {a.apartment_id: a for a in view.allocations}
    assert by_apt[apt1.id].allocation_profile_id == heating_prof.id
    assert by_apt[apt1.id].lease_id == lease1.id
    assert by_apt[apt1.id].payer_responsibility == "tenant"
    assert by_apt[apt1.id].is_closed_unit is False
    assert by_apt[apt1.id].allocated_amount == Decimal("880.00")
    assert by_apt[apt1.id].allocated_liters == Decimal("880.00")
    assert by_apt[apt1.id].expense_bill_id is not None

    assert by_apt[apt2.id].lease_id is None
    assert by_apt[apt2.id].payer_responsibility == "owner"
    assert by_apt[apt2.id].is_closed_unit is True
    assert by_apt[apt2.id].allocated_amount == Decimal("120.00")
    assert by_apt[apt2.id].allocated_liters == Decimal("120.00")
    assert by_apt[apt2.id].expense_bill_id is not None

    # Verify single unified ExpenseBill & per-apartment/per-obligor ExpenseAllocations
    assert view.purchase.expense_bill_id is not None
    assert by_apt[apt1.id].expense_bill_id == view.purchase.expense_bill_id
    assert by_apt[apt2.id].expense_bill_id == view.purchase.expense_bill_id

    all_oil_bills = ledger_repo.list_expense_bills(bld.id, organization_id=default_org.id)
    assert len(all_oil_bills) == 1
    bill = all_oil_bills[0]
    assert bill.id == view.purchase.expense_bill_id
    assert bill.origin_type == "oil_purchase"
    assert bill.collection_mode == "standalone"
    assert bill.status == "issued"
    assert bill.issued_at is not None
    assert bill.silo == "building"
    assert bill.beneficiary_type == "building"
    assert bill.apartment_id is None
    assert bill.lease_id is None
    assert bill.allocation_profile_id == heating_prof.id
    assert bill.payer_responsibility == "tenant"
    assert bill.amount_base == Decimal("1000.00")

    eas = ledger_repo.list_expense_allocations(organization_id=default_org.id, expense_bill_id=bill.id)
    assert len(eas) == 3
    assert all(e.collection_mode == "standalone" and e.building_id == bld.id for e in eas)
    ea1_by_payer = {e.lease_payer_id: e for e in eas if e.apartment_id == apt1.id}
    assert ea1_by_payer[p_a.id].lease_id == lease1.id
    assert ea1_by_payer[p_a.id].amount_due == Decimal("528.00")
    assert ea1_by_payer[p_b.id].lease_id == lease1.id
    assert ea1_by_payer[p_b.id].amount_due == Decimal("352.00")

    ea2 = [e for e in eas if e.apartment_id == apt2.id]
    assert len(ea2) == 1
    assert ea2[0].lease_id is None
    assert ea2[0].payer_responsibility == "owner"
    assert ea2[0].unit_owner_id == owner2.id
    assert ea2[0].amount_due == Decimal("120.00")

    # BuildingPresenter exposes expense_bill_uuid on BuildingOilPurchaseItem when ledger_repo is provided
    from app.presenters.building_presenter import BuildingPresenter

    presenter = BuildingPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        policy_engine=SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo),
        ledger_repo=ledger_repo,
    )
    vm = presenter.present(admin, building_uuid=bld.public_uuid, year=2026, month=12)
    assert vm.oil is not None
    p_item = next(p for p in vm.oil.purchases if p.public_uuid == view.purchase.public_uuid)
    assert p_item.expense_bill_uuid == bill.public_uuid

    # project_oil_closeout reads only lease1 tenant allocations from the shared multi-unit bill
    from app.services._rent_oil_closeout import project_oil_closeout

    open_oil, _ = project_oil_closeout(building_repo, ledger_repo, lease1)
    assert len(open_oil) == 2
    assert {item.lease_payer_uuid: item.outstanding_amount for item in open_oil} == {
        p_a.public_uuid: Decimal("528.00"),
        p_b.public_uuid: Decimal("352.00"),
    }
    assert all(item.expense_bill_uuid == bill.public_uuid for item in open_oil)

    # Custom weights override creates 1 single bill; zero-weight apt has expense_bill_id=None
    view_custom = oil_svc.create_oil_purchase(
        admin,
        bld.public_uuid,
        purchase_date=date(2026, 12, 10),
        liters=Decimal("100"),
        total_cost=Decimal("100.00"),
        custom_weights={apt1.public_uuid: Decimal("100"), apt2.public_uuid: Decimal("0")},
    )
    custom_by_apt = {a.apartment_id: a for a in view_custom.allocations}
    assert view_custom.purchase.expense_bill_id is not None
    assert custom_by_apt[apt1.id].allocated_amount == Decimal("100.00")
    assert custom_by_apt[apt1.id].expense_bill_id == view_custom.purchase.expense_bill_id
    assert custom_by_apt[apt2.id].allocated_amount == Decimal("0.00")
    assert custom_by_apt[apt2.id].expense_bill_id is None
    assert len(ledger_repo.list_expense_bills(bld.id, organization_id=default_org.id)) == 2


def test_oil_purchase_update_and_delete_payment_guards(
    db_session: Session, default_org: IamOrganization
) -> None:
    """OilService blocks deletion/amount reduction when verified payments exist on linked expense_allocations."""
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    oil_svc = OilService(
        building_repo=building_repo, iam_repo=iam_repo, ledger_repo=ledger_repo, now_fn=lambda: FIXED_NOW
    )
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="oilguard@oil.gr", role="org_admin")
    bld, apt1, _ = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=True)
    assert bld.id is not None and apt1.id is not None

    lease1 = building_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            tenant_name="Ένοικος",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("500.00"),
        )
    )
    assert lease1.id is not None
    payer = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease1.id,
            payer_name="Ένοικος",
            payer_role="primary_tenant",
        )
    )

    view = oil_svc.create_oil_purchase(
        admin,
        bld.public_uuid,
        purchase_date=date(2026, 12, 5),
        liters=Decimal("200"),
        price_per_liter=Decimal("1.00"),
    )
    alloc1 = next(a for a in view.allocations if a.apartment_id == apt1.id)
    assert alloc1.expense_bill_id is not None
    assert alloc1.expense_bill_id == view.purchase.expense_bill_id
    exp_allocs = ledger_repo.list_expense_allocations(
        organization_id=default_org.id, expense_bill_id=alloc1.expense_bill_id
    )
    ea = next(e for e in exp_allocs if e.apartment_id == apt1.id)
    assert ea.id is not None

    # Record a verified payment against the expense_allocation
    pmt = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=payer.id,
            payment_date=date(2026, 12, 6),
            amount_base=Decimal("50.00"),
            verification_status="verified",
        )
    )
    assert pmt.id is not None
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=default_org.id,
            payment_id=pmt.id,
            target_type="specific_bill",
            expense_bill_id=alloc1.expense_bill_id,
            expense_allocation_id=ea.id,
            lease_payer_id=payer.id,
            allocated_amount=Decimal("50.00"),
        )
    )
    ledger_repo.update_expense_allocation_settlement(
        ea.public_uuid, amount_paid=Decimal("50.00"), status="partially_paid", organization_id=default_org.id
    )

    # Reducing total_cost is blocked with OilConflictError (409)
    with pytest.raises(OilConflictError) as exc_red:
        oil_svc.update_oil_purchase(admin, bld.public_uuid, view.purchase.public_uuid, total_cost=Decimal("150.00"))
    assert exc_red.value.http_status == 409

    # Deleting is blocked with OilConflictError (409)
    with pytest.raises(OilConflictError) as exc_del:
        oil_svc.delete_oil_purchase(admin, bld.public_uuid, view.purchase.public_uuid)
    assert exc_del.value.http_status == 409

    # Increasing total_cost succeeds and preserves paid amount on expense_allocation
    increased = oil_svc.update_oil_purchase(
        admin, bld.public_uuid, view.purchase.public_uuid, liters=Decimal("300"), price_per_liter=Decimal("1.00")
    )
    assert increased.purchase.total_cost == Decimal("300.00")
    updated_ea = ledger_repo.get_expense_allocation_by_uuid(ea.public_uuid, organization_id=default_org.id)
    assert updated_ea is not None
    assert updated_ea.amount_due == Decimal("150.00")
    assert updated_ea.amount_paid == Decimal("50.00")
    assert updated_ea.status == "partially_paid"

    # Unpaid purchase can be reduced and deleted cleanly
    unpaid_view = oil_svc.create_oil_purchase(
        admin,
        bld.public_uuid,
        purchase_date=date(2026, 12, 8),
        liters=Decimal("100"),
        price_per_liter=Decimal("1.00"),
    )
    unpaid_bill_ids = {a.expense_bill_id for a in unpaid_view.allocations if a.expense_bill_id is not None}
    assert unpaid_bill_ids == {unpaid_view.purchase.expense_bill_id}
    reduced = oil_svc.update_oil_purchase(
        admin, bld.public_uuid, unpaid_view.purchase.public_uuid, liters=Decimal("80")
    )
    assert reduced.purchase.total_cost == Decimal("80.00")
    oil_svc.delete_oil_purchase(admin, bld.public_uuid, unpaid_view.purchase.public_uuid)
    for bid in unpaid_bill_ids:
        assert ledger_repo.get_expense_bill_by_id(bid, organization_id=default_org.id) is None


def test_oil_settlement_move_in_preview_confirm_idempotency_and_silo(
    db_session: Session, default_org: IamOrganization
) -> None:
    """OilSettlementService previews/commits Move-In with fingerprint, idempotency, roommate splits, and BUILDING_SILO."""
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    oil_svc = OilService(
        building_repo=building_repo, iam_repo=iam_repo, ledger_repo=ledger_repo, now_fn=lambda: FIXED_NOW
    )
    settlement_svc = OilSettlementService(
        building_repo=building_repo, ledger_repo=ledger_repo, iam_repo=iam_repo, now_fn=lambda: FIXED_NOW
    )
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="mvin@oil.gr", role="org_admin")
    bld, apt1, apt2 = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=True)
    assert bld.id is not None and apt1.id is not None and apt2.id is not None

    _, bld_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="mvin_ba@oil.gr", role="building_admin",
        scope_type="building", scope_id=bld.id,
    )
    _, owner = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="mvin_own@oil.gr", role="unit_owner",
        scope_type="unit", scope_id=apt1.id,
    )

    profile = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            name="Θέρμανση",
            code="heating",
            allocation_method="per_mill",
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("400")),
                AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("600")),
            ),
        )
    )
    oil_svc.create_oil_purchase(
        admin, bld.public_uuid, purchase_date=date(2026, 11, 1), liters=Decimal("1000"), price_per_liter=Decimal("1.50")
    )

    lease = building_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            tenant_name="Γιώργος & Άννα",
            start_date=date(2026, 12, 1),
            monthly_rent=Decimal("600.00"),
        )
    )
    assert lease.id is not None
    p1 = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease.id,
            payer_name="Γιώργος",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("60"),
            grace_days=0,
        )
    )
    p2 = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease.id,
            payer_name="Άννα",
            payer_role="roommate",
            charge_category="oil",
            split_type="percentage",
            split_value=Decimal("40"),
            grace_days=5,
        )
    )
    building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease.id,
            payer_name="Επίδομα",
            payer_role="third_party",
            charge_category="rent",
            split_type="fixed_amount",
            split_value=Decimal("150"),
        )
    )

    with pytest.raises(OilValidationError, match="Move-In requires"):
        settlement_svc.preview_move_in(
            bld_admin, bld.public_uuid, lease_uuid=lease.public_uuid,
            settlement_date=date(2026, 12, 1), level_cm=Decimal("25"),
        )

    # 1. Read-only preview: 25 cm * 20 L/cm = 500 L @ 1.50 = 750.00 -> 40% share = 300.00 (180 + 120)
    preview = settlement_svc.preview_move_in(
        bld_admin,
        bld.public_uuid,
        lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 1),
        level_cm=Decimal("25"),
        due_date=date(2026, 12, 10),
        allocation_profile_uuid=profile.public_uuid,
    )
    assert preview.settlement_type == "move_in"
    assert preview.direction == "charge"
    assert preview.remaining_liters == Decimal("500.00")
    assert preview.tank_total_value == Decimal("750.00")
    assert preview.effective_share_pct == Decimal("40.0000")
    assert preview.gross_amount == Decimal("300.00")
    assert preview.offset_amount == Decimal("0.00")
    assert preview.net_amount == Decimal("300.00")
    assert [(p.lease_payer_uuid, p.gross_amount, p.due_date) for p in preview.payers] == [
        (p1.public_uuid, Decimal("180.00"), date(2026, 12, 10)),
        (p2.public_uuid, Decimal("120.00"), date(2026, 12, 15)),
    ]
    assert preview.reserve_movements == ()
    assert not building_repo.list_oil_tank_settlements(organization_id=default_org.id, lease_id=lease.id)

    # 2. Silo guard: unit_owner cannot confirm Move-In
    with pytest.raises(SiloAccessDeniedError):
        settlement_svc.confirm_move_in(
            owner,
            bld.public_uuid,
            lease_uuid=lease.public_uuid,
            settlement_date=date(2026, 12, 1),
            preview_fingerprint=preview.fingerprint,
            level_cm=Decimal("25"),
            due_date=date(2026, 12, 10),
            allocation_profile_uuid=profile.public_uuid,
        )

    # 3. Stale fingerprint rejected (409)
    with pytest.raises(OilConflictError):
        settlement_svc.confirm_move_in(
            bld_admin,
            bld.public_uuid,
            lease_uuid=lease.public_uuid,
            settlement_date=date(2026, 12, 1),
            preview_fingerprint="stale-fingerprint",
            level_cm=Decimal("25"),
            due_date=date(2026, 12, 10),
            allocation_profile_uuid=profile.public_uuid,
        )

    # 4. Confirmed commit creates balance + settlement + ExpenseBill(oil_move_in) + ExpenseAllocations (no reserve entries)
    view = settlement_svc.confirm_move_in(
        bld_admin,
        bld.public_uuid,
        lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 1),
        preview_fingerprint=preview.fingerprint,
        level_cm=Decimal("25"),
        due_date=date(2026, 12, 10),
        allocation_profile_uuid=profile.public_uuid,
        idempotency_key="mvin-key-1",
    )
    assert view.settlement.settlement_type == "move_in"
    assert view.settlement.gross_amount == Decimal("300.00")
    assert view.balance_uuid is not None
    assert view.expense_bill_uuid is not None
    assert view.reserve_entries == ()
    assert len(view.payers) == 2

    bill = ledger_repo.get_expense_bill_by_uuid(view.expense_bill_uuid, organization_id=default_org.id)
    assert bill is not None
    assert bill.origin_type == "oil_move_in"
    assert bill.entry_direction == "charge"
    assert bill.lease_id == lease.id
    assert bill.amount_base == Decimal("300.00")

    eas = ledger_repo.list_expense_allocations(organization_id=default_org.id, expense_bill_id=bill.id)
    assert {ea.lease_payer_id: ea.amount_due for ea in eas} == {
        p1.id: Decimal("180.00"),
        p2.id: Decimal("120.00"),
    }

    # 5. Idempotent replay returns exact same view; mismatched payload with same key raises 409
    replay = settlement_svc.confirm_move_in(
        bld_admin,
        bld.public_uuid,
        lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 1),
        preview_fingerprint=preview.fingerprint,
        level_cm=Decimal("25"),
        due_date=date(2026, 12, 10),
        allocation_profile_uuid=profile.public_uuid,
        idempotency_key="mvin-key-1",
    )
    assert replay.settlement.public_uuid == view.settlement.public_uuid

    with pytest.raises(OilConflictError):
        settlement_svc.confirm_move_in(
            bld_admin,
            bld.public_uuid,
            lease_uuid=lease.public_uuid,
            settlement_date=date(2026, 12, 1),
            preview_fingerprint=preview.fingerprint,
            level_cm=Decimal("30"),
            due_date=date(2026, 12, 10),
            allocation_profile_uuid=profile.public_uuid,
            idempotency_key="mvin-key-1",
        )

    # 6. Auto-sync Move-In edit increases gross -> updates balance, settlement & ExpenseBill/Allocations
    edited_mvin = settlement_svc.update_settlement(
        bld_admin,
        bld.public_uuid,
        view.settlement.public_uuid,
        level_cm=Decimal("30"),
    )
    assert edited_mvin.settlement.gross_amount == Decimal("360.00")
    upd_bill = ledger_repo.get_expense_bill_by_uuid(edited_mvin.expense_bill_uuid, organization_id=default_org.id)
    assert upd_bill is not None and upd_bill.amount_base == Decimal("360.00")

    # Mark partial payment on p1 allocation -> reducing Move-In gross below paid blocks with 409
    upd_eas = {
        ea.lease_payer_id: ea
        for ea in ledger_repo.list_expense_allocations(organization_id=default_org.id, expense_bill_id=upd_bill.id)
    }
    ledger_repo.update_expense_allocation_settlement(
        upd_eas[p1.id].public_uuid, amount_paid=Decimal("100.00"), status="partially_paid", organization_id=default_org.id
    )
    with pytest.raises(OilConflictError):
        settlement_svc.update_settlement(
            bld_admin,
            bld.public_uuid,
            view.settlement.public_uuid,
            level_cm=Decimal("20"),
        )


def test_oil_settlement_move_out_layers_isolated_offsets_reserve_sync_and_manual_override(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Move-Out uses N->N-1 layers, isolates BUILDING_SILO offsets per payer, syncs 3 entities on edit, and supports manual_override."""
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    oil_svc = OilService(
        building_repo=building_repo, iam_repo=iam_repo, ledger_repo=ledger_repo, now_fn=lambda: FIXED_NOW
    )
    settlement_svc = OilSettlementService(
        building_repo=building_repo, ledger_repo=ledger_repo, iam_repo=iam_repo, now_fn=lambda: FIXED_NOW
    )
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="mvout@oil.gr", role="org_admin")
    bld, apt1, apt2 = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=True)
    assert bld.id is not None and apt1.id is not None and apt2.id is not None
    bld = building_repo.update_building(replace(bld, initial_reserve_fund=Decimal("500.00")), organization_id=default_org.id)
    assert bld is not None

    building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            name="Θέρμανση",
            code="heating",
            allocation_method="per_mill",
            closed_unit_owner_pct=Decimal("30.0000"),
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("400")),
                AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("600")),
            ),
        )
    )

    # Pre-lease purchase (apt1 closed -> owner 15%): 500 L @ 1.00
    oil_svc.create_oil_purchase(
        admin, bld.public_uuid, purchase_date=date(2026, 10, 1), liters=Decimal("500"), price_per_liter=Decimal("1.00")
    )

    building_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
        valid_from=date(2026, 11, 1),
    ))
    lease = building_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            tenant_name="Μάρκος & Ελένη",
            start_date=date(2026, 11, 1),
            monthly_rent=Decimal("600.00"),
        )
    )
    assert lease.id is not None
    p_markos = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease.id,
            payer_name="Μάρκος",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("60"),
        )
    )
    p_eleni = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease.id,
            payer_name="Ελένη",
            payer_role="roommate",
            charge_category="oil",
            split_type="percentage",
            split_value=Decimal("40"),
        )
    )
    assert p_markos.id is not None and p_eleni.id is not None

    # Move-In at 40% share, 200 L @ 1.00 = 80.00 (48.00 + 32.00) -> pay only Eleni's 32.00, leave Markos's 48.00 unpaid!
    mvin_prev = settlement_svc.preview_move_in(
        admin, bld.public_uuid, lease_uuid=lease.public_uuid, settlement_date=date(2026, 11, 1),
        remaining_liters=Decimal("200"), share_pct=Decimal("40"),
    )
    mvin_view = settlement_svc.confirm_move_in(
        admin, bld.public_uuid, lease_uuid=lease.public_uuid, settlement_date=date(2026, 11, 1),
        preview_fingerprint=mvin_prev.fingerprint, remaining_liters=Decimal("200"), share_pct=Decimal("40"),
    )
    mvin_bill = ledger_repo.get_expense_bill_by_uuid(mvin_view.expense_bill_uuid, organization_id=default_org.id)
    assert mvin_bill is not None and mvin_bill.id is not None
    mvin_eas = {
        ea.lease_payer_id: ea
        for ea in ledger_repo.list_expense_allocations(organization_id=default_org.id, expense_bill_id=mvin_bill.id)
    }
    ledger_repo.update_expense_allocation_settlement(
        mvin_eas[p_eleni.id].public_uuid, amount_paid=Decimal("32.00"), status="paid", organization_id=default_org.id
    )

    # Mark apt2 occupied for the purchase using explicit 60/40 weights.
    building_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt2.id,
        valid_from=date(2026, 11, 1),
    ))
    building_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt2.id, tenant_name="Ένοικος Β",
            start_date=date(2026, 11, 1), monthly_rent=Decimal("500.00"),
        )
    )
    # Now apt1 has 40% and apt2 has 60% in heating profile; create purchase 2: 500 L @ 1.20 = 600.00 -> apt1 share 40% = 240.00 (144 + 96)
    p2_view = oil_svc.create_oil_purchase(
        admin,
        bld.public_uuid,
        purchase_date=date(2026, 11, 15),
        liters=Decimal("400"),
        price_per_liter=Decimal("1.25"),
        custom_weights={apt1.public_uuid: Decimal("60"), apt2.public_uuid: Decimal("40")},
    )
    p2_apt1_alloc = next(a for a in p2_view.allocations if a.apartment_id == apt1.id)
    assert p2_apt1_alloc.share_pct == Decimal("60.0000")
    assert p2_apt1_alloc.expense_bill_id is not None
    # Leave p2_apt1 unpaid (180.00 for Markos, 120.00 for Eleni) -> Move-Out valuation MUST still honor 60%!
    # Also add a common charge assessment of 50.00 for Markos
    stmt = ledger_repo.get_or_create_statement(bld.id, 2026, 11, organization_id=default_org.id)
    assert stmt.id is not None
    ledger_repo.update_statement_status(stmt.public_uuid, "issued", organization_id=default_org.id)
    assess_markos = ledger_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id,
            statement_id=stmt.id,
            apartment_id=apt1.id,
            lease_id=lease.id,
            lease_payer_id=p_markos.id,
            payer_responsibility="tenant",
            currency="EUR",
            amount_due=Decimal("50.00"),
            due_date=date(2026, 11, 10),
        )
    )

    # Mark Eleni's purchase 2 share paid so Eleni has 0 debt (to verify Markos's excess debt doesn't touch Eleni)
    p2_eas = {
        ea.lease_payer_id: ea
        for ea in ledger_repo.list_expense_allocations(
            organization_id=default_org.id, expense_bill_id=p2_apt1_alloc.expense_bill_id
        )
        if ea.apartment_id == apt1.id
    }
    ledger_repo.update_expense_allocation_settlement(
        p2_eas[p_eleni.id].public_uuid, amount_paid=Decimal("120.00"), status="paid", organization_id=default_org.id
    )

    # Move-Out on 2026-12-10 with 700 L remaining (35 cm * 20):
    # Layer N (Purchase 2): 400 L @ 1.25 = 500.00 @ 60% = 300.00
    # Layer N-1 (Purchase 1, pre-lease): 300 L @ 1.00 = 300.00 @ 40% (Move-In fallback!) = 120.00
    # Total gross = 420.00 -> Markos (60%) = 252.00, Eleni (40%) = 168.00
    # Markos open debts: oil Move-In (48.00) + oil purchase (180.00) + common charge (50.00) = 278.00 > 252.00
    # -> Markos offsets 48.00 + 180.00 + 24.00 (of 50.00) = 252.00, net = 0.00; assessment remaining = 26.00
    # -> Eleni has 0 debt -> keeps full 168.00!
    mvout_prev = settlement_svc.preview_move_out(
        admin,
        bld.public_uuid,
        lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 10),
        level_cm=Decimal("35"),
    )
    assert mvout_prev.gross_amount == Decimal("420.00")
    assert mvout_prev.offset_amount == Decimal("252.00")
    assert mvout_prev.net_amount == Decimal("168.00")
    assert len(mvout_prev.layers) == 2
    assert mvout_prev.layers[0].share_source == "oil_purchase_allocation"
    assert mvout_prev.layers[1].share_source == "move_in_fallback"

    mvout_view = settlement_svc.confirm_move_out(
        admin,
        bld.public_uuid,
        lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 10),
        preview_fingerprint=mvout_prev.fingerprint,
        level_cm=Decimal("35"),
    )
    assert mvout_view.settlement.gross_amount == Decimal("420.00")
    assert mvout_view.settlement.offset_amount == Decimal("252.00")
    assert mvout_view.settlement.net_amount == Decimal("168.00")
    assert mvout_view.expense_bill_uuid is not None

    refund_bill = ledger_repo.get_expense_bill_by_uuid(mvout_view.expense_bill_uuid, organization_id=default_org.id)
    assert refund_bill is not None and refund_bill.id is not None
    assert refund_bill.origin_type == "oil_move_out"
    assert refund_bill.entry_direction == "refund"
    refund_eas = {
        ea.lease_payer_id: ea
        for ea in ledger_repo.list_expense_allocations(organization_id=default_org.id, expense_bill_id=refund_bill.id)
    }
    assert refund_eas[p_markos.id].amount_due == Decimal("252.00")
    assert refund_eas[p_markos.id].amount_paid == Decimal("252.00")
    assert refund_eas[p_markos.id].status == "paid"
    assert refund_eas[p_eleni.id].amount_due == Decimal("168.00")
    assert refund_eas[p_eleni.id].amount_paid == Decimal("0.00")
    assert refund_eas[p_eleni.id].status == "unpaid"

    # Verify BUILDING_SILO targets were updated
    updated_assess = ledger_repo.get_assessment_by_uuid(assess_markos.public_uuid, organization_id=default_org.id)
    assert updated_assess is not None
    assert updated_assess.amount_paid == Decimal("24.00")
    assert updated_assess.status == "partially_paid"
    updated_stmt = ledger_repo.get_statement_by_uuid(stmt.public_uuid, organization_id=default_org.id)
    assert updated_stmt is not None and updated_stmt.status == "partially_paid"

    # Verify Reserve Fund balance: 500 - (252 + 168) + 252 = 332.00
    summary = settlement_svc.get_reserve_fund_summary(admin, bld.public_uuid)
    assert summary.balance.closing_balance == Decimal("332.00")
    assert len(summary.entries) == 3  # 2 withdrawals + 1 offset_recovery

    # Auto-sync Edit (manual_override=False): change level_cm to 20 cm (400 L from Purchase 2 @ 1.25 * 60% = 300.00)
    # Markos (180.00) vs Eleni (120.00); Markos offsets 48 + 132 = 180.00 (assessment goes back to 0.00 paid / issued!)
    edited = settlement_svc.update_settlement(
        admin,
        bld.public_uuid,
        mvout_view.settlement.public_uuid,
        level_cm=Decimal("20"),
    )
    assert edited.settlement.manual_override is False
    assert edited.desync_warning is None
    assert edited.settlement.gross_amount == Decimal("300.00")
    assert edited.settlement.offset_amount == Decimal("180.00")
    assert edited.settlement.net_amount == Decimal("120.00")

    reverted_assess = ledger_repo.get_assessment_by_uuid(assess_markos.public_uuid, organization_id=default_org.id)
    assert reverted_assess is not None and reverted_assess.amount_paid == Decimal("0.00")
    assert reverted_assess.status == "unpaid"
    reverted_stmt = ledger_repo.get_statement_by_uuid(stmt.public_uuid, organization_id=default_org.id)
    assert reverted_stmt is not None and reverted_stmt.status == "issued"

    # Reserve fund synced automatically: 500 - 300 + 180 = 380.00
    summary_after_edit = settlement_svc.get_reserve_fund_summary(admin, bld.public_uuid)
    assert summary_after_edit.balance.closing_balance == Decimal("380.00")
    synced_bill = ledger_repo.get_expense_bill_by_uuid(edited.expense_bill_uuid, organization_id=default_org.id)
    assert synced_bill is not None and synced_bill.amount_base == Decimal("300.00")

    # Manual Override Edit (manual_override=True): breaks sync and marks both settlement + bill
    overridden = settlement_svc.update_settlement(
        admin,
        bld.public_uuid,
        edited.settlement.public_uuid,
        gross_amount=Decimal("400.00"),
        manual_override=True,
        notes="Special agreement",
    )
    assert overridden.settlement.manual_override is True
    assert overridden.desync_warning == "manual_override_desynced"
    assert overridden.settlement.gross_amount == Decimal("400.00")
    assert overridden.settlement.net_amount == Decimal("220.00")  # 400 - 180
    marked_bill = ledger_repo.get_expense_bill_by_uuid(overridden.expense_bill_uuid, organization_id=default_org.id)
    assert marked_bill is not None
    assert marked_bill.manual_override is True
    assert marked_bill.amount_base == Decimal("300.00")  # Intentionally desynced!
    assert settlement_svc.get_reserve_fund_summary(admin, bld.public_uuid).balance.closing_balance == Decimal("380.00")


def test_reserve_fund_manual_crud_and_settlement_coupling_guards(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Manual ReserveFundEntry CRUD works even without oil tank; coupled entries require force_manual_override."""
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    settlement_svc = OilSettlementService(
        building_repo=building_repo, ledger_repo=ledger_repo, iam_repo=iam_repo, now_fn=lambda: FIXED_NOW
    )
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="res@oil.gr", role="org_admin")
    # Building WITHOUT oil tank still supports reserve fund CRUD
    bld_no_oil, apt_no_oil, _ = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=False)
    assert bld_no_oil.id is not None

    e1 = settlement_svc.create_reserve_fund_entry(
        admin,
        bld_no_oil.public_uuid,
        entry_date=date(2026, 12, 1),
        entry_type="replenishment",
        amount=Decimal("250.00"),
        party_type="owner",
        apartment_uuid=apt_no_oil.public_uuid,
        description="Initial owner replenishment",
    )
    assert e1.entry.amount == Decimal("250.00")
    assert e1.entry.source_type == "manual"
    assert settlement_svc.get_reserve_fund_summary(admin, bld_no_oil.public_uuid).balance.closing_balance == Decimal("250.00")

    e1_upd = settlement_svc.update_reserve_fund_entry(
        admin, bld_no_oil.public_uuid, e1.entry.public_uuid, amount=Decimal("300.00")
    )
    assert e1_upd.entry.amount == Decimal("300.00")
    settlement_svc.delete_reserve_fund_entry(admin, bld_no_oil.public_uuid, e1.entry.public_uuid)
    assert settlement_svc.list_reserve_fund_entries(admin, bld_no_oil.public_uuid) == []

    # Coupled entry guard on oil-enabled building
    bld, apt1, _ = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=True)
    assert bld.id is not None and apt1.id is not None
    building_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
        valid_from=date(2026, 11, 1),
    ))
    lease = building_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt1.id, tenant_name="Τάσος",
            start_date=date(2026, 11, 1), monthly_rent=Decimal("500.00"),
        )
    )
    assert lease.id is not None
    building_repo.create_lease_payer(
        LeasePayerRecord(organization_id=default_org.id, lease_id=lease.id, payer_name="Τάσος", payer_role="primary_tenant")
    )
    oil_svc = OilService(building_repo=building_repo, iam_repo=iam_repo, ledger_repo=ledger_repo, now_fn=lambda: FIXED_NOW)
    oil_svc.create_oil_purchase(
        admin, bld.public_uuid, purchase_date=date(2026, 11, 1), liters=Decimal("500"), price_per_liter=Decimal("1.00")
    )
    prev = settlement_svc.preview_move_out(
        admin, bld.public_uuid, lease_uuid=lease.public_uuid, settlement_date=date(2026, 12, 1),
        remaining_liters=Decimal("200"),
    )
    assert prev.layers[0].share_source == "oil_purchase_allocation"
    view = settlement_svc.confirm_move_out(
        admin, bld.public_uuid, lease_uuid=lease.public_uuid, settlement_date=date(2026, 12, 1),
        preview_fingerprint=prev.fingerprint, remaining_liters=Decimal("200"),
    )
    assert len(view.reserve_entries) == 2
    coupled_uuid = view.reserve_entries[0].public_uuid

    with pytest.raises(OilConflictError):
        settlement_svc.delete_reserve_fund_entry(admin, bld.public_uuid, coupled_uuid)

    settlement_svc.update_reserve_fund_entry(
        admin, bld.public_uuid, coupled_uuid, amount=Decimal("90.00"), force_manual_override=True
    )
    reloaded = settlement_svc.get_settlement(admin, bld.public_uuid, view.settlement.public_uuid)
    assert reloaded.settlement.manual_override is True
    assert reloaded.desync_warning == "manual_override_desynced"

    # Voiding reverts & clears coupled entries cleanly
    voided = settlement_svc.update_settlement(
        admin, bld.public_uuid, view.settlement.public_uuid, status="void"
    )
    assert voided.settlement.status == "void"
    assert voided.reserve_entries == ()
    assert voided.expense_bill_uuid is None


def test_oil_purchase_with_advance_settlement_and_no_double_charge(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Linking an oil purchase to an issued advance updates the tank once, preserves reserve, and avoids double-charging."""
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    finance_repo = SQLAlchemyFinanceRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    oil_svc = OilService(
        building_repo=building_repo,
        iam_repo=iam_repo,
        ledger_repo=ledger_repo,
        finance_repo=finance_repo,
        now_fn=lambda: FIXED_NOW,
    )
    adv_svc = AdvanceService(
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        finance_repo=finance_repo,
        iam_repo=iam_repo,
        now_fn=lambda: FIXED_NOW,
    )
    settlement_svc = OilSettlementService(
        building_repo=building_repo, ledger_repo=ledger_repo, iam_repo=iam_repo, now_fn=lambda: FIXED_NOW
    )
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="oiladv@oil.gr", role="building_admin")
    bld, apt_a, apt_b = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=True)
    assert bld.id is not None and apt_a.id is not None and apt_b.id is not None
    apt_c = building_repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Γ1", floor="3", sqm=Decimal("75"))
    )
    assert apt_c.id is not None

    prof = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            name="Θέρμανση 30/40/30",
            code="heating",
            allocation_method="per_mill",
            shares=(
                AllocationProfileShareRecord(apartment_id=apt_a.id, share_value=Decimal("300")),
                AllocationProfileShareRecord(apartment_id=apt_b.id, share_value=Decimal("400")),
                AllocationProfileShareRecord(apartment_id=apt_c.id, share_value=Decimal("300")),
            ),
        )
    )
    for apt, name in ((apt_a, "Ένοικος Α"), (apt_b, "Ένοικος Β"), (apt_c, "Ένοικος Γ")):
        assert apt.id is not None
        building_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id,
            valid_from=date(2026, 1, 1),
        ))
        lease = building_repo.create_lease(
            LeaseRecord(
                organization_id=default_org.id,
                apartment_id=apt.id,
                tenant_name=name,
                start_date=date(2026, 1, 1),
                monthly_rent=Decimal("500.00"),
            )
        )
        assert lease.id is not None
        building_repo.create_lease_payer(
            LeasePayerRecord(
                organization_id=default_org.id,
                lease_id=lease.id,
                payer_name=name,
                payer_role="primary_tenant",
            )
        )

    # Create & issue advance request: 1,000 EUR (A=300, B=400, C=300)
    draft = adv_svc.create_draft(
        admin,
        building_uuid=bld.public_uuid,
        title="Προκαταβολή Πετρελαίου",
        total_requested=Decimal("1000.00"),
        purpose_type="oil_purchase",
        payer_responsibility="tenant",
        allocation_profile_uuid=prof.public_uuid,
    )
    issued = adv_svc.issue(admin, request_uuid=draft.request.public_uuid, issue_date=date(2026, 12, 1))
    commit_by_apt = {c.relationship.apartment_id: c for c in issued.commitments}

    # Collect 800 EUR: A=300, B=200, C=300
    for apt, amt in ((apt_a, Decimal("300.00")), (apt_b, Decimal("200.00")), (apt_c, Decimal("300.00"))):
        adv_svc.record_collection(
            admin,
            request_uuid=issued.request.public_uuid,
            commitment_uuid=commit_by_apt[apt.id].public_uuid,
            amount=amt,
            payment_date=date(2026, 12, 2),
        )

    # Create single oil purchase of 950 EUR linked to advance request
    view = oil_svc.create_oil_purchase(
        admin,
        bld.public_uuid,
        purchase_date=date(2026, 12, 5),
        liters=Decimal("950"),
        price_per_liter=Decimal("1.00"),
        allocation_profile_uuid=prof.public_uuid,
        advance_request_uuid=issued.request.public_uuid,
        due_date=date(2026, 12, 20),
    )

    # 1. Tank updated exactly once (single oil purchase, snapshots have no duplicate ExpenseBills)
    purchases = building_repo.list_oil_purchases(bld.id, organization_id=default_org.id)
    assert len(purchases) == 1
    assert purchases[0].total_cost == Decimal("950.00")
    assert len(view.allocations) == 3
    assert all(a.expense_bill_id is None for a in view.allocations)

    # 2. Reserve fund is untouched
    assert settlement_svc.get_reserve_fund_summary(admin, bld.public_uuid).balance.closing_balance == Decimal("0.00")

    # 3. Advance request settled with oil_purchase_id link; zero oil_purchase bills; single advance_settlement bill for 180 EUR
    settled = adv_svc.get_advance_request(admin, request_uuid=issued.request.public_uuid)
    assert settled.request.status == "settled"
    assert settled.request.oil_purchase_id == view.purchase.id
    all_bills = ledger_repo.list_expense_bills(bld.id, organization_id=default_org.id)
    assert all(b.origin_type != "oil_purchase" for b in all_bills)
    adv_bills = [b for b in all_bills if b.origin_type == "advance_settlement"]
    assert len(adv_bills) == 1
    assert adv_bills[0].collection_mode == "standalone"
    assert adv_bills[0].amount_base == Decimal("180.00")
    eas = ledger_repo.list_expense_allocations(organization_id=default_org.id, expense_bill_id=adv_bills[0].id)
    assert len(eas) == 1
    assert eas[0].apartment_id == apt_b.id
    assert eas[0].amount_due == Decimal("180.00")

    # Credits created for A (15 EUR) and C (15 EUR)
    credits = finance_repo.list_credit_sources(organization_id=default_org.id)
    assert sorted((c.relationship.apartment_id, c.original_amount) for c in credits) == [
        (apt_a.id, Decimal("15.0000")),
        (apt_c.id, Decimal("15.0000")),
    ]

    # 4. Guard against double-link, update, and delete on advance-linked purchase
    with pytest.raises(OilConflictError) as exc_dup:
        oil_svc.create_oil_purchase(
            admin,
            bld.public_uuid,
            purchase_date=date(2026, 12, 6),
            liters=Decimal("100"),
            price_per_liter=Decimal("1.00"),
            advance_request_uuid=issued.request.public_uuid,
        )
    assert exc_dup.value.http_status == 409
    assert len(building_repo.list_oil_purchases(bld.id, organization_id=default_org.id)) == 1

    with pytest.raises(OilConflictError):
        oil_svc.update_oil_purchase(admin, bld.public_uuid, view.purchase.public_uuid, liters=Decimal("1000"))
    with pytest.raises(OilConflictError):
        oil_svc.delete_oil_purchase(admin, bld.public_uuid, view.purchase.public_uuid)


def test_oil_purchase_linked_tank_levels_sync_fifo_and_guards(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Linked purchase_before/purchase_after balances sync atomically with FIFO, validation, and 409 guards."""
    from app.schemas.property import OilPurchaseCreateRequest, OilPurchaseUpdateRequest

    oil_svc, _, building_repo, iam_repo, pwd_svc = _make_services(db_session)
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="levels@oil.gr", role="org_admin")
    bld, _, _ = _seed_building_and_apartments(building_repo, org_id=default_org.id, has_oil_tank=True)
    assert bld.id is not None  # 200*100/1000 = 20 L/cm, height = 150 cm (3000 L)

    # Prior purchase establishes pre-existing inventory price = 1.00 EUR/L (1000 L)
    oil_svc.create_oil_purchase(
        admin,
        bld.public_uuid,
        purchase_date=date(2026, 11, 1),
        liters=Decimal("1000"),
        price_per_liter=Decimal("1.00"),
    )

    # 1. Validation: after < before rejected BEFORE inserting purchase
    with pytest.raises(OilValidationError):
        oil_svc.create_oil_purchase(
            admin,
            bld.public_uuid,
            purchase_date=date(2026, 12, 1),
            liters=Decimal("500"),
            price_per_liter=Decimal("1.50"),
            level_before_cm=Decimal("40"),   # 800 L
            liters_after=Decimal("700"),     # < 800 L
        )
    assert len(building_repo.list_oil_purchases(bld.id, organization_id=default_org.id)) == 1

    # 2. Cannot manually record purchase_before/purchase_after directly
    with pytest.raises(OilValidationError):
        oil_svc.record_oil_tank_balance(
            admin,
            bld.public_uuid,
            measurement_date=date(2026, 12, 1),
            height_cm=Decimal("20"),
            measurement_type="purchase_before",
        )

    # 3. Create purchase with level_before_cm (cm -> L) and liters_after (L -> cm)
    created = oil_svc.create_oil_purchase(
        admin,
        bld.public_uuid,
        purchase_date=date(2026, 12, 1),
        liters=Decimal("500"),
        price_per_liter=Decimal("1.50"),
        level_before_cm=Decimal("25"),    # 500 L
        liters_after=Decimal("1000"),     # 50 cm
    )
    assert created.before_balance is not None
    assert created.after_balance is not None
    b_before = created.before_balance
    b_after = created.after_balance

    assert b_before.measurement_type == "purchase_before"
    assert b_before.source_purchase_id == created.purchase.id
    assert b_before.measured_at == datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    assert b_before.level_cm == Decimal("25.00")
    assert b_before.liters == Decimal("500.00")
    # FIFO before this purchase uses only prior purchase (500 L @ 1.00 = 500.00)
    assert b_before.estimated_value == Decimal("500.00")

    assert b_after.measurement_type == "purchase_after"
    assert b_after.source_purchase_id == created.purchase.id
    assert b_after.measured_at == datetime(2026, 12, 1, 0, 1, tzinfo=timezone.utc)
    assert b_after.level_cm == Decimal("50.00")
    assert b_after.liters == Decimal("1000.00")
    # FIFO after this purchase: 500 L @ 1.50 + 500 L @ 1.00 = 1250.00
    assert b_after.estimated_value == Decimal("1250.00")

    # list_oil_purchases and list_oil_tank_balances expose links cleanly
    listed_purchases = oil_svc.list_oil_purchases(admin, bld.public_uuid)
    p2_listed = next(p for p in listed_purchases if p.purchase.public_uuid == created.purchase.public_uuid)
    assert p2_listed.before_balance is not None and p2_listed.before_balance.public_uuid == b_before.public_uuid
    assert p2_listed.after_balance is not None and p2_listed.after_balance.public_uuid == b_after.public_uuid

    listed_balances = oil_svc.list_oil_tank_balances(admin, bld.public_uuid)
    by_uuid = {b.balance.public_uuid: b for b in listed_balances}
    assert by_uuid[b_before.public_uuid].source_purchase_uuid == created.purchase.public_uuid
    assert by_uuid[b_after.public_uuid].source_purchase_uuid == created.purchase.public_uuid

    # 4. Deleting a linked measurement individually fails with HTTP 409
    with pytest.raises(OilConflictError) as exc_del:
        oil_svc.delete_oil_tank_balance(admin, bld.public_uuid, b_before.public_uuid)
    assert exc_del.value.http_status == 409

    # 5. Editing linked measurement works (keeps type/source_purchase_id locked, enforces before <= after)
    with pytest.raises(OilValidationError):
        oil_svc.update_oil_tank_balance(admin, bld.public_uuid, b_before.public_uuid, liters=Decimal("1200"))
    with pytest.raises(OilValidationError):
        oil_svc.update_oil_tank_balance(admin, bld.public_uuid, b_after.public_uuid, height_cm=Decimal("10"))

    edited_before = oil_svc.update_oil_tank_balance(
        admin,
        bld.public_uuid,
        b_before.public_uuid,
        liters=Decimal("400"),
        notes="Dipstick check",
    )
    assert edited_before.balance.level_cm == Decimal("20.00")
    assert edited_before.balance.liters == Decimal("400.00")
    assert edited_before.balance.notes == "Dipstick check"
    assert edited_before.balance.measurement_type == "purchase_before"
    assert edited_before.balance.source_purchase_id == created.purchase.id
    assert edited_before.source_purchase_uuid == created.purchase.public_uuid

    # 6. PATCH with omitted level fields preserves linked measurements & updates date/FIFO
    patch_date_only = OilPurchaseUpdateRequest(purchase_date=date(2026, 12, 5))
    assert "level_before_cm" not in patch_date_only.model_fields_set
    updated_date = oil_svc.update_oil_purchase(
        admin,
        bld.public_uuid,
        created.purchase.public_uuid,
        **{f: getattr(patch_date_only, f) for f in patch_date_only.model_fields_set},
    )
    assert updated_date.before_balance is not None
    assert updated_date.before_balance.public_uuid == b_before.public_uuid
    assert updated_date.before_balance.measured_at == datetime(2026, 12, 5, 0, 0, tzinfo=timezone.utc)
    assert updated_date.before_balance.notes == "Dipstick check"
    assert updated_date.after_balance is not None
    assert updated_date.after_balance.measured_at == datetime(2026, 12, 5, 0, 1, tzinfo=timezone.utc)

    # 7. PATCH with explicit null clears linked measurement; omitting keeps the other
    patch_clear = OilPurchaseUpdateRequest(level_before_cm=None, liters_before=None)
    assert "level_before_cm" in patch_clear.model_fields_set
    updated_cleared = oil_svc.update_oil_purchase(
        admin,
        bld.public_uuid,
        created.purchase.public_uuid,
        **{f: getattr(patch_clear, f) for f in patch_clear.model_fields_set},
    )
    assert updated_cleared.before_balance is None
    assert updated_cleared.after_balance is not None
    assert updated_cleared.after_balance.public_uuid == b_after.public_uuid

    # 8. PATCH adding back level_before_cm creates a new linked measurement
    readded = oil_svc.update_oil_purchase(
        admin,
        bld.public_uuid,
        created.purchase.public_uuid,
        level_before_cm=Decimal("15"),  # 300 L
    )
    assert readded.before_balance is not None
    assert readded.before_balance.liters == Decimal("300.00")
    assert readded.before_balance.estimated_value == Decimal("300.00")

    # 9. Schema accepts optional fields on create
    create_schema = OilPurchaseCreateRequest(
        purchase_date=date(2026, 12, 10),
        liters=Decimal("100"),
        price_per_liter=Decimal("1.20"),
        level_before_cm=Decimal("10"),
        liters_after=Decimal("300"),
    )
    assert create_schema.level_before_cm == Decimal("10")
    assert create_schema.liters_after == Decimal("300")

    # 10. Deleting purchase removes linked balances atomically & records audit logs
    linked_uuids = {readded.before_balance.public_uuid, b_after.public_uuid}
    oil_svc.delete_oil_purchase(admin, bld.public_uuid, created.purchase.public_uuid)
    remaining_balances = {b.balance.public_uuid for b in oil_svc.list_oil_tank_balances(admin, bld.public_uuid)}
    assert linked_uuids.isdisjoint(remaining_balances)
    audits = iam_repo.list_audit_logs(default_org.id)
    del_purchase_audit = next(
        a for a in audits if a.action == "oil_purchase.delete" and a.entity_uuid == created.purchase.public_uuid
    )
    assert set(del_purchase_audit.old_value_json["deleted_balance_uuids"]) == linked_uuids
    del_balance_uuids = {a.entity_uuid for a in audits if a.action == "oil_tank_balance.delete"}
    assert linked_uuids <= del_balance_uuids
