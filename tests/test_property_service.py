"""Unit, 3-Silo security, IBAN step-up, and AST purity tests for ``PropertyService``."""

from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import struct
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam._auth_helpers import TEST_ARGON2_MEMORY_COST, TEST_ARGON2_PARALLELISM, TEST_ARGON2_TIME_COST, Argon2PasswordService
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.step_up import StepUpRequiredError, verify_step_up_auth
from app.iam.subscription_guard import SubscriptionPolicyGuard, SubscriptionRequiredError
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository
from app.services.property_service import (
    PropertyConflictError,
    PropertyService,
    PropertyStepUpRequiredError,
    PropertyValidationError,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SERVICES_DIR = PROJECT_ROOT / "app" / "services"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
TEST_MASTER_KEY = "property-service-unit-test-master-key-v2"
FIXED_NOW = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)
TOTP_SECRET_B32 = "JBSWY3DPEHPK3PXP"


def _compute_totp(secret_b32: str, at: datetime) -> str:
    key = base64.b32decode(secret_b32, casefold=True)
    counter = int(at.timestamp()) // 30
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    pos = digest[-1] & 0x0F
    code_int = (struct.unpack(">I", digest[pos : pos + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return str(code_int).zfill(6)


def _make_service(
    db_session: Session,
    *,
    subscription_guard: SubscriptionPolicyGuard | None = None,
) -> tuple[PropertyService, SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository, FieldCryptoService, Argon2PasswordService]:
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    crypto = FieldCryptoService(TEST_MASTER_KEY)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    svc = PropertyService(
        building_repo=building_repo,
        iam_repo=iam_repo,
        crypto_service=crypto,
        password_service=pwd_svc,
        subscription_guard=subscription_guard,
        now_fn=lambda: FIXED_NOW,
    )
    return svc, building_repo, iam_repo, crypto, pwd_svc


def test_common_step_up_auth_rejects_missing_and_invalid_credentials() -> None:
    crypto = FieldCryptoService(TEST_MASTER_KEY)
    passwords = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    user = IamUserRecord(email="step-up@example.com", password_hash=None)

    with pytest.raises(StepUpRequiredError):
        verify_step_up_auth(
            user,
            crypto_service=crypto,
            password_service=passwords,
            totp_code=None,
            current_password=None,
            now=FIXED_NOW,
        )

    user = IamUserRecord(email="step-up@example.com", password_hash=passwords.hash_password("CorrectPass!1"))
    with pytest.raises(StepUpRequiredError):
        verify_step_up_auth(
            user,
            crypto_service=crypto,
            password_service=passwords,
            totp_code=None,
            current_password="WrongPass!1",
            now=FIXED_NOW,
        )


def _create_user_with_role(
    iam_repo: SQLAlchemyIAMRepository,
    pwd_svc: Argon2PasswordService,
    crypto: FieldCryptoService,
    *,
    org: IamOrganization,
    email: str,
    role: str,
    scope_type: str = "organization",
    scope_id: int | None = None,
    password: str = "SecretPass!123",
    enable_totp: bool = False,
    is_read_only: bool = False,
) -> tuple[IamUserRecord, ActorContext]:
    totp_enc = crypto.encrypt_totp_secret(TOTP_SECRET_B32) if enable_totp else None
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            phone_e164="+306900000001",
            password_hash=pwd_svc.hash_password(password),
            totp_secret_enc=totp_enc,
        )
    )
    assert user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=user.id,
            scope_type=scope_type,
            scope_id=scope_id,
            role=role,
            is_read_only=is_read_only,
        )
    )
    actor = ActorContext(
        user_uuid=user.public_uuid,
        organization_uuid=org.public_uuid,
        active_role=role,
    )
    return user, actor


# ---------------------------------------------------------------------------
# 1. AST Purity Guard
# ---------------------------------------------------------------------------


def test_property_service_has_zero_framework_imports() -> None:
    for filename in ("property_service.py", "_property_helpers.py", "_property_auth.py"):
        source = (SERVICES_DIR / filename).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(FORBIDDEN_PREFIXES), (
                        f"Forbidden import {alias.name!r} in {filename}"
                    )
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(FORBIDDEN_PREFIXES), (
                    f"Forbidden import from {node.module!r} in {filename}"
                )


