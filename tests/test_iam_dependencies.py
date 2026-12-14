from __future__ import annotations

from collections.abc import Iterator
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.database import get_db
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
    MAGIC_LINK_HEADER_NAME,
    SESSION_COOKIE_NAME,
    AccessMode,
    ActorContext,
    DataSilo,
    LocalBuiltInAuthProvider,
    PolicyDecision,
    SiloPolicyEngine,
    get_auth_provider,
    get_building_repository,
    get_current_actor,
    get_iam_repository,
    get_silo_policy_engine,
    require_insurance_silo_access,
    require_silo_access,
)
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository


@pytest.fixture()
def iam_client(db_engine: Engine) -> Iterator[TestClient]:
    """Build an isolated FastAPI TestClient wired with the real IAM dependency chain."""
    test_app = FastAPI()

    @test_app.get("/_test/actor")
    def read_actor(actor: ActorContext = Depends(get_current_actor)) -> dict:
        return actor.model_dump()

    @test_app.get("/_test/building/{building_uuid}")
    def read_building_silo(
        building_uuid: str,
        decision: PolicyDecision = Depends(require_silo_access(DataSilo.BUILDING_SILO, AccessMode.READ)),
    ) -> dict:
        return {"building_uuid": building_uuid, "decision": _decision_dict(decision)}

    @test_app.post("/_test/building/{building_uuid}")
    def write_building_silo(
        building_uuid: str,
        decision: PolicyDecision = Depends(require_silo_access(DataSilo.BUILDING_SILO, AccessMode.WRITE)),
    ) -> dict:
        return {"building_uuid": building_uuid, "decision": _decision_dict(decision)}

    @test_app.get("/_test/ownership/{apartment_uuid}")
    def read_ownership_silo(
        apartment_uuid: str,
        decision: PolicyDecision = Depends(require_silo_access(DataSilo.OWNERSHIP_SILO, AccessMode.READ)),
    ) -> dict:
        return {"apartment_uuid": apartment_uuid, "decision": _decision_dict(decision)}

    @test_app.post("/_test/ownership/{apartment_uuid}")
    def write_ownership_silo(
        apartment_uuid: str,
        decision: PolicyDecision = Depends(require_silo_access(DataSilo.OWNERSHIP_SILO, AccessMode.WRITE)),
    ) -> dict:
        return {"apartment_uuid": apartment_uuid, "decision": _decision_dict(decision)}

    @test_app.get("/_test/tenancy/{lease_uuid}")
    def read_tenancy_silo(
        lease_uuid: str,
        decision: PolicyDecision = Depends(require_silo_access(DataSilo.TENANCY_SILO, AccessMode.READ)),
    ) -> dict:
        return {"lease_uuid": lease_uuid, "decision": _decision_dict(decision)}

    @test_app.post("/_test/tenancy/{lease_uuid}")
    def write_tenancy_silo(
        lease_uuid: str,
        decision: PolicyDecision = Depends(
            require_silo_access(DataSilo.TENANCY_SILO, AccessMode.WRITE, required_action="submit_payment")
        ),
    ) -> dict:
        return {"lease_uuid": lease_uuid, "decision": _decision_dict(decision)}

    @test_app.get("/_test/query-ownership")
    def read_ownership_by_query(
        decision: PolicyDecision = Depends(
            require_silo_access(DataSilo.OWNERSHIP_SILO, AccessMode.READ, apartment_uuid_param="unit_uuid")
        ),
    ) -> dict:
        return {"decision": _decision_dict(decision)}

    @test_app.get("/_test/insurance/read")
    def read_insurance(
        decision: PolicyDecision = Depends(require_insurance_silo_access(AccessMode.READ)),
    ) -> dict:
        return {"decision": _decision_dict(decision)}

    @test_app.post("/_test/insurance/write")
    def write_insurance(
        decision: PolicyDecision = Depends(require_insurance_silo_access(AccessMode.WRITE)),
    ) -> dict:
        return {"decision": _decision_dict(decision)}

    @test_app.get("/_test/insurance/ownership-only")
    def read_ownership_insurance(
        decision: PolicyDecision = Depends(
            require_insurance_silo_access(AccessMode.READ, expected_silo=DataSilo.OWNERSHIP_SILO)
        ),
    ) -> dict:
        return {"decision": _decision_dict(decision)}

    TestingSessionLocal = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    def override_get_db() -> Iterator[Session]:
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    test_app.dependency_overrides[get_db] = override_get_db
    with TestClient(test_app) as client:
        yield client


