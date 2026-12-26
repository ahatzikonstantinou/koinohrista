"""Integration & 3-Silo Security Tests for `/api/v2/settings/*` and `/api/v2/iam/*`."""

from __future__ import annotations

import base64
import hashlib
import hmac
import struct
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.countries import CountryRegistry
from app.db.models import IamAuditLog, IamMagicLink, IamOrganization
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam import SESSION_COOKIE_NAME, LocalBuiltInAuthProvider
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository


def _totp_now(secret_b32: str) -> str:
    padded = secret_b32 + ("=" * ((-len(secret_b32)) % 8))
    key = base64.b32decode(padded, casefold=True)
    counter = int(datetime.now(timezone.utc).timestamp()) // 30
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    pos = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[pos : pos + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def _login(client: TestClient, email: str, password: str) -> str:
    client.cookies.clear()
    resp = client.post("/api/v2/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    cookie = resp.cookies.get(SESSION_COOKIE_NAME)
    assert cookie
    client.cookies.clear()
    return cookie


def _use_cookie(client: TestClient, cookie: str | None) -> None:
    client.cookies.clear()
    if cookie is not None:
        client.cookies.set(SESSION_COOKIE_NAME, cookie)


def _seed_settings_iam_world(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> dict[str, Any]:
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    auth = LocalBuiltInAuthProvider.for_testing(iam_repo)

    org1_id = default_org.id
    org2_id = second_org.id
    assert org1_id is not None and org2_id is not None

    pw = "StrongPass#2026"
    pw_hash = auth.hash_password(pw)

    platform_org_admin = iam_repo.create_user(
        IamUserRecord(
            email="platform.admin@example.com",
            password_hash=pw_hash,
            ui_language="el",
            reporting_currency="EUR",
            is_platform_admin=True,
        )
    )
    org_admin = iam_repo.create_user(
        IamUserRecord(
            email="org.admin@example.com",
            password_hash=pw_hash,
            ui_language="el",
            reporting_currency="EUR",
            is_platform_admin=False,
        )
    )
    building_admin = iam_repo.create_user(
        IamUserRecord(
            email="bldg.admin@example.com",
            password_hash=pw_hash,
            ui_language="el",
            reporting_currency="EUR",
        )
    )
    owner_one = iam_repo.create_user(
        IamUserRecord(
            email="owner1@example.com",
            password_hash=pw_hash,
            ui_language="el",
            reporting_currency="EUR",
        )
    )
    owner_two = iam_repo.create_user(
        IamUserRecord(
            email="owner2@example.com",
            password_hash=pw_hash,
            ui_language="en",
            reporting_currency="EUR",
        )
    )
    dual_role_user = iam_repo.create_user(
        IamUserRecord(
            email="dual.role@example.com",
            password_hash=pw_hash,
            ui_language="el",
            reporting_currency="EUR",
        )
    )
    other_org_admin = iam_repo.create_user(
        IamUserRecord(
            email="other.org@example.com",
            password_hash=pw_hash,
            ui_language="en",
            reporting_currency="EUR",
        )
    )

    for u in (
        platform_org_admin,
        org_admin,
        building_admin,
        owner_one,
        owner_two,
        dual_role_user,
        other_org_admin,
    ):
        assert u.id is not None

    b1 = b_repo.create_building(
        BuildingRecord(
            organization_id=org1_id,
            name="Ευδόξου 26",
            address="Ευδόξου 26",
            city="Αθήνα",
        )
    )
    b_other = b_repo.create_building(
        BuildingRecord(
            organization_id=org2_id,
            name="Ξένο Κτήριο",
            address="Ξένης 10",
            city="Θεσσαλονίκη",
        )
    )
    assert b1.id is not None and b_other.id is not None

    apt1 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Α1",
            floor="1ος",
            sqm=Decimal("80.00"),
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Α2",
            floor="2ος",
            sqm=Decimal("80.00"),
        )
    )
    assert apt1.id is not None and apt2.id is not None

    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1_id,
            apartment_id=apt1.id,
            user_id=owner_one.id,
            owner_name="Ιδιοκτήτης 1",
            ownership_share_pct=Decimal("60.00"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
        )
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1_id,
            apartment_id=apt2.id,
            user_id=owner_two.id,
            owner_name="Ιδιοκτήτης 2",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
        )
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1_id,
            apartment_id=apt1.id,
            user_id=dual_role_user.id,
            owner_name="Διπλός Ρόλος",
            ownership_share_pct=Decimal("40.00"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
        )
    )

    lease1 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org1_id,
            apartment_id=apt1.id,
            tenant_name="Ένοικος Α1",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("600.00"),
            is_active=True,
        )
    )
    assert lease1.id is not None
    b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org1_id,
            lease_id=lease1.id,
            payer_name="Ένοικος Α1",
            payer_role="primary_tenant",
            split_value=Decimal("100.00"),
        )
    )

    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1_id,
            user_id=platform_org_admin.id,
            role="org_admin",
            scope_type="organization",
            scope_id=org1_id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1_id,
            user_id=org_admin.id,
            role="org_admin",
            scope_type="organization",
            scope_id=org1_id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1_id,
            user_id=building_admin.id,
            role="building_admin",
            scope_type="building",
            scope_id=b1.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1_id,
            user_id=owner_one.id,
            role="unit_owner",
            scope_type="unit",
            scope_id=apt1.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1_id,
            user_id=owner_two.id,
            role="unit_owner",
            scope_type="unit",
            scope_id=apt2.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1_id,
            user_id=dual_role_user.id,
            role="building_admin",
            scope_type="building",
            scope_id=b1.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1_id,
            user_id=dual_role_user.id,
            role="unit_owner",
            scope_type="unit",
            scope_id=apt1.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org2_id,
            user_id=other_org_admin.id,
            role="org_admin",
            scope_type="organization",
            scope_id=org2_id,
        )
    )
    db_session.commit()

    return {
        "password": pw,
        "org1": default_org,
        "org2": second_org,
        "platform_org_admin": platform_org_admin,
        "org_admin": org_admin,
        "building_admin": building_admin,
        "owner_one": owner_one,
        "owner_two": owner_two,
        "dual_role_user": dual_role_user,
        "other_org_admin": other_org_admin,
        "b1": b1,
        "b_other": b_other,
        "apt1": apt1,
        "apt2": apt2,
        "lease1": lease1,
    }


