"""Integration & 3-Silo security tests for Buildings & Leases FastAPI v2 routers."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.countries import CountryRegistry, registry
from app.db.models.rent import RentCharge
from app.domain.building import BuildingRecord
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam import SESSION_COOKIE_NAME, LocalBuiltInAuthProvider
from app.iam._auth_helpers import Argon2PasswordService
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import DataSilo, PolicyTarget, SiloPolicyEngine
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.services.rent_billing_service import RentBillingService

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
    assert client.post("/api/v2/buildings/jurisdiction/preview", json={}).status_code == 401
    assert client.get("/api/v2/buildings/missing").status_code == 401
    assert client.get("/api/v2/leases?building_uuid=missing").status_code == 401


@pytest.fixture
def jurisdiction_country(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    base = json.loads((registry.COUNTRIES_DIR / "gr.json").read_text(encoding="utf-8"))
    (tmp_path / "gr.json").write_text(json.dumps(base), encoding="utf-8")
    synthetic = dict(
        base,
        country_code="XA",
        base_currency="KWD",
        rental_policies=[
            {
                "policy_version": f"xa-{region.lower()}-v1",
                "contract_category": "residential",
                "subdivision": f"XA-{region}",
                "effective_from": "2025-01-01",
                "rent": {"time_zone": zone},
            }
            for region, zone in (("N", "Europe/London"), ("S", "Europe/Athens"))
        ],
        property_address_rules=[
            {"postal_code_prefix": "20", "subdivision": "XA-N"},
            {"postal_code_prefix": "20", "subdivision": "XA-S"},
        ],
    )
    (tmp_path / "xa.json").write_text(json.dumps(synthetic), encoding="utf-8")
    monkeypatch.setattr(registry, "COUNTRIES_DIR", tmp_path)
    CountryRegistry.load.cache_clear()
    try:
        yield
    finally:
        CountryRegistry.load.cache_clear()


def test_building_jurisdiction_preview_create_and_patch(
    client: TestClient, db_session: Session, default_org, jurisdiction_country,
) -> None:
    org = default_org
    org.property_country_code = "XA"
    org.property_subdivision = "XA-N"
    org.property_time_zone = "Europe/London"
    _, admin_token = _create_user_with_session(
        db_session, org_id=org.id, org_uuid=org.public_uuid, email="jurisdiction@example.com", role="org_admin",
    )
    headers = _bearer(admin_token)
    base_path = "/api/v2/buildings"
    preview_path = f"{base_path}/jurisdiction/preview"
    inherited = client.post(preview_path, headers=headers, json={})
    assert inherited.status_code == 200
    assert inherited.json()["exception_countries"] == []
    inherited_fields = {
        "country_code": "XA", "subdivision": "XA-N", "base_currency": "KWD", "time_zone": "Europe/London",
    }
    assert {field: inherited.json()["jurisdiction"][field] for field in inherited_fields} == inherited_fields
    assert client.post(preview_path, headers=headers, json={"country_code": "GR"}).status_code == 404
    assert client.post(base_path, headers=headers, json={"name": "Forbidden", "country_code": "GR"}).status_code == 404

    address = {"postal_code": "20123"}
    ambiguous = client.post(preview_path, headers=headers, json=address)
    assert ambiguous.status_code == 200
    assert ambiguous.json()["jurisdiction"] is None
    assert ambiguous.json()["choices"] == [
        {"subdivision": "XA-N", "locality": None}, {"subdivision": "XA-S", "locality": None},
    ]
    rejected = client.post(base_path, headers=headers, json={"name": "Ambiguous", **address})
    assert rejected.status_code == 422
    assert rejected.json()["detail"]["choices"] == ambiguous.json()["choices"]
    assert not SQLAlchemyBuildingRepository(db_session).list_buildings(organization_id=org.id)

    selection = {**address, "subdivision": "XA-S"}
    preview = client.post(preview_path, headers=headers, json=selection).json()["jurisdiction"]
    assert preview["subdivision"] == "XA-S"
    assert preview["time_zone"] == "Europe/Athens"
    assert preview["jurisdiction_source"] == "address"
    stale = client.post(base_path, headers=headers, json={
        "name": "Stale", **selection, "expected_jurisdiction": inherited.json()["jurisdiction"],
    })
    assert stale.status_code == 409
    created = client.post(base_path, headers=headers, json={
        "name": "Resolved", **selection, "expected_jurisdiction": preview,
    })
    assert created.status_code == 201
    path = f"{base_path}/{created.json()['public_uuid']}"
    renamed = client.patch(path, headers=headers, json={"name": "Renamed"})
    assert renamed.status_code == 200
    assert renamed.json()["name"] == "Renamed"
    for response in (created, renamed, client.get(path, headers=headers)):
        assert {field: response.json()[field] for field in preview} == preview
    detail = client.get(f"{path}/detail", headers=headers)
    assert detail.status_code == 200
    assert detail.json()["subdivision"] == "XA-S"
    assert detail.json()["base_currency"] == "KWD"
    assert detail.json()["time_zone"] == "Europe/Athens"


def test_building_country_exception_requires_writable_org_admin(
    client: TestClient, db_session: Session, default_org, jurisdiction_country,
) -> None:
    org = default_org
    org.allow_multi_country = True
    _, owner_token = _create_user_with_session(
        db_session, org_id=org.id, org_uuid=org.public_uuid, email="property-owner@example.com", role="unit_owner",
    )
    _, admin_token = _create_user_with_session(
        db_session, org_id=org.id, org_uuid=org.public_uuid, email="property-admin@example.com", role="org_admin",
    )
    path = "/api/v2/buildings"
    override = {"country_code": "XA", "subdivision": "XA-N"}
    owner_headers, admin_headers = _bearer(owner_token), _bearer(admin_token)
    assert client.post(f"{path}/jurisdiction/preview", headers=owner_headers, json={}).json()["exception_countries"] == []
    assert client.post(f"{path}/jurisdiction/preview", headers=owner_headers, json=override).status_code == 404
    assert client.post(path, headers=owner_headers, json={"name": "Override", **override}).status_code == 404
    preview = client.post(f"{path}/jurisdiction/preview", headers=admin_headers, json=override)
    assert preview.status_code == 200
    assert preview.json()["exception_countries"] == ["XA"]
    assert preview.json()["jurisdiction"]["jurisdiction_source"] == "override"
    created = client.post(path, headers=admin_headers, json={"name": "Override", **override})
    assert created.status_code == 201
    assert created.json()["country_code"] == "XA"
    rejected = client.patch(f"{path}/{created.json()['public_uuid']}", headers=admin_headers, json={"country_code": "GR"})
    assert rejected.status_code == 422


def test_onboarding_to_building_jurisdiction_across_organizations(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, jurisdiction_country,
) -> None:
    monkeypatch.setenv("DEPLOYMENT_MODE", "self_hosted")
    monkeypatch.setenv("ENABLE_SELF_REGISTRATION", "true")
    buildings = "/api/v2/buildings"
    preview_url = f"{buildings}/jurisdiction/preview"

    setup = client.post("/api/v2/auth/first-run-setup", json={
        "organization_name": "Greek Properties", "email": "bootstrap@example.com",
        "password": _TEST_PASSWORD, "property_country_code": "GR",
    })
    assert setup.status_code == 201, setup.text
    platform_cookie = setup.cookies.get(SESSION_COOKIE_NAME)
    assert platform_cookie
    greek_org = setup.json()["organization_uuid"]
    greek_creation = client.post(buildings, json={"name": "Greek Building"})
    assert greek_creation.status_code == 201, greek_creation.text
    greek_building = greek_creation.json()
    assert (greek_building["country_code"], greek_building["base_currency"]) == ("GR", "EUR")
    greek_url = f"{buildings}/{greek_building['public_uuid']}"

    client.cookies.clear()
    registration = client.post("/api/v2/auth/register", json={
        "organization_name": "Regional Properties", "email": "regional@example.com",
        "password": _TEST_PASSWORD, "property_country_code": "XA", "property_subdivision": "XA-N",
        "ui_language": "en", "locale_country_code": "GR", "reporting_currency": "EUR",
    })
    assert registration.status_code == 201, registration.text
    regional_org = registration.json()["organization_uuid"]
    assert regional_org != greek_org
    assert client.get(greek_url).status_code == 404

    address = {"postal_code": "20123"}
    ambiguous = client.post(preview_url, json=address)
    assert ambiguous.status_code == 200, ambiguous.text
    assert ambiguous.json()["jurisdiction"] is None
    assert ambiguous.json()["choices"] == [
        {"subdivision": "XA-N", "locality": None}, {"subdivision": "XA-S", "locality": None},
    ]
    assert client.post(buildings, json={"name": "Unresolved", **address}).status_code == 422
    selected = {**address, "subdivision": "XA-S"}
    resolved = client.post(preview_url, json=selected)
    assert resolved.status_code == 200, resolved.text
    regional_creation = client.post(buildings, json={
        "name": "Building by Address", **selected, "expected_jurisdiction": resolved.json()["jurisdiction"],
    })
    assert regional_creation.status_code == 201, regional_creation.text
    regional_building = regional_creation.json()
    assert (regional_building["country_code"], regional_building["subdivision"],
            regional_building["base_currency"], regional_building["jurisdiction_source"]) == ("XA", "XA-S", "KWD", "address")
    regional_url = f"{buildings}/{regional_building['public_uuid']}"

    invite = client.post("/api/v2/iam/users", json={
        "email": "invited.admin@example.com", "send_invite": True,
        "roles": [{"role": "org_admin", "scope_type": "organization"}],
    })
    assert invite.status_code == 201, invite.text
    client.cookies.clear()
    claim = client.post("/api/v2/auth/claim-invite", json={
        "token": invite.json()["invite"]["raw_token"], "password": _TEST_PASSWORD,
    })
    assert claim.status_code == 200, claim.text
    assert claim.json()["organization_uuid"] == regional_org
    assert claim.json()["active_role"] == "org_admin"
    invited_cookie = claim.cookies.get(SESSION_COOKIE_NAME)
    assert invited_cookie
    assert client.get(greek_url).status_code == 404
    assert client.post(preview_url, json={"country_code": "GR"}).status_code == 404
    assert client.post(buildings, json={"name": "Forged Country", "country_code": "GR"}).status_code == 404

    inherited_creation = client.post(buildings, json={"name": "Building Before Default Change"})
    assert inherited_creation.status_code == 201, inherited_creation.text
    inherited_building = inherited_creation.json()
    assert (inherited_building["subdivision"], inherited_building["time_zone"]) == ("XA-N", "Europe/London")
    inherited_url = f"{buildings}/{inherited_building['public_uuid']}"

    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE_NAME, platform_cookie)
    changed = client.patch(f"/api/v2/iam/organizations/{regional_org}", json={"property_subdivision": "XA-S"})
    assert changed.status_code == 200, changed.text
    assert changed.json()["property_time_zone"] == "Europe/Athens"
    greek_readback = client.get(greek_url)
    assert greek_readback.status_code == 200, greek_readback.text
    assert greek_readback.json() == greek_building

    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE_NAME, invited_cookie)
    after_change = client.post(buildings, json={"name": "Building After Default Change"})
    assert after_change.status_code == 201, after_change.text
    new_building = after_change.json()
    assert (new_building["country_code"], new_building["subdivision"], new_building["time_zone"],
            new_building["base_currency"]) == ("XA", "XA-S", "Europe/Athens", "KWD")
    for path, before in ((regional_url, regional_building), (inherited_url, inherited_building)):
        readback = client.get(path)
        assert readback.status_code == 200, readback.text
        assert readback.json() == before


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
    assert client.get(f"/api/v2/buildings/{bld_uuid}", headers=_bearer(other_org_token)).status_code == 404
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

    # Legacy 'metered' method and reading fields on shares -> 422
    legacy_metered = client.post(
        f"/api/v2/buildings/{bld_uuid}/allocation-profiles",
        headers=_bearer(admin_token),
        json={
            "name": "Legacy Metered",
            "allocation_method": "metered",
            "shares": [{"apartment_uuid": a1_uuid, "share_value": "1"}],
        },
    )
    assert legacy_metered.status_code == 422

    legacy_readings = client.post(
        f"/api/v2/buildings/{bld_uuid}/allocation-profiles",
        headers=_bearer(admin_token),
        json={
            "name": "Legacy Readings",
            "allocation_method": "per_mill",
            "shares": [
                {
                    "apartment_uuid": a1_uuid,
                    "share_value": "1000",
                    "previous_reading": "10",
                    "current_reading": "20",
                    "rollover_max": "9999",
                }
            ],
        },
    )
    assert legacy_readings.status_code == 422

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


def test_lease_filing_reminder_tracks_the_agreement_change(
    client: TestClient, db_session: Session, default_org, monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 3, 10, 12, tzinfo=timezone.utc)
    monkeypatch.setattr("app.services.lease_service.utcnow", lambda: now)
    repo = SQLAlchemyBuildingRepository(db_session)
    building = repo.create_building(BuildingRecord(
        organization_id=default_org.id, name="Filing building", country_code="GR",
    ))
    db_session.commit()
    _, token = _create_user_with_session(
        db_session, org_id=default_org.id, org_uuid=default_org.public_uuid,
        email="filing-owner@example.com", role="org_admin", scope_type="organization",
    )
    _, other_token = _create_user_with_session(
        db_session, org_id=default_org.id, org_uuid=default_org.public_uuid,
        email="filing-manager@example.com", role="building_admin", scope_type="building", scope_id=building.id,
    )
    headers = _bearer(token)
    apartment = client.post(
        f"/api/v2/buildings/{building.public_uuid}/apartments", headers=headers, json={"name": "A1"},
    ).json()
    created = client.post("/api/v2/leases", headers=headers, json={
        "apartment_uuid": apartment["public_uuid"], "start_date": "2026-03-10", "end_date": "2026-12-31",
        "monthly_rent": "300", "tenants": [{"full_name": "Tenant", "percentage": "100"}],
    })
    assert created.status_code == 201, created.text
    path = f"/api/v2/leases/{created.json()['public_uuid']}"
    history = f"{path}/filing-history"
    dashboard = f"/api/v2/ui/dashboard?building_uuid={building.public_uuid}&year=2026&month=1"
    draft = {"change_intent": "amendment", "monthly_rent": "330", "effective_from": "2026-04-01"}
    preview = client.patch(path, headers=headers, json={**draft, "dry_run": True})
    assert preview.status_code == 200, preview.text
    assert preview.json()["filing"]["action"] == "amendment_filing"
    assert preview.json()["filing"]["after"] == {"monthly_rent": "330"}
    assert client.get(history, headers=headers).json() == []
    assert client.patch(path, headers=headers, json=draft).status_code == 409
    saved = client.patch(path, headers=headers, json={
        **draft, "confirmed_preview": preview.json(), "filing_reminder": True,
    })
    assert saved.status_code == 200, saved.text
    row, = client.get(history, headers=headers).json()
    assert row["status"] == "pending"
    assert row["effective_from"] == "2026-04-01"
    reminder, = client.get(dashboard, headers=headers).json()["lease_filing_reminders"]
    assert reminder["change_uuid"] == row["uuid"]
    assert client.get(dashboard, headers=_bearer(other_token)).json()["lease_filing_reminders"] == []
    assert client.get(history, headers=_bearer(other_token)).status_code == 404

    action = f"{history}/{row['uuid']}"
    completed = client.patch(action, headers=headers, json={"operation": "complete", "completed_on": "2026-03-10"})
    assert completed.status_code == 200, completed.text
    assert completed.json()["completed_on"] == "2026-03-10"
    assert client.get(dashboard, headers=headers).json()["lease_filing_reminders"] == []
    corrected = client.patch(action, headers=headers, json={"operation": "reclassify"})
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["intent"] == "correction"
    assert corrected.json()["status"] == "needs_review"
    assert corrected.json()["completed_on"] == "2026-03-10"
    assert len(client.get(dashboard, headers=headers).json()["lease_filing_reminders"]) == 1
    reviewed = client.patch(action, headers=headers, json={"operation": "complete", "completed_on": "2026-03-10"})
    assert reviewed.status_code == 200, reviewed.text
    assert reviewed.json()["status"] == "reviewed"
    assert reviewed.json()["reviewed_on"] == reviewed.json()["completed_on"] == "2026-03-10"
    assert client.get(dashboard, headers=headers).json()["lease_filing_reminders"] == []
    listing = client.get(f"/api/v2/leases?building_uuid={building.public_uuid}", headers=headers)
    assert listing.status_code == 200, listing.text
    assert {Decimal(term["monthly_amount"]) for term in listing.json()["active_leases"][0]["rent_terms"]} == {300, 330}

    term_extension = {"end_date": "2027-12-31", "change_intent": "extension"}
    renewal = client.patch(path, headers=headers, json={**term_extension, "dry_run": True})
    assert renewal.status_code == 200, renewal.text
    assert renewal.json()["filing"]["action"] == "none"
    assert renewal.json()["filing"]["after"] == {"end_date": "2027-12-31"}
    renewed = client.patch(path, headers=headers, json={
        **term_extension, "confirmed_preview": renewal.json(),
    })
    assert renewed.status_code == 200, renewed.text
    assert len(client.get(history, headers=headers).json()) == 2


@pytest.mark.parametrize("charge_source", ["generated", "import"])
def test_unit_owners_and_leases_silo_and_lifecycle(
    client: TestClient,
    db_session: Session,
    default_org,
    monkeypatch: pytest.MonkeyPatch,
    charge_source: str,
) -> None:
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr("app.services.lease_service.utcnow", lambda: now)
    monkeypatch.setattr("app.presenters.leases_presenter.normalize_utc_datetime", lambda _: now)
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
        role="org_admin",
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
            "effective_from": "2026-01-01",
            "billing_cycle": {"unit": "month", "interval": 1, "anchor_day": 1},
            "due_day": 5,
            "proration_strategy": "actual_days",
            "clause_code": "base-clause",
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
    assert lease_resp.status_code == 201, lease_resp.text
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
            "tenants": [{"full_name": "Prospective tenant", "percentage": "100"}],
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
    initial = list_resp.json()["active_leases"][0]["active_term"]
    assert initial["billing_cycle"] == "monthly"
    assert initial["due_day"] == 5
    assert initial["clause_code"] == "base-clause"
    assert initial["coverage_from"] == "2026-01-01"
    assert list_resp.json()["allowed_strategies"]["proration"]["allowed"] == ["actual_days", "full_period"]

    rent_repo = SQLAlchemyRentRepository(db_session)
    issuance = RentBillingService(rent_repo, bld_repo).generate_missing(
        default_org.id, lease_uuid, config=CountryRegistry.resolve(
            "GR", contract_category="residential", reference_date=now.date(),
        ), now=now,
    )
    db_session.commit()
    charge, = issuance.created
    if charge_source == "import":
        imported = db_session.get(RentCharge, charge.id)
        imported.source = "import"
        imported.calculation_snapshot = {}
        db_session.commit()

    patch_path = f"/api/v2/leases/{lease_uuid}"
    change = {"effective_from": "2026-01-01", "monthly_rent": "675.00", "clause_code": None}
    if charge_source == "import":
        change["change_intent"] = "correction"
    assert client.patch(patch_path, headers=_bearer(b_admin_token), json=change).status_code == 404
    assert client.patch(patch_path, headers=_bearer(admin_token), json=change).status_code == 409
    dry_run = client.patch(patch_path, headers=_bearer(admin_token), json={**change, "dry_run": True})
    assert dry_run.status_code == 200, dry_run.text
    preview = dry_run.json()
    assert preview["charge_uuids"] == [charge.public_uuid]
    correction, = preview["corrections"]
    assert Decimal(correction["previous"]) == Decimal("650")
    assert Decimal(correction["proposed"]) == Decimal("675")
    assert rent_repo.list_settlements_by_charge_ids([charge.id], organization_id=default_org.id) == []
    assert client.patch(
        patch_path, headers=_bearer(admin_token),
        json={**change, "monthly_rent": "676.00", "confirmed_preview": preview},
    ).status_code == 409
    changed = client.patch(
        patch_path, headers=_bearer(admin_token), json={**change, "confirmed_preview": preview},
    )
    assert changed.status_code == 200, changed.text
    assert Decimal(changed.json()["monthly_rent"]) == Decimal("675")
    settlement, = rent_repo.list_settlements_by_charge_ids([charge.id], organization_id=default_org.id)
    assert settlement.amount == Decimal("-25")

    # Amend the rent and extend the lease in one change.
    amendment = {
        "end_date": "2027-12-31", "monthly_rent": "700.00", "change_intent": "amendment",
        "effective_from": "2027-01-01", "due_day": 12,
        "proration_strategy": "full_period", "clause_code": "renewed-clause",
    }
    dry_amendment = client.patch(patch_path, headers=_bearer(admin_token), json={**amendment, "dry_run": True})
    assert dry_amendment.status_code == 200, dry_amendment.text
    renew_resp = client.patch(patch_path, headers=_bearer(admin_token), json={
        **amendment, "confirmed_preview": dry_amendment.json(),
    })
    assert renew_resp.status_code == 200
    assert renew_resp.json()["end_date"] == "2027-12-31"
    assert Decimal(renew_resp.json()["monthly_rent"]) == Decimal("675")
    renewed = client.get(
        f"/api/v2/leases?building_uuid={bld.public_uuid}", headers=_bearer(admin_token),
    ).json()["active_leases"][0]
    current, future = sorted(renewed["rent_terms"], key=lambda term: term["valid_from"])
    assert renewed["active_term"]["public_uuid"] == current["public_uuid"]
    assert current["valid_to"] == "2027-01-01"
    assert current["clause_code"] is None
    assert future["valid_from"] == "2027-01-01"
    assert Decimal(future["monthly_amount"]) == Decimal("700")
    assert (future["due_day"], future["proration_strategy"], future["clause_code"]) == (
        12, "full_period", "renewed-clause",
    )

    # Replacing a payer starts a new version while issued liability stays with the original payer.
    ledger_before = rent_repo.list_charge_payers(charge.id, organization_id=default_org.id)
    original_uuid = renewed["payers"][0]["public_uuid"]
    original = bld_repo.get_lease_payer_by_uuid(original_uuid, organization_id=default_org.id)
    former_user, _ = _create_user_with_session(
        db_session, org_id=default_org.id, org_uuid=default_org.public_uuid,
        email="former-payer@example.com", role="tenant", scope_type="lease", scope_id=original.lease_id,
    )
    bld_repo.update_lease_payer(replace(original, user_id=former_user.id), organization_id=default_org.id)
    db_session.commit()
    former_actor = ActorContext(
        organization_uuid=default_org.public_uuid, user_uuid=former_user.public_uuid, active_role="tenant",
    )
    policy = SiloPolicyEngine(iam_repo=SQLAlchemyIAMRepository(db_session), building_repo=bld_repo)
    payer_path = f"{patch_path}/payers"
    original_path = f"{payer_path}/{original_uuid}"
    headers = _bearer(admin_token)
    duplicate = client.post(payer_path, headers=headers, json={
        "full_name": original.payer_name.upper(), "charge_category": "rent", "split_value": "50",
        "valid_from": "2026-02-01",
    })
    assert duplicate.status_code == 409
    assert duplicate.json()["detail"]["code"] == "leases.payer_overlapping"
    changes = {
        "full_name": "Replacement payer", "charge_category": "rent", "split_type": "fixed_amount",
        "split_value": "675", "grace_days": 4, "valid_to": "2026-07-01",
    }
    disallowed = client.patch(original_path, headers=headers, json={**changes, "effective_from": "2026-01-15"})
    assert disallowed.status_code == 409
    assert disallowed.json()["detail"]["code"] == "leases.payer_issued_conflict"
    assert client.delete(
        original_path, headers=headers, params={"effective_from": "2026-01-15"},
    ).status_code == 409

    replaced = client.patch(original_path, headers=headers, json={**changes, "effective_from": "2026-02-01"})
    assert replaced.status_code == 200, replaced.text
    successor = replaced.json()
    assert successor["public_uuid"] != original_uuid
    assert (successor["valid_from"], successor["valid_to"], successor["grace_days"]) == (
        "2026-02-01", "2026-07-01", 4,
    )
    assert successor["split_type"] == "fixed_amount"
    assert Decimal(successor["split_value"]) == Decimal("675")
    assert bld_repo.get_lease_payer_by_uuid(successor["public_uuid"], organization_id=default_org.id).user_id is None
    assert rent_repo.list_charge_payers(charge.id, organization_id=default_org.id) == ledger_before

    target = PolicyTarget(lease_uuid=lease_uuid)
    policy.evaluate(former_actor, DataSilo.TENANCY_SILO, target,
                    as_of=datetime(2026, 1, 31, 21, 59, tzinfo=timezone.utc))
    with pytest.raises(SiloAccessDeniedError):
        policy.evaluate(former_actor, DataSilo.TENANCY_SILO, target,
                        as_of=datetime(2026, 1, 31, 22, tzinfo=timezone.utc))

    now = datetime(2026, 2, 1, tzinfo=timezone.utc)
    listing = client.get(f"/api/v2/leases?building_uuid={bld.public_uuid}", headers=headers)
    current_lease, = listing.json()["active_leases"]
    history = {p["public_uuid"]: p for p in current_lease["payers"]}
    assert current_lease["tenant_name"] == "Replacement payer"
    assert history[original_uuid]["valid_to"] == "2026-02-01"
    assert history[original_uuid]["is_active"] is False
    assert history[successor["public_uuid"]]["is_active"] is True
    assert client.patch(original_path, headers=headers, json={"grace_days": 9}).status_code == 404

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
            "valid_from": "2026-02-01",
            "valid_to": "2026-04-01",
        },
    )
    assert payer_resp.status_code == 201
    payer_uuid = payer_resp.json()["public_uuid"]

    upd_payer = client.patch(
        f"/api/v2/leases/{lease_uuid}/payers/{payer_uuid}",
        headers=_bearer(admin_token),
        json={"grace_days": 7, "effective_from": "2026-02-10", "valid_to": None},
    )
    assert upd_payer.status_code == 200
    assert upd_payer.json()["grace_days"] == 7
    assert upd_payer.json()["valid_from"] == "2026-02-10"
    assert upd_payer.json()["valid_to"] is None
    roommate_successor_uuid = upd_payer.json()["public_uuid"]
    assert roommate_successor_uuid != payer_uuid

    assert client.delete(
        f"/api/v2/leases/{lease_uuid}/payers/{roommate_successor_uuid}",
        headers=_bearer(admin_token),
        params={"effective_from": "2026-02-15"},
    ).status_code == 204
    closed = bld_repo.get_lease_payer_by_uuid(roommate_successor_uuid, organization_id=default_org.id)
    assert (closed.valid_to, closed.is_active) == (date(2026, 2, 15), False)

    # Terminate only after reviewing the financial closeout.
    term_path = f"/api/v2/leases/{lease_uuid}"
    term_payload = {"termination_date": "2026-09-30"}
    preview = client.post(f"{term_path}/settlement/preview", headers=headers, json=term_payload)
    assert preview.status_code == 200, preview.text
    term_resp = client.post(
        f"{term_path}/terminate", headers=headers,
        json={**term_payload, "preview_fingerprint": preview.json()["fingerprint"]},
    )
    assert term_resp.status_code == 200
    assert term_resp.json()["status"] == "terminated"
    assert term_resp.json()["end_date"] == "2026-09-30"


def test_lease_settlement_requires_current_preview_and_records_only_confirmed_funds(
    client, db_session, default_org, second_org, monkeypatch,
):
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    monkeypatch.setattr("app.services.lease_service.utcnow", lambda: now)
    monkeypatch.setattr("app.presenters.leases_presenter.normalize_utc_datetime", lambda _: now)
    _, admin_token = _create_user_with_session(
        db_session, org_id=default_org.id, org_uuid=default_org.public_uuid,
        email="settlement-admin@example.com", role="org_admin",
    )
    headers = _bearer(admin_token)
    building = client.post("/api/v2/buildings", headers=headers, json={"name": "Closeout"})
    assert building.status_code == 201, building.text
    apartments = f"/api/v2/buildings/{building.json()['public_uuid']}/apartments"
    apartment = client.post(
        apartments, headers=headers, json={"name": "A1", "sqm": "65"},
    )
    assert apartment.status_code == 201, apartment.text
    apartment_uuid = apartment.json()["public_uuid"]
    owner = client.post(f"{apartments}/{apartment_uuid}/owners", headers=headers, json={
        "full_name": "Rental owner", "ownership_type": "full_ownership", "ownership_pct": "100",
    })
    assert owner.status_code == 201, owner.text
    created = client.post("/api/v2/leases", headers=headers, json={
        "apartment_uuid": apartment_uuid, "start_date": "2026-01-01", "end_date": "2026-01-31",
        "monthly_rent": "200", "deposit_amount": "700",
        "filing_reminder": True,
        "payers": [{"full_name": "Rental payer", "split_value": "100"}],
    })
    assert created.status_code == 201, created.text
    lease_uuid = created.json()["public_uuid"]
    payer_uuid = created.json()["payers"][0]["public_uuid"]
    building_repo = SQLAlchemyBuildingRepository(db_session)
    rent_repo = SQLAlchemyRentRepository(db_session)
    lease = building_repo.get_lease_by_uuid(lease_uuid, organization_id=default_org.id)
    issued = RentBillingService(rent_repo, building_repo).generate_missing(
        default_org.id, lease_uuid, config=CountryRegistry.resolve(
            "GR", contract_category="residential", reference_date=now.date(),
        ), now=now,
    )
    charge, = issued.created
    db_session.commit()
    lease_path = f"/api/v2/leases/{lease_uuid}"
    preview_path = f"{lease_path}/settlement/preview"
    confirm_path = f"{lease_path}/terminate"
    receipt_path = f"{lease_path}/deposit/receipts"
    payload = {"termination_date": "2026-01-31"}
    scope = {"organization_id": default_org.id, "lease_id": lease.id}

    empty = client.post(preview_path, headers=headers, json=payload).json()
    assert Decimal(empty["principal_amount"]) == 0
    assert Decimal(empty["additional_owed_by_tenant"]) == 200
    balance, = empty["rent_balances"]
    assert balance["charge_uuid"] == charge.public_uuid
    assert balance["payer_uuid"] == payer_uuid
    assert balance["cycle_start"] == "2026-01-01"
    assert rent_repo.list_deposit_movements(**scope) == []
    assert client.post(confirm_path, headers=headers, json=payload).status_code == 422

    receipt_payload = {"amount": "500", "received_on": "2026-01-01", "reason": "Bank transfer"}
    confirmation = {**payload, "preview_fingerprint": empty["fingerprint"]}
    _, tenant_token = _create_user_with_session(
        db_session, org_id=default_org.id, org_uuid=default_org.public_uuid,
        email="settlement-tenant@example.com", role="tenant", scope_type="lease", scope_id=lease.id,
    )
    _, external_token = _create_user_with_session(
        db_session, org_id=second_org.id, org_uuid=second_org.public_uuid,
        email="settlement-external@example.com", role="org_admin",
    )
    for token in (tenant_token, external_token):
        forbidden = {**_bearer(token), "Idempotency-Key": "rejected-receipt"}
        for path, body in ((preview_path, payload), (confirm_path, confirmation), (receipt_path, receipt_payload)):
            assert client.post(path, headers=forbidden, json=body).status_code == 404
    receipt_headers = {**headers, "Idempotency-Key": "deposit-transfer"}
    assert client.post(receipt_path, headers=headers, json=receipt_payload).status_code == 422
    for invalid, message in (
        ({"amount": "500.001"}, "Deposit receipt amount must match the currency precision."),
        ({"received_on": "2026-01-02"}, "Deposit receipt date must be on or before the local date."),
    ):
        response = client.post(receipt_path, headers=receipt_headers, json={**receipt_payload, **invalid})
        assert response.status_code == 422 and response.json()["detail"] == message, response.text
    receipt = client.post(receipt_path, headers=receipt_headers, json=receipt_payload)
    assert receipt.status_code == 201, receipt.text
    retry = client.post(receipt_path, headers=receipt_headers, json=receipt_payload)
    assert retry.status_code == 201 and retry.json() == receipt.json()
    assert client.post(receipt_path, headers=receipt_headers, json={**receipt_payload, "amount": "501"}).status_code == 409
    assert client.post(confirm_path, headers=headers, json=confirmation).status_code == 409

    deductions = [
        {"category": "unpaid_rent", "amount": "200", "description": "January rent",
         "charge_payer_uuid": balance["charge_payer_uuid"]},
        {"category": "damages", "amount": "50", "description": "Agreed repair"},
    ]
    assert client.post(preview_path, headers=headers, json={**payload, "deductions": deductions}).status_code == 422
    settlement = {**payload, "allow_rent_offset": True, "deductions": deductions}
    reviewed = client.post(preview_path, headers=headers, json=settlement)
    assert reviewed.status_code == 200, reviewed.text
    view = reviewed.json()
    assert Decimal(view["refund_to_tenant"]) == 250
    assert Decimal(view["rent_balances"][0]["applied_offset"]) == 200
    assert [(row["category"], row["charge_payer_uuid"]) for row in view["applied_items"]] == [
        ("unpaid_rent", balance["charge_payer_uuid"]), ("damages", None),
    ]
    confirm = {**settlement, "preview_fingerprint": view["fingerprint"]}
    assert client.post(confirm_path, headers=headers, json={**confirm, "notes": "Changed"}).status_code == 409
    # Leaving a preview unconfirmed preserves the lease and both ledgers.
    db_session.expire_all()
    assert building_repo.get_lease_by_uuid(lease_uuid, organization_id=default_org.id).is_active
    assert rent_repo.list_settlements_by_charge_ids([charge.id], organization_id=default_org.id) == []
    assert [row.movement_type for row in rent_repo.list_deposit_movements(**scope)] == ["receipt"]
    top_up = client.post(receipt_path, headers={**headers, "Idempotency-Key": "deposit-cash"}, json={
        **receipt_payload, "amount": "100", "reason": "Cash deposit",
    })
    assert top_up.status_code == 201, top_up.text
    assert client.post(confirm_path, headers=headers, json=confirm).status_code == 409
    current = client.post(preview_path, headers=headers, json=settlement).json()
    assert Decimal(current["refund_to_tenant"]) == 350
    assert Decimal(current["additional_owed_by_tenant"]) == 0
    confirm["preview_fingerprint"] = current["fingerprint"]
    confirm["filing_reminder"] = True
    result = client.post(confirm_path, headers=headers, json=confirm)
    assert result.status_code == 200 and result.json()["status"] == "terminated", result.text
    assert client.post(confirm_path, headers=headers, json=confirm).json() == result.json()
    filings = client.get(f"{lease_path}/filing-history", headers=headers)
    assert filings.status_code == 200, filings.text
    assert [(row["action"], row["status"]) for row in filings.json()] == [
        ("end_filing", "pending"), ("initial_filing", "pending"),
    ]
    assert client.post(receipt_path, headers=receipt_headers, json=receipt_payload).json() == receipt.json()
    assert client.post(receipt_path, headers={**headers, "Idempotency-Key": "after-close"}, json=receipt_payload).status_code == 409
    offsets = rent_repo.list_settlements_by_charge_ids([charge.id], organization_id=default_org.id)
    assert [(row.settlement_type, row.amount) for row in offsets] == [("deposit_offset", Decimal("200"))]
    assert rent_repo.get_confirmed_deposit_balance(**scope) == 350
    logs = SQLAlchemyIAMRepository(db_session).list_audit_logs(
        default_org.id, entity_uuid=lease_uuid, action="deposit.receipt_recorded",
    )
    assert len(logs) == 2


def test_past_lease_requires_coverage_decision(client, db_session, default_org, monkeypatch):
    now = datetime(2026, 2, 1, 22, 30, tzinfo=timezone.utc)  # February 2 at the property
    monkeypatch.setattr("app.services.lease_service.utcnow", lambda: now)
    monkeypatch.setattr("app.presenters.leases_presenter.normalize_utc_datetime", lambda _: now)
    _, token = _create_user_with_session(
        db_session, org_id=default_org.id, org_uuid=default_org.public_uuid,
        email="historical-lease@example.com", role="org_admin",
    )
    headers = _bearer(token)
    building = client.post("/api/v2/buildings", headers=headers, json={"name": "Historical coverage"}).json()
    apartments = f"/api/v2/buildings/{building['public_uuid']}/apartments"
    list_path = f"/api/v2/leases?building_uuid={building['public_uuid']}"
    payload = {
        "apartment_uuid": client.post(apartments, headers=headers, json={"name": "A1", "sqm": "65"}).json()["public_uuid"],
        "start_date": "2026-02-01", "monthly_rent": "500",
        "tenants": [{"full_name": "Historical tenant", "percentage": "100"}],
        "billing_cycle": {"unit": "month", "interval": 1, "anchor_day": 15},
    }

    for fields in ({}, {"coverage_from": "2026-02-01"}, {"effective_from": "2026-02-02"}):
        response = client.post("/api/v2/leases", headers=headers, json={**payload, **fields})
        assert response.status_code == 422, response.text
    listing = client.get(list_path, headers=headers).json()
    assert listing["property_today"] == "2026-02-02"
    assert listing["active_leases"] == []

    deferred = client.post("/api/v2/leases", headers=headers, json={**payload, "coverage_from": None})
    assert deferred.status_code == 201, deferred.text
    payload["apartment_uuid"] = client.post(
        apartments, headers=headers, json={"name": "A2", "sqm": "65"},
    ).json()["public_uuid"]
    prospective = client.post("/api/v2/leases", headers=headers, json={**payload, "coverage_from": "2026-02-02"})
    assert prospective.status_code == 201, prospective.text
    leases = {item["public_uuid"]: item for item in client.get(list_path, headers=headers).json()["active_leases"]}
    assert leases[deferred.json()["public_uuid"]]["active_term"]["coverage_from"] is None
    assert leases[prospective.json()["public_uuid"]]["active_term"]["coverage_from"] == "2026-02-02"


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


def test_submeter_profile_participants_and_baseline_api(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
) -> None:
    """Step 32: submeter profile participants, default_collection_mode, frozen initial baselines & 404 isolation."""
    _, admin_token = _create_user_with_session(
        db_session,
        org_id=default_org.id,
        org_uuid=default_org.public_uuid,
        email="submeter_admin@example.com",
        role="building_admin",
        scope_type="organization",
    )
    _, other_org_token = _create_user_with_session(
        db_session,
        org_id=second_org.id,
        org_uuid=second_org.public_uuid,
        email="submeter_other@example.com",
        role="building_admin",
        scope_type="organization",
    )
    headers = _bearer(admin_token)
    other_headers = _bearer(other_org_token)

    bld_uuid = client.post(
        "/api/v2/buildings",
        headers=headers,
        json={"name": "Submeter Bld", "country_code": "GR"},
    ).json()["public_uuid"]
    a1_uuid = client.post(
        f"/api/v2/buildings/{bld_uuid}/apartments",
        headers=headers,
        json={"name": "4ος", "sqm": "90"},
    ).json()["public_uuid"]
    a2_uuid = client.post(
        f"/api/v2/buildings/{bld_uuid}/apartments",
        headers=headers,
        json={"name": "Γκαρσονιέρα", "sqm": "40"},
    ).json()["public_uuid"]
    a3_uuid = client.post(
        f"/api/v2/buildings/{bld_uuid}/apartments",
        headers=headers,
        json={"name": "Ισόγειο", "sqm": "60"},
    ).json()["public_uuid"]

    # Non-submeter profile rejects submeter registration with 422
    mill_prof = client.post(
        f"/api/v2/buildings/{bld_uuid}/allocation-profiles",
        headers=headers,
        json={
            "name": "Χιλιοστά",
            "allocation_method": "per_mill",
            "shares": [
                {"apartment_uuid": a1_uuid, "share_value": "500"},
                {"apartment_uuid": a2_uuid, "share_value": "500"},
            ],
        },
    )
    assert mill_prof.status_code == 201, mill_prof.text
    assert (
        client.post(
            f"/api/v2/buildings/{bld_uuid}/allocation-profiles/{mill_prof.json()['public_uuid']}/submeters",
            headers=headers,
            json={
                "apartment_uuid": a1_uuid,
                "meter_code": "BAD-01",
                "unit": "hours",
                "initial_reading": "10",
                "initial_reading_date": "2026-01-01",
            },
        ).status_code
        == 422
    )

    # Duplicate participant rejected with 422
    dup_resp = client.post(
        f"/api/v2/buildings/{bld_uuid}/allocation-profiles",
        headers=headers,
        json={
            "name": "Αέριο Διπλότυπο",
            "allocation_method": "submeter",
            "default_collection_mode": "standalone",
            "closed_unit_owner_pct": None,
            "participants": [
                {"apartment_uuid": a1_uuid, "is_active": True},
                {"apartment_uuid": a1_uuid, "is_active": True},
            ],
        },
    )
    assert dup_resp.status_code == 422, dup_resp.text

    # Valid submeter profile with 2 active participants and standalone default_collection_mode
    create_prof = client.post(
        f"/api/v2/buildings/{bld_uuid}/allocation-profiles",
        headers=headers,
        json={
            "name": "Φυσικό Αέριο",
            "allocation_method": "submeter",
            "default_collection_mode": "standalone",
            "closed_unit_owner_pct": None,
            "participants": [
                {"apartment_uuid": a1_uuid, "is_active": True},
                {"apartment_uuid": a2_uuid, "is_active": True},
            ],
        },
    )
    assert create_prof.status_code == 201, create_prof.text
    prof = create_prof.json()
    prof_uuid = prof["public_uuid"]
    assert prof["allocation_method"] == "submeter"
    assert prof["default_collection_mode"] == "standalone"
    assert {pt["apartment_uuid"] for pt in prof["participants"]} == {a1_uuid, a2_uuid}

    submeters_url = f"/api/v2/buildings/{bld_uuid}/allocation-profiles/{prof_uuid}/submeters"
    # Non-participant apartment rejected with 422
    assert (
        client.post(
            submeters_url,
            headers=headers,
            json={
                "apartment_uuid": a3_uuid,
                "meter_code": "G-03",
                "unit": "hours",
                "initial_reading": "50",
                "initial_reading_date": "2026-01-01",
            },
        ).status_code
        == 422
    )

    # Register physical submeters with frozen initial baselines (no expense bill)
    m1 = client.post(
        submeters_url,
        headers=headers,
        json={
            "apartment_uuid": a1_uuid,
            "meter_code": "G-4OS",
            "unit": "hours",
            "initial_reading": "9998",
            "initial_reading_date": "2026-01-01",
            "rollover_max": "9999",
        },
    )
    assert m1.status_code == 201, m1.text
    assert Decimal(str(m1.json()["initial_reading"])) == Decimal("9998")
    assert Decimal(str(m1.json()["rollover_max"])) == Decimal("9999")

    m2 = client.post(
        submeters_url,
        headers=headers,
        json={
            "apartment_uuid": a2_uuid,
            "meter_code": "G-STUDIO",
            "unit": "hours",
            "initial_reading": "100",
            "initial_reading_date": "2026-01-01",
        },
    )
    assert m2.status_code == 201, m2.text

    listed = client.get(submeters_url, headers=headers)
    assert listed.status_code == 200, listed.text
    assert {m["meter_label"] for m in listed.json()} == {"G-4OS", "G-STUDIO"}

    # Reopen building detail and verify saved submeter profile persists
    detail = client.get(f"/api/v2/buildings/{bld_uuid}/detail", headers=headers)
    assert detail.status_code == 200, detail.text
    saved = next(p for p in detail.json()["allocation_profiles"] if p["public_uuid"] == prof_uuid)
    assert saved["allocation_method"] == "submeter"
    assert saved["default_collection_mode"] == "standalone"
    assert {pt["apartment_uuid"] for pt in saved["participants"]} == {a1_uuid, a2_uuid}

    # Verify frozen initial reading snapshots have expense_bill_id=None
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    bld_rec = bld_repo.get_building_by_uuid(bld_uuid, organization_id=default_org.id)
    assert bld_rec is not None and bld_rec.id is not None
    m1_rec = bld_repo.get_submeter_by_uuid(m1.json()["public_uuid"], organization_id=default_org.id)
    assert m1_rec is not None and m1_rec.id is not None
    snaps = bld_repo.list_meter_readings_for_building(bld_rec.id, organization_id=default_org.id, meter_ids=[m1_rec.id])
    assert len(snaps) == 1
    assert snaps[0].reading_type == "initial"
    assert snaps[0].expense_bill_id is None

    # PATCH existing submeter updates meter & initial snapshot in place (no duplicate)
    patched = client.patch(
        f"{submeters_url}/{m1.json()['public_uuid']}",
        headers=headers,
        json={
            "meter_code": "G-4OS-UPDATED",
            "initial_reading": "510.25",
            "rollover_max": "99999",
        },
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["meter_label"] == "G-4OS-UPDATED"
    assert Decimal(patched.json()["initial_reading"]) == Decimal("510.25")
    assert Decimal(patched.json()["rollover_max"]) == Decimal("99999")

    listed_after_patch = client.get(submeters_url, headers=headers)
    assert listed_after_patch.status_code == 200, listed_after_patch.text
    assert len(listed_after_patch.json()) == 2

    # Second active submeter for the same (profile, apartment) is rejected with 409 Conflict
    dup_post = client.post(
        submeters_url,
        headers=headers,
        json={
            "apartment_uuid": a1_uuid,
            "meter_code": "G-4OS-DUP",
            "unit": "hours",
            "initial_reading": "0",
            "initial_reading_date": "2026-01-01",
        },
    )
    assert dup_post.status_code == 409, dup_post.text

    # Cross-org Zero Enumeration -> 404
    assert client.get(submeters_url, headers=other_headers).status_code == 404
    assert (
        client.patch(
            f"{submeters_url}/{m1.json()['public_uuid']}",
            headers=other_headers,
            json={"initial_reading": "1"},
        ).status_code
        == 404
    )
    assert (
        client.post(
            submeters_url,
            headers=other_headers,
            json={
                "apartment_uuid": a1_uuid,
                "meter_code": "HACK",
                "unit": "hours",
                "initial_reading": "0",
                "initial_reading_date": "2026-01-01",
            },
        ).status_code
        == 404
    )
