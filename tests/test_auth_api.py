"""Integration and security tests for FastAPI v2 Auth & Magic-Link Router (`app/routers/auth.py`)."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

import app.main as main_mod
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
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository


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
            general_mills=Decimal("500.00"),
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            name="Α2",
            floor="2ος",
            general_mills=Decimal("500.00"),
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

    b_repo.create_lease_payer(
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
) -> None:
    world = _seed_auth_world(db_session, default_org, second_org)
    provider: LocalBuiltInAuthProvider = world["provider"]
    org1 = world["org1"]
    bld, apt1, apt2, lease1 = world["bld"], world["apt1"], world["apt2"], world["lease1"]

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
    assert client.get(f"/api/v2/leases/{lease1.public_uuid}/pdf/receipt", params={"format": "html"}).status_code == 200
    assert client.get(f"/api/v2/leases/{lease2.public_uuid}/pdf/receipt", params={"format": "html"}).status_code == 404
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
