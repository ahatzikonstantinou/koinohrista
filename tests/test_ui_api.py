"""Integration tests for FastAPI v2 Thin UI Router (`app/routers/ui.py`)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseBillRecord,
)
from app.iam import MAGIC_LINK_HEADER_NAME, SESSION_COOKIE_NAME, LocalBuiltInAuthProvider
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyLedgerRepository,
)


def _seed_ui_world(db_session: Session, default_org, second_org) -> dict:
    iam_repo = SQLAlchemyIAMRepository(db_session)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)
    auth = LocalBuiltInAuthProvider.for_testing(iam_repo)

    org1_id = default_org.id
    org2_id = second_org.id
    assert org1_id is not None and org2_id is not None

    # Buildings: B1 (with oil tank, 2 apts), B2 (no oil tank, 5 apts), B_other (Org 2)
    b1 = b_repo.create_building(
        BuildingRecord(
            organization_id=org1_id,
            name="Ευδόξου 26",
            address="Ευδόξου 26",
            city="Αθήνα",
            module_overrides={"has_oil_tank": True},
        )
    )
    b2 = b_repo.create_building(
        BuildingRecord(
            organization_id=org1_id,
            name="Πατησίων 100",
            address="Πατησίων 100",
            city="Αθήνα",
            module_overrides={"has_oil_tank": False},
        )
    )
    b_other = b_repo.create_building(
        BuildingRecord(
            organization_id=org2_id,
            name="Ξένο Κτήριο",
            address="Ξένης 1",
            city="Θεσσαλονίκη",
        )
    )
    assert b1.id is not None and b2.id is not None and b_other.id is not None

    apt1 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Α1",
            floor="1ος",
            sqm=Decimal("75.00"),
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Α2",
            floor="2ος",
            sqm=Decimal("75.00"),
        )
    )
    assert apt1.id is not None and apt2.id is not None
    heating_profile = b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org1_id,
            building_id=b1.id,
            name="Θέρμανση",
            code="heating",
            allocation_method="per_mill",
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("500.0000")),
                AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("500.0000")),
            ),
        )
    )
    b2_apts = [
        b_repo.create_apartment(
            ApartmentRecord(
                organization_id=org1_id,
                building_id=b2.id,
                name=f"Β{i}",
                floor=f"{i}ος",
            )
        )
        for i in range(1, 6)
    ]
    apt_other = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org2_id,
            building_id=b_other.id,
            name="Ξ1",
        )
    )
    assert apt1.id is not None and apt2.id is not None and apt_other.id is not None

    # Oil tank data for B1
    b_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=org1_id,
            building_id=b1.id,
            measured_at=datetime(2026, 3, 1, 8, 0, tzinfo=timezone.utc),
            liters=Decimal("400.00"),
            unit_price=Decimal("1.30"),
            estimated_value=Decimal("520.00"),
        )
    )
    b_repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=org1_id,
            building_id=b1.id,
            purchase_date=date(2026, 3, 5),
            liters=Decimal("500.00"),
            price_per_liter=Decimal("1.30"),
            total_cost=Decimal("650.00"),
            billing_year=2026,
            billing_month=3,
            remaining_liters=Decimal("500.00"),
        )
    )

    # Users & Roles
    def _create_user_with_role(
        email: str, role: str, scope_type: str, scope_id: int | None, org_id: int = org1_id
    ) -> tuple[IamUserRecord, str]:
        user = iam_repo.create_user(
            IamUserRecord(
                email=email,
                password_hash=auth.hash_password("Pass123!"),
                is_active=True,
            )
        )
        assert user.id is not None
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org_id,
                user_id=user.id,
                role=role,
                scope_type=scope_type,
                scope_id=scope_id,
            )
        )
        session = auth.authenticate_with_password(
            email=email, password="Pass123!", preferred_role=role
        )
        return user, session.raw_token

    b1_admin, b1_admin_tok = _create_user_with_role(
        "b1admin@example.com", "building_admin", "building", b1.id
    )
    b2_admin, b2_admin_tok = _create_user_with_role(
        "b2admin@example.com", "building_admin", "building", b2.id
    )
    owner1, owner1_tok = _create_user_with_role(
        "owner1@example.com", "unit_owner", "unit", apt1.id
    )
    other_org_user, other_org_tok = _create_user_with_role(
        "other@example.com", "building_admin", "organization", None, org_id=org2_id
    )
    assert owner1.id is not None

    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org1_id,
            apartment_id=apt1.id,
            owner_name="Κώστας Παπαδόπουλος",
            user_id=owner1.id,
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )

    # Lease for apt1 + Multi-role user (building_admin on b1 + tenant on apt1)
    lease1 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org1_id,
            apartment_id=apt1.id,
            tenant_name="Μαρία Γεωργίου",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("600.00"),
            is_active=True,
        )
    )
    assert lease1.id is not None

    dual_user = iam_repo.create_user(
        IamUserRecord(
            email="dual@example.com",
            password_hash=auth.hash_password("Pass123!"),
            is_active=True,
        )
    )
    assert dual_user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1_id,
            user_id=dual_user.id,
            role="building_admin",
            scope_type="building",
            scope_id=b1.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org1_id,
            user_id=dual_user.id,
            role="tenant",
            scope_type="lease",
            scope_id=lease1.id,
        )
    )
    payer1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org1_id,
            lease_id=lease1.id,
            payer_name="Μαρία Γεωργίου",
            user_id=dual_user.id,
            split_value=Decimal("100.00"),
        )
    )
    assert payer1.id is not None
    dual_session = auth.authenticate_with_password(
        email="dual@example.com", password="Pass123!", preferred_role="building_admin"
    )

    # Magic link scoped to lease1
    magic_link = auth.issue_magic_link(
        organization_uuid=default_org.public_uuid,
        scope_type="lease",
        scope_id=lease1.id,
        permissions={"role": "tenant", "actions": ["read"]},
    )

    # Statement + Assessments + Specific Bill for 2026-03
    stmt = l_repo.get_or_create_statement(
        b1.id,
        2026,
        3,
        organization_id=org1_id,
        due_date=date(2026, 3, 20),
    )
    assert stmt.id is not None
    l_repo.update_statement_status(
        stmt.public_uuid,
        "issued",
        total_amount=Decimal("200.00"),
        organization_id=org1_id,
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org1_id,
            building_id=b1.id,
            common_charge_statement_id=stmt.id,
            title="Καθαρισμός Κλιμακοστασίου",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("200.00"),
            category="general",
            bill_date=date(2026, 3, 2),
            include_in_monthly_sheet=True,
        )
    )
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org1_id,
            statement_id=stmt.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=payer1.id,
            payer_responsibility="tenant",
            amount_due=Decimal("100.00"),
            due_date=date(2026, 3, 20),
        )
    )
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org1_id,
            statement_id=stmt.id,
            apartment_id=apt2.id,
            payer_responsibility="owner",
            amount_due=Decimal("100.00"),
            due_date=date(2026, 3, 20),
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org1_id,
            building_id=b1.id,
            apartment_id=apt1.id,
            title="Επισκευή Βρύσης Α1",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("45.00"),
            category="plumbing",
            payer_responsibility="tenant",
            include_in_monthly_sheet=False,
            track_settlement=True,
            bill_date=date(2026, 3, 10),
            due_date=date(2026, 3, 25),
        )
    )

    db_session.commit()
    return {
        "org1": default_org,
        "org2": second_org,
        "b1": b1,
        "b2": b2,
        "b_other": b_other,
        "apt1": apt1,
        "apt2": apt2,
        "heating_profile": heating_profile,
        "b2_apts": b2_apts,
        "apt_other": apt_other,
        "lease1": lease1,
        "b1_admin": b1_admin,
        "b1_admin_tok": b1_admin_tok,
        "b2_admin_tok": b2_admin_tok,
        "owner1_tok": owner1_tok,
        "other_org_tok": other_org_tok,
        "dual_user": dual_user,
        "dual_tok": dual_session.raw_token,
        "magic_tok": magic_link.raw_token,
    }


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_ui_endpoints_require_authentication(client: TestClient) -> None:
    fake_uuid = str(uuid.uuid4())
    assert client.get("/api/v2/ui/context").status_code == 401
    assert client.get("/api/v2/ui/dashboard", params={"building_uuid": fake_uuid}).status_code == 401
    assert client.get("/api/v2/ui/units", params={"building_uuid": fake_uuid}).status_code == 401
    assert client.get(f"/api/v2/ui/units/{fake_uuid}").status_code == 401
    assert client.post("/api/v2/ui/workspace/switch", json={"target_role": "tenant"}).status_code == 401
    assert client.patch("/api/v2/ui/preferences", json={"theme_mode": "dark"}).status_code == 401
    assert client.get("/api/v2/ui/portal/tenant").status_code == 401
    assert (
        client.post(
            "/api/v2/ui/heating-oil/what-if",
            json={"building_uuid": fake_uuid, "liters": "100", "unit_price": "1.20"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v2/ui/payments/quick",
            json={"apartment_uuid": fake_uuid, "amount": "50.00"},
        ).status_code
        == 401
    )


def test_ui_context_zero_dead_ui_and_zero_enumeration(
    client: TestClient, db_session: Session, default_org, second_org
) -> None:
    world = _seed_ui_world(db_session, default_org, second_org)

    # B1 has oil tank -> heating_oil enabled
    resp_b1 = client.get(
        "/api/v2/ui/context",
        params={"building_uuid": world["b1"].public_uuid, "screen": "units"},
        headers=_bearer(world["b1_admin_tok"]),
    )
    assert resp_b1.status_code == 200
    body_b1 = resp_b1.json()
    assert body_b1["shell_type"] == "main_workspace"
    assert body_b1["has_oil_tank"] is True
    assert "heating_oil" in body_b1["enabled_modules"]
    assert any(item["id"] == "building" for item in body_b1["navigation_items"])
    assert all(item["id"] != "heating_oil" for item in body_b1["navigation_items"])
    assert body_b1["density"] == "bento_cards"
    assert body_b1["apartment_count"] == 2

    # B2 has NO oil tank and 5 apartments -> heating_oil omitted & compact_grid density
    resp_b2 = client.get(
        "/api/v2/ui/context",
        params={"building_uuid": world["b2"].public_uuid, "screen": "units"},
        headers=_bearer(world["b2_admin_tok"]),
    )
    assert resp_b2.status_code == 200
    body_b2 = resp_b2.json()
    assert body_b2["has_oil_tank"] is False
    assert "heating_oil" not in body_b2["enabled_modules"]
    assert all(item["id"] != "heating_oil" for item in body_b2["navigation_items"])
    assert body_b2["density"] == "compact_grid"
    assert body_b2["apartment_count"] == 5

    # Cross-org / unauthorized / invalid UUID -> 404 Zero Enumeration
    for bad_uuid in (world["b_other"].public_uuid, world["b2"].public_uuid, str(uuid.uuid4()), "bad-uuid"):
        r = client.get(
            "/api/v2/ui/context",
            params={"building_uuid": bad_uuid},
            headers=_bearer(world["b1_admin_tok"]),
        )
        assert r.status_code == 404
        assert r.json()["detail"] == "Not found"


def test_ui_dashboard_silo_scoping_and_oil_card(
    client: TestClient, db_session: Session, default_org, second_org
) -> None:
    world = _seed_ui_world(db_session, default_org, second_org)

    # B1 admin sees all 2 units and oil summary card
    resp_admin = client.get(
        "/api/v2/ui/dashboard",
        params={"building_uuid": world["b1"].public_uuid, "year": 2026, "month": 3},
        headers=_bearer(world["b1_admin_tok"]),
    )
    assert resp_admin.status_code == 200
    dash_admin = resp_admin.json()
    assert dash_admin["apartment_count"] == 2
    assert dash_admin["has_oil_tank"] is True
    assert dash_admin["oil_summary"] is not None
    assert "id" not in dash_admin

    # Owner1 only sees their 1 unit (apt1) via OWNERSHIP_SILO
    resp_owner = client.get(
        "/api/v2/ui/dashboard",
        params={"building_uuid": world["b1"].public_uuid, "year": 2026, "month": 3},
        headers=_bearer(world["owner1_tok"]),
    )
    assert resp_owner.status_code == 200
    dash_owner = resp_owner.json()
    assert dash_owner["apartment_count"] == 1
    assert "OWNERSHIP_SILO" in dash_owner["visible_silos"]

    # B2 admin (no oil tank) gets oil_summary=None
    resp_b2 = client.get(
        "/api/v2/ui/dashboard",
        params={"building_uuid": world["b2"].public_uuid, "year": 2026, "month": 3},
        headers=_bearer(world["b2_admin_tok"]),
    )
    assert resp_b2.status_code == 200
    assert resp_b2.json()["oil_summary"] is None

    # Cross-org & unauthorized -> 404
    assert (
        client.get(
            "/api/v2/ui/dashboard",
            params={"building_uuid": world["b_other"].public_uuid, "year": 2026, "month": 3},
            headers=_bearer(world["b1_admin_tok"]),
        ).status_code
        == 404
    )


def test_ui_units_list_unit_card_and_magic_link_isolation(
    client: TestClient, db_session: Session, default_org, second_org
) -> None:
    world = _seed_ui_world(db_session, default_org, second_org)

    # Units list for b1_admin
    resp_list = client.get(
        "/api/v2/ui/units",
        params={"building_uuid": world["b1"].public_uuid, "year": 2026, "month": 3, "sort": "overdue_first"},
        headers=_bearer(world["b1_admin_tok"]),
    )
    assert resp_list.status_code == 200
    list_body = resp_list.json()
    assert list_body["density"] == "bento_cards"
    assert len(list_body["items"]) == 2
    assert {item["apartment_uuid"] for item in list_body["items"]} == {
        world["apt1"].public_uuid,
        world["apt2"].public_uuid,
    }

    # Invalid sort rejected with 422
    assert (
        client.get(
            "/api/v2/ui/units",
            params={"building_uuid": world["b1"].public_uuid, "sort": "invalid_sort"},
            headers=_bearer(world["b1_admin_tok"]),
        ).status_code
        == 422
    )

    # Unit card for apt1 separates unpaid_period_assessments vs specific_bills
    resp_card = client.get(
        f"/api/v2/ui/units/{world['apt1'].public_uuid}",
        params={"year": 2026, "month": 3},
        headers=_bearer(world["b1_admin_tok"]),
    )
    assert resp_card.status_code == 200
    card = resp_card.json()
    assert card["apartment_uuid"] == world["apt1"].public_uuid
    assert len(card["unpaid_period_assessments"]) == 1
    assert Decimal(card["unpaid_period_assessments"][0]["balance_due"]) == Decimal("100.00")
    assert len(card["specific_bills"]) == 1
    assert card["specific_bills"][0]["title"] == "Επισκευή Βρύσης Α1"
    assert Decimal(card["specific_bills"][0]["balance_due"]) == Decimal("45.00")

    # Owner1 cannot read apt2 or apt_other -> 404 Zero Enumeration
    for forbidden_apt in (world["apt2"].public_uuid, world["apt_other"].public_uuid, str(uuid.uuid4())):
        assert (
            client.get(
                f"/api/v2/ui/units/{forbidden_apt}",
                headers=_bearer(world["owner1_tok"]),
            ).status_code
            == 404
        )

    # Magic link actor sees tenant_portal, can read apt1, denied (404) for apt2
    magic_headers = {MAGIC_LINK_HEADER_NAME: world["magic_tok"]}
    magic_ctx = client.get("/api/v2/ui/context", headers=magic_headers)
    assert magic_ctx.status_code == 200
    assert magic_ctx.json()["shell_type"] == "tenant_portal"
    assert magic_ctx.json()["workspace_switcher"]["show"] is False

    assert client.get(f"/api/v2/ui/units/{world['apt1'].public_uuid}", headers=magic_headers).status_code == 200
    assert client.get(f"/api/v2/ui/units/{world['apt2'].public_uuid}", headers=magic_headers).status_code == 404


def test_workspace_switch_persists_role_audit_and_rejects_unauthorized(
    client: TestClient, db_session: Session, default_org, second_org
) -> None:
    world = _seed_ui_world(db_session, default_org, second_org)

    # Initial context via cookie: building_admin with multi-role switcher shown
    client.cookies.set(SESSION_COOKIE_NAME, world["dual_tok"])
    try:
        ctx_before = client.get("/api/v2/ui/context")
        assert ctx_before.status_code == 200
        before_json = ctx_before.json()
        assert before_json["active_role"] == "building_admin"
        assert before_json["shell_type"] == "main_workspace"
        assert before_json["workspace_switcher"]["show"] is True
        assert [opt["role"] for opt in before_json["workspace_switcher"]["options"]] == [
            "building_admin",
            "tenant",
        ]

        # Switch to tenant
        sw_resp = client.post(
            "/api/v2/ui/workspace/switch",
            json={"target_role": "tenant"},
        )
        assert sw_resp.status_code == 200
        sw_json = sw_resp.json()
        assert sw_json["active_role"] == "tenant"
        assert sw_json["shell_type"] == "tenant_portal"
        assert sw_json["shell_url"] == "/portal/tenant"
        assert sw_json["workspace_switcher"]["return_to_management_url"] == "/"
        assert sw_json["workspace_switcher"]["return_to_management_role"] == "building_admin"

        # Subsequent GET /context reflects persisted role across a new DB session
        ctx_after = client.get("/api/v2/ui/context")
        assert ctx_after.status_code == 200
        assert ctx_after.json()["active_role"] == "tenant"
        assert ctx_after.json()["shell_type"] == "tenant_portal"

        # Audit log recorded session_role_switched
        iam_repo = SQLAlchemyIAMRepository(db_session)
        logs = iam_repo.list_audit_logs(world["org1"].id, action="session_role_switched")
        assert len(logs) == 1
        assert logs[0].old_value_json == {"active_role": "building_admin"}
        assert logs[0].new_value_json == {"active_role": "tenant"}

        # Switching to ungranted role -> 403 Forbidden
        denied = client.post(
            "/api/v2/ui/workspace/switch",
            json={"target_role": "org_admin"},
        )
        assert denied.status_code == 403
    finally:
        client.cookies.clear()

    # Magic link cannot switch role -> 403 Forbidden
    magic_denied = client.post(
        "/api/v2/ui/workspace/switch",
        json={"target_role": "building_admin"},
        headers={MAGIC_LINK_HEADER_NAME: world["magic_tok"]},
    )
    assert magic_denied.status_code == 403


def test_preferences_patch_persistence_and_validation(
    client: TestClient, db_session: Session, default_org, second_org
) -> None:
    world = _seed_ui_world(db_session, default_org, second_org)
    headers = _bearer(world["b1_admin_tok"])

    # 1. Invalid custom HEX values rejected (422)
    for bad_hex in ("not-hex", "#12345", "#1234567", "#GGGGGG", "1D4ED8", ""):
        r = client.patch(
            "/api/v2/ui/preferences",
            json={"accent_preset": "custom", "accent_custom_hex": bad_hex},
            headers=headers,
        )
        assert r.status_code == 422, f"Expected 422 for {bad_hex!r}"

    # 2. accent_preset='custom' without accent_custom_hex rejected (422)
    assert (
        client.patch(
            "/api/v2/ui/preferences",
            json={"accent_preset": "custom"},
            headers=headers,
        ).status_code
        == 422
    )

    # 3. Invalid font_scale_pct / theme_mode / extra field rejected (422)
    assert (
        client.patch("/api/v2/ui/preferences", json={"font_scale_pct": 110}, headers=headers).status_code
        == 422
    )
    assert (
        client.patch("/api/v2/ui/preferences", json={"theme_mode": "neon"}, headers=headers).status_code
        == 422
    )
    assert (
        client.patch("/api/v2/ui/preferences", json={"unknown_key": "x"}, headers=headers).status_code
        == 422
    )

    # 4. Foreign / unauthorized building in density override -> 404 Zero Enumeration (and no mutation)
    assert (
        client.patch(
            "/api/v2/ui/preferences",
            json={
                "theme_mode": "dark",
                "density": {
                    "screen": "units",
                    "building_uuid": world["b_other"].public_uuid,
                    "density": "compact_grid",
                },
            },
            headers=headers,
        ).status_code
        == 404
    )

    # 5. Valid PATCH persists theme, font scale, accent custom HEX, language, and per-screen density
    patch_resp = client.patch(
        "/api/v2/ui/preferences",
        json={
            "theme_mode": "high_contrast",
            "font_scale_pct": 140,
            "accent_preset": "custom",
            "accent_custom_hex": "#1d4ed8",
            "ui_language": "en",
            "density": {
                "screen": "units",
                "building_uuid": world["b1"].public_uuid,
                "density": "compact_grid",
            },
        },
        headers=headers,
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    assert patched["density"] == "compact_grid"
    assert patched["accessibility"] == {
        "theme_mode": "high_contrast",
        "accent_preset": "custom",
        "accent_custom_hex": "#1D4ED8",
        "font_scale_pct": 140,
        "ui_language": "en",
        "text_direction": "ltr",
    }

    # Verify persistence on subsequent GET /context and GET /units
    ctx_check = client.get(
        "/api/v2/ui/context",
        params={"building_uuid": world["b1"].public_uuid, "screen": "units"},
        headers=headers,
    )
    assert ctx_check.status_code == 200
    assert ctx_check.json()["density"] == "compact_grid"
    assert ctx_check.json()["accessibility"]["theme_mode"] == "high_contrast"
    assert ctx_check.json()["accessibility"]["accent_custom_hex"] == "#1D4ED8"
    assert ctx_check.json()["accessibility"]["font_scale_pct"] == 140

    units_check = client.get(
        "/api/v2/ui/units",
        params={"building_uuid": world["b1"].public_uuid, "year": 2026, "month": 3},
        headers=headers,
    )
    assert units_check.status_code == 200
    assert units_check.json()["density"] == "compact_grid"

    # Dashboard screen was NOT overridden, so b1 (2 apts) still defaults to bento_cards
    dash_ctx = client.get(
        "/api/v2/ui/context",
        params={"building_uuid": world["b1"].public_uuid, "screen": "dashboard"},
        headers=headers,
    )
    assert dash_ctx.status_code == 200
    assert dash_ctx.json()["density"] == "bento_cards"

    # Magic link cannot update preferences -> 403
    assert (
        client.patch(
            "/api/v2/ui/preferences",
            json={"theme_mode": "dark"},
            headers={MAGIC_LINK_HEADER_NAME: world["magic_tok"]},
        ).status_code
        == 403
    )


def test_ui_tenant_portal_endpoint_silo_trust_banner_and_zero_enumeration(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.iam.crypto import FieldCryptoService, _build_cached_service

    master_key = "test-ui-portal-master-key-32bytes"
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", master_key)
    _build_cached_service.cache_clear()
    try:
        world = _seed_ui_world(db_session, default_org, second_org)
        crypto = FieldCryptoService(master_key)
        b_repo = SQLAlchemyBuildingRepository(db_session)
        iban_plain = "GR1601101250000000012300695"
        from dataclasses import replace

        b_repo.update_building(
            replace(
                world["b1"],
                beneficiary_name="Διαχείριση Ευδόξου 26",
                iban_encrypted=crypto.encrypt_iban(iban_plain),
                iban_hmac=crypto.compute_iban_hmac(iban_plain),
            ),
            organization_id=world["org1"].id,
        )
        db_session.commit()

        # Magic link scoped to lease1 gets Trust Banner + IBAN Copy-Helpers + Zero Switcher
        ml_resp = client.get(
            "/api/v2/ui/portal/tenant",
            params={"year": 2026, "month": 3},
            headers={MAGIC_LINK_HEADER_NAME: world["magic_tok"]},
        )
        assert ml_resp.status_code == 200
        ml_json = ml_resp.json()
        assert ml_json["visible_silos"] == ["TENANCY_SILO"]
        assert ml_json["trust_banner"]["beneficiary_name"] == "Διαχείριση Ευδόξου 26"
        assert ml_json["trust_banner"]["iban_lock_verified"] is True
        assert ml_json["trust_banner"]["is_first_payment"] is True
        assert ml_json["copy_helpers"]["iban_display"] == iban_plain
        assert ml_json["copy_helpers"]["can_copy_iban"] is True
        assert Decimal(ml_json["total_balance_due"]) == Decimal("745.00")
        assert ml_json["workspace_switcher"]["show"] is False

        # Cross-building query -> 404 Zero Enumeration
        assert (
            client.get(
                "/api/v2/ui/portal/tenant",
                params={"building_uuid": world["b2"].public_uuid},
                headers={MAGIC_LINK_HEADER_NAME: world["magic_tok"]},
            ).status_code
            == 404
        )

        # Non-tenant roles cannot access tenant portal -> 404 Zero Enumeration
        assert (
            client.get(
                "/api/v2/ui/portal/tenant",
                headers=_bearer(world["b1_admin_tok"]),
            ).status_code
            == 404
        )
        assert (
            client.get(
                "/api/v2/ui/portal/tenant",
                headers=_bearer(world["owner1_tok"]),
            ).status_code
            == 404
        )

        # Dual-role user switched to tenant sees return_to_management_url="/"
        sw = client.post(
            "/api/v2/ui/workspace/switch",
            json={"target_role": "tenant"},
            headers=_bearer(world["dual_tok"]),
        )
        assert sw.status_code == 200
        dual_resp = client.get(
            "/api/v2/ui/portal/tenant",
            params={"year": 2026, "month": 3},
            headers=_bearer(world["dual_tok"]),
        )
        assert dual_resp.status_code == 200
        dual_json = dual_resp.json()
        assert dual_json["workspace_switcher"]["show"] is True
        assert dual_json["workspace_switcher"]["return_to_management_url"] == "/"
    finally:
        _build_cached_service.cache_clear()


def test_ui_heating_oil_what_if_endpoint_bidirectional_and_400_guard(
    client: TestClient, db_session: Session, default_org, second_org
) -> None:
    world = _seed_ui_world(db_session, default_org, second_org)
    b_repo = SQLAlchemyBuildingRepository(db_session)
    purchases_before = len(b_repo.list_oil_purchases(world["b1"].id, organization_id=world["org1"].id))

    # 1. Valid bidirectional calculation (liters + unit_price -> total_cost) with 30%/70% live preview
    resp = client.post(
        "/api/v2/ui/heating-oil/what-if",
        json={
            "building_uuid": world["b1"].public_uuid,
            "allocation_profile_uuid": world["heating_profile"].public_uuid,
            "year": 2026,
            "month": 3,
            "liters": "500.00",
            "unit_price": "1.30",
        },
        headers=_bearer(world["b1_admin_tok"]),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["is_what_if"] is True
    assert body["computed_field"] == "total_cost"
    assert Decimal(body["total_cost"]) == Decimal("650.00")
    assert body["closed_unit_rule_applied"] is True
    assert body["visible_apartments_count"] == 2
    # Must NOT persist anything to DB
    assert len(b_repo.list_oil_purchases(world["b1"].id, organization_id=world["org1"].id)) == purchases_before

    # 2. Owner1 gets Silo-filtered preview (only apt1 visible)
    owner_resp = client.post(
        "/api/v2/ui/heating-oil/what-if",
        json={
            "building_uuid": world["b1"].public_uuid,
            "allocation_profile_uuid": world["heating_profile"].public_uuid,
            "year": 2026,
            "month": 3,
            "liters": "500.00",
            "total_cost": "650.00",
        },
        headers=_bearer(world["owner1_tok"]),
    )
    assert owner_resp.status_code == 200
    assert owner_resp.json()["computed_field"] == "unit_price"
    assert Decimal(owner_resp.json()["unit_price"]) == Decimal("1.30")
    assert owner_resp.json()["visible_apartments_count"] == 1
    assert owner_resp.json()["shares"][0]["apartment_uuid"] == world["apt1"].public_uuid

    # 3. Building without oil tank (b2) -> HTTP 400 ModuleDisabledError
    disabled_resp = client.post(
        "/api/v2/ui/heating-oil/what-if",
        json={
            "building_uuid": world["b2"].public_uuid,
            "liters": "100.00",
            "unit_price": "1.30",
        },
        headers=_bearer(world["b2_admin_tok"]),
    )
    assert disabled_resp.status_code == 400

    # 4. Invalid bidirectional input (only 1 of 3 provided) -> 422
    invalid_resp = client.post(
        "/api/v2/ui/heating-oil/what-if",
        json={"building_uuid": world["b1"].public_uuid, "liters": "100.00"},
        headers=_bearer(world["b1_admin_tok"]),
    )
    assert invalid_resp.status_code == 422

    # 5. Cross-org / unauthorized / magic-link tenant -> 404 Zero Enumeration
    for bad_bld, tok, is_magic in (
        (world["b_other"].public_uuid, world["b1_admin_tok"], False),
        (world["b2"].public_uuid, world["b1_admin_tok"], False),
        (world["b1"].public_uuid, world["magic_tok"], True),
    ):
        hdrs = {MAGIC_LINK_HEADER_NAME: tok} if is_magic else _bearer(tok)
        r = client.post(
            "/api/v2/ui/heating-oil/what-if",
            json={"building_uuid": bad_bld, "liters": "100.00", "unit_price": "1.30"},
            headers=hdrs,
        )
        assert r.status_code == 404
        assert r.json()["detail"] == "Not found"


def test_ui_quick_payment_idempotency_silo_decimal_validation_and_audit_log(
    client: TestClient, db_session: Session, default_org, second_org
) -> None:
    world = _seed_ui_world(db_session, default_org, second_org)
    l_repo = SQLAlchemyLedgerRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)

    # 1. Validation checks (422)
    for bad_payload in (
        {"apartment_uuid": world["apt1"].public_uuid, "amount": "0.00"},
        {"apartment_uuid": world["apt1"].public_uuid, "amount": "-5.00"},
        {"apartment_uuid": world["apt1"].public_uuid, "amount": True},
        {"apartment_uuid": world["apt1"].public_uuid, "amount": "abc"},
        {"apartment_uuid": world["apt1"].public_uuid, "amount": "10.00", "payment_method": "crypto"},
        {
            "apartment_uuid": world["apt1"].public_uuid,
            "amount": "10.00",
            "lease_payer_uuid": str(uuid.uuid4()),
            "unit_owner_uuid": str(uuid.uuid4()),
        },
    ):
        r = client.post(
            "/api/v2/ui/payments/quick",
            json=bad_payload,
            headers=_bearer(world["b1_admin_tok"]),
        )
        assert r.status_code == 422

    # Blank Idempotency-Key -> 422
    assert (
        client.post(
            "/api/v2/ui/payments/quick",
            json={"apartment_uuid": world["apt1"].public_uuid, "amount": "10.00"},
            headers={**_bearer(world["b1_admin_tok"]), "Idempotency-Key": "   "},
        ).status_code
        == 422
    )

    # 2. Zero Enumeration (404): cross-silo (building_admin paying rent), cross-unit, cross-org, read-only magic link
    assert (
        client.post(
            "/api/v2/ui/payments/quick",
            json={
                "apartment_uuid": world["apt1"].public_uuid,
                "amount": "600.00",
                "target_type": "rent",
                "year": 2026,
                "month": 3,
            },
            headers=_bearer(world["b1_admin_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v2/ui/payments/quick",
            json={"apartment_uuid": world["apt2"].public_uuid, "amount": "50.00"},
            headers=_bearer(world["owner1_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v2/ui/payments/quick",
            json={"apartment_uuid": world["apt_other"].public_uuid, "amount": "50.00"},
            headers=_bearer(world["b1_admin_tok"]),
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/api/v2/ui/payments/quick",
            json={"apartment_uuid": world["apt1"].public_uuid, "amount": "50.00"},
            headers={MAGIC_LINK_HEADER_NAME: world["magic_tok"]},
        ).status_code
        == 404
    )

    # 3. Record mixed quick payment (100.00 assessment + 45.00 specific_bill) with Idempotency-Key
    idem_headers = {**_bearer(world["b1_admin_tok"]), "Idempotency-Key": "quick-pay-apt1-001"}
    quick_payload = {
        "apartment_uuid": world["apt1"].public_uuid,
        "amount": "145.00",
        "payment_date": "2026-03-21",
        "payment_method": "bank_transfer",
        "target_type": "mixed",
        "year": 2026,
        "month": 3,
        "reference_code": "RF-145",
    }
    first = client.post("/api/v2/ui/payments/quick", json=quick_payload, headers=idem_headers)
    assert first.status_code == 200
    first_json = first.json()
    assert first_json["idempotent_replay"] is False
    assert first_json["idempotency_key"] == "quick-pay-apt1-001"
    assert first_json["verification_status"] == "verified"
    assert Decimal(first_json["amount"]) == Decimal("145.00")
    assert [(a["target_type"], Decimal(a["allocated_amount"])) for a in first_json["allocations"]] == [
        ("common_charge_assessment", Decimal("100.00")),
        ("specific_bill", Decimal("45.00")),
    ]

    # Verify unit card balance is now 0.00 for building_admin and audit log exists
    card_after = client.get(
        f"/api/v2/ui/units/{world['apt1'].public_uuid}",
        params={"year": 2026, "month": 3},
        headers=_bearer(world["b1_admin_tok"]),
    )
    assert card_after.status_code == 200
    assert Decimal(card_after.json()["total_balance_due"]) == Decimal("0.00")
    assert card_after.json()["unpaid_period_assessments"] == []

    logs_after_first = iam_repo.list_audit_logs(world["org1"].id, action="quick_payment_recorded")
    assert len(logs_after_first) == 1
    assert logs_after_first[0].entity_uuid == first_json["payment_uuid"]

    # 4. Idempotent replay (e.g. keepalive flush) returns identical payment_uuid without duplicate DB rows
    replay = client.post("/api/v2/ui/payments/quick", json=quick_payload, headers=idem_headers)
    assert replay.status_code == 200
    replay_json = replay.json()
    assert replay_json["idempotent_replay"] is True
    assert replay_json["payment_uuid"] == first_json["payment_uuid"]
    assert len(l_repo.list_payments(world["b1"].id, organization_id=world["org1"].id)) == 1
    assert len(iam_repo.list_audit_logs(world["org1"].id, action="quick_payment_recorded")) == 1

    # 5. Reusing Idempotency-Key with a DIFFERENT payload -> 409 Conflict
    conflict = client.post(
        "/api/v2/ui/payments/quick",
        json={**quick_payload, "amount": "150.00"},
        headers=idem_headers,
    )
    assert conflict.status_code == 409

    # 6. Owner1 records rent payment via OWNERSHIP_SILO -> settles rent
    rent_resp = client.post(
        "/api/v2/ui/payments/quick",
        json={
            "apartment_uuid": world["apt1"].public_uuid,
            "amount": "600.00",
            "payment_date": "2026-03-22",
            "target_type": "rent",
            "target_uuid": world["lease1"].public_uuid,
            "year": 2026,
            "month": 3,
        },
        headers={**_bearer(world["owner1_tok"]), "Idempotency-Key": "owner-rent-001"},
    )
    assert rent_resp.status_code == 200
    assert rent_resp.json()["verification_status"] == "verified"
    owner_card = client.get(
        f"/api/v2/ui/units/{world['apt1'].public_uuid}",
        params={"year": 2026, "month": 3},
        headers=_bearer(world["owner1_tok"]),
    )
    assert owner_card.status_code == 200
    assert Decimal(owner_card.json()["rent_summary"]["balance_due"]) == Decimal("0.00")
    assert owner_card.json()["rent_summary"]["status"] == "paid"

    # 7. Dual-user switched to tenant records self-reported payment -> pending_review
    assert (
        client.post(
            "/api/v2/ui/workspace/switch",
            json={"target_role": "tenant"},
            headers=_bearer(world["dual_tok"]),
        ).status_code
        == 200
    )
    tenant_pmt = client.post(
        "/api/v2/ui/payments/quick",
        json={
            "apartment_uuid": world["apt1"].public_uuid,
            "amount": "50.00",
            "target_type": "rent",
            "year": 2026,
            "month": 3,
        },
        headers={**_bearer(world["dual_tok"]), "Idempotency-Key": "tenant-pmt-001"},
    )
    assert tenant_pmt.status_code == 200
    assert tenant_pmt.json()["verification_status"] == "pending_review"
    portal_after = client.get(
        "/api/v2/ui/portal/tenant",
        params={"year": 2026, "month": 3},
        headers=_bearer(world["dual_tok"]),
    )
    assert portal_after.status_code == 200
    assert Decimal(portal_after.json()["pending_review_amount"]) == Decimal("50.00")