def test_auth_provider_factory_env_selection(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = get_iam_repository(db_session)
    assert isinstance(repo, SQLAlchemyIAMRepository)

    monkeypatch.delenv("AUTH_PROVIDER", raising=False)
    assert isinstance(get_auth_provider(repo), LocalBuiltInAuthProvider)

    monkeypatch.setenv("AUTH_PROVIDER", "LOCAL")
    assert isinstance(get_auth_provider(repo), LocalBuiltInAuthProvider)

    monkeypatch.setenv("AUTH_PROVIDER", "oidc")
    with pytest.raises(NotImplementedError):
        get_auth_provider(repo)

    monkeypatch.setenv("AUTH_PROVIDER", "unknown_provider")
    with pytest.raises(ValueError, match="Unsupported AUTH_PROVIDER"):
        get_auth_provider(repo)


def test_get_current_actor_cookie_and_revocation_flow(
    db_session: Session,
    default_org: IamOrganization,
    iam_client: TestClient,
) -> None:
    # 1. Missing credentials -> 401
    missing_resp = iam_client.get("/_test/actor")
    assert missing_resp.status_code == 401
    assert missing_resp.headers.get("www-authenticate") == "Bearer"

    # 2. Seed user, role, and active session
    repo = SQLAlchemyIAMRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(repo)
    user = repo.create_user(
        IamUserRecord(
            email="admin@example.com",
            password_hash=provider.hash_password("AdminSecret#2026"),
            ui_language="el",
            reporting_currency="EUR",
        )
    )
    assert user.id is not None
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=user.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    db_session.commit()

    issued = provider.authenticate_with_password(
        email="admin@example.com",
        password="AdminSecret#2026",
        organization_uuid=default_org.public_uuid,
    )
    db_session.commit()

    # 3. Valid session cookie -> 200 ActorContext
    iam_client.cookies.set(SESSION_COOKIE_NAME, issued.raw_token)
    ok_resp = iam_client.get("/_test/actor")
    assert ok_resp.status_code == 200
    payload = ok_resp.json()
    assert payload["user_uuid"] == user.public_uuid
    assert payload["organization_uuid"] == default_org.public_uuid
    assert payload["active_role"] == "building_admin"
    assert payload["is_magic_link"] is False
    assert payload["session_uuid"] == issued.session_uuid
    assert payload["user_locale_pack"]["ui_language"] == "el"

    # 4. Empty cookie -> 401
    iam_client.cookies.set(SESSION_COOKIE_NAME, "   ")
    assert iam_client.get("/_test/actor").status_code == 401

    # 5. Revoked session -> 401
    assert provider.revoke_session(issued.session_uuid, organization_uuid=default_org.public_uuid) is True
    db_session.commit()
    iam_client.cookies.set(SESSION_COOKIE_NAME, issued.raw_token)
    assert iam_client.get("/_test/actor").status_code == 401

    # 6. Expired session -> 401
    past_issue = provider.create_session_for_user(
        user_uuid=user.public_uuid,
        organization_uuid=default_org.public_uuid,
        ttl_seconds=60,
        as_of=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    db_session.commit()
    iam_client.cookies.set(SESSION_COOKIE_NAME, past_issue.raw_token)
    assert iam_client.get("/_test/actor").status_code == 401


def test_get_current_actor_magic_link_headers_and_precedence(
    db_session: Session,
    default_org: IamOrganization,
    iam_client: TestClient,
) -> None:
    repo = SQLAlchemyIAMRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(repo)

    user = repo.create_user(
        IamUserRecord(
            email="owner@example.com",
            password_hash=provider.hash_password("OwnerSecret#2026"),
        )
    )
    assert user.id is not None
    repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=user.id,
            scope_type="organization",
            role="unit_owner",
        )
    )
    db_session.commit()

    session_issued = provider.authenticate_with_password(
        email="owner@example.com",
        password="OwnerSecret#2026",
        organization_uuid=default_org.public_uuid,
    )
    magic_link = provider.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=17,
        permissions={"role": "tenant", "actions": ["view_balance"]},
    )
    db_session.commit()

    # 1. X-Magic-Link-Token header -> 200 magic-link ActorContext
    resp_header = iam_client.get(
        "/_test/actor",
        headers={MAGIC_LINK_HEADER_NAME: magic_link.raw_token},
    )
    assert resp_header.status_code == 200
    data = resp_header.json()
    assert data["is_magic_link"] is True
    assert data["user_uuid"] is None
    assert data["organization_uuid"] == default_org.public_uuid
    assert data["active_role"] == "tenant"
    assert data["magic_link_scope"]["scope_type"] == "lease"
    assert data["magic_link_scope"]["scope_id"] == 17

    # 2. Authorization: Bearer <magic_link_token> -> 200 magic-link ActorContext
    resp_bearer_ml = iam_client.get(
        "/_test/actor",
        headers={"Authorization": f"Bearer {magic_link.raw_token}"},
    )
    assert resp_bearer_ml.status_code == 200
    assert resp_bearer_ml.json()["is_magic_link"] is True
    assert resp_bearer_ml.json()["active_role"] == "tenant"

    # 3. Authorization: Bearer <session_token> -> 200 session ActorContext
    resp_bearer_sess = iam_client.get(
        "/_test/actor",
        headers={"Authorization": f"Bearer {session_issued.raw_token}"},
    )
    assert resp_bearer_sess.status_code == 200
    assert resp_bearer_sess.json()["is_magic_link"] is False
    assert resp_bearer_sess.json()["session_uuid"] == session_issued.session_uuid

    # 4. Precedence: valid X-Magic-Link-Token overrides valid cookie
    iam_client.cookies.set(SESSION_COOKIE_NAME, session_issued.raw_token)
    resp_precedence = iam_client.get(
        "/_test/actor",
        headers={MAGIC_LINK_HEADER_NAME: magic_link.raw_token},
    )
    assert resp_precedence.status_code == 200
    assert resp_precedence.json()["is_magic_link"] is True

    # 5. Security: invalid X-Magic-Link-Token MUST return 401 and NOT fall back to cookie
    resp_no_fallback = iam_client.get(
        "/_test/actor",
        headers={MAGIC_LINK_HEADER_NAME: "bogus-magic-token"},
    )
    assert resp_no_fallback.status_code == 401

    # 6. Malformed Authorization header -> 401 (no cookie fallback)
    assert iam_client.get("/_test/actor", headers={"Authorization": "Basic abc"}).status_code == 401
    assert iam_client.get("/_test/actor", headers={"Authorization": "Bearer   "}).status_code == 401

    # 7. Revoked magic link -> 401
    iam_client.cookies.clear()
    assert provider.revoke_magic_link(magic_link.magic_link_uuid, organization_uuid=default_org.public_uuid) is True
    db_session.commit()
    assert (
        iam_client.get("/_test/actor", headers={MAGIC_LINK_HEADER_NAME: magic_link.raw_token}).status_code == 401
    )
    assert (
        iam_client.get("/_test/actor", headers={"Authorization": f"Bearer {magic_link.raw_token}"}).status_code
        == 401
    )


