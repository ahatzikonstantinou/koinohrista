"""API & RBAC tests for Oil Tank Balance Edit/Delete and Building Tasks CRUD."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.models.building import Apartment, Building, Lease, LeasePayer, UnitOwner
from app.db.models.iam import IamAuditLog, IamOrganization, IamUser, IamUserRole

def _login(client: TestClient, email: str, password: str = "Passw0rd!Strong") -> dict[str, str]:
    resp = client.post("/api/v2/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200, resp.text
    csrf = client.cookies.get("koinohrista_csrf") or resp.json().get("csrf_token", "")
    return {"X-CSRF-Token": csrf} if csrf else {}

@pytest.fixture
def seed_oil_and_tasks(db_session: Session) -> dict[str, str]:
    now = datetime.now(timezone.utc)
    org = IamOrganization(name="Tasks & Oil Org", is_active=True, created_at=now, updated_at=now)
    db_session.add(org)
    db_session.flush()

    bld = Building(
        organization_id=org.id,
        name="Κτήριο Αθηνών",
        city="Athens",
        address="Πατησίων 10",
        country_code="GR",
        time_zone="Europe/Athens",
        jurisdiction_source="organization",
        jurisdiction_effective_from=now.date(),
        policy_version="gr-residential-v1",
        includes_utilities=True,
        module_overrides={"has_oil_tank": True},
        oil_tank_length_cm=Decimal("200.0000"),
        oil_tank_width_cm=Decimal("100.0000"),
        oil_tank_height_cm=Decimal("150.0000"),
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    db_session.add(bld)
    db_session.flush()

    apt = Apartment(
        organization_id=org.id,
        building_id=bld.id,
        name="Α1",
        floor="1",
        sqm=Decimal("80.0000"),
        occupant_count=2,
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    db_session.add(apt)
    db_session.flush()

    lease = Lease(
        organization_id=org.id,
        apartment_id=apt.id,
        tenant_name="Ένοικος Α1",
        start_date=date(2025, 1, 1),
        monthly_rent=Decimal("500.0000"),
        currency="EUR",
        is_active=True,
        created_at=now,
        updated_at=now,
    )
    db_session.add(lease)
    db_session.flush()

    db_session.add(
        LeasePayer(
            organization_id=org.id,
            lease_id=lease.id,
            payer_name="Ένοικος Α1",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("100.0000"),
            is_active=True,
            created_at=now,
            updated_at=now,
        )
    )

    pw = PasswordHasher().hash("Passw0rd!Strong")
    admin_u = IamUser(email="admin@tasks.test", password_hash=pw, is_active=True, created_at=now, updated_at=now)
    owner_u = IamUser(email="owner@tasks.test", password_hash=pw, is_active=True, created_at=now, updated_at=now)
    tenant_u = IamUser(email="tenant@tasks.test", password_hash=pw, is_active=True, created_at=now, updated_at=now)
    db_session.add_all([admin_u, owner_u, tenant_u])
    db_session.flush()

    db_session.add(
        UnitOwner(
            organization_id=org.id,
            apartment_id=apt.id,
            user_id=owner_u.id,
            owner_name="Ιδιοκτήτης Α1",
            ownership_type="full_ownership",
            ownership_share_pct=Decimal("100.0000"),
            is_active=True,
            created_at=now,
            updated_at=now,
        )
    )
    db_session.add_all([
        IamUserRole(organization_id=org.id, user_id=admin_u.id, role="building_admin", scope_type="building", scope_id=bld.id, created_at=now),
        IamUserRole(organization_id=org.id, user_id=owner_u.id, role="unit_owner", scope_type="unit", scope_id=apt.id, created_at=now),
        IamUserRole(organization_id=org.id, user_id=tenant_u.id, role="tenant", scope_type="lease", scope_id=lease.id, created_at=now),
    ])

    db_session.commit()
    return {
        "building_uuid": bld.public_uuid,
        "apartment_uuid": apt.public_uuid,
        "lease_uuid": lease.public_uuid,
    }

def test_oil_balance_update_and_delete_with_audit(
    client: TestClient, db_session: Session, seed_oil_and_tasks: dict[str, str]
) -> None:
    b_uuid = seed_oil_and_tasks["building_uuid"]
    headers = _login(client, "admin@tasks.test")

    p_resp = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-purchases",
        json={"purchase_date": "2025-02-01", "liters": "2000", "price_per_liter": "1.20"},
        headers=headers,
    )
    assert p_resp.status_code == 201, p_resp.text

    create_resp = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-balances",
        json={"measurement_date": "2025-02-10", "height_cm": "50", "notes": "Αρχική"},
        headers=headers,
    )
    assert create_resp.status_code == 201, create_resp.text
    bal_uuid = create_resp.json()["public_uuid"]
    assert Decimal(create_resp.json()["liters"]) == Decimal("1000.00")

    patch_resp = client.patch(
        f"/api/v2/buildings/{b_uuid}/oil-balances/{bal_uuid}",
        json={"height_cm": "75", "notes": "Διορθωμένη"},
        headers=headers,
    )
    assert patch_resp.status_code == 200, patch_resp.text
    assert Decimal(patch_resp.json()["liters"]) == Decimal("1500.00")
    assert Decimal(patch_resp.json()["estimated_value"]) == Decimal("1800.00")

    del_resp = client.delete(f"/api/v2/buildings/{b_uuid}/oil-balances/{bal_uuid}", headers=headers)
    assert del_resp.status_code == 204

    db_session.expire_all()
    actions = {row.action for row in db_session.query(IamAuditLog).all()}
    assert {"oil_tank_balance.create", "oil_tank_balance.update", "oil_tank_balance.delete"}.issubset(actions)

def test_building_tasks_crud_and_silo_zero_enumeration(
    client: TestClient, seed_oil_and_tasks: dict[str, str]
) -> None:
    b_uuid = seed_oil_and_tasks["building_uuid"]
    admin_hdr = _login(client, "admin@tasks.test")

    c_resp = client.post(
        f"/api/v2/buildings/{b_uuid}/tasks",
        json={
            "title": "Συντήρηση ανελκυστήρα",
            "category": "maintenance",
            "priority": "high",
            "due_date": "2025-03-15",
            "assignee_name": "Τεχνική ΑΕ",
            "estimated_cost": "180.00",
        },
        headers=admin_hdr,
    )
    assert c_resp.status_code == 201, c_resp.text
    task_uuid = c_resp.json()["public_uuid"]
    assert c_resp.json()["completed_at"] is None

    u_resp = client.patch(
        f"/api/v2/buildings/{b_uuid}/tasks/{task_uuid}",
        json={"status": "completed"},
        headers=admin_hdr,
    )
    assert u_resp.status_code == 200
    assert u_resp.json()["completed_at"] is not None

    owner_hdr = _login(client, "owner@tasks.test")
    list_owner = client.get(f"/api/v2/buildings/{b_uuid}/tasks")
    assert list_owner.status_code == 200
    assert len(list_owner.json()) == 1
    assert client.post(f"/api/v2/buildings/{b_uuid}/tasks", json={"title": "Blocked"}, headers=owner_hdr).status_code == 404
    assert client.patch(f"/api/v2/buildings/{b_uuid}/tasks/{task_uuid}", json={"status": "open"}, headers=owner_hdr).status_code == 404
    assert client.delete(f"/api/v2/buildings/{b_uuid}/tasks/{task_uuid}", headers=owner_hdr).status_code == 404

    _login(client, "tenant@tasks.test")
    assert client.get(f"/api/v2/buildings/{b_uuid}/tasks").status_code == 404

    admin_hdr2 = _login(client, "admin@tasks.test")
    assert client.delete(f"/api/v2/buildings/{b_uuid}/tasks/{task_uuid}", headers=admin_hdr2).status_code == 204


def test_oil_settlements_move_in_move_out_update_and_reserve_fund_api(
    client: TestClient, seed_oil_and_tasks: dict[str, str]
) -> None:
    b_uuid = seed_oil_and_tasks["building_uuid"]
    apt_uuid = seed_oil_and_tasks["apartment_uuid"]
    lease_uuid = seed_oil_and_tasks["lease_uuid"]
    admin_hdr = _login(client, "admin@tasks.test")

    # Strict extra="forbid" check
    bad_req = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-settlements/move-in/preview",
        json={"lease_uuid": lease_uuid, "settlement_date": "2025-01-01", "unknown_field": 1},
        headers=admin_hdr,
    )
    assert bad_req.status_code == 422

    # Create heating allocation profile (1000‰ on A1)
    prof_resp = client.post(
        f"/api/v2/buildings/{b_uuid}/allocation-profiles",
        json={
            "name": "Θέρμανση",
            "allocation_method": "per_mill",
            "is_default": True,
            "shares": [{"apartment_uuid": apt_uuid, "share_value": "1000.0000"}],
        },
        headers=admin_hdr,
    )
    assert prof_resp.status_code == 201, prof_resp.text
    prof_uuid = prof_resp.json()["public_uuid"]

    # Record initial purchase before Move-In (1000 L @ 1.20)
    p1 = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-purchases",
        json={"purchase_date": "2024-12-20", "liters": "1000", "price_per_liter": "1.20"},
        headers=admin_hdr,
    )
    assert p1.status_code == 201, p1.text

    # 1. Move-In Preview + Confirm (idempotent)
    mi_preview = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-settlements/move-in/preview",
        json={
            "lease_uuid": lease_uuid,
            "settlement_date": "2025-01-01",
            "level_cm": "25",  # 25 * 200 * 100 / 1000 = 500 L
            "allocation_profile_uuid": prof_uuid,
        },
        headers=admin_hdr,
    )
    assert mi_preview.status_code == 200, mi_preview.text
    mi_data = mi_preview.json()
    assert mi_data["settlement_type"] == "move_in"
    assert mi_data["direction"] == "charge"
    assert Decimal(mi_data["remaining_liters"]) == Decimal("500.00")
    assert Decimal(mi_data["gross_amount"]) == Decimal("600.00")
    assert len(mi_data["layers"]) == 1
    assert "purchase_id" not in mi_data["layers"][0]

    mi_confirm_payload = {
        "lease_uuid": lease_uuid,
        "settlement_date": "2025-01-01",
        "level_cm": "25",
        "allocation_profile_uuid": prof_uuid,
        "preview_fingerprint": mi_data["fingerprint"],
    }
    mi_hdr = {**admin_hdr, "Idempotency-Key": "mi-key-1"}
    mi_confirm = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-settlements/move-in",
        json=mi_confirm_payload,
        headers=mi_hdr,
    )
    assert mi_confirm.status_code == 201, mi_confirm.text
    mi_out = mi_confirm.json()
    mi_uuid = mi_out["public_uuid"]
    assert Decimal(mi_out["net_amount"]) == Decimal("600.00")
    assert mi_out["expense_bill_uuid"] is not None

    # Idempotent replay returns same UUID
    mi_replay = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-settlements/move-in",
        json=mi_confirm_payload,
        headers=mi_hdr,
    )
    assert mi_replay.status_code == 201
    assert mi_replay.json()["public_uuid"] == mi_uuid

    # 2. Auto-synced update on Move-In, then manual_override=True
    mi_patch = client.patch(
        f"/api/v2/buildings/{b_uuid}/oil-settlements/{mi_uuid}",
        json={"level_cm": "30", "notes": "Updated measurement"},
        headers=admin_hdr,
    )
    assert mi_patch.status_code == 200, mi_patch.text
    assert Decimal(mi_patch.json()["remaining_liters"]) == Decimal("600.00")
    assert Decimal(mi_patch.json()["gross_amount"]) == Decimal("720.00")
    assert mi_patch.json()["manual_override"] is False
    assert mi_patch.json()["desync_warning"] is None

    mi_manual = client.patch(
        f"/api/v2/buildings/{b_uuid}/oil-settlements/{mi_uuid}",
        json={"manual_override": True, "gross_amount": "700.00"},
        headers=admin_hdr,
    )
    assert mi_manual.status_code == 200, mi_manual.text
    assert mi_manual.json()["manual_override"] is True
    assert mi_manual.json()["desync_warning"] == "manual_override_desynced"
    assert Decimal(mi_manual.json()["gross_amount"]) == Decimal("700.00")

    # 3. Record purchase during tenancy (500 L @ 1.40) -> triggers open BUILDING_SILO debt + layer
    p2 = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-purchases",
        json={"purchase_date": "2025-02-01", "liters": "500", "price_per_liter": "1.40"},
        headers=admin_hdr,
    )
    assert p2.status_code == 201, p2.text

    # 4. Move-Out Preview + Confirm (40 cm = 800 L -> 500 L @ 1.40 + 300 L @ 1.20)
    rejected = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-settlements/move-out/preview",
        json={
            "lease_uuid": lease_uuid,
            "settlement_date": "2025-03-01",
            "level_cm": "40",
            "allocation_profile_uuid": "profile-selection-is-not-supported",
        },
        headers=admin_hdr,
    )
    assert rejected.status_code == 422, rejected.text

    mo_preview = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-settlements/move-out/preview",
        json={
            "lease_uuid": lease_uuid,
            "settlement_date": "2025-03-01",
            "level_cm": "40",
            "allow_offset": True,
        },
        headers=admin_hdr,
    )
    assert mo_preview.status_code == 200, mo_preview.text
    mo_data = mo_preview.json()
    assert mo_data["settlement_type"] == "move_out"
    assert mo_data["direction"] == "refund"
    assert Decimal(mo_data["remaining_liters"]) == Decimal("800.00")
    assert len(mo_data["layers"]) == 2
    assert len(mo_data["eligible_debts"]) >= 1
    assert Decimal(mo_data["offset_amount"]) > Decimal("0.00")

    mo_confirm = client.post(
        f"/api/v2/buildings/{b_uuid}/oil-settlements/move-out",
        json={
            "lease_uuid": lease_uuid,
            "settlement_date": "2025-03-01",
            "level_cm": "40",
            "allow_offset": True,
            "preview_fingerprint": mo_data["fingerprint"],
        },
        headers=admin_hdr,
    )
    assert mo_confirm.status_code == 201, mo_confirm.text
    mo_out = mo_confirm.json()
    assert len(mo_out["reserve_entries"]) >= 1

    # List & Get oil settlements
    listed = client.get(
        f"/api/v2/buildings/{b_uuid}/oil-settlements",
        params={"lease_uuid": lease_uuid},
    )
    assert listed.status_code == 200
    assert len(listed.json()) == 2

    fetched = client.get(f"/api/v2/buildings/{b_uuid}/oil-settlements/{mo_out['public_uuid']}")
    assert fetched.status_code == 200
    assert fetched.json()["public_uuid"] == mo_out["public_uuid"]

    # 5. Reserve Fund Summary & Manual CRUD + Coupled Entry Guard
    rf_summary = client.get(
        f"/api/v2/buildings/{b_uuid}/reserve-fund",
        params={"target_minimum_balance": "1000.00"},
    )
    assert rf_summary.status_code == 200, rf_summary.text
    assert rf_summary.json()["building_uuid"] == b_uuid
    assert len(rf_summary.json()["entries"]) >= 1

    coupled_uuid = mo_out["reserve_entries"][0]["public_uuid"]
    coupled_del = client.delete(
        f"/api/v2/buildings/{b_uuid}/reserve-fund/entries/{coupled_uuid}",
        headers=admin_hdr,
    )
    assert coupled_del.status_code == 409

    rf_create = client.post(
        f"/api/v2/buildings/{b_uuid}/reserve-fund/entries",
        json={
            "entry_date": "2025-03-05",
            "entry_type": "contribution",
            "amount": "250.00",
            "party_type": "building",
            "description": "Manual reserve top-up",
        },
        headers=admin_hdr,
    )
    assert rf_create.status_code == 201, rf_create.text
    rf_entry_uuid = rf_create.json()["public_uuid"]

    rf_list = client.get(
        f"/api/v2/buildings/{b_uuid}/reserve-fund/entries",
        params={"entry_type": "contribution"},
    )
    assert rf_list.status_code == 200
    assert any(e["public_uuid"] == rf_entry_uuid for e in rf_list.json())

    rf_patch = client.patch(
        f"/api/v2/buildings/{b_uuid}/reserve-fund/entries/{rf_entry_uuid}",
        json={"amount": "300.00", "notes": "Corrected"},
        headers=admin_hdr,
    )
    assert rf_patch.status_code == 200
    assert Decimal(rf_patch.json()["amount"]) == Decimal("300.00")

    rf_del = client.delete(
        f"/api/v2/buildings/{b_uuid}/reserve-fund/entries/{rf_entry_uuid}",
        headers=admin_hdr,
    )
    assert rf_del.status_code == 204

    # 6. RBAC & Zero Enumeration checks
    owner_hdr = _login(client, "owner@tasks.test")
    assert client.get(f"/api/v2/buildings/{b_uuid}/oil-settlements").status_code == 200
    assert client.get(f"/api/v2/buildings/{b_uuid}/reserve-fund").status_code == 200
    assert (
        client.post(
            f"/api/v2/buildings/{b_uuid}/reserve-fund/entries",
            json={"entry_date": "2025-03-05", "entry_type": "contribution", "amount": "10.00"},
            headers=owner_hdr,
        ).status_code
        == 404
    )

    _login(client, "tenant@tasks.test")
    assert client.get(f"/api/v2/buildings/{b_uuid}/oil-settlements").status_code == 404
    assert client.get(f"/api/v2/buildings/{b_uuid}/reserve-fund").status_code == 404
