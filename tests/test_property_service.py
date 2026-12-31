"""Unit, 3-Silo security, IBAN step-up, and AST purity tests for ``PropertyService``."""

from __future__ import annotations

import ast
import base64
import hashlib
import hmac
import json
import struct
import zoneinfo
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.countries import CountryPackValidationError, CountryRegistry, registry
from app.db.models import IamOrganization
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam._auth_helpers import TEST_ARGON2_MEMORY_COST, TEST_ARGON2_PARALLELISM, TEST_ARGON2_TIME_COST, Argon2PasswordService
from app.iam.crypto import FieldCryptoService
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.step_up import StepUpRequiredError, verify_step_up_auth
from app.iam.subscription_guard import SubscriptionPolicyGuard, SubscriptionRequiredError
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository, SQLAlchemyLedgerRepository
from app.services.platform_org_service import PlatformOrgNotFoundError, PlatformOrgService, PlatformOrgValidationError
from app.services.property_service import (
    JurisdictionChangeRequest,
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
    now_fn: Callable[[], datetime] = lambda: FIXED_NOW,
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
        now_fn=now_fn,
    )
    return svc, building_repo, iam_repo, crypto, pwd_svc


@pytest.fixture(scope="module", autouse=True)
def local_property_time_zones(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    root = tmp_path_factory.mktemp("property_zones")
    zones = {"Europe/Athens": 2, "Test/East": 9, "Test/West": -5}
    for key, offset in zones.items():
        path = root.joinpath(*key.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(
            struct.pack(">4sc15x6I", b"TZif", b"\0", 0, 0, 0, 0, 1, 4)
            + struct.pack(">iBB", offset * 3600, 0, 0) + b"TST\0"
        )
    original_path = zoneinfo.TZPATH
    zoneinfo.ZoneInfo.clear_cache(only_keys=zones)
    zoneinfo.reset_tzpath([str(root), *original_path])
    try:
        yield
    finally:
        zoneinfo.ZoneInfo.clear_cache(only_keys=zones)
        zoneinfo.reset_tzpath(original_path)


@pytest.fixture
def jurisdiction_packs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    base = json.loads((registry.COUNTRIES_DIR / "gr.json").read_text(encoding="utf-8"))
    (tmp_path / "gr.json").write_text(json.dumps(base), encoding="utf-8")
    synthetic = dict(base, country_code="XA", base_currency="KWD", rental_policies=[
        {
            "policy_version": version, "contract_category": "residential", "subdivision": subdivision,
            "effective_from": start, **({"effective_to": end} if end else {}), "rent": {"time_zone": zone},
        }
        for version, subdivision, start, end, zone in (
            ("xa-north-v1", "XA-N", "2025-01-01", "2026-12-15", "Test/East"),
            ("xa-north-v2", "XA-N", "2026-12-15", None, "Test/East"),
            ("xa-south-v1", "XA-S", "2025-01-01", None, "Test/West"),
        )
    ], property_address_rules=[
        {"city": "Northport", "subdivision": "XA-N"},
        {"city": "Southport", "subdivision": "XA-S"},
        {"postal_code_prefix": "20", "subdivision": "XA-N"},
        {"postal_code_prefix": "20", "subdivision": "XA-S"},
        {"postal_code_prefix": "90", "subdivision": "XA-S"},
    ])
    path = tmp_path / "xa.json"
    path.write_text(json.dumps(synthetic), encoding="utf-8")
    monkeypatch.setattr(registry, "COUNTRIES_DIR", tmp_path)
    CountryRegistry.load.cache_clear()
    try:
        yield path
    finally:
        CountryRegistry.load.cache_clear()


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
    for filename in ("property_service.py", "_property_buildings.py", "_property_jurisdiction.py",
                     "_property_linking.py", "_property_helpers.py", "_property_auth.py", "platform_org_service.py"):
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


def test_platform_admin_creates_and_changes_property_defaults_without_rewriting_buildings(
    db_session: Session, default_org: IamOrganization, jurisdiction_packs: Path,
) -> None:
    svc, building_repo, iam_repo, crypto, pwd_svc = _make_service(db_session)
    _, org_admin = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="org-admin@example.com", role="org_admin",
    )
    platform_admin = iam_repo.create_user(IamUserRecord(email="platform@example.com", is_platform_admin=True))
    organizations = PlatformOrgService(iam_repo, building_repo, now_fn=lambda: FIXED_NOW)
    inputs = dict(name="Regional Portfolio", initial_admin_email="portfolio-admin@example.com", property_country_code=" xa ")
    with pytest.raises(PlatformOrgNotFoundError):
        organizations.create_organization(org_admin, **inputs)
    with pytest.raises(PlatformOrgValidationError, match="Select a property subdivision"):
        organizations.create_organization(platform_admin, **inputs)
    with pytest.raises(PlatformOrgValidationError, match="supported property time zone"):
        organizations.create_organization(platform_admin, **inputs, property_subdivision="XA-N", property_time_zone="Test/West")
    assert iam_repo.get_user_by_email(inputs["initial_admin_email"]) is None
    assert {org.id for org in iam_repo.list_organizations()} == {default_org.id}

    org = organizations.create_organization(
        platform_admin, **inputs, property_subdivision="xa-n", allow_multi_country=True,
    ).organization
    assert (org.property_country_code, org.property_subdivision, org.property_time_zone, org.allow_multi_country) == (
        "XA", "XA-N", "Test/East", True,
    )
    actor = ActorContext(user_uuid=platform_admin.public_uuid, organization_uuid=org.public_uuid, active_role="org_admin")
    building = svc.create_building(actor, name="Inherited Building").building
    assert (building.country_code, building.subdivision, building.time_zone, building.base_currency) == (
        "XA", "XA-N", "Test/East", "KWD",
    )
    assert building.policy_version == "xa-north-v1"
    assert building.jurisdiction_source == "organization"
    organizations.update_organization(platform_admin, org.public_uuid, property_country_code="GR", allow_multi_country=False)
    assert svc.get_building(actor, building.public_uuid).building == building
    assert svc.create_building(actor, name="New Defaults").building.country_code == "GR"
    org_logs = {log.action: log for log in iam_repo.list_audit_logs(org.id, entity_type="organization")}
    assert org_logs["platform_org_created"].new_value_json["property_country_code"] == "XA"
    assert org_logs["platform_org_updated"].old_value_json["property_time_zone"] == "Test/East"
    assert org_logs["platform_org_updated"].new_value_json["property_time_zone"] == "Europe/Athens"


def test_address_resolves_subdivision_and_ambiguity_from_installed_pack(
    db_session: Session, default_org: IamOrganization, jurisdiction_packs: Path,
) -> None:
    svc, _, iam_repo, crypto, pwd_svc = _make_service(
        db_session, now_fn=lambda: datetime(2026, 12, 14, 22, tzinfo=timezone.utc),
    )
    org = iam_repo.get_organization_by_uuid(default_org.public_uuid)
    iam_repo.update_organization(replace(org, property_country_code="XA", property_subdivision="XA-S", property_time_zone="Test/West"))
    _, actor = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="regional@example.com", role="building_admin",
    )
    with pytest.raises(PropertyValidationError, match="address is ambiguous"):
        svc.create_building(actor, name="Ambiguous", postal_code="20 800")
    with pytest.raises(PropertyValidationError, match="different property jurisdictions"):
        svc.create_building(actor, name="Conflicting", city="Northport", postal_code="90000")
    with pytest.raises(PropertyValidationError, match="conflicts with the address"):
        svc.create_building(actor, name="Conflicting selection", postal_code="90000", subdivision="XA-N")

    clarified = svc.create_building(actor, name="Clarified", postal_code="20800", subdivision="xa-n").building
    resolved = svc.create_building(actor, name="Resolved", city=" northport ", postal_code="20-800").building
    for building in (clarified, resolved):
        assert (building.country_code, building.subdivision, building.time_zone) == ("XA", "XA-N", "Test/East")
        assert building.jurisdiction_source == "address"
        assert building.jurisdiction_effective_from == date(2026, 12, 15)
        assert building.policy_version == "xa-north-v2"
    with pytest.raises(PropertyValidationError, match="requires a jurisdiction change preview"):
        svc.update_building(actor, resolved.public_uuid, city="Southport", postal_code="90000")
    assert svc.get_building(actor, resolved.public_uuid).building == resolved