def test_get_current_actor_cookie_resolves_magic_link_with_silo_enforcement(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    iam_client: TestClient,
) -> None:
    w = _seed_silo_http_world(db_session, default_org, second_org)
    provider: LocalBuiltInAuthProvider = w["provider"]
    org1 = w["org1"]
    bld1, apt1, lease1, lease2 = w["bld1"], w["apt1"], w["lease1"], w["lease2"]

    ro_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="lease",
        scope_id=lease1.id,
        permissions={"role": "tenant", "actions": ["view_balance"]},
    )
    expired_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="lease",
        scope_id=lease1.id,
        permissions={"role": "tenant", "actions": ["view_balance"]},
        ttl_seconds=30,
        as_of=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    db_session.commit()

    # Valid magic link inside HttpOnly session cookie resolves ActorContext and enforces 3 Silos
    iam_client.cookies.set(SESSION_COOKIE_NAME, ro_ml.raw_token)
    actor_resp = iam_client.get("/_test/actor")
    assert actor_resp.status_code == 200
    actor_json = actor_resp.json()
    assert actor_json["is_magic_link"] is True
    assert actor_json["user_uuid"] is None
    assert actor_json["active_role"] == "tenant"
    assert actor_json["magic_link_scope"]["scope_type"] == "lease"
    assert actor_json["magic_link_scope"]["scope_id"] == lease1.id

    # Allowed TENANCY_SILO read -> 200; write / other lease / other silos -> 404 Zero Enumeration
    assert iam_client.get(f"/_test/tenancy/{lease1.public_uuid}").status_code == 200
    assert iam_client.post(f"/_test/tenancy/{lease1.public_uuid}").status_code == 404
    assert iam_client.get(f"/_test/tenancy/{lease2.public_uuid}").status_code == 404
    assert iam_client.get(f"/_test/ownership/{apt1.public_uuid}").status_code == 404
    assert iam_client.get(f"/_test/building/{bld1.public_uuid}").status_code == 404

    # Invalid Authorization header still must NOT fall back to the valid magic-link cookie
    assert iam_client.get("/_test/actor", headers={"Authorization": "Bearer invalid-token"}).status_code == 401

    # Revoking the magic link immediately invalidates cookie authentication -> 401
    assert provider.revoke_magic_link(ro_ml.magic_link_uuid, organization_uuid=org1.public_uuid) is True
    db_session.commit()
    assert iam_client.get("/_test/actor").status_code == 401

    # Expired magic link inside cookie -> 401
    iam_client.cookies.set(SESSION_COOKIE_NAME, expired_ml.raw_token)
    assert iam_client.get("/_test/actor").status_code == 401


