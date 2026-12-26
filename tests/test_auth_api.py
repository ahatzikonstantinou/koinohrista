"""Integration and security tests for FastAPI v2 Auth & Magic-Link Router (`app/routers/auth.py`)."""

from __future__ import annotations

import ast
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

import app.main as main_mod
from app.countries import CountryRegistry
from app.database import get_db
from app.db.models import IamOrganization
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam import (
    SESSION_COOKIE_NAME,
    ActorContext,
    InvalidTokenError,
    IssuedMagicLink,
    LocalBuiltInAuthProvider,
    get_auth_provider,
)
from app.main import app
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
)


def _seed_auth_world(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> dict[str, Any]:
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    provider = LocalBuiltInAuthProvider.for_testing(iam_repo)

    assert default_org.id is not None and second_org.id is not None

    legacy_provider = LocalBuiltInAuthProvider(
        iam_repo,
        argon2_time_cost=1,
        argon2_memory_cost=512,
        argon2_parallelism=1,
    )
    admin_legacy_hash = legacy_provider.hash_password("AdminPass#2026")
    tenant_hash = provider.hash_password("TenantPass#2026")

    admin_user = iam_repo.create_user(
        IamUserRecord(
            email="admin.auth@example.com",
            password_hash=admin_legacy_hash,
            ui_language="el",
            reporting_currency="EUR",
        )
    )
    tenant_user = iam_repo.create_user(
        IamUserRecord(
            email="tenant.auth@example.com",
            password_hash=tenant_hash,
            ui_language="en",
            reporting_currency="EUR",
        )
    )
    inactive_user = iam_repo.create_user(
        IamUserRecord(
            email="inactive.auth@example.com",
            password_hash=tenant_hash,
            is_active=False,
        )
    )
    assert admin_user.id is not None and tenant_user.id is not None and inactive_user.id is not None

    bld = b_repo.create_building(
        BuildingRecord(
            organization_id=default_org.id,
            name="Ευδόξου 26",
            address="Ευδόξου 26",
            city="Αθήνα",
        )
    )
    assert bld.id is not None
    apt1 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            name="Α1",
            floor="1ος",
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            name="Α2",
            floor="2ος",
        )
    )
    assert apt1.id is not None and apt2.id is not None

    lease1 = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt1.id,
            tenant_name="Ένοικος Α1",
            start_date=date(2026, 1, 1),
        )
    )
    lease2 = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id,
            apartment_id=apt2.id,
            tenant_name="Ένοικος Α2",
            start_date=date(2026, 1, 1),
        )
    )
    assert lease1.id is not None and lease2.id is not None

    payer1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease1.id,
            user_id=tenant_user.id,
            payer_name="Ένοικος Α1",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("100.0000"),
        )
    )

    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=admin_user.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=admin_user.id,
            scope_type="lease",
            scope_id=lease1.id,
            role="tenant",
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
            user_id=inactive_user.id,
            scope_type="organization",
            role="building_admin",
        )
    )
    db_session.commit()

    return {
        "iam_repo": iam_repo,
        "provider": provider,
        "org1": default_org,
        "org2": second_org,
        "bld": bld,
        "apt1": apt1,
        "apt2": apt2,
        "lease1": lease1,
        "lease2": lease2,
        "payer1": payer1,
        "admin_user": admin_user,
        "tenant_user": tenant_user,
        "inactive_user": inactive_user,
        "legacy_hash": admin_legacy_hash,
    }


def _set_cookie_headers(response) -> list[str]:
    return response.headers.get_list("set-cookie")