def test_settings_profile_password_and_2fa_lifecycle(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", "test-master-key-for-settings-2fa-001")
    world = _seed_settings_iam_world(db_session, default_org, second_org)

    _use_cookie(client, None)
    assert client.get("/api/v2/settings/context").status_code == 401

    cookie1 = _login(client, world["owner_one"].email, world["password"])
    cookie2 = _login(client, world["owner_one"].email, world["password"])

    _use_cookie(client, cookie1)
    ctx_resp = client.get("/api/v2/settings/context")
    assert ctx_resp.status_code == 200
    ctx = ctx_resp.json()
    assert ctx["profile"]["email"] == world["owner_one"].email
    assert ctx["capabilities"]["can_edit_receipt_template"] is True
    assert ctx["capabilities"]["can_edit_notice_template"] is False
    assert ctx["capabilities"]["can_manage_org_users"] is False

    prof_resp = client.patch(
        "/api/v2/settings/profile",
        json={
            "ui_language": "en",
            "font_scale_pct": 120,
            "theme_mode": "dark",
            "accent_preset": "calm",
            "phone_e164": "+306900000001",
        },
    )
    assert prof_resp.status_code == 200, prof_resp.text
    prof = prof_resp.json()
    assert prof["ui_language"] == "en"
    assert prof["font_scale_pct"] == 120
    assert prof["theme_mode"] == "dark"
    assert prof["phone_e164"] == "+306900000001"

    clear_resp = client.patch("/api/v2/settings/profile", json={"clear_phone": True})
    assert clear_resp.status_code == 200
    assert clear_resp.json()["phone_e164"] is None

    # 2FA Setup -> Confirm -> Disable
    setup_resp = client.post("/api/v2/settings/2fa/setup")
    assert setup_resp.status_code == 200, setup_resp.text
    setup_data = setup_resp.json()
    secret_b32 = setup_data["secret_b32"]
    assert setup_data["otpauth_uri"].startswith("otpauth://totp/")
    assert "<svg" in setup_data["qr_svg"] and "</svg>" in setup_data["qr_svg"]

    bad_confirm = client.post(
        "/api/v2/settings/2fa/confirm",
        json={"secret_b32": secret_b32, "totp_code": "000000"},
    )
    assert bad_confirm.status_code in (400, 401, 422)

    ok_confirm = client.post(
        "/api/v2/settings/2fa/confirm",
        json={"secret_b32": secret_b32, "totp_code": _totp_now(secret_b32)},
    )
    assert ok_confirm.status_code == 200, ok_confirm.text
    assert ok_confirm.json()["totp_enabled"] is True

    disable_resp = client.post(
        "/api/v2/settings/2fa/disable",
        json={"current_password": world["password"], "totp_code": _totp_now(secret_b32)},
    )
    assert disable_resp.status_code == 200, disable_resp.text
    assert disable_resp.json()["totp_enabled"] is False

    # Change password & revoke other sessions
    new_pw = "NewStrongPass#2026"
    pw_resp = client.post(
        "/api/v2/settings/password",
        json={
            "current_password": world["password"],
            "new_password": new_pw,
            "revoke_other_sessions": True,
        },
    )
    assert pw_resp.status_code == 200, pw_resp.text
    assert pw_resp.json()["changed"] is True
    assert pw_resp.json()["revoked_sessions_count"] >= 1

    _use_cookie(client, cookie2)
    assert client.get("/api/v2/settings/context").status_code == 401

    _login(client, world["owner_one"].email, new_pw)


def test_settings_templates_silo_isolation_and_dual_role_preview(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    world = _seed_settings_iam_world(db_session, default_org, second_org)

    b_cookie = _login(client, world["building_admin"].email, world["password"])
    o_cookie = _login(client, world["owner_one"].email, world["password"])
    dual_cookie = _login(client, world["dual_role_user"].email, world["password"])

    # Building admin: can access notice (200), gets 404 on receipt
    _use_cookie(client, b_cookie)
    assert (
        client.get(
            "/api/v2/settings/templates/notice",
            params={"building_uuid": world["b1"].public_uuid},
        ).status_code
        == 200
    )
    assert (
        client.get(
            "/api/v2/settings/templates/receipt",
            params={"building_uuid": world["b1"].public_uuid},
        ).status_code
        == 404
    )

    # Unit owner: can access receipt (200), gets 404 on notice
    _use_cookie(client, o_cookie)
    assert client.get("/api/v2/settings/templates/receipt").status_code == 200
    assert (
        client.get(
            "/api/v2/settings/templates/notice",
            params={"building_uuid": world["b1"].public_uuid},
        ).status_code
        == 404
    )

    # Dual-role: can save custom notice and preview Combined Receipt
    _use_cookie(client, dual_cookie)
    put_resp = client.put(
        "/api/v2/settings/templates/notice",
        json={
            "lang": "el",
            "building_uuid": world["b1"].public_uuid,
            "scope_type": "building",
            "custom_title": "Ειδική Ειδοποίηση {{building_name}}",
            "custom_body": "<p>Ποσό: {{total_amount}}</p>",
        },
    )
    assert put_resp.status_code == 200, put_resp.text
    assert put_resp.json()["is_customized"] is True

    prev_resp = client.post(
        "/api/v2/settings/templates/receipt/preview",
        json={
            "lang": "el",
            "combined_mode": True,
            "fmt": "html",
            "custom_title": "Συνδυασμένη Απόδειξη",
        },
    )
    assert prev_resp.status_code == 200, prev_resp.text
    assert "text/html" in prev_resp.headers["content-type"]
    assert "Συνδυασμένη Απόδειξη" in prev_resp.text

    del_resp = client.delete(
        "/api/v2/settings/templates/notice",
        params={"lang": "el", "building_uuid": world["b1"].public_uuid, "scope_type": "building"},
    )
    assert del_resp.status_code == 200
    assert del_resp.json()["deleted"] is True


def test_settings_context_empty_db_works(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
) -> None:
    """Empty DB (org_admin with zero buildings) still renders settings context cleanly."""
    iam_repo = SQLAlchemyIAMRepository(db_session)
    auth = LocalBuiltInAuthProvider.for_testing(iam_repo)
    pw = "EmptyDbPass#2026"
    user = iam_repo.create_user(
        IamUserRecord(
            email="empty.org@example.com",
            password_hash=auth.hash_password(pw),
            ui_language="el",
        )
    )
    assert user.id is not None and default_org.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=user.id,
            role="org_admin",
            scope_type="organization",
            scope_id=default_org.id,
        )
    )
    db_session.commit()

    cookie = _login(client, user.email, pw)
    _use_cookie(client, cookie)
    resp = client.get("/api/v2/settings/context")
    assert resp.status_code == 200
    data = resp.json()
    assert data["iban_summaries"] == []
    assert data["capabilities"]["can_manage_org_users"] is True
    assert len(data["placeholder_catalog"]) > 0