# ---------------------------------------------------------------------------
# 2. 1st-Building Bootstrap & Building CRUD
# ---------------------------------------------------------------------------


def test_first_building_bootstrap_org_admin_and_org_unit_owner(
    db_session: Session, default_org: IamOrganization
) -> None:
    svc, _, iam_repo, crypto, pwd_svc = _make_service(db_session)
    _, owner_actor = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="owner@example.com", role="unit_owner", scope_type="organization"
    )
    _, admin_actor = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="admin@example.com", role="building_admin", scope_type="organization"
    )
    _, tenant_actor = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="tenant@example.com", role="tenant", scope_type="organization"
    )

    with pytest.raises(SiloAccessDeniedError):
        svc.create_building(tenant_actor, name="Blocked Tenant Building")

    # Org-level unit_owner can create the 1st building in an empty DB
    first = svc.create_building(
        owner_actor,
        name="Ευδόξου 26",
        address="Ευδόξου 26",
        city="Αθήνα",
        postal_code="11743",
        country_code="GR",
        has_oil_tank=True,
        reserve_fund_target=Decimal("1500.00"),
        oil_tank_capacity_liters=Decimal("3000.00"),
        oil_tank_height_cm=Decimal("150.00"),
    )
    assert first.building.name == "Ευδόξου 26"
    assert first.building.has_oil_tank is True
    assert first.building.oil_cm_to_liters == Decimal("20.0000")
    assert first.oil_tank_capacity_liters == Decimal("3000.00")
    assert first.postal_code == "11743"
    assert first.has_iban is False

    # Once a building exists, unit_owner cannot create a 2nd building or edit BUILDING_SILO
    with pytest.raises(SiloAccessDeniedError):
        svc.create_building(owner_actor, name="Second By Owner")
    with pytest.raises(SiloAccessDeniedError):
        svc.update_building(owner_actor, first.building.public_uuid, name="Hacked")

    # org_admin can create additional buildings & update existing building
    second = svc.create_building(admin_actor, name="Πατησίων 100", country_code="gr", has_oil_tank=False)
    assert second.building.has_oil_tank is False
    updated = svc.update_building(
        admin_actor,
        second.building.public_uuid,
        has_oil_tank=True,
        postal_code="11257",
        reserve_fund_target=Decimal("2000.00"),
    )
    assert updated.building.has_oil_tank is True
    assert updated.postal_code == "11257"
    assert updated.building.initial_reserve_fund == Decimal("2000.0000")


def test_saas_resource_quotas_for_buildings_and_units(
    db_session: Session, default_org: IamOrganization
) -> None:
    default_org.subscription_status = "active"
    default_org.max_buildings = 1
    default_org.max_units = 1
    db_session.commit()

    guard = SubscriptionPolicyGuard(deployment_mode="saas", now_fn=lambda: FIXED_NOW)
    svc, building_repo, iam_repo, crypto, pwd_svc = _make_service(
        db_session,
        subscription_guard=guard,
    )
    _, admin = _create_user_with_role(
        iam_repo,
        pwd_svc,
        crypto,
        org=default_org,
        email="quota_admin@example.com",
        role="building_admin",
        scope_type="organization",
    )

    building = svc.create_building(admin, name="Quota Building")
    with pytest.raises(SubscriptionRequiredError) as building_exc:
        svc.create_building(admin, name="Quota Building 2")
    assert building_exc.value.reason == "building_quota_exceeded"

    svc.create_apartment(admin, building.building.public_uuid, name="Quota Unit")
    assert len(
        building_repo.list_apartments_for_building(
            building.building.id,
            organization_id=default_org.id,
            active_only=True,
        )
    ) == 1
    assert iam_repo.get_organization_by_uuid(default_org.public_uuid).max_units == 1
    with pytest.raises(SubscriptionRequiredError) as unit_exc:
        svc.create_apartment(admin, building.building.public_uuid, name="Quota Unit 2")
    assert unit_exc.value.reason == "unit_quota_exceeded"


