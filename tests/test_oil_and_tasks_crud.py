"""API & RBAC tests for Oil Tank Balance Edit/Delete and Building Tasks CRUD."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db.models.building import Apartment, Building, Lease, UnitOwner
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
    return {"building_uuid": bld.public_uuid}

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
