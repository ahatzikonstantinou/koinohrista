"""Unit, 3-Silo isolation, Anti-Phishing Trust Banner, What-If Oil & AST purity tests."""

from __future__ import annotations

import ast
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines import EngineValidationError, ModuleDisabledError
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.local_provider import LocalBuiltInAuthProvider
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import (
    CopyHelpersViewModel,
    HeatingOilWhatIfPresenter,
    OilWhatIfApartmentShare,
    OilWhatIfRequest,
    OilWhatIfViewModel,
    TenantPortalPresenter,
    TenantPortalViewModel,
    TrustBannerViewModel,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository

ROOT_DIR = Path(__file__).resolve().parent.parent
PRESENTERS_DIR = ROOT_DIR / "app" / "presenters"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette", "app.db", "app.database")
AS_OF = datetime(2026, 3, 15, 10, 0, tzinfo=timezone.utc)
TEST_MASTER_KEY = "unit-test-master-key-for-koinohrista-v2"
VALID_IBAN = "GR1601101250000000012300695"


def _iter_presenter_files() -> list[Path]:
    assert PRESENTERS_DIR.is_dir()
    files = sorted(PRESENTERS_DIR.rglob("*.py"))
    assert files
    return files


@pytest.mark.parametrize(
    "py_file",
    _iter_presenter_files(),
    ids=lambda p: p.relative_to(ROOT_DIR).as_posix(),
)
def test_portal_and_oil_presenters_have_no_forbidden_imports(py_file: Path) -> None:
    """Every module in app/presenters must stay free of SQLAlchemy, FastAPI, and DB imports."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imports: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append((node.lineno, node.module))

    rel_path = py_file.relative_to(ROOT_DIR).as_posix()
    for lineno, module_name in imports:
        for forbidden in FORBIDDEN_PREFIXES:
            assert not (
                module_name == forbidden or module_name.startswith(f"{forbidden}.")
            ), f"{rel_path}:{lineno} imports forbidden module '{module_name}'"


def _setup_presenters(db_session: Session, *, crypto: FieldCryptoService | None = None):
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)
    policy = SiloPolicyEngine(iam_repo, b_repo)
    auth = LocalBuiltInAuthProvider.for_testing(iam_repo)
    portal_presenter = TenantPortalPresenter(
        iam_repo=iam_repo,
        building_repo=b_repo,
        ledger_repo=l_repo,
        policy_engine=policy,
        crypto_service=crypto,
    )
    oil_presenter = HeatingOilWhatIfPresenter(
        iam_repo=iam_repo,
        building_repo=b_repo,
        policy_engine=policy,
    )
    return iam_repo, b_repo, l_repo, policy, auth, portal_presenter, oil_presenter


def _build_portal_and_oil_world(db_session: Session, org_id: int, org_uuid: str):
    crypto = FieldCryptoService(TEST_MASTER_KEY)
    iam_repo, b_repo, l_repo, policy, auth, portal_p, oil_p = _setup_presenters(
        db_session, crypto=crypto
    )

    bld = b_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Ευδόξου 26",
            city="Αθήνα",
            address="Ευδόξου 26",
            country_code="GR",
            base_currency="EUR",
            beneficiary_name="Διαχείριση Ευδόξου 26",
            iban_encrypted=crypto.encrypt_iban(VALID_IBAN),
            iban_hmac=crypto.compute_iban_hmac(VALID_IBAN),
            module_overrides={"has_oil_tank": True},
        )
    )
    bld_no_tank = b_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Χωρίς Δεξαμενή",
            city="Αθήνα",
            address="Στουρνάρη 10",
            country_code="GR",
            base_currency="EUR",
            includes_utilities=False,
            module_overrides={"has_oil_tank": False},
        )
    )
    assert bld.id is not None and bld_no_tank.id is not None

    apt1 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="Α1",
            floor="1ος",
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="Β1",
            floor="2ος",
        )
    )
    apt3 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="Γ1",
            floor="3ος",
        )
    )
    apt_no_tank = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=bld_no_tank.id,
            name="Δ1",
            floor="1ος",
        )
    )
    apt_dual = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=bld_no_tank.id,
            name="Δ2",
            floor="2ος",
        )
    )
    assert (
        apt1.id is not None
        and apt2.id is not None
        and apt3.id is not None
        and apt_no_tank.id is not None
        and apt_dual.id is not None
    )
    b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="Θέρμανση",
            code="heating",
            allocation_method="per_mill",
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("400.0000")),
                AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("400.0000")),
                AllocationProfileShareRecord(apartment_id=apt3.id, share_value=Decimal("200.0000")),
            ),
        )
    )

    # Users
    admin_u = iam_repo.create_user(IamUserRecord(email="p_admin@example.com", ui_language="el"))
    owner1_u = iam_repo.create_user(IamUserRecord(email="p_owner1@example.com", ui_language="el"))
    t1_u = iam_repo.create_user(IamUserRecord(email="p_t1@example.com", ui_language="el"))
    co_t3a_u = iam_repo.create_user(IamUserRecord(email="p_t3a@example.com", ui_language="en"))
    co_t3b_u = iam_repo.create_user(IamUserRecord(email="p_t3b@example.com", ui_language="el"))
    staff_u = iam_repo.create_user(IamUserRecord(email="p_staff@example.com"))
    agent_u = iam_repo.create_user(IamUserRecord(email="p_agent@example.com"))
    acc_u = iam_repo.create_user(IamUserRecord(email="p_acc@example.com"))
    dual_u = iam_repo.create_user(IamUserRecord(email="p_dual@example.com", ui_language="el"))
    no_tank_t_u = iam_repo.create_user(IamUserRecord(email="p_notank@example.com"))
    assert all(
        u.id is not None
        for u in (admin_u, owner1_u, t1_u, co_t3a_u, co_t3b_u, staff_u, agent_u, acc_u, dual_u, no_tank_t_u)
    )

    # Owners: owner1 owns apt1; owner2 (non-user) owns apt2 & apt3
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apt1.id,
            owner_name="Νίκος Ιδιοκτήτης",
            user_id=owner1_u.id,
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apt2.id,
            owner_name="Κώστας Β1",
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )

    # Leases:
    # - apt1 has an inactive old lease (must not leak!) + active lease1 (dual_u + t1_u)
    # - apt2 is closed (vacant) for 30%/70% oil test
    # - apt3 has active lease3 with co-tenants co_t3a_u (50%) & co_t3b_u (50%)
    # - apt_no_tank has active lease_nt (no common charges)
    lease_old = b_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apt1.id,
            tenant_name="Παλιός Ένοικος",
            start_date=date(2024, 1, 1),
            end_date=date(2025, 12, 31),
            monthly_rent=Decimal("450.00"),
            is_active=False,
        )
    )
    lease1 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apt1.id,
            tenant_name="Μαρία Γεωργίου",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("600.00"),
            is_active=True,
        )
    )
    lease3 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apt3.id,
            tenant_name="Συγκάτοικοι Γ1",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("500.00"),
            is_active=True,
        )
    )
    lease_nt = b_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apt_no_tank.id,
            tenant_name="Ελένη Δ1",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("400.00"),
            is_active=True,
        )
    )
    lease_dual = b_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apt_dual.id,
            tenant_name="Διπλός Χρήστης",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("420.00"),
            is_active=True,
        )
    )
    assert lease_old.id and lease1.id and lease3.id and lease_nt.id and lease_dual.id

    lp1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=lease1.id,
            payer_name="Μαρία Γεωργίου",
            user_id=t1_u.id,
            split_value=Decimal("100.00"),
        )
    )
    lp3_a = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=lease3.id,
            payer_name="Άλεξ Α",
            user_id=co_t3a_u.id,
            split_value=Decimal("50.00"),
        )
    )
    lp3_b = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=lease3.id,
            payer_name="Μάριος Β",
            user_id=co_t3b_u.id,
            split_value=Decimal("50.00"),
        )
    )
    lp_nt = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=lease_nt.id,
            payer_name="Ελένη Δ1",
            user_id=no_tank_t_u.id,
            split_value=Decimal("100.00"),
        )
    )
    lp_dual = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=lease_dual.id,
            payer_name="Διπλός Χρήστης",
            user_id=dual_u.id,
            split_value=Decimal("100.00"),
        )
    )
    assert lp1.id and lp3_a.id and lp3_b.id and lp_nt.id and lp_dual.id

    # Roles
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=admin_u.id, role="building_admin", scope_type="building", scope_id=bld.id
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=owner1_u.id, role="unit_owner", scope_type="unit", scope_id=apt1.id
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=t1_u.id, role="tenant", scope_type="lease", scope_id=lease1.id
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=co_t3a_u.id, role="tenant", scope_type="lease", scope_id=lease3.id
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=co_t3b_u.id, role="tenant", scope_type="lease", scope_id=lease3.id
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=staff_u.id, role="field_staff", scope_type="building", scope_id=bld.id
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=agent_u.id, role="agent", scope_type="unit", scope_id=apt1.id, granted_by_user_id=owner1_u.id
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=acc_u.id, role="accountant", scope_type="building", scope_id=bld.id
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=dual_u.id, role="building_admin", scope_type="building", scope_id=bld.id
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=dual_u.id, role="tenant", scope_type="lease", scope_id=lease_dual.id
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=no_tank_t_u.id, role="tenant", scope_type="lease", scope_id=lease_nt.id
        )
    )

    # Statement + Bills + Assessments for 2026-03
    stmt = l_repo.get_or_create_statement(
        bld.id, 2026, 3, organization_id=org_id, due_date=date(2026, 3, 25)
    )
    assert stmt.id is not None
    l_repo.update_statement_status(
        stmt.public_uuid, "issued", total_amount=Decimal("250.00"), organization_id=org_id
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id,
            building_id=bld.id,
            common_charge_statement_id=stmt.id,
            title="Καθαρισμός",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("250.00"),
            category="general",
            bill_date=date(2026, 3, 2),
            provider_name="CleanCo",
            provider_paid_date=date(2026, 3, 5),
            include_in_monthly_sheet=True,
        )
    )
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id,
            statement_id=stmt.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=lp1.id,
            payer_responsibility="tenant",
            amount_due=Decimal("100.00"),
            due_date=date(2026, 3, 25),
        )
    )
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id,
            statement_id=stmt.id,
            apartment_id=apt3.id,
            lease_id=lease3.id,
            lease_payer_id=lp3_a.id,
            payer_responsibility="tenant",
            amount_due=Decimal("25.00"),
            due_date=date(2026, 3, 25),
        )
    )
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id,
            statement_id=stmt.id,
            apartment_id=apt3.id,
            lease_id=lease3.id,
            lease_payer_id=lp3_b.id,
            payer_responsibility="tenant",
            amount_due=Decimal("25.00"),
            due_date=date(2026, 3, 25),
        )
    )

    # Specific bills: one owner-only on apt1 (must NOT appear for tenant!), one shared on apt3
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt1.id,
            title="Επισκευή Πόρτας Ιδιοκτήτη",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("120.00"),
            category="repair",
            payer_responsibility="owner",
            include_in_monthly_sheet=False,
            track_settlement=True,
            bill_date=date(2026, 3, 3),
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt3.id,
            title="Αλλαγή Κλειδαριάς",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("60.00"),
            category="repair",
            payer_responsibility="tenant",
            include_in_monthly_sheet=False,
            track_settlement=True,
            bill_date=date(2026, 3, 4),
        )
    )

    # Payments for Anti-Phishing Trust Banner testing:
    # 1) Old inactive lease payment on apt1 (must NOT appear on lease1!)
    l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt1.id,
            lease_id=lease_old.id,
            payment_date=date(2025, 12, 1),
            amount_base=Decimal("450.00"),
            verification_status="verified",
        )
    )
    # 2) Owner payment on apt1 (must NOT appear for tenant!)
    l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt1.id,
            payer_type="owner",
            payment_date=date(2026, 3, 12),
            amount_base=Decimal("120.00"),
            verification_status="verified",
        )
    )
    # 3) Verified payments on lease1 (Feb 5: 650.00, Mar 4: 700.00 -> latest verified = 700.00 on 2026-03-04)
    l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=lp1.id,
            payment_date=date(2026, 2, 5),
            amount_base=Decimal("650.00"),
            verification_status="verified",
        )
    )
    l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=lp1.id,
            payment_date=date(2026, 3, 4),
            amount_base=Decimal("700.00"),
            verification_status="verified",
        )
    )
    # 4) Pending_review payment on lease1 (must NOT be selected as verified Trust Banner proof!)
    l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=lp1.id,
            payment_date=date(2026, 3, 10),
            amount_base=Decimal("999.00"),
            verification_status="pending_review",
        )
    )
    # 5) Co-tenant B paid on lease3; Co-tenant A has NO verified payment -> A sees is_first_payment=True!
    pmt_t3b = l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt3.id,
            lease_id=lease3.id,
            lease_payer_id=lp3_b.id,
            payment_date=date(2026, 3, 6),
            amount_base=Decimal("250.00"),
            verification_status="verified",
        )
    )
    assert pmt_t3b.id is not None
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id,
            payment_id=pmt_t3b.id,
            target_type="rent",
            lease_payer_id=lp3_b.id,
            billing_year=2026,
            billing_month=3,
            allocated_amount=Decimal("250.00"),
        )
    )

    ml_lease1 = auth.issue_magic_link(
        organization_uuid=org_uuid,
        scope_type="lease",
        scope_id=lease1.id,
        permissions={"role": "tenant", "actions": ["read"]},
        as_of=AS_OF,
    )
    ml_lease1_actor = auth.resolve_magic_link(ml_lease1.raw_token, as_of=AS_OF)

    ml_bld = auth.issue_magic_link(
        organization_uuid=org_uuid,
        scope_type="building",
        scope_id=bld.id,
        permissions={"actions": ["read"]},
        as_of=AS_OF,
    )
    ml_bld_actor = auth.resolve_magic_link(ml_bld.raw_token, as_of=AS_OF)

    actors = {
        "admin": ActorContext(user_uuid=admin_u.public_uuid, organization_uuid=org_uuid, active_role="building_admin"),
        "owner1": ActorContext(user_uuid=owner1_u.public_uuid, organization_uuid=org_uuid, active_role="unit_owner"),
        "t1": ActorContext(user_uuid=t1_u.public_uuid, organization_uuid=org_uuid, active_role="tenant"),
        "co_t3a": ActorContext(user_uuid=co_t3a_u.public_uuid, organization_uuid=org_uuid, active_role="tenant"),
        "co_t3b": ActorContext(user_uuid=co_t3b_u.public_uuid, organization_uuid=org_uuid, active_role="tenant"),
        "staff": ActorContext(user_uuid=staff_u.public_uuid, organization_uuid=org_uuid, active_role="field_staff"),
        "agent": ActorContext(user_uuid=agent_u.public_uuid, organization_uuid=org_uuid, active_role="agent"),
        "acc": ActorContext(user_uuid=acc_u.public_uuid, organization_uuid=org_uuid, active_role="accountant"),
        "dual_admin": ActorContext(user_uuid=dual_u.public_uuid, organization_uuid=org_uuid, active_role="building_admin"),
        "dual_tenant": ActorContext(user_uuid=dual_u.public_uuid, organization_uuid=org_uuid, active_role="tenant"),
        "no_tank_tenant": ActorContext(user_uuid=no_tank_t_u.public_uuid, organization_uuid=org_uuid, active_role="tenant"),
        "ml_lease1": ml_lease1_actor,
        "ml_bld": ml_bld_actor,
    }
    return {
        "crypto": crypto,
        "iam_repo": iam_repo,
        "b_repo": b_repo,
        "l_repo": l_repo,
        "portal_p": portal_p,
        "oil_p": oil_p,
        "bld": bld,
        "bld_no_tank": bld_no_tank,
        "apts": {"apt1": apt1, "apt2": apt2, "apt3": apt3, "apt_nt": apt_no_tank},
        "leases": {"lease1": lease1, "lease3": lease3, "lease_nt": lease_nt},
        "actors": actors,
    }


def test_tenant_portal_trust_banner_iban_lock_copy_helpers_and_pdfs(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_portal_and_oil_world(db_session, default_org.id, default_org.public_uuid)
    portal_p: TenantPortalPresenter = sc["portal_p"]
    bld: BuildingRecord = sc["bld"]
    lease1: LeaseRecord = sc["leases"]["lease1"]

    for actor_key in ("ml_lease1", "t1"):
        vm = portal_p.present(sc["actors"][actor_key], year=2026, month=3, as_of=AS_OF)
        assert isinstance(vm, TenantPortalViewModel)
        assert vm.visible_silos == ("TENANCY_SILO",)
        assert vm.building_uuid == bld.public_uuid
        assert vm.lease_uuid == lease1.public_uuid
        assert vm.apartment_name == "Α1"

        # Trust Banner (Anti-Phishing)
        tb = vm.trust_banner
        assert isinstance(tb, TrustBannerViewModel)
        assert tb.beneficiary_name == "Διαχείριση Ευδόξου 26"
        assert tb.building_name == "Ευδόξου 26"
        assert tb.iban_lock_verified is True
        assert tb.iban_masked == FieldCryptoService.mask_iban(VALID_IBAN)
        assert tb.is_first_payment is False
        assert tb.last_payment_amount == Decimal("700.00")
        assert tb.last_payment_date == date(2026, 3, 4)
        assert tb.last_payment_currency == "EUR"

        # Copy-Helpers (verified IBAN + exact total due + payment reference)
        ch = vm.copy_helpers
        assert isinstance(ch, CopyHelpersViewModel)
        assert ch.iban_display == VALID_IBAN
        assert ch.can_copy_iban is True
        assert ch.amount_due == Decimal("700.00")  # 600 rent + 100 CC (owner specific_bill excluded!)
        assert ch.can_copy_amount is True
        assert ch.currency == "EUR"
        assert "Ευδόξου 26" in ch.payment_reference and "Α1" in ch.payment_reference and "2026-03" in ch.payment_reference

        # PDF Links & Read-Only Breakdown
        assert vm.receipt_pdf_url.startswith(f"/api/v2/leases/{lease1.public_uuid}/pdf/receipt?")
        assert "year=2026" in vm.receipt_pdf_url and "month=3" in vm.receipt_pdf_url
        assert vm.notice_pdf_url is not None
        assert vm.notice_pdf_url.startswith(f"/api/v2/leases/{lease1.public_uuid}/pdf/notice?")

        assert vm.common_charges_balance_due == Decimal("100.00")
        assert vm.rent_balance_due == Decimal("600.00")
        assert vm.specific_bills_balance_due == Decimal("0.00")
        assert vm.specific_bills == ()
        assert len(vm.unpaid_period_assessments) == 1
        assert vm.unpaid_period_assessments[0].expense_breakdown[0].is_read_only is True
        assert vm.workspace_switcher.show is False
        assert vm.workspace_switcher.return_to_management_url is None


def test_tenant_portal_tampered_iban_missing_crypto_and_owner_fallback(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_portal_and_oil_world(db_session, default_org.id, default_org.public_uuid)
    b_repo: SQLAlchemyBuildingRepository = sc["b_repo"]
    bld: BuildingRecord = sc["bld"]
    crypto: FieldCryptoService = sc["crypto"]
    portal_p: TenantPortalPresenter = sc["portal_p"]

    # 1. Tampered HMAC -> iban_lock_verified=False and iban_display=None (anti-phishing protection!)
    tampered_hmac = "0" * 64
    from dataclasses import replace

    b_repo.update_building(replace(bld, iban_hmac=tampered_hmac))
    vm_tampered = portal_p.present(sc["actors"]["t1"], year=2026, month=3, as_of=AS_OF)
    assert vm_tampered.trust_banner.iban_lock_verified is False
    assert vm_tampered.trust_banner.iban_masked is None
    assert vm_tampered.copy_helpers.iban_display is None
    assert vm_tampered.copy_helpers.can_copy_iban is False

    # 2. Missing crypto_service -> cannot verify or expose IBAN
    b_repo.update_building(replace(bld, iban_hmac=crypto.compute_iban_hmac(VALID_IBAN)))
    no_crypto_presenter = TenantPortalPresenter(
        iam_repo=sc["iam_repo"],
        building_repo=b_repo,
        ledger_repo=sc["l_repo"],
        policy_engine=SiloPolicyEngine(sc["iam_repo"], b_repo),
        crypto_service=None,
    )
    vm_nocrypto = no_crypto_presenter.present(sc["actors"]["t1"], year=2026, month=3, as_of=AS_OF)
    assert vm_nocrypto.trust_banner.iban_lock_verified is False
    assert vm_nocrypto.copy_helpers.iban_display is None

    # 3. Building IBAN unset -> fallback to active operational owner payout IBAN when single owner
    b_repo.update_building(replace(bld, beneficiary_name=None, iban_encrypted=None, iban_hmac=None))
    apt1_owner = b_repo.list_unit_owners_for_apartment(sc["apts"]["apt1"].id, organization_id=default_org.id)[0]
    owner_iban = "GR9608100010000001234567890"
    b_repo.update_unit_owner(
        replace(
            apt1_owner,
            payout_iban_encrypted=crypto.encrypt_iban(owner_iban),
            payout_iban_hmac=crypto.compute_iban_hmac(owner_iban),
        )
    )
    vm_fallback = portal_p.present(sc["actors"]["t1"], year=2026, month=3, as_of=AS_OF)
    assert vm_fallback.trust_banner.beneficiary_name == "Νίκος Ιδιοκτήτης"
    assert vm_fallback.trust_banner.iban_lock_verified is True
    assert vm_fallback.copy_helpers.iban_display == owner_iban


def test_tenant_portal_co_tenant_first_payment_switcher_and_zero_dead_ui(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_portal_and_oil_world(db_session, default_org.id, default_org.public_uuid)
    portal_p: TenantPortalPresenter = sc["portal_p"]

    # Co-tenant A (has NOT paid yet; only Co-tenant B paid 250) -> A sees is_first_payment=True and 50% share!
    vm_a = portal_p.present(sc["actors"]["co_t3a"], year=2026, month=3, as_of=AS_OF)
    assert vm_a.tenant_name == "Άλεξ Α"
    assert vm_a.trust_banner.is_first_payment is True
    assert vm_a.trust_banner.last_payment_amount is None
    assert vm_a.trust_banner.last_payment_date is None
    assert vm_a.rent_balance_due == Decimal("250.00")
    assert vm_a.common_charges_balance_due == Decimal("25.00")
    assert vm_a.specific_bills_balance_due == Decimal("30.00")
    assert vm_a.total_balance_due == Decimal("305.00")
    assert vm_a.accessibility.ui_language == "en"
    assert "lang=en" in vm_a.receipt_pdf_url

    # Co-tenant B (paid 250 rent) -> B sees own verified last payment and 0 rent due!
    vm_b = portal_p.present(sc["actors"]["co_t3b"], year=2026, month=3, as_of=AS_OF)
    assert vm_b.trust_banner.is_first_payment is False
    assert vm_b.trust_banner.last_payment_amount == Decimal("250.00")
    assert vm_b.trust_banner.last_payment_date == date(2026, 3, 6)
    assert vm_b.rent_balance_due == Decimal("0.00")
    assert vm_b.total_balance_due == Decimal("55.00")  # 25 CC + 30 specific_bill

    # Multi-role user switched to 'tenant' sees return_to_management_url == '/'
    vm_dual = portal_p.present(sc["actors"]["dual_tenant"], year=2026, month=3, as_of=AS_OF)
    assert vm_dual.workspace_switcher.show is True
    assert vm_dual.workspace_switcher.return_to_management_url == "/"
    assert vm_dual.workspace_switcher.return_to_management_role == "building_admin"

    # Building without utilities -> Zero Dead UI hides notice_pdf_url & common_charges
    vm_nt = portal_p.present(sc["actors"]["no_tank_tenant"], year=2026, month=3, as_of=AS_OF)
    assert vm_nt.includes_utilities is False
    assert vm_nt.notice_pdf_url is None
    assert vm_nt.unpaid_period_assessments == ()
    assert vm_nt.common_charges_balance_due == Decimal("0.00")
    assert vm_nt.total_balance_due == Decimal("400.00")


def test_tenant_portal_strict_silo_and_frozen_models(
    db_session: Session, default_org, second_org
) -> None:
    assert default_org.id is not None and second_org.id is not None
    sc = _build_portal_and_oil_world(db_session, default_org.id, default_org.public_uuid)
    portal_p: TenantPortalPresenter = sc["portal_p"]
    bld: BuildingRecord = sc["bld"]

    # Non-tenant roles & building-scoped magic links are denied (404 Zero Enumeration)
    for denied_key in ("admin", "owner1", "staff", "agent", "acc", "dual_admin", "ml_bld"):
        with pytest.raises(SiloAccessDeniedError):
            portal_p.present(sc["actors"][denied_key], building_uuid=bld.public_uuid, as_of=AS_OF)

    # Cross-org actor & bad UUIDs
    other_actor = ActorContext(
        user_uuid=str(uuid.uuid4()), organization_uuid=second_org.public_uuid, active_role="tenant"
    )
    for bad_kwargs in (
        {"actor": other_actor, "building_uuid": bld.public_uuid},
        {"actor": sc["actors"]["t1"], "building_uuid": "not-a-uuid"},
        {"actor": sc["actors"]["t1"], "lease_uuid": "not-a-uuid"},
        {"actor": sc["actors"]["t1"], "lease_uuid": sc["leases"]["lease3"].public_uuid},
    ):
        act = bad_kwargs.pop("actor")
        with pytest.raises(SiloAccessDeniedError):
            portal_p.present(act, as_of=AS_OF, **bad_kwargs)

    vm = portal_p.present(sc["actors"]["t1"], year=2026, month=3, as_of=AS_OF)
    with pytest.raises(ValidationError):
        vm.total_balance_due = Decimal("0.00")  # type: ignore[misc]
    with pytest.raises(ValidationError):
        vm.trust_banner.iban_lock_verified = False  # type: ignore[misc]


def test_heating_oil_whatif_bidirectional_and_closed_unit_allocation_without_db_writes(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_portal_and_oil_world(db_session, default_org.id, default_org.public_uuid)
    oil_p: HeatingOilWhatIfPresenter = sc["oil_p"]
    b_repo: SQLAlchemyBuildingRepository = sc["b_repo"]
    bld: BuildingRecord = sc["bld"]
    apts = sc["apts"]
    admin = sc["actors"]["admin"]

    # 1. Compute total_cost from liters * unit_price (Α1:400 Α, Β1:400 Κ, Γ1:200 Α -> 30%/70%)
    vm_total = oil_p.preview(
        admin,
        OilWhatIfRequest(
            building_uuid=bld.public_uuid,
            year=2026,
            month=3,
            liters=Decimal("500.00"),
            unit_price=Decimal("1.40"),
        ),
        as_of=AS_OF,
    )
    assert isinstance(vm_total, OilWhatIfViewModel)
    assert vm_total.is_what_if is True
    assert vm_total.has_oil_tank is True
    assert vm_total.is_read_only is False
    assert vm_total.computed_field == "total_cost"
    assert vm_total.total_cost == Decimal("700.00")
    assert vm_total.closed_unit_rule_applied is True
    assert vm_total.closed_unit_owner_pct == Decimal("30.00")
    assert vm_total.total_allocated == Decimal("700.00")
    assert sum((s.total_charge for s in vm_total.shares), Decimal("0.00")) == Decimal("700.00")

    by_name = {s.apartment_name: s for s in vm_total.shares}
    assert isinstance(by_name["Β1"], OilWhatIfApartmentShare)
    # Closed unit B1: 30% * 400 = 120/1000 * 700 = 84.00 owner charge
    assert by_name["Β1"].occupancy_status == "Κ"
    assert by_name["Β1"].payer_responsibility == "owner"
    assert by_name["Β1"].owner_charge == Decimal("84.00")
    assert by_name["Β1"].tenant_charge == Decimal("0.00")
    # Open units share remaining 616.00 at 400:200 (2:1) -> A1=410.67, G1=205.33
    assert by_name["Α1"].tenant_charge == Decimal("410.67")
    assert by_name["Γ1"].tenant_charge == Decimal("205.33")

    # 2. Compute liters from unit_price & total_cost
    vm_liters = oil_p.preview(
        admin,
        OilWhatIfRequest(
            building_uuid=bld.public_uuid,
            year=2026,
            month=3,
            unit_price=Decimal("1.40"),
            total_cost=Decimal("700.00"),
        ),
        as_of=AS_OF,
    )
    assert vm_liters.computed_field == "liters"
    assert vm_liters.liters == Decimal("500.00")

    # 3. Compute unit_price from liters & total_cost
    vm_price = oil_p.preview(
        admin,
        OilWhatIfRequest(
            building_uuid=bld.public_uuid,
            year=2026,
            month=3,
            liters=Decimal("500.00"),
            total_cost=Decimal("700.00"),
        ),
        as_of=AS_OF,
    )
    assert vm_price.computed_field == "unit_price"
    assert vm_price.unit_price == Decimal("1.4000")

    # 4. Manual share overrides by apartment_uuid
    vm_manual = oil_p.preview(
        admin,
        OilWhatIfRequest(
            building_uuid=bld.public_uuid,
            year=2026,
            month=3,
            liters=Decimal("500.00"),
            unit_price=Decimal("1.40"),
            total_cost=Decimal("700.00"),
            manual_share_overrides={
                apts["apt1"].public_uuid: Decimal("50.00"),
                apts["apt2"].public_uuid: Decimal("50.00"),
            },
        ),
        as_of=AS_OF,
    )
    assert vm_manual.computed_field == "none"
    assert vm_manual.used_manual_overrides is True
    assert vm_manual.closed_unit_rule_applied is False
    manual_by_name = {s.apartment_name: s for s in vm_manual.shares}
    assert manual_by_name["Α1"].total_charge == Decimal("350.00")
    assert manual_by_name["Β1"].total_charge == Decimal("350.00")
    assert manual_by_name["Γ1"].total_charge == Decimal("0.00")

    # 5. Saved heating AllocationProfile overrides apartment default mills
    assert bld.id is not None and apts["apt1"].id and apts["apt2"].id and apts["apt3"].id
    equal_profile = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            name="Προφίλ Θέρμανσης",
            code="heating",
            allocation_method="equal",
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=apts["apt1"].id, share_value=Decimal("1")),
                AllocationProfileShareRecord(apartment_id=apts["apt2"].id, share_value=Decimal("1")),
                AllocationProfileShareRecord(apartment_id=apts["apt3"].id, share_value=Decimal("1")),
            ),
        )
    )
    vm_prof = oil_p.preview(
        admin,
        OilWhatIfRequest(
            building_uuid=bld.public_uuid,
            allocation_profile_uuid=equal_profile.public_uuid,
            year=2026,
            month=3,
            liters=Decimal("300.00"),
            unit_price=Decimal("1.00"),
        ),
        as_of=AS_OF,
    )
    assert vm_prof.allocation_method == "equal"
    assert {s.total_charge for s in vm_prof.shares} == {Decimal("100.00")}

    # Verify ZERO database side-effects from What-If previews
    assert b_repo.list_oil_purchases(bld.id, organization_id=default_org.id) == []
    assert b_repo.list_oil_tank_balances(bld.id, organization_id=default_org.id) == []


def test_heating_oil_whatif_guards_silo_and_zero_enumeration(
    db_session: Session, default_org, second_org
) -> None:
    assert default_org.id is not None and second_org.id is not None
    sc = _build_portal_and_oil_world(db_session, default_org.id, default_org.public_uuid)
    oil_p: HeatingOilWhatIfPresenter = sc["oil_p"]
    bld: BuildingRecord = sc["bld"]
    bld_no_tank: BuildingRecord = sc["bld_no_tank"]
    apts = sc["apts"]

    # 1. Owner sees ONLY their owned unit(s) in shares (read-only), never other owners' units
    vm_owner = oil_p.preview(
        sc["actors"]["owner1"],
        OilWhatIfRequest(
            building_uuid=bld.public_uuid,
            year=2026,
            month=3,
            liters=Decimal("500.00"),
            unit_price=Decimal("1.40"),
        ),
        as_of=AS_OF,
    )
    assert vm_owner.is_read_only is True
    assert vm_owner.visible_apartments_count == 1
    assert [s.apartment_uuid for s in vm_owner.shares] == [apts["apt1"].public_uuid]
    assert vm_owner.shares[0].tenant_charge == Decimal("410.67")

    # Owner cannot pass overrides for an apartment they do not own (404 Zero Enumeration)
    with pytest.raises(SiloAccessDeniedError):
        oil_p.preview(
            sc["actors"]["owner1"],
            OilWhatIfRequest(
                building_uuid=bld.public_uuid,
                liters=Decimal("100"),
                unit_price=Decimal("1.00"),
                manual_share_overrides={apts["apt2"].public_uuid: Decimal("100")},
            ),
            as_of=AS_OF,
        )

    # 2. Unauthorized roles (tenant, magic_link, field_staff, agent, cross-org) -> 404 Zero Enumeration
    # EVEN when target building has has_oil_tank=False (must NOT leak 400 module state!)
    other_admin = ActorContext(
        user_uuid=str(uuid.uuid4()), organization_uuid=second_org.public_uuid, active_role="building_admin"
    )
    for denied in ("t1", "ml_lease1", "staff", "agent"):
        with pytest.raises(SiloAccessDeniedError):
            oil_p.preview(
                sc["actors"][denied],
                OilWhatIfRequest(
                    building_uuid=bld.public_uuid, liters=Decimal("100"), unit_price=Decimal("1.20")
                ),
                as_of=AS_OF,
            )
    with pytest.raises(SiloAccessDeniedError):
        oil_p.preview(
            other_admin,
            OilWhatIfRequest(
                building_uuid=bld_no_tank.public_uuid, liters=Decimal("100"), unit_price=Decimal("1.20")
            ),
            as_of=AS_OF,
        )

    # 3. Authorized org-scoped building_admin on building with has_oil_tank=False -> ModuleDisabledError (HTTP 400)
    org_admin_u = sc["iam_repo"].create_user(IamUserRecord(email="p_orgadmin@example.com"))
    assert org_admin_u.id is not None
    sc["iam_repo"].grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=org_admin_u.id,
            role="building_admin",
            scope_type="organization",
            scope_id=None,
        )
    )
    org_admin = ActorContext(
        user_uuid=org_admin_u.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="building_admin",
    )
    with pytest.raises(ModuleDisabledError) as exc_400:
        oil_p.preview(
            org_admin,
            OilWhatIfRequest(
                building_uuid=bld_no_tank.public_uuid,
                liters=Decimal("100.00"),
                unit_price=Decimal("1.20"),
            ),
            as_of=AS_OF,
        )
    assert exc_400.value.http_status == 400

    # 4. Math validation errors -> EngineValidationError (HTTP 422)
    with pytest.raises(EngineValidationError) as exc_422_few:
        oil_p.preview(
            sc["actors"]["admin"],
            OilWhatIfRequest(building_uuid=bld.public_uuid, liters=Decimal("100")),
            as_of=AS_OF,
        )
    assert exc_422_few.value.http_status == 422

    with pytest.raises(EngineValidationError) as exc_422_bad:
        oil_p.preview(
            sc["actors"]["admin"],
            OilWhatIfRequest(
                building_uuid=bld.public_uuid,
                liters=Decimal("100"),
                unit_price=Decimal("1.50"),
                total_cost=Decimal("999.00"),
            ),
            as_of=AS_OF,
        )
    assert exc_422_bad.value.http_status == 422

    # 5. Building with has_oil_tank=True and 0 apartments still returns valid bidirectional calc
    bld_empty = sc["b_repo"].create_building(
        BuildingRecord(
            organization_id=default_org.id,
            name="Κενό Κτήριο Πετρελαίου",
            module_overrides={"has_oil_tank": True},
        )
    )
    vm_empty = oil_p.preview(
        org_admin,
        OilWhatIfRequest(
            building_uuid=bld_empty.public_uuid,
            liters=Decimal("200"),
            unit_price=Decimal("1.25"),
        ),
        as_of=AS_OF,
    )
    assert vm_empty.total_cost == Decimal("250.00")
    assert vm_empty.shares == ()