def test_country_override_requires_opt_in_and_writable_org_admin(
    db_session: Session, default_org: IamOrganization, jurisdiction_packs: Path,
) -> None:
    svc, _, iam_repo, crypto, pwd_svc = _make_service(db_session)
    _, admin = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="admin@example.com", role="org_admin",
    )
    _, building_admin = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="build-admin@example.com", role="building_admin",
    )
    inputs = dict(name="Foreign", country_code="XA", postal_code="90000")
    with pytest.raises(SiloAccessDeniedError):
        svc.create_building(admin, **inputs)
    org = iam_repo.get_organization_by_uuid(default_org.public_uuid)
    iam_repo.update_organization(replace(org, allow_multi_country=True))
    _, read_only = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="read-only@example.com", role="org_admin", is_read_only=True,
    )
    forged_role = building_admin.model_copy(update={"active_role": "org_admin"})
    for actor in (building_admin, forged_role, read_only):
        with pytest.raises(SiloAccessDeniedError):
            svc.create_building(actor, **inputs)
    created = svc.create_building(admin, **inputs).building
    assert (created.country_code, created.subdivision, created.jurisdiction_source) == ("XA", "XA-S", "override")
    assert created.base_currency == "KWD"


def test_jurisdiction_preview_revalidates_date_and_revision_and_keeps_financial_history(
    db_session: Session, default_org: IamOrganization, second_org: IamOrganization, jurisdiction_packs: Path,
) -> None:
    now = FIXED_NOW
    svc, repo, iam_repo, crypto, pwd_svc = _make_service(db_session, now_fn=lambda: now)
    for org in (default_org, second_org):
        persisted = iam_repo.get_organization_by_uuid(org.public_uuid)
        iam_repo.update_organization(replace(persisted, allow_multi_country=True))
    _, admin = _create_user_with_role(iam_repo, pwd_svc, crypto, org=default_org, email="admin@example.com", role="org_admin")
    _, other_admin = _create_user_with_role(iam_repo, pwd_svc, crypto, org=second_org, email="other@example.com", role="org_admin")
    _, building_admin = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="build@example.com", role="building_admin",
    )
    building = svc.create_building(admin, name="Current", city="Athens").building
    uuid = building.public_uuid
    ledger = SQLAlchemyLedgerRepository(db_session)
    old_charge = ledger.get_or_create_statement(building.id, 2026, 11, organization_id=default_org.id)
    old_charge = ledger.update_statement_status(
        old_charge.public_uuid, "issued", total_amount=Decimal("135.25"), issued_at=FIXED_NOW,
        organization_id=default_org.id,
    )
    request = JurisdictionChangeRequest(date(2026, 12, 15), country_code="XA", city="Northport", postal_code="20800")
    for actor in (building_admin, other_admin):
        with pytest.raises(SiloAccessDeniedError):
            svc.preview_building_jurisdiction_change(actor, uuid, request)
    with pytest.raises(PropertyValidationError, match="requires a jurisdiction change preview"):
        svc.update_building(admin, uuid, country_code="XA")

    preview = svc.preview_building_jurisdiction_change(admin, uuid, request)
    assert preview.differences["jurisdiction_effective_from"] == ("2026-12-14", "2026-12-15")
    assert preview.differences["base_currency"] == ("EUR", "KWD")
    assert preview.proposed.policy_version == "xa-north-v2"
    assert svc.get_building(admin, uuid).building == building
    assert [log.action for log in iam_repo.list_audit_logs(default_org.id, entity_uuid=uuid)] == ["building_created"]
    with pytest.raises(PropertyValidationError, match="on its local effective date"):
        svc.confirm_building_jurisdiction_change(admin, uuid, preview)

    svc.update_building(admin, uuid, name="Renamed")
    assert repo.update_building(building, organization_id=default_org.id, expected_updated_at=building.updated_at) is None
    with pytest.raises(PropertyConflictError, match="changed after the jurisdiction preview"):
        svc.confirm_building_jurisdiction_change(admin, uuid, preview)
    preview = svc.preview_building_jurisdiction_change(admin, uuid, request)
    now = datetime(2026, 12, 14, 22, tzinfo=timezone.utc)
    with pytest.raises(PropertyConflictError, match="jurisdiction changed after the preview"):
        svc.confirm_building_jurisdiction_change(admin, uuid, replace(preview, proposed=preview.current))
    persisted_org = iam_repo.get_organization_by_uuid(default_org.public_uuid)
    iam_repo.update_organization(replace(persisted_org, allow_multi_country=False))
    with pytest.raises(SiloAccessDeniedError):
        svc.confirm_building_jurisdiction_change(admin, uuid, preview)
    iam_repo.update_organization(replace(persisted_org, allow_multi_country=True))
    confirmed = svc.confirm_building_jurisdiction_change(admin, uuid, preview, ip_address="127.0.0.1")
    assert confirmed.building.name == "Renamed"
    assert (confirmed.building.city, confirmed.postal_code) == ("Northport", "20800")
    assert confirmed.building.jurisdiction_effective_from == request.effective_from
    assert ledger.get_statement_by_uuid(old_charge.public_uuid, organization_id=default_org.id) == old_charge
    logs = iam_repo.list_audit_logs(default_org.id, entity_uuid=uuid, action="building_jurisdiction_changed")
    assert len(logs) == 1
    assert logs[0].old_value_json == preview.current.audit_values()
    assert logs[0].new_value_json == preview.proposed.audit_values()
    assert logs[0].ip_address == "127.0.0.1"
    with pytest.raises(PropertyConflictError):
        svc.confirm_building_jurisdiction_change(admin, uuid, preview)