def test_building_country_validation_and_cross_org_zero_enumeration(
    db_session: Session, default_org: IamOrganization, second_org: IamOrganization
) -> None:
    svc, _, iam_repo, crypto, pwd_svc = _make_service(db_session)
    _, admin1 = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="a1@example.com", role="building_admin", scope_type="organization"
    )
    _, admin2 = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=second_org, email="a2@example.com", role="building_admin", scope_type="organization"
    )

    with pytest.raises(PropertyValidationError):
        svc.create_building(admin1, name="Invalid Country", country_code="XX")

    bld = svc.create_building(admin1, name="Org1 Building")
    with pytest.raises(SiloAccessDeniedError):
        svc.get_building(admin2, bld.building.public_uuid)
    with pytest.raises(SiloAccessDeniedError):
        svc.update_building(admin2, bld.building.public_uuid, name="Cross Org")


# ---------------------------------------------------------------------------
# 3. IBAN Step-Up (Password vs 2FA TOTP) & Audit Logs
# ---------------------------------------------------------------------------


def test_building_iban_step_up_password_and_totp_and_audit(
    db_session: Session, default_org: IamOrganization
) -> None:
    svc, _, iam_repo, crypto, pwd_svc = _make_service(db_session)
    admin_user, admin_no_2fa = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="nopfa@example.com", role="building_admin", scope_type="organization", password="MyPassword1!"
    )
    _, admin_2fa = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="with2fa@example.com", role="building_admin", scope_type="organization", password="MyPassword2!", enable_totp=True
    )

    # Requires current_password when 2FA is not enabled
    with pytest.raises(PropertyStepUpRequiredError):
        svc.create_building(admin_no_2fa, name="IBAN No Auth", iban="GR1601101250000000012300695")
    with pytest.raises(PropertyStepUpRequiredError):
        svc.create_building(admin_no_2fa, name="IBAN Wrong Pass", iban="GR1601101250000000012300695", current_password="Wrong")

    view = svc.create_building(
        admin_no_2fa,
        name="IBAN Building",
        iban="GR16 0110 1250 0000 0001 2300 695",
        current_password="MyPassword1!",
        ip_address="127.0.0.1",
    )
    assert view.has_iban is True
    assert view.iban_masked == "GR16*******************0695"
    assert view.building.iban_encrypted is not None
    assert "12300695" not in view.iban_masked

    # Updating name without changing IBAN does NOT require step-up
    renamed = svc.update_building(admin_no_2fa, view.building.public_uuid, name="IBAN Building Renamed")
    assert renamed.has_iban is True
    assert renamed.iban_masked == "GR16*******************0695"

    # User with 2FA enabled MUST provide TOTP code (password alone is rejected)
    with pytest.raises(PropertyStepUpRequiredError):
        svc.update_building(
            admin_2fa,
            view.building.public_uuid,
            iban="GR9608100010000001234567890",
            current_password="MyPassword2!",
        )
    with pytest.raises(PropertyStepUpRequiredError):
        svc.update_building(
            admin_2fa,
            view.building.public_uuid,
            iban="GR9608100010000001234567890",
            totp_code="000000",
        )

    valid_totp = _compute_totp(TOTP_SECRET_B32, FIXED_NOW)
    updated_iban = svc.update_building(
        admin_2fa,
        view.building.public_uuid,
        iban="GR9608100010000001234567890",
        totp_code=valid_totp,
    )
    assert updated_iban.iban_masked == "GR96*******************7890"

    # Clearing IBAN also requires step-up
    with pytest.raises(PropertyStepUpRequiredError):
        svc.update_building(admin_2fa, view.building.public_uuid, clear_iban=True)
    cleared = svc.update_building(
        admin_2fa, view.building.public_uuid, clear_iban=True, totp_code=valid_totp
    )
    assert cleared.has_iban is False
    assert cleared.iban_masked is None

    # Verify audit logs exist and never expose plaintext IBAN
    logs = iam_repo.list_audit_logs(default_org.id, entity_type="building", entity_uuid=view.building.public_uuid)
    assert len(logs) >= 4
    serialized = str([l.new_value_json for l in logs])
    assert "01101250000000012300695" not in serialized
    assert "08100010000001234567890" not in serialized


# ---------------------------------------------------------------------------
# 4. Allocation Profiles (1000‰ Rule) & Apartments
# ---------------------------------------------------------------------------