def test_login_logout_cookie_flags_rehash_and_session_revocation(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    world = _seed_auth_world(db_session, default_org, second_org)

    # 1. Invalid credentials / unknown email / inactive user / wrong org -> 401 (no cookie set)
    for payload in (
        {"email": "admin.auth@example.com", "password": "WrongPassword!"},
        {"email": "nobody@example.com", "password": "AdminPass#2026"},
        {"email": "inactive.auth@example.com", "password": "TenantPass#2026"},
        {
            "email": "admin.auth@example.com",
            "password": "AdminPass#2026",
            "organization_uuid": world["org2"].public_uuid,
        },
        {
            "email": "tenant.auth@example.com",
            "password": "TenantPass#2026",
            "preferred_role": "building_admin",
        },
    ):
        bad_resp = client.post("/api/v2/auth/login", json=payload)
        assert bad_resp.status_code == 401
        assert bad_resp.json()["detail"] == "Invalid authentication credentials."
        assert bad_resp.headers.get("referrer-policy") == "no-referrer"
        assert "no-store" in bad_resp.headers.get("cache-control", "")
        assert _set_cookie_headers(bad_resp) == []

    # 2. Malformed / empty / extra payload fields -> 422
    assert client.post("/api/v2/auth/login", json={"email": "  ", "password": "x"}).status_code == 422
    assert client.post("/api/v2/auth/login", json={"email": "a@b.com", "password": ""}).status_code == 422
    assert (
        client.post(
            "/api/v2/auth/login",
            json={"email": "a@b.com", "password": "x", "extra_field": True},
        ).status_code
        == 422
    )

    # 3. Valid login sets HttpOnly; SameSite=Strict cookie (non-Secure on HTTP dev), no raw token in JSON
    login_resp = client.post(
        "/api/v2/auth/login",
        json={"email": "  ADMIN.AUTH@example.com ", "password": "AdminPass#2026"},
    )
    assert login_resp.status_code == 200
    body = login_resp.json()
    assert body["authenticated"] is True
    assert body["organization_uuid"] == world["org1"].public_uuid
    assert body["user_uuid"] == world["admin_user"].public_uuid
    assert body["active_role"] == "building_admin"
    assert body["shell_type"] == "main_workspace"
    assert body["shell_url"] == "/"
    assert body["user_locale_pack"]["ui_language"] == "el"
    assert "raw_token" not in body
    assert login_resp.headers.get("referrer-policy") == "no-referrer"
    assert "no-store" in login_resp.headers.get("cache-control", "")

    cookies = _set_cookie_headers(login_resp)
    assert len(cookies) == 1
    cookie_header = cookies[0]
    cookie_lower = cookie_header.lower()
    assert f"{SESSION_COOKIE_NAME}=" in cookie_header
    assert "httponly" in cookie_lower
    assert "samesite=strict" in cookie_lower
    assert "path=/" in cookie_lower
    assert "secure" not in cookie_lower

    raw_cookie_token = client.cookies.get(SESSION_COOKIE_NAME)
    assert raw_cookie_token is not None
    assert raw_cookie_token not in login_resp.text

    # Transparent Argon2id rehash committed to DB
    db_session.expire_all()
    refreshed_admin = world["iam_repo"].get_user_by_id(world["admin_user"].id)
    assert refreshed_admin is not None
    assert refreshed_admin.password_hash != world["legacy_hash"]

    # 4. Subsequent request authenticates via HttpOnly cookie alone
    ctx_resp = client.get("/api/v2/ui/context")
    assert ctx_resp.status_code == 200
    assert ctx_resp.json()["active_role"] == "building_admin"
    assert ctx_resp.json()["workspace_switcher"]["show"] is True

    # 5. Logout revokes session in DB and deletes the cookie
    logout_resp = client.post("/api/v2/auth/logout")
    assert logout_resp.status_code == 200
    assert logout_resp.json() == {"logged_out": True, "session_revoked": True}
    assert logout_resp.headers.get("referrer-policy") == "no-referrer"
    assert "no-store" in logout_resp.headers.get("cache-control", "")
    logout_cookies = _set_cookie_headers(logout_resp)
    assert len(logout_cookies) == 1
    assert f"{SESSION_COOKIE_NAME}=" in logout_cookies[0]
    assert "max-age=0" in logout_cookies[0].lower()
    assert "httponly" in logout_cookies[0].lower()
    assert "samesite=strict" in logout_cookies[0].lower()

    # Neither cookie jar nor replaying the old Bearer token works after logout
    assert client.get("/api/v2/ui/context").status_code == 401
    assert (
        client.get(
            "/api/v2/ui/context",
            headers={"Authorization": f"Bearer {raw_cookie_token}"},
        ).status_code
        == 401
    )

    # 6. Idempotent logout when already unauthenticated
    second_logout = client.post("/api/v2/auth/logout")
    assert second_logout.status_code == 200
    assert second_logout.json() == {"logged_out": True, "session_revoked": False}

    # 7. Login with preferred_role='tenant' returns tenant_portal shell metadata
    tenant_login = client.post(
        "/api/v2/auth/login",
        json={
            "email": "tenant.auth@example.com",
            "password": "TenantPass#2026",
            "preferred_role": "tenant",
        },
    )
    assert tenant_login.status_code == 200
    assert tenant_login.json()["active_role"] == "tenant"
    assert tenant_login.json()["shell_type"] == "tenant_portal"
    assert tenant_login.json()["shell_url"] == "/portal/tenant"


def test_cookie_secure_flag_in_https_and_prod_modes(
    db_engine: Engine,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _seed_auth_world(db_session, default_org, second_org)
    monkeypatch.setattr(main_mod, "init_database", lambda: None)
    TestingSessionLocal = sessionmaker(
        bind=db_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        # 1. Direct HTTPS request -> Secure attribute present
        with TestClient(app, base_url="https://testserver") as https_client:
            resp_https = https_client.post(
                "/api/v2/auth/login",
                json={"email": "tenant.auth@example.com", "password": "TenantPass#2026"},
            )
            assert resp_https.status_code == 200
            cookie_https = _set_cookie_headers(resp_https)[0].lower()
            assert "httponly" in cookie_https
            assert "samesite=strict" in cookie_https
            assert "; secure" in cookie_https

        # 2. Reverse-proxy X-Forwarded-Proto: https -> Secure attribute present
        with TestClient(app) as http_client:
            resp_fwd = http_client.post(
                "/api/v2/auth/login",
                json={"email": "tenant.auth@example.com", "password": "TenantPass#2026"},
                headers={"X-Forwarded-Proto": "https"},
            )
            assert resp_fwd.status_code == 200
            assert "; secure" in _set_cookie_headers(resp_fwd)[0].lower()

            # 3. Production environment flag -> Secure attribute on login & logout
            monkeypatch.setenv("KOINOHRISTA_ENV", "production")
            resp_prod = http_client.post(
                "/api/v2/auth/login",
                json={"email": "tenant.auth@example.com", "password": "TenantPass#2026"},
            )
            assert resp_prod.status_code == 200
            assert "; secure" in _set_cookie_headers(resp_prod)[0].lower()

            resp_prod_logout = http_client.post("/api/v2/auth/logout")
            assert resp_prod_logout.status_code == 200
            assert "; secure" in _set_cookie_headers(resp_prod_logout)[0].lower()

            # 4. Explicit override KOINOHRISTA_COOKIE_SECURE=false disables Secure even in prod
            monkeypatch.setenv("KOINOHRISTA_COOKIE_SECURE", "false")
            resp_override = http_client.post(
                "/api/v2/auth/login",
                json={"email": "tenant.auth@example.com", "password": "TenantPass#2026"},
            )
            assert resp_override.status_code == 200
            assert "; secure" not in _set_cookie_headers(resp_override)[0].lower()
    finally:
        app.dependency_overrides.clear()


def test_magic_link_redirect_303_headers_cookie_and_3_silo_enforcement(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    record_verified_november_rent,
) -> None:
    world = _seed_auth_world(db_session, default_org, second_org)
    provider: LocalBuiltInAuthProvider = world["provider"]
    org1 = world["org1"]
    bld, apt1, apt2, lease1 = world["bld"], world["apt1"], world["apt2"], world["lease1"]
    record_verified_november_rent(bld, lease1, world["payer1"], Decimal("400.00"))

    valid_ml = provider.issue_magic_link(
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
        as_of=datetime.now(timezone.utc) - timedelta(minutes=10),
    )
    revoked_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="lease",
        scope_id=lease1.id,
        permissions={"role": "tenant", "actions": ["view_balance"]},
    )
    provider.revoke_magic_link(revoked_ml.magic_link_uuid, organization_uuid=org1.public_uuid)
    db_session.commit()

    # 1. Invalid / expired / revoked magic links -> 401 with no-referrer & no-store, no cookie set
    for bad_token in ("nonexistent-token-123", expired_ml.raw_token, revoked_ml.raw_token):
        err_resp = client.get(f"/m/{bad_token}", follow_redirects=False)
        assert err_resp.status_code == 401
        assert err_resp.headers.get("referrer-policy") == "no-referrer"
        assert "no-store" in err_resp.headers.get("cache-control", "")
        assert _set_cookie_headers(err_resp) == []

    # 2. Valid magic link -> 303 See Other to /portal/tenant (token stripped from Location URL)
    ml_resp = client.get(f"/m/{valid_ml.raw_token}", follow_redirects=False)
    assert ml_resp.status_code == 303
    assert ml_resp.headers.get("location") == "/portal/tenant"
    assert valid_ml.raw_token not in ml_resp.headers.get("location", "")
    assert ml_resp.headers.get("referrer-policy") == "no-referrer"
    assert "no-store" in ml_resp.headers.get("cache-control", "")

    cookies = _set_cookie_headers(ml_resp)
    assert len(cookies) == 1
    cookie_lower = cookies[0].lower()
    assert f"{SESSION_COOKIE_NAME}={valid_ml.raw_token}" in cookies[0]
    assert "httponly" in cookie_lower
    assert "samesite=strict" in cookie_lower
    assert "path=/" in cookie_lower
    assert "max-age=" in cookie_lower

    # 3. Magic-link cookie resolves Tenant Portal UI context and enforces strict 3-Silo boundaries
    ctx_resp = client.get("/api/v2/ui/context")
    assert ctx_resp.status_code == 200
    ctx_json = ctx_resp.json()
    assert ctx_json["is_magic_link"] is True
    assert ctx_json["active_role"] == "tenant"
    assert ctx_json["shell_type"] == "tenant_portal"
    assert ctx_json["shell_url"] == "/portal/tenant"
    assert ctx_json["workspace_switcher"]["show"] is False

    lease1, lease2 = world["lease1"], world["lease2"]

    # Own apartment unit card & scoped units list -> 200 (only apt1 visible); other unit/lease/building silo -> 404
    assert client.get(f"/api/v2/ui/units/{apt1.public_uuid}").status_code == 200
    units_list = client.get("/api/v2/ui/units", params={"building_uuid": bld.public_uuid})
    assert units_list.status_code == 200
    assert [item["apartment_uuid"] for item in units_list.json()["items"]] == [apt1.public_uuid]
    assert client.get(f"/api/v2/ui/units/{apt2.public_uuid}").status_code == 404
    receipt_period = {"format": "html", "year": 2026, "month": 11}
    assert client.get(f"/api/v2/leases/{lease1.public_uuid}/pdf/receipt", params=receipt_period).status_code == 200
    assert client.get(f"/api/v2/leases/{lease2.public_uuid}/pdf/receipt", params=receipt_period).status_code == 404
    assert client.get(f"/api/v2/buildings/{bld.public_uuid}/pdf/doorbells", params={"format": "html"}).status_code == 404
    assert (
        client.post("/api/v2/ui/workspace/switch", json={"target_role": "building_admin"}).status_code
        == 403
    )

    # 4. Logout clears the browser cookie without destroying the reusable magic link in DB
    ml_logout = client.post("/api/v2/auth/logout")
    assert ml_logout.status_code == 200
    assert ml_logout.json() == {"logged_out": True, "session_revoked": False}
    assert client.get("/api/v2/ui/context").status_code == 401

    # Re-opening the same valid magic link still works until explicitly revoked
    reopen_resp = client.get(f"/m/{valid_ml.raw_token}", follow_redirects=False)
    assert reopen_resp.status_code == 303
    assert client.get("/api/v2/ui/context").status_code == 200

    # 5. Revoking the magic link immediately blocks cookie access on subsequent requests
    assert provider.revoke_magic_link(valid_ml.magic_link_uuid, organization_uuid=org1.public_uuid) is True
    db_session.commit()
    assert client.get("/api/v2/ui/context").status_code == 401


def test_login_returns_501_when_provider_lacks_password_auth(
    client: TestClient,
) -> None:
    class _MinimalExternalProvider:
        def resolve_session(self, raw_token: str, *, as_of=None, touch_last_seen=True) -> ActorContext:
            raise InvalidTokenError("Unsupported")

        def resolve_magic_link(self, raw_token: str, *, as_of=None) -> ActorContext:
            raise InvalidTokenError("Unsupported")

        def revoke_session(self, session_uuid: str, *, organization_uuid=None, as_of=None) -> bool:
            return False

        def issue_magic_link(self, **kwargs) -> IssuedMagicLink:
            raise NotImplementedError

        def revoke_magic_link(self, magic_link_uuid: str, *, organization_uuid=None, as_of=None) -> bool:
            return False

    app.dependency_overrides[get_auth_provider] = lambda: _MinimalExternalProvider()
    try:
        resp = client.post(
            "/api/v2/auth/login",
            json={"email": "oidc.user@example.com", "password": "SomePassword#2026"},
        )
        assert resp.status_code == 501
    finally:
        app.dependency_overrides.pop(get_auth_provider, None)


def test_onboarding_service_ast_purity() -> None:
    path = Path(__file__).resolve().parents[1] / "app" / "services" / "onboarding_service.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    forbidden = ("sqlalchemy", "fastapi", "starlette")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(forbidden)
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(forbidden)


def test_first_run_setup_auto_login_and_permanent_404_lock(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DEPLOYMENT_MODE", raising=False)
    monkeypatch.delenv("ENABLE_SELF_REGISTRATION", raising=False)

    status_before = client.get("/api/v2/auth/setup-status")
    assert status_before.status_code == 200
    assert status_before.json() == {
        "setup_required": True,
        "self_registration_enabled": False,
        "deployment_mode": "self_hosted",
        "property_jurisdiction_options": [{
            "country_code": "GR",
            "country_name": "Greece",
            "subdivisions": [{"subdivision": None, "time_zones": ["Europe/Athens"]}],
        }],
    }
    assert "no-store" in status_before.headers.get("cache-control", "")

    setup_resp = client.post(
        "/api/v2/auth/first-run-setup",
        json={
            "organization_name": "Διαχείριση Ευδόξου",
            "email": "Owner.Admin@example.com",
            "password": "SetupPassword#2026",
            "enable_dual_role": True,
            "ui_language": "el",
        },
    )
    assert setup_resp.status_code == 201
    body = setup_resp.json()
    assert body["authenticated"] is True
    assert body["active_role"] == "org_admin"
    assert body["shell_type"] == "main_workspace"
    assert body["shell_url"] == "/"
    assert "raw_token" not in body
    cookies = _set_cookie_headers(setup_resp)
    assert len(cookies) == 1
    assert "httponly" in cookies[0].lower()
    assert "samesite=strict" in cookies[0].lower()

    # Auto-login session cookie works immediately and exposes dual-role switcher
    ctx_resp = client.get("/api/v2/ui/context")
    assert ctx_resp.status_code == 200
    assert ctx_resp.json()["active_role"] == "org_admin"
    assert ctx_resp.json()["workspace_switcher"]["show"] is True

    iam_repo = SQLAlchemyIAMRepository(db_session)
    created_user = iam_repo.get_user_by_email("owner.admin@example.com")
    assert created_user is not None
    assert created_user.is_platform_admin is True
    assert created_user.password_hash is not None

    status_after = client.get("/api/v2/auth/setup-status")
    assert status_after.status_code == 200
    assert status_after.json()["setup_required"] is False
    assert status_after.json()["property_jurisdiction_options"] == []

    # Permanent 404 lock after first user exists (even after logout)
    assert client.post("/api/v2/auth/logout").status_code == 200
    locked_resp = client.post(
        "/api/v2/auth/first-run-setup",
        json={
            "organization_name": "Rogue Org",
            "email": "attacker@example.com",
            "password": "SetupPassword#2026",
        },
    )
    assert locked_resp.status_code == 404

    # Can log back in with the newly created admin credentials
    relogin = client.post(
        "/api/v2/auth/login",
        json={"email": "owner.admin@example.com", "password": "SetupPassword#2026"},
    )
    assert relogin.status_code == 200


def test_self_registration_guard_and_saas_register(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEPLOYMENT_MODE", "self_hosted")
    monkeypatch.delenv("ENABLE_SELF_REGISTRATION", raising=False)

    disabled_resp = client.post(
        "/api/v2/auth/register",
        json={
            "organization_name": "Blocked SaaS Org",
            "email": "blocked@example.com",
            "password": "RegisterPass#2026",
        },
    )
    assert disabled_resp.status_code == 404

    monkeypatch.setenv("DEPLOYMENT_MODE", "saas")
    status_resp = client.get("/api/v2/auth/setup-status")
    assert status_resp.status_code == 200
    assert status_resp.json()["self_registration_enabled"] is True
    assert status_resp.json()["deployment_mode"] == "saas"

    reg_resp = client.post(
        "/api/v2/auth/register",
        json={
            "organization_name": "SaaS Customer Org",
            "email": "saas.owner@example.com",
            "password": "RegisterPass#2026",
        },
    )
    assert reg_resp.status_code == 201
    reg_body = reg_resp.json()
    assert reg_body["organization_uuid"] != default_org.public_uuid
    assert reg_body["active_role"] == "org_admin"
    assert client.get("/api/v2/ui/context").status_code == 200

    iam_repo = SQLAlchemyIAMRepository(db_session)
    org = iam_repo.get_organization_by_uuid(reg_body["organization_uuid"])
    user = iam_repo.get_user_by_email("saas.owner@example.com")
    assert org is not None and org.subscription_status == "trialing"
    assert user is not None and user.is_platform_admin is False

    dup_resp = client.post(
        "/api/v2/auth/register",
        json={
            "organization_name": "Duplicate Org",
            "email": "saas.owner@example.com",
            "password": "RegisterPass#2026",
        },
    )
    assert dup_resp.status_code == 409


@pytest.mark.parametrize("route", ["first-run-setup", "register"])
def test_organization_onboarding_uses_active_property_choices_independent_of_locale(
    route: str,
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ENABLE_SELF_REGISTRATION", "true")
    load = CountryRegistry.load
    greece = load("GR")
    policy = greece.rental_policies[0]
    zone = policy.rent["time_zone"]
    ontario = replace(policy, subdivision="CA-ON", rent={"time_zone": replace(
        zone, default="America/Toronto", allowed=("America/Toronto", "America/Thunder_Bay"),
        override_at=("organization",),
    )})
    british_columbia = replace(policy, subdivision="CA-BC", rent={
        "time_zone": replace(zone, default="America/Vancouver"),
    })
    local_policy = replace(ontario, locality="Toronto")
    future_policy = replace(ontario, subdivision="CA-QC", effective_from=date(9999, 1, 1))
    canada = replace(greece, country_code="CA", country_name="Canada", rental_policies=(
        ontario, british_columbia, local_policy, future_policy,
    ))
    monkeypatch.setattr(CountryRegistry, "load", staticmethod(lambda code: canada if code == "CA" else load(code)))
    monkeypatch.setattr(CountryRegistry, "list_available", staticmethod(lambda: ("CA", "GR")))

    choices = client.get("/api/v2/auth/setup-status").json()["property_jurisdiction_options"]
    assert [choice["country_code"] for choice in choices] == ["CA", "GR"]
    assert choices[0] == {
        "country_code": "CA",
        "country_name": "Canada",
        "subdivisions": [
            {"subdivision": "CA-BC", "time_zones": ["America/Vancouver"]},
            {"subdivision": "CA-ON", "time_zones": ["America/Thunder_Bay", "America/Toronto"]},
        ],
    }

    url = f"/api/v2/auth/{route}"
    payload = {
        "organization_name": "Ontario Properties",
        "email": "ontario@example.com",
        "password": "OnboardingPass#2026",
        "ui_language": "el",
        "locale_country_code": "GB",
        "reporting_currency": "GBP",
    }
    assert client.post(url, json=payload).status_code == 422
    payload["property_country_code"] = "CA"
    assert client.post(url, json=payload).status_code == 422
    payload["property_subdivision"] = "CA-ON"
    assert client.post(url, json=payload).status_code == 422
    assert client.post(url, json={**payload, "property_time_zone": "America/Vancouver"}).status_code == 422
    repo = SQLAlchemyIAMRepository(db_session)
    assert repo.get_user_by_email(payload["email"]) is None

    response = client.post(url, json={**payload, "property_time_zone": "America/Thunder_Bay"})
    assert response.status_code == 201
    body = response.json()
    organization = repo.get_organization_by_uuid(body["organization_uuid"])
    assert organization is not None
    assert (organization.property_country_code, organization.property_subdivision, organization.property_time_zone) == (
        "CA", "CA-ON", "America/Thunder_Bay",
    )
    assert body["user_locale_pack"]["locale_country_code"] == "GB"


def test_claim_invite_one_time_activation_and_auto_login(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    world = _seed_auth_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = world["iam_repo"]
    provider: LocalBuiltInAuthProvider = world["provider"]
    org1, apt1 = world["org1"], world["apt1"]
    default_org.property_subdivision = "CA-ON"
    default_org.property_country_code = "CA"
    default_org.property_time_zone = "America/Toronto"

    invited_user = iam_repo.create_user(
        IamUserRecord(
            email="invited.owner@example.com",
            password_hash=None,
            ui_language="el",
            is_active=False,
        )
    )
    assert invited_user.id is not None and apt1.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1.id,
            user_id=invited_user.id,
            scope_type="unit",
            scope_id=apt1.id,
            role="unit_owner",
        )
    )
    invite_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="unit",
        scope_id=apt1.id,
        user_uuid=invited_user.public_uuid,
        permissions={"purpose": "invite_claim", "role": "unit_owner"},
        ttl_seconds=7 * 24 * 3600,
    )
    portal_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="lease",
        scope_id=world["lease1"].id,
        permissions={"role": "tenant", "actions": ["view_balance"]},
    )
    db_session.commit()

    # Invite token cannot be used on GET /m/{token} and portal magic link cannot be claimed
    assert client.get(f"/m/{invite_ml.raw_token}", follow_redirects=False).status_code == 401
    assert (
        client.post(
            "/api/v2/auth/claim-invite",
            json={"token": portal_ml.raw_token, "password": "ClaimedPass#2026"},
        ).status_code
        == 401
    )

    invite_payload = {"token": invite_ml.raw_token, "password": "ClaimedPass#2026"}
    assert client.post(
        "/api/v2/auth/claim-invite",
        json={**invite_payload, "property_country_code": "GR"},
    ).status_code == 422
    claim_resp = client.post("/api/v2/auth/claim-invite", json=invite_payload)
    assert claim_resp.status_code == 200
    claim_body = claim_resp.json()
    assert claim_body["authenticated"] is True
    assert claim_body["user_uuid"] == invited_user.public_uuid
    assert claim_body["active_role"] == "unit_owner"
    assert claim_body["shell_type"] == "main_workspace"
    assert len(_set_cookie_headers(claim_resp)) == 1
    assert client.get("/api/v2/ui/context").status_code == 200

    # One-time invite token is revoked after claim
    replay_resp = client.post(
        "/api/v2/auth/claim-invite",
        json={"token": invite_ml.raw_token, "password": "AnotherPass#2026"},
    )
    assert replay_resp.status_code == 401

    db_session.expire_all()
    assert (default_org.property_country_code, default_org.property_subdivision, default_org.property_time_zone) == (
        "CA", "CA-ON", "America/Toronto",
    )
    refreshed = iam_repo.get_user_by_id(invited_user.id)
    assert refreshed is not None
    assert refreshed.is_active is True
    assert refreshed.password_hash is not None
    audit_logs = iam_repo.list_audit_logs(org1.id, action="invite_claimed")
    assert len(audit_logs) == 1
    assert audit_logs[0].entity_uuid == invited_user.public_uuid

    # Password login works after logout
    assert client.post("/api/v2/auth/logout").status_code == 200
    login_resp = client.post(
        "/api/v2/auth/login",
        json={"email": "invited.owner@example.com", "password": "ClaimedPass#2026"},
    )
    assert login_resp.status_code == 200


def test_upgrade_magic_link_lease_preserves_history_and_building_staff_with_revoke(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    record_verified_november_rent,
) -> None:
    world = _seed_auth_world(db_session, default_org, second_org)
    iam_repo: SQLAlchemyIAMRepository = world["iam_repo"]
    b_repo = SQLAlchemyBuildingRepository(db_session)
    provider: LocalBuiltInAuthProvider = world["provider"]
    org1, bld, lease2 = world["org1"], world["bld"], world["lease2"]

    # Unlinked LeasePayer (user_id=None) with existing payment history on lease2
    payer2 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org1.id,
            lease_id=lease2.id,
            user_id=None,
            payer_name="Ένοικος Α2",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("100.0000"),
        )
    )
    record_verified_november_rent(bld, lease2, payer2, Decimal("450.00"))

    lease_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="lease",
        scope_id=lease2.id,
        permissions={"role": "tenant", "actions": ["view_balance", "submit_payment"]},
    )
    staff_ml = provider.issue_magic_link(
        organization_uuid=org1.public_uuid,
        scope_type="building",
        scope_id=bld.id,
        permissions={"role": "field_staff", "actions": ["upload_receipt"]},
    )
    db_session.commit()

    # 1. Password session cannot call upgrade-magic-link -> 403
    client.post(
        "/api/v2/auth/login",
        json={"email": "admin.auth@example.com", "password": "AdminPass#2026"},
    )
    assert (
        client.post(
            "/api/v2/auth/upgrade-magic-link",
            json={"email": "x@example.com", "password": "UpgradePass#2026"},
        ).status_code
        == 403
    )
    client.post("/api/v2/auth/logout")

    # 2. Authenticate via lease magic link
    assert client.get(f"/m/{lease_ml.raw_token}", follow_redirects=False).status_code == 303

    # Attempting to hijack an existing admin email with wrong password -> 409
    hijack_resp = client.post(
        "/api/v2/auth/upgrade-magic-link",
        json={"email": "admin.auth@example.com", "password": "WrongPassword#2026"},
    )
    assert hijack_resp.status_code == 409

    # Valid lease magic-link upgrade (keep magic link active)
    upgrade_resp = client.post(
        "/api/v2/auth/upgrade-magic-link",
        json={
            "email": "tenant.a2@example.com",
            "password": "TenantA2Pass#2026",
            "revoke_magic_link": False,
        },
    )
    assert upgrade_resp.status_code == 200
    up_body = upgrade_resp.json()
    assert up_body["active_role"] == "tenant"
    assert up_body["shell_type"] == "tenant_portal"
    assert up_body["shell_url"] == "/portal/tenant"
    assert len(_set_cookie_headers(upgrade_resp)) == 1

    # New session cookie accesses Tenant Portal and retains existing payment history
    portal_resp = client.get("/api/v2/ui/portal/tenant", params={"year": 2026, "month": 12})
    assert portal_resp.status_code == 200
    trust_banner = portal_resp.json()["trust_banner"]
    assert trust_banner["is_first_payment"] is False
    assert Decimal(str(trust_banner["last_payment_amount"])) == Decimal("450.00")

    db_session.expire_all()
    upgraded_user = iam_repo.get_user_by_email("tenant.a2@example.com")
    assert upgraded_user is not None and upgraded_user.id is not None
    linked_payer = b_repo.get_lease_payer_by_uuid(payer2.public_uuid, organization_id=org1.id)
    assert linked_payer is not None and linked_payer.user_id == upgraded_user.id

    # Old magic link remains valid when revoke_magic_link=False, and password login also works
    client.post("/api/v2/auth/logout")
    assert (
        client.post(
            "/api/v2/auth/login",
            json={"email": "tenant.a2@example.com", "password": "TenantA2Pass#2026"},
        ).status_code
        == 200
    )
    client.post("/api/v2/auth/logout")
    assert client.get(f"/m/{lease_ml.raw_token}", follow_redirects=False).status_code == 303
    client.post("/api/v2/auth/logout")

    # 3. Building-scoped field_staff magic link upgrade with revoke_magic_link=True
    assert client.get(f"/m/{staff_ml.raw_token}", follow_redirects=False).status_code == 303
    staff_upgrade = client.post(
        "/api/v2/auth/upgrade-magic-link",
        json={
            "email": "staff.evdoxou@example.com",
            "password": "StaffPass#2026",
            "revoke_magic_link": True,
        },
    )
    assert staff_upgrade.status_code == 200
    assert staff_upgrade.json()["active_role"] == "field_staff"

    # Old staff magic link is now revoked (401), while password login works
    assert client.get(f"/m/{staff_ml.raw_token}", follow_redirects=False).status_code == 401
    staff_login = client.post(
        "/api/v2/auth/login",
        json={"email": "staff.evdoxou@example.com", "password": "StaffPass#2026"},
    )
    assert staff_login.status_code == 200
    assert staff_login.json()["active_role"] == "field_staff"
    assert len(iam_repo.list_audit_logs(org1.id, action="magic_link_upgraded")) == 2