def test_pack_validates_jurisdictions_in_local_address_rules(jurisdiction_packs: Path) -> None:
    pack = json.loads(jurisdiction_packs.read_text(encoding="utf-8"))
    pack["property_address_rules"][0]["subdivision"] = "XA-UNKNOWN"
    jurisdiction_packs.write_text(json.dumps(pack), encoding="utf-8")
    with pytest.raises(CountryPackValidationError, match="references an unknown rental jurisdiction"):
        CountryRegistry.load("XA")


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
        iam_repo, pwd_svc, crypto, org=default_org, email="org_adm@example.com", role="org_admin", scope_type="organization", password="AdmPass!1"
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
        occupant_count=3,
        property_identifiers={"kaek": "123456789012", "atak": "12345678901", "property_number": "A1"},
    )
    assert upd_apt1.apartment.occupant_count == 3
    assert upd_apt1.apartment.property_identifiers == {
        "kaek": "123456789012", "atak": "12345678901", "property_number": "A1",
    }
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


# ---------------------------------------------------------------------------
# 6. Submeter Profile Rules & Unified Method Validation (Step 12)
# ---------------------------------------------------------------------------


def test_submeter_profile_rules_and_legacy_metered_rejection(
    db_session: Session, default_org: IamOrganization
) -> None:
    svc, _, iam_repo, crypto, pwd_svc = _make_service(db_session)
    _, admin = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="sub_adm@example.com", role="building_admin", scope_type="organization"
    )
    b1 = svc.create_building(admin, name="Κτήριο Α", country_code="GR")
    b2 = svc.create_building(admin, name="Κτήριο Β", country_code="GR")
    a1 = svc.create_apartment(admin, b1.building.public_uuid, name="4ος")
    a2 = svc.create_apartment(admin, b1.building.public_uuid, name="Γκαρσονιέρα")
    other_apt = svc.create_apartment(admin, b2.building.public_uuid, name="Ξένο")

    # Legacy 'metered' method is rejected on create
    with pytest.raises(PropertyValidationError, match="submeter"):
        svc.create_allocation_profile(
            admin, b1.building.public_uuid, name="Old Metered", allocation_method="metered"
        )

    # Invalid default_collection_mode is rejected
    with pytest.raises(PropertyValidationError, match="default_collection_mode"):
        svc.create_allocation_profile(
            admin,
            b1.building.public_uuid,
            name="Bad Mode",
            allocation_method="submeter",
            default_collection_mode="invalid",
        )

    # Submeter rejects closed_unit_owner_pct and shares
    with pytest.raises(PropertyValidationError, match="closed_unit_owner_pct"):
        svc.create_allocation_profile(
            admin,
            b1.building.public_uuid,
            name="Gas Closed",
            allocation_method="submeter",
            closed_unit_owner_pct=Decimal("30.00"),
            participants=[a1.apartment.public_uuid],
        )
    with pytest.raises(PropertyValidationError, match="participants"):
        svc.create_allocation_profile(
            admin,
            b1.building.public_uuid,
            name="Gas Shares",
            allocation_method="submeter",
            shares=[(a1.apartment.public_uuid, Decimal("100"))],
        )

    # Submeter rejects duplicate apartments, foreign-building apartments, and legacy reading keys
    with pytest.raises(PropertyValidationError, match="Duplicate"):
        svc.create_allocation_profile(
            admin,
            b1.building.public_uuid,
            name="Gas Dup",
            allocation_method="submeter",
            participants=[a1.apartment.public_uuid, a1.apartment.public_uuid],
        )
    with pytest.raises(PropertyValidationError, match="does not belong"):
        svc.create_allocation_profile(
            admin,
            b1.building.public_uuid,
            name="Gas Other Bldg",
            allocation_method="submeter",
            participants=[a1.apartment.public_uuid, other_apt.apartment.public_uuid],
        )
    for forbidden_key, forbidden_val in (
        ("previous_reading", Decimal("10")),
        ("current_reading", Decimal("20")),
        ("rollover_max", Decimal("9999")),
        ("share_value", Decimal("500")),
        ("closed_unit_owner_pct", Decimal("30")),
    ):
        with pytest.raises(PropertyValidationError, match=forbidden_key):
            svc.create_allocation_profile(
                admin,
                b1.building.public_uuid,
                name="Gas Forbidden",
                allocation_method="submeter",
                participants=[{"apartment_uuid": a1.apartment.public_uuid, forbidden_key: forbidden_val}],
            )

    # Valid submeter profile with unique selected apartments and standalone default
    gas = svc.create_allocation_profile(
        admin,
        b1.building.public_uuid,
        name="Φυσικό Αέριο",
        allocation_method="submeter",
        default_collection_mode="standalone",
        participants=[a1.apartment.public_uuid, {"apartment_uuid": a2.apartment.public_uuid, "is_active": True}],
    )
    assert gas.profile.allocation_method == "submeter"
    assert gas.profile.default_collection_mode == "standalone"
    assert gas.profile.shares == ()
    assert {p.apartment_id for p in gas.profile.participants} == {a1.apartment.id, a2.apartment.id}

    # Updating submeter to 'metered' or setting closed_unit_owner_pct is rejected
    with pytest.raises(PropertyValidationError, match="submeter"):
        svc.update_allocation_profile(
            admin, b1.building.public_uuid, gas.profile.public_uuid, allocation_method="metered"
        )
    with pytest.raises(PropertyValidationError, match="closed_unit_owner_pct"):
        svc.update_allocation_profile(
            admin, b1.building.public_uuid, gas.profile.public_uuid, closed_unit_owner_pct=Decimal("25")
        )

    # Updating participants replaces them cleanly
    gas_updated = svc.update_allocation_profile(
        admin,
        b1.building.public_uuid,
        gas.profile.public_uuid,
        participants=[a2.apartment.public_uuid],
    )
    assert [p.apartment_id for p in gas_updated.profile.participants] == [a2.apartment.id]

    # Non-submeter profile rejects reading keys on shares and participants
    with pytest.raises(PropertyValidationError, match="previous_reading"):
        svc.create_allocation_profile(
            admin,
            b1.building.public_uuid,
            name="Mills Readings",
            allocation_method="per_mill",
            shares=[{"apartment_uuid": a1.apartment.public_uuid, "share_value": Decimal("1000"), "previous_reading": Decimal("1")}],
        )
    with pytest.raises(PropertyValidationError, match="submeter"):
        svc.create_allocation_profile(
            admin,
            b1.building.public_uuid,
            name="Mills Participants",
            allocation_method="per_mill",
            participants=[a1.apartment.public_uuid],
        )

    # Switching from submeter -> per_mill clears participants and validates 1000‰
    with pytest.raises(PropertyValidationError, match="1000.0000"):
        svc.update_allocation_profile(
            admin, b1.building.public_uuid, gas.profile.public_uuid, allocation_method="per_mill"
        )
    switched = svc.update_allocation_profile(
        admin,
        b1.building.public_uuid,
        gas.profile.public_uuid,
        allocation_method="per_mill",
        default_collection_mode="common_charges",
        closed_unit_owner_pct=Decimal("30"),
        shares=[(a1.apartment.public_uuid, Decimal("600")), (a2.apartment.public_uuid, Decimal("400"))],
    )
    assert switched.profile.allocation_method == "per_mill"
    assert switched.profile.default_collection_mode == "common_charges"
    assert switched.profile.participants == ()
    assert len(switched.shares) == 2

    # Switching back to submeter clears shares
    switched_back = svc.update_allocation_profile(
        admin,
        b1.building.public_uuid,
        gas.profile.public_uuid,
        allocation_method="submeter",
        participants=[a1.apartment.public_uuid, a2.apartment.public_uuid],
    )
    assert switched_back.profile.allocation_method == "submeter"
    assert switched_back.profile.shares == ()
    assert len(switched_back.profile.participants) == 2