def test_allocation_profiles_1000_mills_and_apartments_country_metadata(
    db_session: Session, default_org: IamOrganization
) -> None:
    svc, _, iam_repo, crypto, pwd_svc = _make_service(db_session)
    _, admin = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="prof_admin@example.com", role="building_admin", scope_type="organization"
    )
    bld = svc.create_building(admin, name="Κτήριο Χιλιοστών", country_code="GR")

    # Invalid KAEK (must be 12 digits in GR)
    with pytest.raises(PropertyValidationError):
        svc.create_apartment(
            admin, bld.building.public_uuid, name="Α1", property_identifiers={"kaek": "12345"}
        )

    a1 = svc.create_apartment(
        admin,
        bld.building.public_uuid,
        name="Α1",
        floor="1ος",
        sqm=Decimal("85.50"),
        property_identifiers={"kaek": "123456789012", "atak": "12345678901"},
    )
    a2 = svc.create_apartment(
        admin, bld.building.public_uuid, name="Β1", floor="2ος", sqm=Decimal("100.00")
    )
    assert a1.apartment.property_identifiers == {"kaek": "123456789012", "atak": "12345678901"}

    # Duplicate apartment name -> 409 conflict
    with pytest.raises(PropertyConflictError):
        svc.create_apartment(admin, bld.building.public_uuid, name="Α1")

    # Legacy mill arguments are rejected by the apartment service contract.
    with pytest.raises(TypeError):
        svc.create_apartment(
            admin,
            bld.building.public_uuid,
            name="Ανάλογος",
            common_mills=Decimal("400"),
        )

    # per_mill must sum to 1000.0000‰
    with pytest.raises(PropertyValidationError):
        svc.create_allocation_profile(
            admin,
            bld.building.public_uuid,
            name="Θέρμανση",
            allocation_method="per_mill",
            shares=[(a1.apartment.public_uuid, Decimal("400")), (a2.apartment.public_uuid, Decimal("500"))],
        )

    prof = svc.create_allocation_profile(
        admin,
        bld.building.public_uuid,
        name="Θέρμανση",
        allocation_method="per_mill",
        is_default=True,
        shares=[(a1.apartment.public_uuid, Decimal("400")), (a2.apartment.public_uuid, Decimal("600"))],
    )
    assert len(prof.shares) == 2
    assert prof.profile.is_default is True

    # Equal profile allowed without 1000‰, but switching it to per_mill without valid shares fails
    eq_prof = svc.create_allocation_profile(
        admin, bld.building.public_uuid, name="Ισόποσα", allocation_method="equal", is_default=True
    )
    with pytest.raises(PropertyValidationError):
        svc.update_allocation_profile(
            admin, bld.building.public_uuid, eq_prof.profile.public_uuid, allocation_method="per_mill"
        )

    # Updating shares to valid 1000‰ succeeds and previous default was cleared
    profiles = svc.list_allocation_profiles(admin, bld.building.public_uuid)
    assert sum(1 for p in profiles if p.profile.is_default) == 1
    assert svc.delete_allocation_profile(admin, bld.building.public_uuid, eq_prof.profile.public_uuid) is True


# ---------------------------------------------------------------------------
# 5. Unit Owners (OWNERSHIP_SILO), Co-Ownership Types & Silo Isolation
# ---------------------------------------------------------------------------


