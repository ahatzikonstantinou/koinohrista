"""Integration & 3-Silo security tests for Buildings & Leases FastAPI v2 routers."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.domain.building import BuildingRecord
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam import LocalBuiltInAuthProvider
from app.iam._auth_helpers import Argon2PasswordService
from app.iam.crypto import FieldCryptoService
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository

_TEST_PASSWORD = "StrongTestPassword!123"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _create_user_with_session(
    db_session: Session,
    *,
    org_id: int,
    org_uuid: str,
    email: str,
    role: str,
    scope_type: str = "organization",
    scope_id: int | None = None,
) -> tuple[IamUserRecord, str]:
    iam_repo = SQLAlchemyIAMRepository(db_session)
    pw_hash = Argon2PasswordService().hash_password(_TEST_PASSWORD)
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            password_hash=pw_hash,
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
    provider = LocalBuiltInAuthProvider(iam_repo)
    issued = provider.create_session_for_user(
        user_uuid=user.public_uuid,
        organization_uuid=org_uuid,
        active_role=role,
    )
    db_session.commit()
    return user, issued.raw_token


def test_unauthenticated_requests_return_401(client: TestClient) -> None:
    assert client.get("/api/v2/buildings/detail").status_code == 401
    assert client.post("/api/v2/buildings", json={"name": "Test"}).status_code == 401
    assert client.get("/api/v2/leases?building_uuid=missing").status_code == 401


def test_empty_db_bootstrap_and_iban_step_up(
    client: TestClient,
    db_session: Session,
    default_org,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", Fernet.generate_key().decode("ascii"))
    _, owner_token = _create_user_with_session(
        db_session,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="owner1@example.com",
        role="unit_owner",
    )

    detail_resp = client.get("/api/v2/buildings/detail", headers=_bearer(owner_token))
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["is_empty"] is True
    assert detail["can_create_building"] is True

    # Creating 1st building with IBAN without password/TOTP must fail with 403
    fail_resp = client.post(
        "/api/v2/buildings",
        headers=_bearer(owner_token),
        json={
            "name": "Ευδόξου 26",
            "city": "Αθήνα",
            "country_code": "GR",
            "has_oil_tank": True,
            "iban": "GR1601101250000000012300695",
        },
    )
    assert fail_resp.status_code == 403

    # Creating 1st building with current_password succeeds and masks IBAN
    ok_resp = client.post(
        "/api/v2/buildings",
        headers=_bearer(owner_token),
        json={
            "name": "Ευδόξου 26",
            "address": "Ευδόξου 26",
            "city": "Αθήνα",
            "postal_code": "11743",
            "country_code": "GR",
            "has_oil_tank": True,
            "reserve_fund_target": "1500.00",
            "oil_tank_capacity_liters": "3000",
            "oil_tank_height_cm": "150",
            "iban": "GR1601101250000000012300695",
            "current_password": _TEST_PASSWORD,
        },
    )
    assert ok_resp.status_code == 201
    created = ok_resp.json()
    assert created["name"] == "Ευδόξου 26"
    assert created["has_oil_tank"] is True
    assert created["has_iban"] is True
    assert created["iban_masked"] is not None
    assert "12300695" not in created["iban_masked"]
    assert created["iban_masked"].endswith("0695")

    _, admin_token = _create_user_with_session(
        db_session,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="bootstrap_admin@example.com",
        role="building_admin",
        scope_type="organization",
    )

    # Fetch detail for created building as org-level admin
    b_detail = client.get(
        f"/api/v2/buildings/{created['public_uuid']}/detail",
        headers=_bearer(admin_token),
    )
    assert b_detail.status_code == 200
    assert b_detail.json()["is_empty"] is False
    assert b_detail.json()["oil"] is not None


def test_building_apartments_profiles_1000_and_zero_enumeration(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
) -> None:
    _, admin_token = _create_user_with_session(
        db_session,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="admin@example.com",
        role="building_admin",
        scope_type="organization",
    )
    _, other_org_token = _create_user_with_session(
        db_session,
        org_id=second_org.id,
        org_uuid=second_org.public_uuid,
        email="other@example.com",
        role="building_admin",
        scope_type="organization",
    )

    bld_resp = client.post(
        "/api/v2/buildings",
        headers=_bearer(admin_token),
        json={"name": "Building A", "country_code": "GR", "has_oil_tank": False},
    )
    assert bld_resp.status_code == 201
    bld_uuid = bld_resp.json()["public_uuid"]

    # Cross-org Zero Enumeration -> 404
    assert client.get(f"/api/v2/buildings/{bld_uuid}/detail", headers=_bearer(other_org_token)).status_code == 404

    # Create two apartments
    a1 = client.post(
        f"/api/v2/buildings/{bld_uuid}/apartments",
        headers=_bearer(admin_token),
        json={
            "name": "Α1",
            "floor": "1ος",
            "sqm": "85.5",
            "property_identifiers": {"kaek": "050123456789"},
        },
    )
    assert a1.status_code == 201
    a1_uuid = a1.json()["public_uuid"]
    assert "heating_mills" not in a1.json()
    assert "common_mills" not in a1.json()
    assert "elevator_mills" not in a1.json()

    a2 = client.post(
        f"/api/v2/buildings/{bld_uuid}/apartments",
        headers=_bearer(admin_token),
        json={"name": "Α2", "floor": "2ος", "sqm": "85.5"},
    )
    assert a2.status_code == 201
    a2_uuid = a2.json()["public_uuid"]

    legacy_create = client.post(
        f"/api/v2/buildings/{bld_uuid}/apartments",
        headers=_bearer(admin_token),
        json={"name": "Απαγορευμένη", "heating_mills": "500", "common_mills": "500"},
    )
    assert legacy_create.status_code == 422

    legacy_update = client.patch(
        f"/api/v2/buildings/{bld_uuid}/apartments/{a1_uuid}",
        headers=_bearer(admin_token),
        json={"elevator_mills": "500"},
    )
    assert legacy_update.status_code == 422

    # Allocation profile with sum != 1000‰ -> 422
    bad_prof = client.post(
        f"/api/v2/buildings/{bld_uuid}/allocation-profiles",
        headers=_bearer(admin_token),
        json={
            "name": "Κοινόχρηστα",
            "allocation_method": "per_mill",
            "shares": [
                {"apartment_uuid": a1_uuid, "share_value": "400"},
                {"apartment_uuid": a2_uuid, "share_value": "500"},
            ],
        },
    )
    assert bad_prof.status_code == 422

    # Allocation profile with sum == 1000‰ -> 201
    good_prof = client.post(
        f"/api/v2/buildings/{bld_uuid}/allocation-profiles",
        headers=_bearer(admin_token),
        json={
            "name": "Κοινόχρηστα",
            "allocation_method": "per_mill",
            "is_default": True,
            "shares": [
                {"apartment_uuid": a1_uuid, "share_value": "450"},
                {"apartment_uuid": a2_uuid, "share_value": "550"},
            ],
        },
    )
    assert good_prof.status_code == 201
    prof_uuid = good_prof.json()["public_uuid"]

    # Update & delete profile
    upd_prof = client.patch(
        f"/api/v2/buildings/{bld_uuid}/allocation-profiles/{prof_uuid}",
        headers=_bearer(admin_token),
        json={"name": "Γενικά 1000‰"},
    )
    assert upd_prof.status_code == 200
    assert upd_prof.json()["name"] == "Γενικά 1000‰"
    assert client.delete(
        f"/api/v2/buildings/{bld_uuid}/allocation-profiles/{prof_uuid}",
        headers=_bearer(admin_token),
    ).status_code == 204


def test_oil_module_400_guard_and_crud(
    client: TestClient,
    db_session: Session,
    default_org,
) -> None:
    _, admin_token = _create_user_with_session(
        db_session,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="oil_admin@example.com",
        role="building_admin",
        scope_type="organization",
    )
    bld = client.post(
        "/api/v2/buildings",
        headers=_bearer(admin_token),
        json={"name": "Oil Building", "has_oil_tank": False},
    ).json()
    bld_uuid = bld["public_uuid"]

    # has_oil_tank == False -> 400
    no_oil_resp = client.post(
        f"/api/v2/buildings/{bld_uuid}/oil-purchases",
        headers=_bearer(admin_token),
        json={"purchase_date": "2026-01-10", "liters": "1000", "total_cost": "1250"},
    )
    assert no_oil_resp.status_code == 400

    # Enable oil tank & geometry
    patch_resp = client.patch(
        f"/api/v2/buildings/{bld_uuid}",
        headers=_bearer(admin_token),
        json={"has_oil_tank": True, "oil_tank_capacity_liters": "2000", "oil_tank_height_cm": "100"},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["has_oil_tank"] is True

    # Create oil purchase (bidirectional: liters + total_cost -> price_per_liter = 1.2500)
    purch = client.post(
        f"/api/v2/buildings/{bld_uuid}/oil-purchases",
        headers=_bearer(admin_token),
        json={"purchase_date": "2026-01-10", "liters": "1000", "total_cost": "1250", "supplier_name": "EKO"},
    )
    assert purch.status_code == 201
    p_data = purch.json()
    assert Decimal(str(p_data["price_per_liter"])) == Decimal("1.2500")

    # Record tank balance (50 cm -> 1000 L)
    bal = client.post(
        f"/api/v2/buildings/{bld_uuid}/oil-balances",
        headers=_bearer(admin_token),
        json={"measurement_date": "2026-01-31", "height_cm": "50"},
    )
    assert bal.status_code == 201
    assert Decimal(str(bal.json()["liters"])) == Decimal("1000.00")

    # Update & delete purchase
    upd_p = client.patch(
        f"/api/v2/buildings/{bld_uuid}/oil-purchases/{p_data['public_uuid']}",
        headers=_bearer(admin_token),
        json={"supplier_name": "Shell"},
    )
    assert upd_p.status_code == 200
    assert upd_p.json()["supplier_name"] == "Shell"
    assert client.delete(
        f"/api/v2/buildings/{bld_uuid}/oil-purchases/{p_data['public_uuid']}",
        headers=_bearer(admin_token),
    ).status_code == 204


def test_unit_owners_and_leases_silo_and_lifecycle(
    client: TestClient,
    db_session: Session,
    default_org,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KOINOHRISTA_MASTER_KEY", Fernet.generate_key().decode("ascii"))
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    bld = bld_repo.create_building(
        BuildingRecord(organization_id=default_org.id, name="Silo Bld", country_code="GR")
    )
    assert bld.id is not None
    db_session.commit()

    _, admin_token = _create_user_with_session(
        db_session,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="silo_admin@example.com",
        role="building_admin",
        scope_type="organization",
    )
    _, b_admin_token = _create_user_with_session(
        db_session,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="b_admin@example.com",
        role="building_admin",
        scope_type="building",
        scope_id=bld.id,
    )

    apt_resp = client.post(
        f"/api/v2/buildings/{bld.public_uuid}/apartments",
        headers=_bearer(admin_token),
        json={"name": "Β1", "sqm": "70"},
    )
    assert apt_resp.status_code == 201
    apt_uuid = apt_resp.json()["public_uuid"]

    # building_admin is blocked from OWNERSHIP_SILO (owners & leases) -> 404
    assert client.get(
        f"/api/v2/buildings/{bld.public_uuid}/apartments/{apt_uuid}/owners",
        headers=_bearer(b_admin_token),
    ).status_code == 404
    assert client.get(
        f"/api/v2/leases?building_uuid={bld.public_uuid}",
        headers=_bearer(b_admin_token),
    ).status_code == 404

    # Create unit owner with payout IBAN + step-up password
    owner_resp = client.post(
        f"/api/v2/buildings/{bld.public_uuid}/apartments/{apt_uuid}/owners",
        headers=_bearer(admin_token),
        json={
            "full_name": "Μαρία Παπαδοπούλου",
            "ownership_type": "full_ownership",
            "ownership_pct": "100",
            "payout_iban": "GR1601101250000000012300695",
            "current_password": _TEST_PASSWORD,
        },
    )
    assert owner_resp.status_code == 201
    assert owner_resp.json()["has_payout_iban"] is True
    assert owner_resp.json()["payout_iban_masked"].endswith("0695")

    # Create lease + payer
    lease_resp = client.post(
        "/api/v2/leases",
        headers=_bearer(admin_token),
        json={
            "apartment_uuid": apt_uuid,
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "monthly_rent": "650.00",
            "deposit_amount": "1300.00",
            "currency": "EUR",
            "payers": [
                {
                    "full_name": "Γιώργος Νικολάου",
                    "payer_role": "primary_tenant",
                    "charge_category": "all",
                    "split_type": "percentage",
                    "split_value": "100",
                    "grace_days": 5,
                }
            ],
        },
    )
    assert lease_resp.status_code == 201
    lease_uuid = lease_resp.json()["public_uuid"]
    assert len(lease_resp.json()["payers"]) == 1

    # Overlapping active lease -> 409
    overlap = client.post(
        "/api/v2/leases",
        headers=_bearer(admin_token),
        json={
            "apartment_uuid": apt_uuid,
            "start_date": "2026-06-01",
            "monthly_rent": "700.00",
        },
    )
    assert overlap.status_code == 409

    # List leases via presenter endpoint
    list_resp = client.get(
        f"/api/v2/leases?building_uuid={bld.public_uuid}",
        headers=_bearer(admin_token),
    )
    assert list_resp.status_code == 200
    assert len(list_resp.json()["active_leases"]) == 1

    # Renew lease
    renew_resp = client.post(
        f"/api/v2/leases/{lease_uuid}/renew",
        headers=_bearer(admin_token),
        json={"new_end_date": "2027-12-31", "new_monthly_rent": "700.00"},
    )
    assert renew_resp.status_code == 200
    assert renew_resp.json()["end_date"] == "2027-12-31"
    assert Decimal(str(renew_resp.json()["monthly_rent"])) == Decimal("700.00")

    # Add roommate payer, update, delete
    payer_resp = client.post(
        f"/api/v2/leases/{lease_uuid}/payers",
        headers=_bearer(admin_token),
        json={
            "full_name": "Ελένη Κώστα",
            "payer_role": "roommate",
            "charge_category": "common_charges",
            "split_type": "percentage",
            "split_value": "50",
            "grace_days": 3,
        },
    )
    assert payer_resp.status_code == 201
    payer_uuid = payer_resp.json()["public_uuid"]

    upd_payer = client.patch(
        f"/api/v2/leases/{lease_uuid}/payers/{payer_uuid}",
        headers=_bearer(admin_token),
        json={"grace_days": 7},
    )
    assert upd_payer.status_code == 200
    assert upd_payer.json()["grace_days"] == 7

    assert client.delete(
        f"/api/v2/leases/{lease_uuid}/payers/{payer_uuid}",
        headers=_bearer(admin_token),
    ).status_code == 204

    # Terminate lease
    term_resp = client.post(
        f"/api/v2/leases/{lease_uuid}/terminate",
        headers=_bearer(admin_token),
        json={"termination_date": "2026-09-30"},
    )
    assert term_resp.status_code == 200
    assert term_resp.json()["status"] == "terminated"


def test_rectangular_oil_tank_dimensions_compute_liters_without_capacity_or_height(
    client: TestClient, db_session: Session, default_org
) -> None:
    """Rectangular tank defined by length_cm & width_cm auto-computes liters from level_cm without capacity/height."""
    _, admin_token = _create_user_with_session(
        db_session,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="oil_rect_admin@example.com",
        role="org_admin",
        scope_type="organization",
        scope_id=None,
    )
    create_resp = client.post(
        "/api/v2/buildings",
        headers=_bearer(admin_token),
        json={
            "name": "Ορθογώνια Δεξαμενή 1",
            "has_oil_tank": True,
            "oil_tank_length_cm": "250",
            "oil_tank_width_cm": "120",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    bld_data = create_resp.json()
    bld_uuid = bld_data["public_uuid"]
    assert Decimal(bld_data["oil_tank_length_cm"]) == Decimal("250.0000")
    assert Decimal(bld_data["oil_tank_width_cm"]) == Decimal("120.0000")
    assert bld_data["oil_tank_capacity_liters"] is None
    assert bld_data["oil_tank_height_cm"] is None

    detail_resp = client.get(f"/api/v2/buildings/{bld_uuid}/detail", headers=_bearer(admin_token))
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert Decimal(detail["oil_tank_length_cm"]) == Decimal("250.0000")
    assert Decimal(detail["oil_tank_width_cm"]) == Decimal("120.0000")

    # 250 * 120 / 1000 = 30 L/cm; 50 cm -> 1500.00 L
    bal_resp = client.post(
        f"/api/v2/buildings/{bld_uuid}/oil-balances",
        headers=_bearer(admin_token),
        json={"measurement_date": "2026-12-01", "height_cm": "50"},
    )
    assert bal_resp.status_code == 201, bal_resp.text
    assert Decimal(bal_resp.json()["liters"]) == Decimal("1500.00")