# ---------------------------------------------------------------------------
# 7. Occupancy Periods, Owner Contacts, Join Codes & Opt-in Discovery
# ---------------------------------------------------------------------------


def test_occupancy_periods_crud_and_overlap_validation(
    db_session: Session, default_org: IamOrganization
) -> None:
    svc, _, iam_repo, crypto, pwd_svc = _make_service(db_session)
    _, admin = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="occ_adm@example.com", role="org_admin", scope_type="organization"
    )
    bld = svc.create_building(admin, name="Κτήριο Κατοίκησης", post_issue_correction_mode="carryover_adjustment")
    assert bld.building.post_issue_correction_mode == "carryover_adjustment"
    apt = svc.create_apartment(admin, bld.building.public_uuid, name="Α1")

    # Update post_issue_correction_mode & invalid mode rejected
    updated_bld = svc.update_building(admin, bld.building.public_uuid, post_issue_correction_mode="reissue")
    assert updated_bld.building.post_issue_correction_mode == "reissue"
    with pytest.raises(PropertyValidationError, match="post_issue_correction_mode"):
        svc.update_building(admin, bld.building.public_uuid, post_issue_correction_mode="invalid")

    # Owner contact fields persisted on create and update
    owner = svc.create_unit_owner(
        admin,
        bld.building.public_uuid,
        apt.apartment.public_uuid,
        full_name="Γιάννης Ιδιοκτήτης",
        ownership_pct=Decimal("100"),
        contact_email="owner-contact@example.com",
        contact_phone="+302101234567",
        postal_address="Αθήνα 100",
        preferred_delivery="email",
    )
    assert owner.owner.contact_email == "owner-contact@example.com"
    assert owner.owner.contact_phone == "+302101234567"
    assert owner.owner.postal_address == "Αθήνα 100"
    assert owner.owner.preferred_delivery == "email"

    owner_upd = svc.update_unit_owner(
        admin,
        bld.building.public_uuid,
        apt.apartment.public_uuid,
        owner.owner.public_uuid,
        preferred_delivery="messaging",
    )
    assert owner_upd.owner.preferred_delivery == "messaging"

    # Create first occupancy period (closed range)
    p1 = svc.create_occupancy_period(
        admin,
        bld.building.public_uuid,
        apt.apartment.public_uuid,
        status="occupied",
        valid_from=date(2026, 1, 1),
        valid_to=date(2026, 6, 30),
        occupant_display_name="Νίκος Παπαδάκης",
        contact_email="nikos@example.com",
        preferred_delivery="email",
    )
    assert p1.status == "occupied"
    assert p1.occupant_display_name == "Νίκος Παπαδάκης"

    # Overlapping inclusive boundary rejected (2026-06-30)
    with pytest.raises(PropertyConflictError, match="overlaps"):
        svc.create_occupancy_period(
            admin,
            bld.building.public_uuid,
            apt.apartment.public_uuid,
            status="vacant",
            valid_from=date(2026, 6, 30),
        )

    # Non-overlapping period starting next day succeeds
    p2 = svc.create_occupancy_period(
        admin,
        bld.building.public_uuid,
        apt.apartment.public_uuid,
        status="vacant",
        valid_from=date(2026, 7, 1),
    )
    assert len(svc.list_occupancy_periods(admin, bld.building.public_uuid, apt.apartment.public_uuid)) == 2

    # Updating p2 self does not conflict; extending backward into p1 conflicts
    p2_upd = svc.update_occupancy_period(
        admin,
        bld.building.public_uuid,
        apt.apartment.public_uuid,
        p2.public_uuid,
        status="owner_occupied",
        occupant_display_name="Γιάννης",
    )
    assert p2_upd.status == "owner_occupied"
    with pytest.raises(PropertyConflictError, match="overlaps"):
        svc.update_occupancy_period(
            admin,
            bld.building.public_uuid,
            apt.apartment.public_uuid,
            p2.public_uuid,
            valid_from=date(2026, 6, 15),
        )

    # Delete succeeds
    assert svc.delete_occupancy_period(admin, bld.building.public_uuid, apt.apartment.public_uuid, p1.public_uuid) is True
    assert len(svc.list_occupancy_periods(admin, bld.building.public_uuid, apt.apartment.public_uuid)) == 1