def test_unit_owners_silo_isolation_types_percentages_and_payout_iban(
    db_session: Session, default_org: IamOrganization
) -> None:
    svc, _, iam_repo, crypto, pwd_svc = _make_service(db_session)
    _, admin = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="org_adm@example.com", role="building_admin", scope_type="organization", password="AdmPass!1"
    )
    bld = svc.create_building(admin, name="Σιλό Κτήριο")
    apt1 = svc.create_apartment(admin, bld.building.public_uuid, name="Δ1")
    apt2 = svc.create_apartment(admin, bld.building.public_uuid, name="Δ2")
    assert bld.building.id is not None and apt1.apartment.id is not None

    _, bld_admin = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="ba@example.com", role="building_admin", scope_type="building", scope_id=bld.building.id
    )
    _, owner_user_actor = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="own1@example.com", role="unit_owner", scope_type="unit", scope_id=apt1.apartment.id, password="OwnerPass!1"
    )
    _, bare_user_actor = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="bare@example.com", role="co_owner", scope_type="unit", scope_id=apt1.apartment.id, password="BarePass!1"
    )

    # Building admin has 404 Zero Access on OWNERSHIP_SILO (Unit Owners)
    with pytest.raises(SiloAccessDeniedError):
        svc.list_unit_owners(bld_admin, bld.building.public_uuid, apt1.apartment.public_uuid)
    with pytest.raises(SiloAccessDeniedError):
        svc.create_unit_owner(
            bld_admin, bld.building.public_uuid, apt1.apartment.public_uuid, full_name="Blocked", ownership_pct=Decimal("50")
        )

    # 50% full_ownership + 50% usufruct + 50% bare_ownership is valid
    o_full = svc.create_unit_owner(
        admin,
        bld.building.public_uuid,
        apt1.apartment.public_uuid,
        full_name="Μαρία Ιδιοκτήτρια",
        email="own1@example.com",
        ownership_type="full_ownership",
        ownership_pct=Decimal("50"),
        payout_iban="GR1601101250000000012300695",
        current_password="AdmPass!1",
    )
    assert o_full.has_payout_iban is True
    assert o_full.payout_iban_masked == "GR16*******************0695"
    assert o_full.email == "own1@example.com"

    o_usufruct = svc.create_unit_owner(
        owner_user_actor,
        bld.building.public_uuid,
        apt1.apartment.public_uuid,
        full_name="Επικαρπωτής",
        ownership_type="usufruct",
        ownership_pct=Decimal("50"),
    )
    o_bare = svc.create_unit_owner(
        owner_user_actor,
        bld.building.public_uuid,
        apt1.apartment.public_uuid,
        full_name="Ψιλός Κύριος",
        email="bare@example.com",
        ownership_type="bare_ownership",
        ownership_pct=Decimal("50"),
    )
    assert o_usufruct.owner.ownership_type == "usufruct"
    assert o_bare.owner.ownership_type == "bare_ownership"

    # bare_ownership co-owner cannot mutate OWNERSHIP_SILO
    with pytest.raises(SiloAccessDeniedError):
        svc.update_unit_owner(
            bare_user_actor,
            bld.building.public_uuid,
            apt1.apartment.public_uuid,
            o_bare.owner.public_uuid,
            full_name="Attempt",
        )

    # Exceeding 100% operational or legal share fails
    with pytest.raises(PropertyValidationError):
        svc.create_unit_owner(
            admin,
            bld.building.public_uuid,
            apt1.apartment.public_uuid,
            full_name="Excess Usufruct",
            ownership_type="usufruct",
            ownership_pct=Decimal("10"),
        )

    # Non-overlapping historical owner (e.g. 2020-2024) succeeds on same apartment
    o_hist = svc.create_unit_owner(
        admin,
        bld.building.public_uuid,
        apt2.apartment.public_uuid,
        full_name="Παλιός Ιδιοκτήτης",
        ownership_type="full_ownership",
        ownership_pct=Decimal("100"),
        valid_from=date(2020, 1, 1),
        valid_to=date(2024, 12, 31),
    )
    assert o_hist.owner.is_current is False
    o_curr = svc.create_unit_owner(
        admin,
        bld.building.public_uuid,
        apt2.apartment.public_uuid,
        full_name="Νέος Ιδιοκτήτης",
        ownership_type="full_ownership",
        ownership_pct=Decimal("100"),
        valid_from=date(2025, 1, 1),
    )
    assert o_curr.owner.is_current is True

    # unit_owner on apt1 can update identifiers on apt1, but NOT building-level fields or apt2
    upd_apt1 = svc.update_apartment(
        owner_user_actor,
        bld.building.public_uuid,
        apt1.apartment.public_uuid,
        property_identifiers={"kaek": "123456789012"},
    )
    assert upd_apt1.apartment.property_identifiers == {"kaek": "123456789012"}
    with pytest.raises(TypeError):
        svc.update_apartment(
            owner_user_actor,
            bld.building.public_uuid,
            apt1.apartment.public_uuid,
            heating_mills=Decimal("999"),
        )
    with pytest.raises(SiloAccessDeniedError):
        svc.list_unit_owners(owner_user_actor, bld.building.public_uuid, apt2.apartment.public_uuid)

    # Unit owner deletion & audit check
    assert svc.delete_unit_owner(admin, bld.building.public_uuid, apt2.apartment.public_uuid, o_hist.owner.public_uuid) is True
    owner_logs = iam_repo.list_audit_logs(default_org.id, entity_type="unit_owner")
    assert len(owner_logs) >= 5