def _decision_dict(decision: PolicyDecision) -> dict:
    payload = asdict(decision)
    payload["silo"] = decision.silo.value
    payload["mode"] = decision.mode.value
    return payload


def _seed_silo_http_world(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> dict:
    iam_repo = SQLAlchemyIAMRepository(db_session)
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(iam_repo)
    pw_hash = provider.hash_password("RouteSecret#2026")

    bld1 = bld_repo.create_building(BuildingRecord(organization_id=default_org.id, name="Athens", address="Patission 10"))
    bld2 = bld_repo.create_building(BuildingRecord(organization_id=default_org.id, name="Thessaloniki", address="Tsimiski 2"))
    org2_bld = bld_repo.create_building(BuildingRecord(organization_id=second_org.id, name="Org2 Bldg", address="Ermou 9"))
    assert bld1.id is not None and bld2.id is not None and org2_bld.id is not None

    apt1 = bld_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld1.id, name="A1"))
    apt2 = bld_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld1.id, name="A2"))
    apt3 = bld_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld2.id, name="B1"))
    assert apt1.id is not None and apt2.id is not None and apt3.id is not None

    lease1 = bld_repo.create_lease(
        LeaseRecord(organization_id=default_org.id, apartment_id=apt1.id, tenant_name="Tenant A1", start_date=date(2026, 1, 1))
    )
    lease2 = bld_repo.create_lease(
        LeaseRecord(organization_id=default_org.id, apartment_id=apt2.id, tenant_name="Tenant A2", start_date=date(2026, 1, 1))
    )
    assert lease1.id is not None and lease2.id is not None

    admin_user = iam_repo.create_user(IamUserRecord(email="http.admin@example.com", password_hash=pw_hash))
    owner_user = iam_repo.create_user(IamUserRecord(email="http.owner@example.com", password_hash=pw_hash))
    pm_user = iam_repo.create_user(IamUserRecord(email="http.pm@example.com", password_hash=pw_hash))
    tenant_user = iam_repo.create_user(IamUserRecord(email="http.tenant@example.com", password_hash=pw_hash))
    heir_user = iam_repo.create_user(IamUserRecord(email="http.heir@example.com", password_hash=pw_hash))
    assert (
        admin_user.id is not None
        and owner_user.id is not None
        and pm_user.id is not None
        and tenant_user.id is not None
        and heir_user.id is not None
    )

    bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            user_id=owner_user.id,
            owner_name="Owner A1",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="usufruct",
        )
    )
    bld_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease1.id,
            user_id=tenant_user.id,
            payer_name="Tenant A1",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("100.0000"),
        )
    )

    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=default_org.id, user_id=admin_user.id, scope_type="building", scope_id=bld1.id, role="building_admin")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=default_org.id, user_id=owner_user.id, scope_type="organization", role="unit_owner")
    )
    pm_role_apt1 = iam_repo.grant_user_role(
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
            user_id=pm_user.id,
            scope_type="unit",
            scope_id=apt3.id,
            role="property_manager",
            granted_by_user_id=owner_user.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=default_org.id, user_id=tenant_user.id, scope_type="lease", scope_id=lease1.id, role="tenant")
    )
    delegation = iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=default_org.id,
            grantor_user_id=owner_user.id,
            delegate_email="http.heir@example.com",
            delegate_user_id=heir_user.id,
            scope_type="organization",
            status="active",
        )
    )
    db_session.commit()

    return {
        "iam_repo": iam_repo,
        "provider": provider,
        "org1": default_org,
        "bld1": bld1,
        "bld2": bld2,
        "org2_bld": org2_bld,
        "apt1": apt1,
        "apt2": apt2,
        "apt3": apt3,
        "lease1": lease1,
        "lease2": lease2,
        "admin_user": admin_user,
        "owner_user": owner_user,
        "pm_user": pm_user,
        "pm_role_apt1": pm_role_apt1,
        "tenant_user": tenant_user,
        "heir_user": heir_user,
        "delegation": delegation,
    }