def test_unit_join_codes_issue_redeem_expiry_and_double_use(
    db_session: Session, default_org: IamOrganization, second_org: IamOrganization
) -> None:
    now = FIXED_NOW
    svc, _, iam_repo, crypto, pwd_svc = _make_service(db_session, now_fn=lambda: now)
    _, admin = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="jc_adm@example.com", role="building_admin", scope_type="organization"
    )
    owner_user, owner_actor = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=second_org, email="jc_owner@example.com", role="unit_owner", scope_type="organization"
    )
    bld = svc.create_building(admin, name="Κτήριο Κωδικών")
    apt = svc.create_apartment(admin, bld.building.public_uuid, name="Β2")

    # Issue code & redeem
    issued = svc.create_unit_join_code(admin, bld.building.public_uuid, apt.apartment.public_uuid, expires_in_days=7)
    assert issued.code
    redeemed = svc.redeem_unit_join_code(owner_actor, code=issued.code)
    assert redeemed.organization_uuid == default_org.public_uuid
    assert redeemed.building_uuid == bld.building.public_uuid
    assert redeemed.apartment_uuid == apt.apartment.public_uuid
    assert redeemed.granted_role == "unit_owner"
    assert redeemed.role_created is True

    # Role was actually granted in target org for that unit
    roles = iam_repo.list_active_user_roles(owner_user.id, organization_id=default_org.id, as_of=now)
    assert any(r.role == "unit_owner" and r.scope_type == "unit" and r.scope_id == apt.apartment.id for r in roles)

    # Double use rejected
    with pytest.raises(PropertyConflictError, match="already been used"):
        svc.redeem_unit_join_code(owner_actor, code=issued.code)

    # Expired code rejected
    exp_issued = svc.create_unit_join_code(admin, bld.building.public_uuid, apt.apartment.public_uuid, expires_in_days=1)
    now = datetime(2026, 12, 20, 10, 0, 0, tzinfo=timezone.utc)
    with pytest.raises(PropertyConflictError, match="expired"):
        svc.redeem_unit_join_code(owner_actor, code=exp_issued.code)

    # Unknown code returns Zero Enumeration 404
    with pytest.raises(SiloAccessDeniedError):
        svc.redeem_unit_join_code(owner_actor, code="nonexistent-code-xyz")