def test_switch_organization_endpoint_and_security_guards(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    world = _seed_auth_world(db_session, default_org, second_org)
    assert default_org.id is not None and second_org.id is not None

    world["iam_repo"].grant_user_role(
        IamUserRoleRecord(
            organization_id=second_org.id,
            user_id=world["admin_user"].id,
            scope_type="organization",
            role="building_admin",
        )
    )
    world["iam_repo"].grant_user_role(
        IamUserRoleRecord(
            organization_id=second_org.id,
            user_id=world["admin_user"].id,
            scope_type="organization",
            role="org_admin",
        )
    )
    db_session.commit()

    login = client.post(
        "/api/v2/auth/login",
        json={"email": "admin.auth@example.com", "password": "AdminPass#2026"},
    )
    assert login.status_code == 200
    raw_token = client.cookies.get(SESSION_COOKIE_NAME)
    assert raw_token is not None

    switched = client.post(
        "/api/v2/auth/switch-organization",
        json={"organization_uuid": second_org.public_uuid},
    )
    assert switched.status_code == 200
    assert switched.json() == {
        "organization_uuid": second_org.public_uuid,
        "active_role": "org_admin",
    }
    assert "no-store" in switched.headers.get("cache-control", "")

    resolved = world["provider"].resolve_session(raw_token)
    assert resolved.organization_uuid == second_org.public_uuid
    assert resolved.active_role == "org_admin"
    assert len(
        world["iam_repo"].list_audit_logs(
            second_org.id,
            entity_type="session",
            entity_uuid=resolved.session_uuid,
            action="session_organization_switched",
        )
    ) == 1

    unknown = client.post(
        "/api/v2/auth/switch-organization",
        json={"organization_uuid": "unknown-org"},
    )
    assert unknown.status_code == 404
    assert unknown.json()["detail"] == "Organization unavailable."

    magic_link = world["provider"].issue_magic_link(
        organization_uuid=second_org.public_uuid,
        scope_type="organization",
    )
    db_session.commit()
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE_NAME, magic_link.raw_token)
    magic_switch = client.post(
        "/api/v2/auth/switch-organization",
        json={"organization_uuid": default_org.public_uuid},
    )
    assert magic_switch.status_code == 401
    assert magic_switch.json()["detail"] == "Invalid or expired authentication credentials."