def _bearer(provider: LocalBuiltInAuthProvider, db_session: Session, email: str, org_uuid: str, role: str | None = None) -> dict[str, str]:
    issued = provider.authenticate_with_password(
        email=email,
        password="RouteSecret#2026",
        organization_uuid=org_uuid,
        preferred_role=role,
    )
    db_session.commit()
    return {"Authorization": f"Bearer {issued.raw_token}"}


def test_require_silo_access_zero_enumeration_404_and_break_glass_audit(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    iam_client: TestClient,
) -> None:
    iam_repo = get_iam_repository(db_session)
    bld_repo = get_building_repository(db_session)
    assert isinstance(bld_repo, SQLAlchemyBuildingRepository)
    assert isinstance(get_silo_policy_engine(iam_repo, bld_repo), SiloPolicyEngine)

    w = _seed_silo_http_world(db_session, default_org, second_org)
    provider: LocalBuiltInAuthProvider = w["provider"]
    org1 = w["org1"]
    bld1, bld2, org2_bld = w["bld1"], w["bld2"], w["org2_bld"]
    apt1, apt2, apt3 = w["apt1"], w["apt2"], w["apt3"]
    lease1, lease2 = w["lease1"], w["lease2"]

    admin_hdr = _bearer(provider, db_session, "http.admin@example.com", org1.public_uuid)
    owner_hdr = _bearer(provider, db_session, "http.owner@example.com", org1.public_uuid)
    pm_hdr = _bearer(provider, db_session, "http.pm@example.com", org1.public_uuid)
    tenant_hdr = _bearer(provider, db_session, "http.tenant@example.com", org1.public_uuid)
    heir_hdr = _bearer(provider, db_session, "http.heir@example.com", org1.public_uuid, role="emergency_delegate")

    # 1. building_admin: R/W in BUILDING_SILO on bld1 -> 200; cross-silo / bld2 / org2_bld -> 404 (never 403)
    assert iam_client.post(f"/_test/building/{bld1.public_uuid}", headers=admin_hdr).status_code == 200
    for forbidden_url in (
        f"/_test/ownership/{apt1.public_uuid}",
        f"/_test/tenancy/{lease1.public_uuid}",
        f"/_test/building/{bld2.public_uuid}",
        f"/_test/building/{org2_bld.public_uuid}",
    ):
        resp = iam_client.get(forbidden_url, headers=admin_hdr)
        assert resp.status_code == 404
        assert resp.json()["detail"] == "Not found"

    # 2. unit_owner: R/W on apt1 in OWNERSHIP_SILO; strictly Read-Only in BUILDING_SILO & TENANCY_SILO
    own_ok = iam_client.post(f"/_test/ownership/{apt1.public_uuid}", headers=owner_hdr)
    assert own_ok.status_code == 200
    assert own_ok.json()["decision"]["is_read_only"] is False

    ro_bld = iam_client.get(f"/_test/building/{bld1.public_uuid}", headers=owner_hdr)
    assert ro_bld.status_code == 200
    assert ro_bld.json()["decision"]["is_read_only"] is True
    assert iam_client.post(f"/_test/building/{bld1.public_uuid}", headers=owner_hdr).status_code == 404

    ro_ten = iam_client.get(f"/_test/tenancy/{lease1.public_uuid}", headers=owner_hdr)
    assert ro_ten.status_code == 200
    assert ro_ten.json()["decision"]["is_read_only"] is True
    assert iam_client.post(f"/_test/tenancy/{lease1.public_uuid}", headers=owner_hdr).status_code == 404
    assert iam_client.get(f"/_test/ownership/{apt2.public_uuid}", headers=owner_hdr).status_code == 404

    # 3. Unit-scoped property_manager: custom query param + write on apt1; 404 on apt2 & TENANCY_SILO write; revocation -> 404
    assert iam_client.get(f"/_test/query-ownership?unit_uuid={apt1.public_uuid}", headers=pm_hdr).status_code == 200
    assert iam_client.post(f"/_test/ownership/{apt1.public_uuid}", headers=pm_hdr).status_code == 200
    assert iam_client.get(f"/_test/tenancy/{lease1.public_uuid}", headers=pm_hdr).json()["decision"]["is_read_only"] is True
    assert iam_client.post(f"/_test/tenancy/{lease1.public_uuid}", headers=pm_hdr).status_code == 404
    assert iam_client.get(f"/_test/ownership/{apt2.public_uuid}", headers=pm_hdr).status_code == 404

    w["iam_repo"].revoke_user_role(w["pm_role_apt1"].id, organization_id=org1.id, revocation_reason="ownership_transfer")
    db_session.commit()
    assert iam_client.get(f"/_test/ownership/{apt1.public_uuid}", headers=pm_hdr).status_code == 404
    assert iam_client.get(f"/_test/ownership/{apt3.public_uuid}", headers=pm_hdr).status_code == 200

    # 4. tenant & Magic Link required_action checks
    assert iam_client.post(f"/_test/tenancy/{lease1.public_uuid}", headers=tenant_hdr).status_code == 200
    assert iam_client.get(f"/_test/tenancy/{lease2.public_uuid}", headers=tenant_hdr).status_code == 404
    assert iam_client.get(f"/_test/ownership/{apt1.public_uuid}", headers=tenant_hdr).status_code == 404

    ro_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="lease",
        scope_id=lease1.id,
        permissions={"role": "tenant", "actions": ["view_balance"]},
    )
    db_session.commit()
    ml_hdr = {MAGIC_LINK_HEADER_NAME: ro_ml.raw_token}
    assert iam_client.get(f"/_test/tenancy/{lease1.public_uuid}", headers=ml_hdr).status_code == 200
    assert iam_client.post(f"/_test/tenancy/{lease1.public_uuid}", headers=ml_hdr).status_code == 404
    assert iam_client.get(f"/_test/ownership/{apt1.public_uuid}", headers=ml_hdr).status_code == 404

    # 5. Active Break-Glass over HTTP -> 200 + persisted break_glass_access audit log with Request IP
    bg_resp = iam_client.post(f"/_test/ownership/{apt1.public_uuid}", headers=heir_hdr)
    assert bg_resp.status_code == 200
    bg_dec = bg_resp.json()["decision"]
    assert bg_dec["via_break_glass"] is True
    assert bg_dec["delegation_uuid"] == w["delegation"].public_uuid
    assert bg_dec["effective_role"] == "unit_owner"
    assert bg_dec["is_read_only"] is False

    # Denied Break-Glass requests return 404 and do NOT create extra audit logs
    assert iam_client.get(f"/_test/ownership/{apt2.public_uuid}", headers=heir_hdr).status_code == 404
    assert iam_client.post(f"/_test/tenancy/{lease1.public_uuid}", headers=heir_hdr).status_code == 404

    db_session.expire_all()
    bg_logs = w["iam_repo"].list_audit_logs(org1.id, action="break_glass_access")
    assert len(bg_logs) == 1
    assert bg_logs[0].actor_user_id == w["heir_user"].id
    assert bg_logs[0].ip_address == "testclient"
    assert bg_logs[0].entity_type == "unit"
    assert bg_logs[0].entity_uuid == apt1.public_uuid
    assert bg_logs[0].new_value_json is not None and bg_logs[0].new_value_json["silo"] == "OWNERSHIP_SILO"