def test_opt_in_address_discovery_zero_enumeration_and_link_requests(
    db_session: Session, default_org: IamOrganization, second_org: IamOrganization
) -> None:
    svc, _, iam_repo, crypto, pwd_svc = _make_service(db_session)
    _, admin1 = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=default_org, email="disc_adm1@example.com", role="building_admin", scope_type="organization"
    )
    owner_user, owner2 = _create_user_with_role(
        iam_repo, pwd_svc, crypto, org=second_org, email="disc_own2@example.com", role="unit_owner", scope_type="organization"
    )
    bld = svc.create_building(
        admin1, name="Κρυφό Κτήριο", address="Ευδόξου 26", postal_code="11743", city="Αθήνα"
    )
    apt = svc.create_apartment(admin1, bld.building.public_uuid, name="Δ1")

    # By default allow_address_discovery is False -> match_found=False
    hidden = svc.discover_building_by_address(
        owner2, address="ευδοξου 26", postal_code="11743", city="αθηνα"
    )
    assert hidden.match_found is False
    assert hidden.request_token is None

    # Enable opt-in address discovery on org1
    org1 = iam_repo.get_organization_by_uuid(default_org.public_uuid)
    iam_repo.update_organization(replace(org1, allow_address_discovery=True))

    # Discovery returns ONLY match_found + opaque token (no names/UUIDs in token)
    found = svc.discover_building_by_address(
        owner2, address="ΕΥΔΟΞΟΥ 26,", postal_code="11743", city="Αθηνα"
    )
    assert found.match_found is True
    assert found.request_token is not None
    assert "Κρυφό Κτήριο" not in found.request_token
    assert bld.building.public_uuid not in found.request_token

    from starlette.requests import Request

    from app.routers.buildings import create_building_link_request
    from app.schemas.property import BuildingLinkRequestCreate

    # The requester's receipt must not expose the matched workspace or building.
    receipt = create_building_link_request(
        Request({"type": "http"}),
        BuildingLinkRequestCreate(request_token=found.request_token, apartment_label="Δ1"),
        owner2, db_session, svc,
    )
    assert receipt.model_dump() == {"public_uuid": receipt.public_uuid, "status": "pending"}

    # Non-admin in second_org cannot list org1 link requests
    with pytest.raises(SiloAccessDeniedError):
        svc.list_link_requests(owner2, bld.building.public_uuid)

    # Admin1 lists and approves link request, linking requester to apartment
    listed = svc.list_link_requests(admin1, bld.building.public_uuid, status="pending")
    assert len(listed) == 1
    decided = svc.decide_link_request(
        admin1,
        bld.building.public_uuid,
        receipt.public_uuid,
        decision="approved",
        apartment_uuid=apt.apartment.public_uuid,
    )
    assert decided.request.status == "approved"
    roles = iam_repo.list_active_user_roles(owner_user.id, organization_id=default_org.id, as_of=FIXED_NOW)
    assert any(r.role == "unit_owner" and r.scope_type == "unit" and r.scope_id == apt.apartment.id for r in roles)

    # Re-deciding an already approved request raises 409
    with pytest.raises(PropertyConflictError, match="already"):
        svc.decide_link_request(
            admin1, bld.building.public_uuid, receipt.public_uuid, decision="rejected"
        )