def test_iam_admin_user_crud_invite_claim_gdpr_and_audit_immutability(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    world = _seed_settings_iam_world(db_session, default_org, second_org)

    org_cookie = _login(client, world["org_admin"].email, world["password"])
    bldg_cookie = _login(client, world["building_admin"].email, world["password"])

    # Non-org_admin gets 404 on org user management
    _use_cookie(client, bldg_cookie)
    assert client.get("/api/v2/iam/users").status_code == 404

    # List users as org_admin
    _use_cookie(client, org_cookie)
    list_resp = client.get("/api/v2/iam/users")
    assert list_resp.status_code == 200, list_resp.text
    assert len(list_resp.json()["users"]) >= 5

    # Create user via Invite-to-Claim
    create_resp = client.post(
        "/api/v2/iam/users",
        json={
            "email": "invited.staff@example.com",
            "send_invite": True,
            "ui_language": "el",
            "roles": [
                {
                    "role": "field_staff",
                    "scope_type": "building",
                    "scope_uuid": world["b1"].public_uuid,
                    "is_read_only": False,
                }
            ],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    invited_uuid = created["user"]["public_uuid"]
    raw_invite_token = created["invite"]["raw_token"]
    assert raw_invite_token
    assert created["user"]["pending_invite_status"] == "pending"

    pending_org_admin_resp = client.post(
        "/api/v2/iam/users",
        json={
            "email": "pending.org.admin@example.com",
            "send_invite": True,
            "roles": [
                {
                    "role": "org_admin",
                    "scope_type": "organization",
                    "is_read_only": False,
                }
            ],
        },
    )
    assert pending_org_admin_resp.status_code == 201, pending_org_admin_resp.text
    pending_org_admin = pending_org_admin_resp.json()
    pending_org_admin_uuid = pending_org_admin["user"]["public_uuid"]
    pending_org_admin_link_uuid = pending_org_admin["invite"]["meta"]["magic_link_uuid"]
    assert pending_org_admin["user"]["pending_invite_status"] == "pending"

    pending_list_resp = client.get("/api/v2/iam/users")
    pending_list = {u["public_uuid"]: u for u in pending_list_resp.json()["users"]}
    assert pending_list[pending_org_admin_uuid]["pending_invite_status"] == "pending"

    revoked_resp = client.post(f"/api/v2/iam/magic-links/{pending_org_admin_link_uuid}/revoke")
    assert revoked_resp.status_code == 200, revoked_resp.text
    revoked_list_resp = client.get("/api/v2/iam/users?include_inactive=true")
    revoked_list = {u["public_uuid"]: u for u in revoked_list_resp.json()["users"]}
    assert revoked_list[pending_org_admin_uuid]["pending_invite_status"] == "revoked"

    expired_org_admin_resp = client.post(
        "/api/v2/iam/users",
        json={
            "email": "expired.org.admin@example.com",
            "send_invite": True,
            "roles": [
                {
                    "role": "org_admin",
                    "scope_type": "organization",
                    "is_read_only": False,
                }
            ],
        },
    )
    assert expired_org_admin_resp.status_code == 201, expired_org_admin_resp.text
    expired_org_admin = expired_org_admin_resp.json()
    expired_org_admin_uuid = expired_org_admin["user"]["public_uuid"]
    expired_link_uuid = expired_org_admin["invite"]["meta"]["magic_link_uuid"]
    expired_link = db_session.query(IamMagicLink).filter(IamMagicLink.public_uuid == expired_link_uuid).one()
    expired_link.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()

    expired_list_resp = client.get("/api/v2/iam/users?include_inactive=true")
    expired_list = {u["public_uuid"]: u for u in expired_list_resp.json()["users"]}
    assert expired_list[expired_org_admin_uuid]["pending_invite_status"] == "expired"

    # Claim invite -> sets password & returns session cookie
    _use_cookie(client, None)
    claim_resp = client.post(
        "/api/v2/auth/claim-invite",
        json={"token": raw_invite_token, "password": "ClaimedPass#2026"},
    )
    assert claim_resp.status_code == 200, claim_resp.text
    assert claim_resp.cookies.get(SESSION_COOKIE_NAME)

    _login(client, "invited.staff@example.com", "ClaimedPass#2026")

    # Deactivate and GDPR-anonymize invited user
    _use_cookie(client, org_cookie)
    patch_resp = client.patch(
        f"/api/v2/iam/users/{invited_uuid}",
        json={"is_active": False},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["is_active"] is False

    del_resp = client.delete(f"/api/v2/iam/users/{invited_uuid}")
    assert del_resp.status_code == 200, del_resp.text
    del_data = del_resp.json()
    assert del_data["anonymized_email"].startswith("deleted_")
    assert del_data["anonymized_email"].endswith("@anonymized.local")

    # Verify IamAuditLog immutability (append-only ORM guard)
    audit_row = db_session.query(IamAuditLog).first()
    assert audit_row is not None
    with pytest.raises(Exception):
        audit_row.action = "tampered"
        db_session.flush()
    db_session.rollback()


def test_iam_admin_3silo_delegations_and_magic_link_lifecycle(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    world = _seed_settings_iam_world(db_session, default_org, second_org)

    o1_cookie = _login(client, world["owner_one"].email, world["password"])
    org_cookie = _login(client, world["org_admin"].email, world["password"])

    # Create a delegate user in org1 (starting with read-only co_owner on apt1)
    _use_cookie(client, org_cookie)
    delegate_resp = client.post(
        "/api/v2/iam/users",
        json={
            "email": "delegate.pm@example.com",
            "password": "DelegatePass#2026",
            "send_invite": False,
            "roles": [
                {
                    "role": "co_owner",
                    "scope_type": "unit",
                    "scope_uuid": world["apt1"].public_uuid,
                    "is_read_only": True,
                }
            ],
        },
    )
    assert delegate_resp.status_code == 201, delegate_resp.text
    delegate_uuid = delegate_resp.json()["user"]["public_uuid"]

    # unit_owner can grant property_manager on their OWN apartment (apt1)
    _use_cookie(client, o1_cookie)
    grant_ok = client.post(
        "/api/v2/iam/roles",
        json={
            "user_uuid": delegate_uuid,
            "role": "property_manager",
            "scope_type": "unit",
            "scope_uuid": world["apt1"].public_uuid,
            "is_read_only": False,
        },
    )
    assert grant_ok.status_code == 201, grant_ok.text
    role_id = grant_ok.json()["role_id"]

    # unit_owner gets 404 when trying to grant on another owner's apartment (apt2)
    grant_other_apt = client.post(
        "/api/v2/iam/roles",
        json={
            "user_uuid": delegate_uuid,
            "role": "property_manager",
            "scope_type": "unit",
            "scope_uuid": world["apt2"].public_uuid,
        },
    )
    assert grant_other_apt.status_code == 404

    # unit_owner gets 404 when trying to grant BUILDING_SILO role
    grant_bldg = client.post(
        "/api/v2/iam/roles",
        json={
            "user_uuid": delegate_uuid,
            "role": "field_staff",
            "scope_type": "building",
            "scope_uuid": world["b1"].public_uuid,
        },
    )
    assert grant_bldg.status_code == 404

    # Revoke role
    revoke_role = client.delete(f"/api/v2/iam/roles/{role_id}")
    assert revoke_role.status_code == 200
    assert revoke_role.json()["revoked"] is True

    # Magic link issue -> rotate -> /m/{token} -> upgrade-magic-link -> revoke
    issue_resp = client.post(
        "/api/v2/iam/magic-links",
        json={
            "scope_type": "lease",
            "scope_uuid": world["lease1"].public_uuid,
            "role": "tenant",
            "is_read_only": True,
            "ttl_days": 30,
        },
    )
    assert issue_resp.status_code == 201, issue_resp.text
    link_uuid = issue_resp.json()["meta"]["magic_link_uuid"]

    rotate_resp = client.post(
        f"/api/v2/iam/magic-links/{link_uuid}/rotate",
        json={"ttl_days": 14},
    )
    assert rotate_resp.status_code == 200, rotate_resp.text
    new_link_uuid = rotate_resp.json()["meta"]["magic_link_uuid"]
    new_raw_token = rotate_resp.json()["raw_token"]
    assert new_link_uuid != link_uuid

    # Resolve /m/{token} (sets magic-link cookie on client) and upgrade to permanent user
    _use_cookie(client, None)
    m_resp = client.get(f"/m/{new_raw_token}", follow_redirects=False)
    assert m_resp.status_code == 303

    upgrade_resp = client.post(
        "/api/v2/auth/upgrade-magic-link",
        json={
            "email": "upgraded.tenant@example.com",
            "password": "UpgradedPass#2026",
            "revoke_magic_link": False,
        },
    )
    assert upgrade_resp.status_code == 200, upgrade_resp.text

    _use_cookie(client, o1_cookie)
    rev_resp = client.post(f"/api/v2/iam/magic-links/{new_link_uuid}/revoke")
    assert rev_resp.status_code == 200
    assert rev_resp.json()["revoked"] is True


def test_saas_subscription_402_vs_readonly_export_and_grace_period(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world = _seed_settings_iam_world(db_session, default_org, second_org)

    default_org.subscription_status = "expired"
    db_session.commit()
    monkeypatch.setenv("DEPLOYMENT_MODE", "saas")

    org_cookie = _login(client, world["org_admin"].email, world["password"])
    plat_cookie = _login(client, world["platform_org_admin"].email, world["password"])

    # Writes are blocked with HTTP 402
    _use_cookie(client, org_cookie)
    assert (
        client.put(
            "/api/v2/settings/templates/notice",
            json={
                "lang": "el",
                "building_uuid": world["b1"].public_uuid,
                "scope_type": "building",
                "custom_title": "Blocked",
            },
        ).status_code
        == 402
    )

    # Read-Only & Export remain accessible (200)
    assert client.get("/api/v2/settings/context").status_code == 200
    assert client.get("/api/v2/iam/users").status_code == 200
    assert client.get("/api/v2/export/xlsx").status_code == 200

    # Non-platform-admin cannot grant grace period (404)
    assert (
        client.post(
            f"/api/v2/iam/organizations/{default_org.public_uuid}/grant-grace-period",
            json={"days": 14, "reason": "Unauthorized attempt"},
        ).status_code
        == 404
    )

    # Platform admin grants 14-day grace period
    _use_cookie(client, plat_cookie)
    grace_resp = client.post(
        f"/api/v2/iam/organizations/{default_org.public_uuid}/grant-grace-period",
        json={"days": 14, "reason": "Bank transfer pending"},
    )
    assert grace_resp.status_code == 200, grace_resp.text
    assert grace_resp.json()["subscription_status"] == "grace"

    # Writes now succeed again!
    _use_cookie(client, org_cookie)
    assert (
        client.put(
            "/api/v2/settings/templates/notice",
            json={
                "lang": "el",
                "building_uuid": world["b1"].public_uuid,
                "scope_type": "building",
                "custom_title": "Allowed after grace",
            },
        ).status_code
        == 200
    )


def test_platform_organization_api_crud_gate_and_step_up(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEPLOYMENT_MODE", "self_hosted")
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", "test-master-key-for-platform-org-api")
    world = _seed_settings_iam_world(db_session, default_org, second_org)

    org_cookie = _login(client, world["org_admin"].email, world["password"])
    _use_cookie(client, org_cookie)
    assert client.get("/api/v2/iam/organizations").status_code == 404
    assert client.post(
        f"/api/v2/iam/organizations/{second_org.public_uuid}/reactivate",
        json={"current_password": world["password"]},
    ).status_code == 404

    plat_cookie = _login(client, world["platform_org_admin"].email, world["password"])
    _use_cookie(client, plat_cookie)
    list_resp = client.get("/api/v2/iam/organizations")
    assert list_resp.status_code == 200, list_resp.text
    assert default_org.public_uuid in {
        item["organization_uuid"] for item in list_resp.json()["organizations"]
    }

    create_resp = client.post(
        "/api/v2/iam/organizations",
        json={
            "name": "Created via API",
            "initial_admin_email": "created.api@example.com",
            "grant_self_org_admin": True,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    created_uuid = created["organization"]["organization_uuid"]
    assert created["organization"]["user_count"] == 2
    assert created["organization"]["allow_multi_country"] is False
    assert created["invite"]["raw_token"]

    patch_resp = client.patch(
        f"/api/v2/iam/organizations/{created_uuid}",
        json={"name": "Renamed via API"},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert patch_resp.json()["name"] == "Renamed via API"

    wrong_name = client.request(
        "DELETE",
        f"/api/v2/iam/organizations/{created_uuid}",
        json={"confirm_name": "created via api", "current_password": world["password"]},
    )
    assert wrong_name.status_code == 422

    missing_step_up = client.request(
        "DELETE",
        f"/api/v2/iam/organizations/{created_uuid}",
        json={"confirm_name": "Renamed via API"},
    )
    assert missing_step_up.status_code == 403

    delete_resp = client.request(
        "DELETE",
        f"/api/v2/iam/organizations/{created_uuid}",
        json={"confirm_name": "Renamed via API", "current_password": world["password"]},
    )
    assert delete_resp.status_code == 200, delete_resp.text
    assert delete_resp.json()["deleted"] is True

    missing_reactivate_step_up = client.post(
        f"/api/v2/iam/organizations/{created_uuid}/reactivate",
        json={"current_password": "wrong-password"},
    )
    assert missing_reactivate_step_up.status_code == 403

    reactivate_resp = client.post(
        f"/api/v2/iam/organizations/{created_uuid}/reactivate",
        json={"current_password": world["password"]},
    )
    assert reactivate_resp.status_code == 200, reactivate_resp.text
    assert reactivate_resp.json()["organization_uuid"] == created_uuid
    assert reactivate_resp.json()["is_active"] is True
    assert reactivate_resp.json()["reactivated_at"]

    already_active = client.post(
        f"/api/v2/iam/organizations/{created_uuid}/reactivate",
        json={"current_password": world["password"]},
    )
    assert already_active.status_code == 409

    unknown_reactivate = client.post(
        "/api/v2/iam/organizations/not-a-uuid/reactivate",
        json={"current_password": world["password"]},
    )
    assert unknown_reactivate.status_code == 404

    grant_resp = client.post(
        f"/api/v2/iam/organizations/{second_org.public_uuid}/grant-self-admin"
    )
    assert grant_resp.status_code == 200, grant_resp.text
    assert grant_resp.json()["role"] == "org_admin"

    delete_second = client.request(
        "DELETE",
        f"/api/v2/iam/organizations/{second_org.public_uuid}",
        json={"confirm_name": second_org.name, "current_password": world["password"]},
    )
    assert delete_second.status_code == 200, delete_second.text


def test_platform_organization_property_defaults_and_country_exceptions(
    client: TestClient,
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEPLOYMENT_MODE", "self_hosted")
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", "test-master-key-for-platform-org-api")
    world = _seed_settings_iam_world(db_session, default_org, second_org)
    load = CountryRegistry.load
    greece = load("GR")
    policy = greece.rental_policies[0]
    zone = replace(
        policy.rent["time_zone"], default="America/Toronto",
        allowed=("America/Toronto", "America/Thunder_Bay"), override_at=("organization",),
    )
    canada = replace(greece, country_code="CA", country_name="Canada", rental_policies=(
        replace(policy, subdivision="CA-ON", rent={"time_zone": zone}),
    ))
    monkeypatch.setattr(CountryRegistry, "load", staticmethod(lambda code: canada if code == "CA" else load(code)))
    monkeypatch.setattr(CountryRegistry, "list_available", staticmethod(lambda: ("CA", "GR")))

    url = "/api/v2/iam/organizations"
    defaults = {
        "property_country_code": "CA",
        "property_subdivision": "CA-ON",
        "property_time_zone": "America/Thunder_Bay",
        "allow_multi_country": True,
    }
    create_payload = {"name": "Property jurisdictions", "initial_admin_email": "jurisdiction@example.com", **defaults}
    _use_cookie(client, _login(client, world["org_admin"].email, world["password"]))
    assert client.post(url, json=create_payload).status_code == 404
    assert client.patch(f"{url}/{default_org.public_uuid}", json=defaults).status_code == 404

    _use_cookie(client, _login(client, world["platform_org_admin"].email, world["password"]))
    listing = client.get(url).json()
    choices = listing["property_jurisdiction_options"]
    original_orgs = {item["organization_uuid"]: item for item in listing["organizations"]}
    assert choices[0] == {
        "country_code": "CA", "country_name": "Canada",
        "subdivisions": [{"subdivision": "CA-ON", "time_zones": ["America/Thunder_Bay", "America/Toronto"]}],
    }
    assert client.post(url, json={**create_payload, "allow_multi_country": "true"}).status_code == 422
    created = client.post(url, json=create_payload)
    assert created.status_code == 201, created.text
    org = created.json()["organization"]
    org_url = f"{url}/{org['organization_uuid']}"
    assert {key: org[key] for key in defaults} == defaults

    invalid = client.patch(org_url, json={"property_time_zone": "Europe/Athens", "allow_multi_country": False})
    assert invalid.status_code == 422
    after_rejection = {item["organization_uuid"]: item for item in client.get(url).json()["organizations"]}
    assert {key: after_rejection[org["organization_uuid"]][key] for key in defaults} == defaults
    renamed = client.patch(org_url, json={"name": "Renamed property jurisdictions"})
    assert renamed.status_code == 200, renamed.text
    assert {key: renamed.json()[key] for key in defaults} == defaults

    changed = client.patch(org_url, json={"property_country_code": "GR", "allow_multi_country": False})
    assert changed.status_code == 200, changed.text
    expected = {
        "property_country_code": "GR", "property_subdivision": None,
        "property_time_zone": "Europe/Athens", "allow_multi_country": False,
    }
    assert {key: changed.json()[key] for key in expected} == expected
    persisted = {item["organization_uuid"]: item for item in client.get(url).json()["organizations"]}
    assert {key: persisted[org["organization_uuid"]][key] for key in expected} == expected
    assert {uuid: persisted[uuid] for uuid in original_orgs} == original_orgs