def test_require_insurance_silo_access_three_silo_xor_and_404(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    iam_client: TestClient,
) -> None:
    w = _seed_silo_http_world(db_session, default_org, second_org)
    provider: LocalBuiltInAuthProvider = w["provider"]
    org1 = w["org1"]
    bld1, org2_bld = w["bld1"], w["org2_bld"]
    apt1, lease1 = w["apt1"], w["lease1"]

    admin_hdr = _bearer(provider, db_session, "http.admin@example.com", org1.public_uuid)
    owner_hdr = _bearer(provider, db_session, "http.owner@example.com", org1.public_uuid)
    tenant_hdr = _bearer(provider, db_session, "http.tenant@example.com", org1.public_uuid)
    heir_hdr = _bearer(provider, db_session, "http.heir@example.com", org1.public_uuid, role="emergency_delegate")

    # 1. XOR / invalid / malformed scope params -> 404 Zero Enumeration
    for bad_query in (
        "",
        f"?building_id={bld1.id}&apartment_id={apt1.id}",
        f"?building_id={bld1.id}&lease_id={lease1.id}",
        "?building_id=abc",
        "?building_id=0",
        "?apartment_id=",
    ):
        assert iam_client.get(f"/_test/insurance/read{bad_query}", headers=admin_hdr).status_code == 404

    # 2. building_admin -> BUILDING_SILO insurance only (OWNERSHIP_SILO / TENANCY_SILO / org2 -> 404)
    bld_ok = iam_client.post(f"/_test/insurance/write?building_id={bld1.id}", headers=admin_hdr)
    assert bld_ok.status_code == 200
    assert bld_ok.json()["decision"]["silo"] == "BUILDING_SILO"
    assert iam_client.get(f"/_test/insurance/read?apartment_id={apt1.id}", headers=admin_hdr).status_code == 404
    assert iam_client.get(f"/_test/insurance/read?lease_id={lease1.id}", headers=admin_hdr).status_code == 404
    assert iam_client.get(f"/_test/insurance/read?building_id={org2_bld.id}", headers=admin_hdr).status_code == 404

    # 3. unit_owner -> R/W on apartment_id, Read-Only on lease_id & building_id; expected_silo enforces OWNERSHIP_SILO
    assert iam_client.post(f"/_test/insurance/write?apartment_id={apt1.id}", headers=owner_hdr).status_code == 200
    assert iam_client.get(f"/_test/insurance/read?lease_id={lease1.id}", headers=owner_hdr).json()["decision"]["is_read_only"] is True
    assert iam_client.post(f"/_test/insurance/write?lease_id={lease1.id}", headers=owner_hdr).status_code == 404
    assert iam_client.get(f"/_test/insurance/ownership-only?apartment_id={apt1.id}", headers=owner_hdr).status_code == 200
    assert iam_client.get(f"/_test/insurance/ownership-only?building_id={bld1.id}", headers=owner_hdr).status_code == 404

    # 4. tenant -> TENANCY_SILO lease_id only
    assert iam_client.post(f"/_test/insurance/write?lease_id={lease1.id}", headers=tenant_hdr).status_code == 200
    assert iam_client.get(f"/_test/insurance/read?apartment_id={apt1.id}", headers=tenant_hdr).status_code == 404

    # 5. Break-Glass insurance write persists break_glass_access audit log
    bg_ins = iam_client.post(f"/_test/insurance/write?apartment_id={apt1.id}", headers=heir_hdr)
    assert bg_ins.status_code == 200
    assert bg_ins.json()["decision"]["via_break_glass"] is True
    db_session.expire_all()
    assert len(w["iam_repo"].list_audit_logs(org1.id, action="break_glass_access")) == 1
