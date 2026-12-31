"""Integration tests for FastAPI v2 Thin UI Router (`app/routers/ui.py`)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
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
    ExpenseAllocationRecord,
    ExpenseBillRecord,
)
from app.domain.rent import PaymentProfileRecord, RentChargeBeneficiaryRecord, RentChargePayerRecord, RentChargeRecord
from app.iam import MAGIC_LINK_HEADER_NAME, SESSION_COOKIE_NAME, LocalBuiltInAuthProvider
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyLedgerRepository,
    SQLAlchemyRentRepository,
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

    unit_owner = b_repo.create_unit_owner(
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
    b_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
        organization_id=org1_id, building_id=apt1.building_id, apartment_id=apt1.id,
        valid_from=date(2026, 1, 1), occupant_display_name="Μαρία Γεωργίου",
    ))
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
            collection_mode="common_charges",
            status="issued",
            issued_at=datetime(2026, 3, 2, tzinfo=timezone.utc),
            silo="building",
            beneficiary_type="building",
        )
    )
    assessment = l_repo.create_assessment(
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
    specific_bill = l_repo.create_expense_bill(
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
            collection_mode="standalone",
            status="issued",
            issued_at=datetime(2026, 3, 10, tzinfo=timezone.utc),
            silo="building",
            beneficiary_type="building",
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
        "payer1": payer1,
        "unit_owner": unit_owner,
        "assessment": assessment,
        "specific_bill": specific_bill,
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
        rent_iban = "DE89370400440532013000"
        from dataclasses import replace

        building = b_repo.update_building(
            replace(
                world["b1"],
                beneficiary_name="Διαχείριση Ευδόξου 26",
                iban_encrypted=crypto.encrypt_iban(iban_plain),
                iban_hmac=crypto.compute_iban_hmac(iban_plain),
            ),
            organization_id=world["org1"].id,
        )
        unit_owner = b_repo.update_unit_owner(replace(
            world["unit_owner"],
            payout_iban_encrypted=crypto.encrypt_iban(rent_iban),
            payout_iban_hmac=crypto.compute_iban_hmac(rent_iban),
        ))
        rent = SQLAlchemyRentRepository(db_session)
        org_id = default_org.id
        charge = rent.create_rent_charge(RentChargeRecord(
            organization_id=org_id, lease_id=world["lease1"].id,
            period_start=date(2026, 3, 1), period_end=date(2026, 4, 1),
            contractual_amount=Decimal("600"), amount_due=Decimal("600"),
        ))
        rent.create_charge_payer(RentChargePayerRecord(
            organization_id=org_id, rent_charge_id=charge.id, payer_id=world["payer1"].id,
            amount_responsible=Decimal("600"),
        ))
        rent.create_charge_beneficiary(RentChargeBeneficiaryRecord(
            organization_id=org_id, rent_charge_id=charge.id, beneficiary_id=unit_owner.id,
            amount_expected=Decimal("600"), ownership_right="full_ownership",
        ))
        for domain, target_fields in (
            ("common_charges", {"building_id": building.id, "destination_hmac": building.iban_hmac}),
            ("rent", {"unit_owner_id": unit_owner.id, "destination_hmac": unit_owner.payout_iban_hmac}),
        ):
            rent.create_payment_profile(PaymentProfileRecord(
                organization_id=org_id, payment_domain=domain, currency="EUR",
                method="epc_sct" if domain == "rent" else "bank_transfer",
                beneficiary_name=domain, approved_by_user_id=world["b1_admin"].id,
                approved_at=datetime(2026, 3, 1, tzinfo=timezone.utc), **target_fields,
            ))
        static_png = (
            "iVBORw0KGgoAAAANSUhEUgAAABkAAAAZCAAAAADhgtq/"
            "AAAAD0lEQVR4nGNgGAWjYDAAAAKKAAHFdYj5AAAAAElFTkSuQmCC"
        )
        rent.create_payment_profile(PaymentProfileRecord(
            organization_id=org_id, payment_domain="common_charges", currency="EUR", method="iris_static",
            building_id=building.id, destination_hmac=building.iban_hmac, beneficiary_name="common_charges",
            static_qr_encrypted=crypto.encrypt_field(static_png), approved_by_user_id=world["b1_admin"].id,
            approved_at=datetime(2026, 3, 1, tzinfo=timezone.utc),
        ))
        db_session.commit()

        # A lease link exposes only its approved, domain-specific instructions.
        ml_resp = client.get(
            "/api/v2/ui/portal/tenant",
            params={"year": 2026, "month": 3},
            headers={MAGIC_LINK_HEADER_NAME: world["magic_tok"]},
        )
        assert ml_resp.status_code == 200
        assert ml_resp.headers["Cache-Control"] == "no-store"
        ml_json = ml_resp.json()
        assert ml_json["visible_silos"] == ["TENANCY_SILO"]
        assert ml_json["trust_banner"]["iban_lock_verified"] is False
        assert ml_json["trust_banner"]["is_first_payment"] is True
        assert ml_json["copy_helpers"]["iban_display"] is None
        assert ml_json["copy_helpers"]["can_copy_iban"] is False
        instructions = {row["payment_domain"]: row for row in ml_json["payment_instructions"]}
        assert set(instructions) == {"common_charges", "rent", "private_bill"}
        assert instructions["common_charges"]["iban_display"] == iban_plain
        assert instructions["common_charges"]["epc_qr_svg"] is None
        assert instructions["rent"]["iban_display"] == rent_iban
        assert instructions["rent"]["epc_qr_svg"].startswith("<svg ")
        assert instructions["rent"]["target_uuid"] == charge.public_uuid
        assert instructions["private_bill"]["status"] == "missing_destination"
        assert instructions["private_bill"]["iban_display"] is None
        assert instructions["common_charges"]["iris_qr_png"] == static_png
        assert all(row["payer_uuid"] == world["payer1"].public_uuid for row in instructions.values())
        assert all("destination_hmac" not in row for row in instructions.values())
        assert Decimal(ml_json["total_balance_due"]) == Decimal("745.00")
        assert ml_json["workspace_switcher"]["show"] is False
        assert ml_json["writable_payer_uuids"] == []

        preview_url = "/api/v2/ui/portal/tenant/payment-instructions"
        preview_query = {
            "year": 2026, "month": 3, "lease_uuid": world["lease1"].public_uuid,
            "payment_domain": "rent", "target_uuid": charge.public_uuid,
            "payer_uuid": world["payer1"].public_uuid, "amount": "30.25",
        }
        magic_headers = {MAGIC_LINK_HEADER_NAME: world["magic_tok"]}
        preview = client.get(preview_url, params=preview_query, headers=magic_headers)
        assert preview.status_code == 200, preview.text
        assert preview.headers["Cache-Control"] == "no-store"
        smaller, = preview.json()
        assert Decimal(smaller["amount_due"]) == Decimal("30.25")
        for field in ("payer_uuid", "beneficiary_name", "iban_display", "payment_reference"):
            assert smaller[field] == instructions["rent"][field]
        assert smaller["epc_qr_svg"].startswith("<svg ")
        assert smaller["epc_qr_svg"] != instructions["rent"]["epc_qr_svg"]
        common, = client.get(preview_url, params={
            **preview_query, "payment_domain": "common_charges",
            "target_uuid": instructions["common_charges"]["target_uuid"],
        }, headers=magic_headers).json()
        assert common["iris_qr_png"] == static_png
        assert common["epc_qr_svg"] is None
        for params in ({"month": 2}, {"payer_uuid": str(uuid.uuid4())}, {"target_uuid": str(uuid.uuid4())}):
            assert client.get(preview_url, params={**preview_query, **params}, headers=magic_headers).status_code == 404
        for amount in ("600.01", "30.251", "0", "-1"):
            assert client.get(preview_url, params={**preview_query, "amount": amount}, headers=magic_headers).status_code == 422
        assert SQLAlchemyLedgerRepository(db_session).list_payments(building.id, organization_id=org_id) == []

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
        assert dual_json["writable_payer_uuids"] == [world["payer1"].public_uuid]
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


def test_owner_only_cannot_collect_an_owner_responsibility_common_charge(
    client: TestClient, db_session: Session, default_org, second_org,
) -> None:
    world = _seed_ui_world(db_session, default_org, second_org)
    apartment = world["apt1"]
    building = world["b1"]
    ledger = SQLAlchemyLedgerRepository(db_session)
    assessment = ledger.create_assessment(CommonChargeAssessmentRecord(
        organization_id=default_org.id, statement_id=world["assessment"].statement_id,
        apartment_id=apartment.id, payer_responsibility="owner", amount_due=Decimal("10.00"),
    ))
    db_session.commit()
    owner = _bearer(world["owner1_tok"])
    payload = {
        "apartment_uuid": apartment.public_uuid, "target_type": "common_charge_assessment",
        "target_uuid": assessment.public_uuid, "payment_date": "2026-03-21",
        "payment_method": "bank_transfer", "year": 2026, "month": 3,
    }
    assert client.post("/api/v2/ui/payments/quick", json={**payload, "amount": "10.00"}, headers=owner).status_code == 404
    receipt = {**payload, "building_uuid": building.public_uuid, "amount_base": "10.00", "currency": "EUR"}
    result = client.post("/api/v2/payments", json=receipt, headers=owner)
    assert result.status_code == 404, result.text
    assert ledger.list_payments(building.id, organization_id=default_org.id) == []

    dashboard = client.get(
        "/api/v2/ui/payments", params={"building_uuid": building.public_uuid, "year": 2026, "month": 3}, headers=owner,
    )
    assert dashboard.status_code == 200, dashboard.text
    item = next(row for row in dashboard.json()["open_receivables"] if row["target_uuid"] == assessment.public_uuid)
    assert not item["can_record_payment"]
    assert item["can_apply_credit"]

    SQLAlchemyIAMRepository(db_session).grant_user_role(IamUserRoleRecord(
        organization_id=default_org.id, user_id=world["unit_owner"].user_id,
        role="building_admin", scope_type="building", scope_id=building.id,
    ))
    db_session.commit()
    result = client.post("/api/v2/payments", headers=owner, json={
        **receipt, "target_type": "mixed", "target_uuid": None,
        "selected_amounts": {assessment.public_uuid: "10.00"},
    })
    assert result.status_code == 404, result.text
    roles = client.put(
        "/api/v2/auth/active-roles", json={"active_roles": ["unit_owner", "building_admin"]}, headers=owner,
    )
    assert roles.status_code == 200, roles.text
    with_management = client.get(
        "/api/v2/ui/payments", params={"building_uuid": building.public_uuid, "year": 2026, "month": 3}, headers=owner,
    )
    assert with_management.status_code == 200, with_management.text
    item = next(row for row in with_management.json()["open_receivables"] if row["target_uuid"] == assessment.public_uuid)
    assert item["can_record_payment"]
    assert client.post("/api/v2/ui/payments/quick", json={**payload, "amount": "10.00"}, headers=owner).status_code == 200


def test_ui_quick_payment_idempotency_silo_decimal_validation_and_audit_log(
    client: TestClient, db_session: Session, default_org, second_org
) -> None:
    world = _seed_ui_world(db_session, default_org, second_org)
    l_repo = SQLAlchemyLedgerRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)

    endpoint = "/api/v2/ui/payments/quick"
    assessment = world["assessment"]
    admin = _bearer(world["b1_admin_tok"])
    card_url = f"/api/v2/ui/units/{world['apt1'].public_uuid}"
    payload = {
        "apartment_uuid": world["apt1"].public_uuid,
        "amount": "100.00",
        "target_type": "common_charge_assessment",
        "target_uuid": assessment.public_uuid,
        "payment_date": "2026-03-21",
        "payment_method": "bank_transfer",
        "year": 2026,
        "month": 3,
    }

    for invalid in (
        {"amount": 0}, {"amount": "-5.00"}, {"amount": True}, {"amount": "abc"},
        {"amount": "1.001"}, {"amount": "145.00"}, {"payment_method": "crypto"},
        {"target_type": "mixed"}, {"target_uuid": None}, {"target_uuid": " "},
        {"selected_amounts": {world["specific_bill"].public_uuid: "45.00"}},
        {"lease_payer_uuid": str(uuid.uuid4()), "unit_owner_uuid": str(uuid.uuid4())},
    ):
        result = client.post(endpoint, json={**payload, **invalid}, headers=admin)
        assert result.status_code == 422, result.text
    assert client.post(endpoint, json=payload, headers={**admin, "Idempotency-Key": " "}).status_code == 422

    for changes, auth in (
        ({"target_uuid": world["specific_bill"].public_uuid}, admin),
        ({"target_type": "rent"}, admin),
        ({"apartment_uuid": world["apt2"].public_uuid}, _bearer(world["owner1_tok"])),
        ({"apartment_uuid": world["apt_other"].public_uuid}, admin),
        ({"lease_payer_uuid": str(uuid.uuid4())}, admin),
        ({}, {MAGIC_LINK_HEADER_NAME: world["magic_tok"]}),
    ):
        result = client.post(endpoint, json={**payload, **changes}, headers=auth)
        assert result.status_code == 404, result.text
    assert l_repo.list_payments(world["b1"].id, organization_id=world["org1"].id) == []

    headers = {**admin, "Idempotency-Key": "quick-pay-apt1-001"}
    assert client.get(card_url, params={"year": 2026, "month": 4}, headers=admin).json()["month"] == 4
    first = client.post(endpoint, json=payload, headers=headers)
    assert first.status_code == 200, first.text
    saved = first.json()
    assert saved["idempotent_replay"] is False
    assert saved["idempotency_key"] == "quick-pay-apt1-001"
    assert saved["verification_status"] == "verified"
    allocation, = saved["allocations"]
    assert allocation["target_uuid"] == assessment.public_uuid
    assert allocation["billing_month"] == 3
    assert Decimal(allocation["allocated_amount"]) == Decimal("100.00")

    card = client.get(card_url, params={"year": 2026, "month": 3}, headers=admin).json()
    assert Decimal(card["total_balance_due"]) == Decimal("45.00")
    assert card["unpaid_period_assessments"] == []
    assert client.post(endpoint, json=payload, headers=headers).json() == {**saved, "idempotent_replay": True}
    assert client.post(endpoint, json={**payload, "amount": "50"}, headers=headers).status_code == 409
    assert client.post(endpoint, json={**payload, "month": 4}, headers=headers).status_code == 409
    assert len(l_repo.list_payments(world["b1"].id, organization_id=world["org1"].id)) == 1
    log, = iam_repo.list_audit_logs(world["org1"].id, action="quick_payment_recorded")
    assert log.entity_uuid == saved["payment_uuid"]

    # building-silo standalone bill: unit_owner cannot collect (404), building_admin succeeds (200)
    bill_payload = {
        **payload, "target_type": "specific_bill", "target_uuid": world["specific_bill"].public_uuid,
        "lease_payer_uuid": world["payer1"].public_uuid, "amount": "45",
    }
    assert client.post(endpoint, json=bill_payload, headers=_bearer(world["owner1_tok"])).status_code == 404
    bill_payment = client.post(endpoint, json=bill_payload, headers=admin)
    assert bill_payment.status_code == 200, bill_payment.text
    assert bill_payment.json()["allocations"][0]["target_uuid"] == world["specific_bill"].public_uuid


def test_ui_quick_rent_requires_one_issued_charge_and_payer(
    client: TestClient, db_session: Session, default_org, second_org,
) -> None:
    world = _seed_ui_world(db_session, default_org, second_org)
    rent = SQLAlchemyRentRepository(db_session)
    buildings = SQLAlchemyBuildingRepository(db_session)
    lease = world["lease1"]
    payer = world["payer1"]
    other = buildings.create_lease_payer(LeasePayerRecord(
        organization_id=default_org.id, lease_id=lease.id, payer_name="Second payer",
        payer_role="co_tenant", split_value=Decimal("50"),
    ))
    charge = rent.create_rent_charge(RentChargeRecord(
        organization_id=default_org.id, lease_id=lease.id, period_start=date(2026, 3, 1),
        period_end=date(2026, 4, 1), contractual_amount=Decimal("600"), amount_due=Decimal("600"),
    ))
    for responsibility in (payer, other):
        rent.create_charge_payer(RentChargePayerRecord(
            organization_id=default_org.id, rent_charge_id=charge.id, payer_id=responsibility.id,
            amount_responsible=Decimal("300"),
        ))
    rent.create_charge_beneficiary(RentChargeBeneficiaryRecord(
        organization_id=default_org.id, rent_charge_id=charge.id, beneficiary_id=world["unit_owner"].id,
        amount_expected=Decimal("600"), ownership_right="full_ownership", share_percentage=Decimal("100"),
    ))
    db_session.commit()

    endpoint = "/api/v2/ui/payments/quick"
    card_url = f"/api/v2/ui/units/{world['apt1'].public_uuid}"
    period = {"year": 2026, "month": 3}
    owner = _bearer(world["owner1_tok"])
    data = {
        **period, "apartment_uuid": world["apt1"].public_uuid, "amount": "50",
        "payment_date": "2026-03-21", "target_type": "rent", "target_uuid": charge.public_uuid,
    }
    admin = _bearer(world["b1_admin_tok"])
    admin_card = client.get(card_url, params=period, headers=admin).json()
    assert admin_card["quick_rent_targets"] == []
    owner_card = client.get(card_url, params=period, headers=owner).json()
    assert {row["lease_payer_uuid"] for row in owner_card["quick_rent_targets"]} == {payer.public_uuid, other.public_uuid}
    assert {row["charge_uuid"] for row in owner_card["quick_rent_targets"]} == {charge.public_uuid}
    assert client.post(endpoint, json=data, headers=owner).status_code == 422
    assert client.post(endpoint, json={**data, "target_uuid": lease.public_uuid}, headers=owner).status_code == 404
    assert client.post(endpoint, json={**data, "lease_payer_uuid": other.public_uuid}, headers=admin).status_code == 404
    rent_payload = {key: value for key, value in data.items() if key != "amount"}
    result = client.post("/api/v2/payments", headers=admin, json={
        **rent_payload, "building_uuid": world["b1"].public_uuid, "amount_base": "50", "currency": "EUR",
        "lease_payer_uuid": other.public_uuid, "payment_method": "bank_transfer",
    })
    assert result.status_code == 404, result.text

    posted = client.post(endpoint, json={**data, "lease_payer_uuid": other.public_uuid}, headers=owner)
    assert posted.status_code == 200, posted.text
    assert posted.json()["allocations"][0]["target_uuid"] == charge.public_uuid
    after = client.get(card_url, params=period, headers=owner).json()["quick_rent_targets"]
    assert {row["lease_payer_uuid"]: Decimal(row["balance_due"]) for row in after} == {
        payer.public_uuid: Decimal("300"), other.public_uuid: Decimal("250"),
    }

    tenant = _bearer(world["dual_tok"])
    assert client.post("/api/v2/ui/workspace/switch", json={"target_role": "tenant"}, headers=tenant).status_code == 200
    own_target, = client.get(card_url, params=period, headers=tenant).json()["quick_rent_targets"]
    assert own_target["lease_payer_uuid"] == payer.public_uuid
    assert client.post(endpoint, json={**data, "lease_payer_uuid": other.public_uuid}, headers=tenant).status_code == 404
    assert client.post(endpoint, json=data, headers=tenant).status_code == 404
    own_payload = {**data, "lease_payer_uuid": payer.public_uuid, "tenant_declaration": True}
    assert client.post(endpoint, json=own_payload, headers=owner).status_code == 404
    assert client.post(
        endpoint, json=own_payload, headers={MAGIC_LINK_HEADER_NAME: world["magic_tok"]},
    ).status_code == 404
    request_headers = {**tenant, "Idempotency-Key": "tenant-rent-declaration"}
    pending = client.post(endpoint, json=own_payload, headers=request_headers)
    assert pending.status_code == 200, pending.text
    assert pending.json()["verification_status"] == "pending_review"
    pending_uuid = pending.json()["payment_uuid"]
    replay = client.post(endpoint, json=own_payload, headers=request_headers)
    assert replay.json() == {**pending.json(), "idempotent_replay": True}

    portal_url = "/api/v2/ui/portal/tenant"
    receipt_url = f"/api/v2/payments/{pending_uuid}/pdf/receipt"
    pending_portal = client.get(portal_url, params=period, headers=tenant).json()
    assert Decimal(pending_portal["pending_review_amount"]) == Decimal("50.00")
    assert pending_portal["payment_receipts"] == []
    assert client.get(receipt_url, params={"format": "html"}, headers=tenant).status_code == 404

    confirmed = client.post(f"/api/v2/payments/{pending_uuid}/verify", json={}, headers=owner)
    assert confirmed.status_code == 200, confirmed.text
    assert client.get(receipt_url, params={"format": "html"}, headers=tenant).status_code == 200
    other_receipt_url = f"/api/v2/payments/{posted.json()['payment_uuid']}/pdf/receipt"
    assert client.get(other_receipt_url, params={"format": "html"}, headers=tenant).status_code == 404
    verified_portal = client.get(portal_url, params=period, headers=tenant).json()
    assert Decimal(verified_portal["pending_review_amount"]) == 0
    receipt, = verified_portal["payment_receipts"]
    assert receipt["payment_uuid"] == pending_uuid
    assert receipt["receipt_pdf_url"].startswith(f"{receipt_url}?")
    assert client.get(portal_url, params={**period, "month": 4}, headers=tenant).json()["payment_receipts"] == []


def test_ui_uncollected_kind_filters_and_quick_advance_collection_api(
    client: TestClient, db_session: Session, default_org, second_org,
) -> None:
    """Step 39: uncollected_kind filters and quick collection against an issued advance commitment."""
    world = _seed_ui_world(db_session, default_org, second_org)
    admin = _bearer(world["b1_admin_tok"])
    tenant_headers = _bearer(world["dual_tok"])
    assert client.post("/api/v2/ui/workspace/switch", json={"target_role": "tenant"}, headers=tenant_headers).status_code == 200
    magic_headers = {MAGIC_LINK_HEADER_NAME: world["magic_tok"]}
    b1_uuid = world["b1"].public_uuid
    apt1_uuid = world["apt1"].public_uuid

    # Create an issued standalone ExpenseAllocation for specific_bill so Uncollected lists it
    l_repo = SQLAlchemyLedgerRepository(db_session)
    sb = world["specific_bill"]
    l_repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id,
            building_id=world["b1"].id,
            expense_bill_id=sb.id,
            apartment_id=world["apt1"].id,
            lease_id=world["lease1"].id,
            lease_payer_id=world["payer1"].id,
            payer_responsibility="tenant",
            collection_mode="standalone",
            beneficiary_type="building",
            share_pct=Decimal("100.0000"),
            amount_due=Decimal("45.00"),
            amount_paid=Decimal("0.00"),
            currency="EUR",
            due_date=date(2026, 3, 25),
        )
    )
    # apt2 is vacant so issuing a tenant advance falls back to apt2's operational owner
    b_repo = SQLAlchemyBuildingRepository(db_session)
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id,
            apartment_id=world["apt2"].id,
            owner_name="Ιδιοκτήτης Α2",
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    db_session.commit()

    # Create & issue a 400 EUR advance across the 50/50 profile -> 200 EUR commitment per apartment
    target = client.post("/api/v2/expenses", headers=admin, json={
        "building_uuid": b1_uuid, "allocation_profile_uuid": world["heating_profile"].public_uuid,
        "title": "Θέρμανση", "billing_year": 2026, "billing_month": 3, "amount_base": "400.00",
        "collection_mode": "standalone", "status": "draft",
    })
    assert target.status_code == 201, target.text
    draft = client.post(
        "/api/v2/expenses/advances",
        headers=admin,
        json={
            "building_uuid": b1_uuid,
            "expense_bill_uuid": target.json()["public_uuid"],
            "title": "Προκαταβολή Θέρμανσης",
            "total_requested": "400.00",
        },
    )
    assert draft.status_code == 201, draft.text
    adv_uuid = draft.json()["public_uuid"]
    issued = client.post(f"/api/v2/expenses/advances/{adv_uuid}/issue", headers=admin, json={})
    assert issued.status_code == 200, issued.text
    c_apt1 = next(c for c in issued.json()["commitments"] if c["apartment_uuid"] == apt1_uuid)

    # Verify GET /api/v2/ui/payments uncollected_kind filtering
    url = "/api/v2/ui/payments"
    base_params = {"building_uuid": b1_uuid, "year": 2026, "month": 3}

    r_all = client.get(url, params={**base_params, "uncollected_kind": "all"}, headers=admin)
    assert r_all.status_code == 200, r_all.text
    assert any(r["collection_mode"] == "common_charges" for r in r_all.json()["open_receivables"])
    assert any(r["collection_mode"] == "standalone" for r in r_all.json()["open_receivables"])
    assert len(r_all.json()["earmarked_advances"]) >= 1

    r_cc = client.get(url, params={**base_params, "uncollected_kind": "common_charges"}, headers=admin)
    assert r_cc.status_code == 200
    assert all(r["collection_mode"] == "common_charges" for r in r_cc.json()["open_receivables"])
    assert r_cc.json()["earmarked_advances"] == []

    r_st = client.get(url, params={**base_params, "uncollected_kind": "standalone"}, headers=admin)
    assert r_st.status_code == 200
    assert all(r["collection_mode"] == "standalone" for r in r_st.json()["open_receivables"])
    assert r_st.json()["earmarked_advances"] == []

    r_adv = client.get(url, params={**base_params, "uncollected_kind": "advances"}, headers=admin)
    assert r_adv.status_code == 200
    assert r_adv.json()["open_receivables"] == []
    assert any(a["advance_commitment_uuid"] == c_apt1["public_uuid"] for a in r_adv.json()["earmarked_advances"])

    # Quick payment against advance commitment: partial collection, excess 422, idempotency replay, 404 guards
    quick_url = "/api/v2/ui/payments/quick"
    qp_payload = {
        "apartment_uuid": apt1_uuid,
        "amount": "120.00",
        "payment_date": "2026-03-22",
        "payment_method": "bank_transfer",
        "target_type": "advance_commitment",
        "target_uuid": c_apt1["public_uuid"],
        "advance_request_uuid": adv_uuid,
        "year": 2026,
        "month": 3,
    }
    assert client.post(quick_url, json=qp_payload, headers=tenant_headers).status_code == 404
    assert client.post(quick_url, json=qp_payload, headers=magic_headers).status_code == 404
    excess_amount = str(Decimal(c_apt1["requested_amount"]) + Decimal("10.00"))
    assert client.post(quick_url, json={**qp_payload, "amount": excess_amount}, headers=admin).status_code == 422

    qp_headers = {**admin, "Idempotency-Key": "quick-adv-001"}
    first = client.post(quick_url, json=qp_payload, headers=qp_headers)
    assert first.status_code == 200, first.text
    assert first.json()["idempotent_replay"] is False
    assert Decimal(first.json()["amount"]) == Decimal("120.00")
    assert first.json()["allocations"][0]["target_type"] == "advance_commitment"
    assert first.json()["allocations"][0]["target_uuid"] == c_apt1["public_uuid"]

    replay = client.post(quick_url, json=qp_payload, headers=qp_headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["payment_uuid"] == first.json()["payment_uuid"]
