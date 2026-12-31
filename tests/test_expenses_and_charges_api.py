"""Integration & 3-Silo security tests for Expenses & Common Charges FastAPI v2 routers."""

from __future__ import annotations

import io
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy.orm import Session

from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.iam import LocalBuiltInAuthProvider
from app.iam._auth_helpers import (
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
)
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository

_TEST_PASSWORD = "StrongTestPassword!123"


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _build_minimal_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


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
    pw_hash = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    ).hash_password(_TEST_PASSWORD)
    user = iam_repo.create_user(IamUserRecord(email=email, password_hash=pw_hash, is_active=True))
    assert user.id is not None
    db_role = "building_admin" if role == "org_admin" else role
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=user.id,
            role=db_role,
            scope_type=scope_type,
            scope_id=scope_id,
        )
    )
    provider = LocalBuiltInAuthProvider(iam_repo)
    issued = provider.create_session_for_user(
        user_uuid=user.public_uuid,
        organization_uuid=org_uuid,
        active_role=db_role,
    )
    db_session.commit()
    return user, issued.raw_token


def _seed_building_world(db_session: Session, *, org_id: int, org_uuid: str) -> dict[str, object]:
    """Seed a building with 2 apartments (1 rented, 1 closed), profile, owners, lease & actors."""
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    building = bld_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Ευδόξου 26",
            address="Ευδόξου 26",
            city="Αθήνα",
            country_code="GR",
            base_currency="EUR",
        )
    )
    assert building.id is not None

    apt_a = bld_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Α1",
            floor="1",
            sqm=Decimal("80.00"),
        )
    )
    apt_b = bld_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Α2",
            floor="2",
            sqm=Decimal("80.00"),
        )
    )
    assert apt_a.id is not None and apt_b.id is not None

    profile = bld_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Γενικά Χιλιοστά",
            code="general",
            allocation_method="per_mill",
            closed_unit_owner_pct=Decimal("30.0000"),
            is_default=True,
            shares=(
                AllocationProfileShareRecord(
                    apartment_id=apt_a.id,
                    share_value=Decimal("500.0000"),
                ),
                AllocationProfileShareRecord(
                    apartment_id=apt_b.id,
                    share_value=Decimal("500.0000"),
                ),
            ),
        )
    )

    _, admin_token = _create_user_with_session(
        db_session,
        org_id=org_id,
        org_uuid=org_uuid,
        email=f"admin-{org_id}@example.com",
        role="building_admin",
        scope_type="building",
        scope_id=building.id,
    )
    owner_a_user, owner_a_token = _create_user_with_session(
        db_session,
        org_id=org_id,
        org_uuid=org_uuid,
        email=f"owner-a-{org_id}@example.com",
        role="unit_owner",
        scope_type="unit",
        scope_id=apt_a.id,
    )
    owner_b_user, owner_b_token = _create_user_with_session(
        db_session,
        org_id=org_id,
        org_uuid=org_uuid,
        email=f"owner-b-{org_id}@example.com",
        role="unit_owner",
        scope_type="unit",
        scope_id=apt_b.id,
    )
    _, accountant_token = _create_user_with_session(
        db_session,
        org_id=org_id,
        org_uuid=org_uuid,
        email=f"accountant-{org_id}@example.com",
        role="accountant",
        scope_type="organization",
    )

    owner_a = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apt_a.id,
            user_id=owner_a_user.id,
            owner_name="Ιδιοκτήτης Α",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
        )
    )
    owner_b = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apt_b.id,
            user_id=owner_b_user.id,
            owner_name="Ιδιοκτήτης Β",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
        )
    )

    bld_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
        organization_id=org_id, building_id=apt_a.building_id, apartment_id=apt_a.id,
        valid_from=date(2026, 1, 1), occupant_display_name="Ένοικος Α",
    ))
    lease_a = bld_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apt_a.id,
            tenant_name="Ένοικος Α",
            start_date=date(2026, 1, 1),
            end_date=date(2027, 12, 31),
            monthly_rent=Decimal("600.00"),
            currency="EUR",
        )
    )
    assert lease_a.id is not None
    bld_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=lease_a.id,
            payer_name="Ένοικος Α",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("100.00"),
        )
    )
    _, tenant_token = _create_user_with_session(
        db_session,
        org_id=org_id,
        org_uuid=org_uuid,
        email=f"tenant-a-{org_id}@example.com",
        role="tenant",
        scope_type="lease",
        scope_id=lease_a.id,
    )
    db_session.commit()

    return {
        "building": building,
        "apt_a": apt_a,
        "apt_b": apt_b,
        "profile": profile,
        "owner_a": owner_a,
        "owner_b": owner_b,
        "lease_a": lease_a,
        "admin_token": admin_token,
        "owner_a_token": owner_a_token,
        "owner_b_token": owner_b_token,
        "accountant_token": accountant_token,
        "tenant_token": tenant_token,
    }


def test_unauthenticated_requests_return_401(client: TestClient) -> None:
    assert client.get("/api/v2/expenses?building_uuid=x").status_code == 401
    assert client.post("/api/v2/expenses", json={}).status_code == 401
    assert client.post("/api/v2/expenses/recurring", json={}).status_code == 401
    assert client.patch("/api/v2/expenses/some-uuid", json={}).status_code == 401
    assert client.delete("/api/v2/expenses/some-uuid").status_code == 401
    assert client.post("/api/v2/expenses/some-uuid/split", json={}).status_code == 401
    assert client.get("/api/v2/expenses/some-uuid/receipt").status_code == 401
    assert client.get("/api/v2/common-charges?building_uuid=x").status_code == 401
    assert client.post("/api/v2/common-charges/calculate", json={}).status_code == 401
    assert client.post("/api/v2/common-charges/some-uuid/issue").status_code == 401
    assert client.post("/api/v2/common-charges/recalculate-adjustment", json={}).status_code == 401
    assert client.post("/api/v2/common-charges/manual-adjustment", json={}).status_code == 401


def test_expense_collection_mode_and_target_persist_across_draft_edits(
    client: TestClient, db_session: Session, default_org,
) -> None:
    world = _seed_building_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    headers = _bearer(world["admin_token"])
    url = "/api/v2/expenses"
    building = world["building"].public_uuid
    profile = world["profile"].public_uuid
    apartment = world["apt_a"].public_uuid
    response = client.post(url, headers=headers, json={
        "building_uuid": building, "title": "Scheduled repair", "amount_base": "40.00",
        "billing_year": 2026, "billing_month": 3, "collection_mode": "common_charges",
        "allocation_profile_uuid": profile, "silo": "building", "status": "draft", "bill_date": None,
    })
    assert response.status_code == 201, response.text
    bill = response.json()
    assert bill["collection_mode"] == "common_charges" and bill["bill_date"] is None
    endpoint = f"{url}/{bill['public_uuid']}"
    for mode, apt, prof in (
        ("standalone", apartment, None), ("standalone", None, profile),
        ("common_charges", None, profile), ("standalone", apartment, None),
    ):
        changed = client.patch(endpoint, headers=headers, json={
            "collection_mode": mode, "apartment_uuid": apt, "allocation_profile_uuid": prof,
        })
        assert changed.status_code == 200, changed.text
        listing = client.get(url, headers=headers, params={"building_uuid": building, "year": 2026, "month": 3})
        row = next(item for item in listing.json()["items"] if item["public_uuid"] == bill["public_uuid"])
        assert row["is_future"] and row["status"] == "draft" and row["silo"] == "building"
        assert (row["collection_mode"], row["apartment_uuid"], row["allocation_profile_uuid"]) == (mode, apt, prof)
        assert bool(row["lease_uuid"]) == bool(apt)
    dated = client.patch(endpoint, headers=headers, json={"bill_date": "2026-03-15"})
    assert dated.status_code == 200, dated.text
    issued = client.post(f"{endpoint}/issue", headers=headers)
    assert issued.status_code == 200, issued.text
    assert issued.json()["apartment_uuid"] == apartment
    assert Decimal(issued.json()["allocations"][0]["amount_due"]) == Decimal("40.00")


def test_standalone_manual_amounts_survive_draft_and_recurring(
    client: TestClient, db_session: Session, default_org,
) -> None:
    world = _seed_building_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    headers = _bearer(world["admin_token"])
    url = "/api/v2/expenses"
    building = world["building"].public_uuid
    amounts = {world["apt_a"].public_uuid: "60.00", world["apt_b"].public_uuid: "90.00"}
    payload = {
        "building_uuid": building, "title": "Shared repair", "amount_base": "150.00",
        "billing_year": 2026, "billing_month": 12, "collection_mode": "standalone",
        "payer_responsibility": "owner", "status": "draft", "manual_amounts": amounts,
    }
    assert client.post(url, headers=headers, json={**payload, "amount_base": "149.99"}).status_code == 422
    assert client.post(url, headers=headers, json={**payload, "collection_mode": "common_charges"}).status_code == 422
    created = client.post(url, headers=headers, json=payload)
    assert created.status_code == 201, created.text
    original = created.json()["public_uuid"]
    recurring = client.post(f"{url}/recurring", headers=headers, json={
        "source_expense_uuid": original, "interval_months": 1, "end_year": 2027, "end_month": 1,
    })
    assert recurring.status_code == 201, recurring.text
    copy, = recurring.json()
    assert copy["status"] == "draft" and not copy["allocations"]
    for uuid, day in [(original, "2026-12-10"), (copy["public_uuid"], "2027-01-10")]:
        dated = client.patch(f"{url}/{uuid}", headers=headers, json={"bill_date": day})
        assert dated.status_code == 200, dated.text
        issued = client.post(f"{url}/{uuid}/issue", headers=headers)
        assert issued.status_code == 200, issued.text
        bill = issued.json()
        assert bill["apartment_uuid"] is None and bill["allocation_profile_uuid"] is None
        listing = client.get(url, headers=headers, params={
            "building_uuid": building, "year": int(day[:4]), "month": int(day[5:7]),
        })
        assert listing.status_code == 200, listing.text
        visible = next(item for item in listing.json()["items"] if item["public_uuid"] == uuid)
        assert {line["apartment_uuid"]: Decimal(line["amount_due"]) for line in visible["allocations"]} == {
            uuid: Decimal(amount) for uuid, amount in amounts.items()
        }


def test_advance_can_link_and_settle_manual_expense(
    client: TestClient, db_session: Session, default_org,
) -> None:
    world = _seed_building_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    headers = _bearer(world["admin_token"])
    url = "/api/v2/expenses"
    building = world["building"].public_uuid
    a, b = world["apt_a"].public_uuid, world["apt_b"].public_uuid
    payload = {
        "building_uuid": building, "title": "Shared repair", "amount_base": "150.00",
        "billing_year": 2026, "billing_month": 6, "collection_mode": "standalone",
        "payer_responsibility": "owner", "status": "draft", "manual_amounts": {a: "60", b: "90"},
    }
    bill = client.post(url, headers=headers, json=payload)
    assert bill.status_code == 201, bill.text
    bill_uuid = bill.json()["public_uuid"]
    advance = client.post(f"{url}/advances", headers=headers, json={
        "building_uuid": building, "title": "Advance", "total_requested": "200",
        "expense_bill_uuid": bill_uuid,
    })
    assert advance.status_code == 201, advance.text
    path = f"{url}/advances/{advance.json()['public_uuid']}"
    edited = client.patch(path, headers=headers, json={"expense_bill_uuid": bill_uuid, "title": "Repair advance"})
    assert edited.status_code == 200 and edited.json()["expense_bill_uuid"] == bill_uuid, edited.text
    issued = client.post(f"{path}/issue", headers=headers, json={"issue_date": "2026-06-05"})
    assert issued.status_code == 200, issued.text
    assert {row["apartment_uuid"]: Decimal(row["requested_amount"]) for row in issued.json()["commitments"]} == {
        a: Decimal("80.00"), b: Decimal("120.00"),
    }
    settled = client.post(f"{path}/settle", headers=headers, json={
        "expense_bill_uuid": bill_uuid, "actual_total_amount": "125.00", "settlement_date": "2026-06-10",
    })
    assert settled.status_code == 200, settled.text
    assert settled.json()["advance"]["settled_expense_bill_uuid"] == bill_uuid
    items = client.get(url, headers=headers, params={
        "building_uuid": building, "year": 2026, "month": 6,
    }).json()["items"]
    item, = (item for item in items if item["public_uuid"] == bill_uuid)
    assert {key: Decimal(amount) for key, amount in item["manual_amounts"].items()} == {
        a: Decimal("50.00"), b: Decimal("75.00"),
    }
    assert {row["apartment_uuid"]: Decimal(row["amount_due"]) for row in item["allocations"]} == {
        a: Decimal("50.00"), b: Decimal("75.00"),
    }


def test_expenses_crud_recurring_split_and_receipt_flow(
    client: TestClient,
    db_session: Session,
    default_org,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KOINOHRISTA_DATA_DIR", str(tmp_path))
    world = _seed_building_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    building = world["building"]
    profile = world["profile"]
    admin_headers = _bearer(world["admin_token"])

    # 1. Create a common-charge expense bill
    create_resp = client.post(
        "/api/v2/expenses",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "allocation_profile_uuid": profile.public_uuid,
            "title": "Καθαριότητα Κλιμακοστασίου",
            "category": "cleaning",
            "billing_year": 2026,
            "billing_month": 11,
            "amount_base": "100.00",
            "currency": "EUR",
            "payer_responsibility": "tenant",
            "bill_type": "common_charge",
            "include_in_monthly_sheet": True,
            "bill_date": "2026-11-05",
            "due_date": "2026-11-25",
            "notes": "Μηνιαία υπηρεσία",
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    expense_uuid = created["public_uuid"]
    assert created["building_uuid"] == building.public_uuid
    assert created["allocation_profile_uuid"] == profile.public_uuid
    assert Decimal(created["amount_base"]) == Decimal("100.00")
    assert created["has_receipt"] is False
    assert "id" not in created and "building_id" not in created

    # 2. List via GET /api/v2/expenses (ExpensesPresenter)
    list_resp = client.get(
        f"/api/v2/expenses?building_uuid={building.public_uuid}&year=2026&month=11",
        headers=admin_headers,
    )
    assert list_resp.status_code == 200
    vm = list_resp.json()
    assert vm["can_write"] is True
    assert vm["can_write_building"] is True
    assert len(vm["items"]) == 1
    assert vm["items"][0]["public_uuid"] == expense_uuid

    # 3. Update expense (PATCH)
    patch_resp = client.patch(
        f"/api/v2/expenses/{expense_uuid}",
        headers=admin_headers,
        json={"amount_base": "120.00", "provider_paid_date": "2026-11-10"},
    )
    assert patch_resp.status_code == 200
    assert Decimal(patch_resp.json()["amount_base"]) == Decimal("120.00")
    assert patch_resp.json()["provider_paid_date"] == "2026-11-10"

    # 4. Upload receipt (reject non-PDF/JPEG/PNG with 415, accept valid PDF)
    bad_upload = client.post(
        f"/api/v2/expenses/{expense_uuid}/receipt",
        headers=admin_headers,
        files={"file": ("evil.pdf", b"not-a-real-pdf-script", "application/pdf")},
    )
    assert bad_upload.status_code == 415

    pdf_bytes = _build_minimal_pdf()
    ok_upload = client.post(
        f"/api/v2/expenses/{expense_uuid}/receipt",
        headers=admin_headers,
        files={"file": ("receipt.pdf", pdf_bytes, "application/pdf")},
    )
    assert ok_upload.status_code == 200
    assert ok_upload.json()["has_receipt"] is True

    dl_resp = client.get(f"/api/v2/expenses/{expense_uuid}/receipt", headers=admin_headers)
    assert dl_resp.status_code == 200
    assert dl_resp.headers["content-type"] == "application/pdf"
    assert dl_resp.headers["x-content-type-options"] == "nosniff"
    assert dl_resp.content.startswith(b"%PDF-")

    # 5. Batch-generate recurring bills (2026-12 current month + 2027-01 future with bill_date=None)
    rec_resp = client.post(
        "/api/v2/expenses/recurring",
        headers=admin_headers,
        json={
            "source_expense_uuid": expense_uuid,
            "interval_months": 1,
            "end_year": 2027,
            "end_month": 1,
        },
    )
    assert rec_resp.status_code == 201
    recurring = rec_resp.json()
    assert len(recurring) == 2
    by_period = {(r["billing_year"], r["billing_month"]): r for r in recurring}
    assert set(by_period) == {(2026, 12), (2027, 1)}
    assert by_period[(2027, 1)]["bill_date"] is None

    # 6. 1-to-N Split: mismatch sum -> 422, exact sum -> 200
    bad_split = client.post(
        f"/api/v2/expenses/{expense_uuid}/split",
        headers=admin_headers,
        json={
            "lines": [
                {"title": "Μέρος Α", "amount_base": "50.00"},
                {"title": "Μέρος Β", "amount_base": "50.00"},
            ]
        },
    )
    assert bad_split.status_code == 422

    ok_split = client.post(
        f"/api/v2/expenses/{expense_uuid}/split",
        headers=admin_headers,
        json={
            "lines": [
                {"title": "Καθαριότητα Α", "amount_base": "70.00", "allocation_profile_uuid": profile.public_uuid},
                {"title": "Καθαριότητα Β", "amount_base": "50.00", "allocation_profile_uuid": profile.public_uuid},
            ]
        },
    )
    assert ok_split.status_code == 200
    split_data = ok_split.json()
    assert split_data["source_expense_uuid"] == expense_uuid
    assert len(split_data["created_expenses"]) == 2

    # 7. Delete one of the created split expenses -> 204
    child_uuid = split_data["created_expenses"][0]["public_uuid"]
    del_resp = client.delete(f"/api/v2/expenses/{child_uuid}", headers=admin_headers)
    assert del_resp.status_code == 204
    # Deleting again returns 404
    assert client.delete(f"/api/v2/expenses/{child_uuid}", headers=admin_headers).status_code == 404


def test_expenses_3_silo_and_zero_enumeration(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("KOINOHRISTA_DATA_DIR", str(tmp_path))
    world = _seed_building_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    building = world["building"]
    apt_a = world["apt_a"]
    apt_b = world["apt_b"]

    admin_headers = _bearer(world["admin_token"])
    owner_a_headers = _bearer(world["owner_a_token"])
    owner_b_headers = _bearer(world["owner_b_token"])
    accountant_headers = _bearer(world["accountant_token"])
    tenant_headers = _bearer(world["tenant_token"])

    _, other_org_token = _create_user_with_session(
        db_session,
        org_id=second_org.id,
        org_uuid=second_org.public_uuid,
        email="org2-admin@example.com",
        role="org_admin",
    )
    other_org_headers = _bearer(other_org_token)

    # Admin creates a common_charge (BUILDING_SILO)
    cc_resp = client.post(
        "/api/v2/expenses",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "title": "ΔΕΗ Κοινοχρήστων",
            "category": "electricity",
            "billing_year": 2026,
            "billing_month": 11,
            "bill_date": "2026-11-05",
            "amount_base": "80.00",
            "bill_type": "common_charge",
            "include_in_monthly_sheet": True,
        },
    )
    assert cc_resp.status_code == 201
    cc_uuid = cc_resp.json()["public_uuid"]

    # Owner A creates a specific_bill on their own apartment (OWNERSHIP_SILO)
    sb_resp = client.post(
        "/api/v2/expenses",
        headers=owner_a_headers,
        json={
            "building_uuid": building.public_uuid,
            "apartment_uuid": apt_a.public_uuid,
            "title": "ΕΥΔΑΠ Α1",
            "category": "water",
            "billing_year": 2026,
            "billing_month": 11,
            "bill_date": "2026-11-06",
            "amount_base": "45.00",
            "bill_type": "specific_bill",
            "include_in_monthly_sheet": False,
        },
    )
    assert sb_resp.status_code == 201
    sb_uuid = sb_resp.json()["public_uuid"]

    # Owner A cannot create common_charge (BUILDING_SILO write denied -> 404)
    assert (
        client.post(
            "/api/v2/expenses",
            headers=owner_a_headers,
            json={
                "building_uuid": building.public_uuid,
                "title": "Μη εξουσιοδοτημένο",
                "billing_year": 2026,
                "billing_month": 11,
                "amount_base": "20.00",
                "bill_type": "common_charge",
                "include_in_monthly_sheet": True,
            },
        ).status_code
        == 404
    )

    # Owner A cannot create specific_bill on Owner B's apartment -> 404
    assert (
        client.post(
            "/api/v2/expenses",
            headers=owner_a_headers,
            json={
                "building_uuid": building.public_uuid,
                "apartment_uuid": apt_b.public_uuid,
                "title": "Ξένο διαμέρισμα",
                "billing_year": 2026,
                "billing_month": 11,
                "amount_base": "30.00",
                "bill_type": "specific_bill",
                "include_in_monthly_sheet": False,
            },
        ).status_code
        == 404
    )

    # Owner B cannot see or mutate Owner A's specific_bill -> 404 Zero Enumeration
    owner_b_list = client.get(
        f"/api/v2/expenses?building_uuid={building.public_uuid}&year=2026&month=11",
        headers=owner_b_headers,
    )
    assert owner_b_list.status_code == 200
    owner_b_uuids = {item["public_uuid"] for item in owner_b_list.json()["items"]}
    assert cc_uuid in owner_b_uuids
    assert sb_uuid not in owner_b_uuids
    assert client.patch(f"/api/v2/expenses/{sb_uuid}", headers=owner_b_headers, json={"title": "Hacked"}).status_code == 404
    assert client.delete(f"/api/v2/expenses/{sb_uuid}", headers=owner_b_headers).status_code == 404

    # Building admin cannot mutate Owner A's specific_bill (OWNERSHIP_SILO isolation -> 404)
    assert client.delete(f"/api/v2/expenses/{sb_uuid}", headers=admin_headers).status_code == 404

    # Accountant is Read-Only
    acc_list = client.get(
        f"/api/v2/expenses?building_uuid={building.public_uuid}&year=2026&month=11",
        headers=accountant_headers,
    )
    assert acc_list.status_code == 200
    assert acc_list.json()["can_write"] is False
    assert client.patch(f"/api/v2/expenses/{cc_uuid}", headers=accountant_headers, json={"title": "No"}).status_code == 404

    # Tenant & cross-org users receive 404
    assert client.get(f"/api/v2/expenses?building_uuid={building.public_uuid}", headers=tenant_headers).status_code == 404
    assert client.get(f"/api/v2/expenses?building_uuid={building.public_uuid}", headers=other_org_headers).status_code == 404
    assert client.delete(f"/api/v2/expenses/{cc_uuid}", headers=other_org_headers).status_code == 404


def test_common_charges_calculate_issue_recalculate_and_manual_adjustment(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
) -> None:
    world = _seed_building_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    building = world["building"]
    apt_a = world["apt_a"]
    apt_b = world["apt_b"]
    profile = world["profile"]

    admin_headers = _bearer(world["admin_token"])
    owner_a_headers = _bearer(world["owner_a_token"])
    accountant_headers = _bearer(world["accountant_token"])
    tenant_headers = _bearer(world["tenant_token"])

    _, other_org_token = _create_user_with_session(
        db_session,
        org_id=second_org.id,
        org_uuid=second_org.public_uuid,
        email="org2-charges@example.com",
        role="org_admin",
    )
    other_org_headers = _bearer(other_org_token)

    # Seed a common charge bill for 2026-10 (100.00 EUR, 500/500 mills, Α1 rented=Α, Α2 closed=Κ 30%/70%)
    bill_resp = client.post(
        "/api/v2/expenses",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "allocation_profile_uuid": profile.public_uuid,
            "title": "ΔΕΗ Οκτωβρίου",
            "category": "electricity",
            "billing_year": 2026,
            "billing_month": 10,
            "bill_date": "2026-10-05",
            "amount_base": "100.00",
            "payer_responsibility": "tenant",
            "bill_type": "common_charge",
            "include_in_monthly_sheet": True,
        },
    )
    assert bill_resp.status_code == 201

    # 1. GET live preview before calculation
    get_resp = client.get(
        f"/api/v2/common-charges?building_uuid={building.public_uuid}&year=2026&month=10",
        headers=admin_headers,
    )
    assert get_resp.status_code == 200
    vm = get_resp.json()
    assert vm["can_write"] is True
    assert vm["statement_status"] == "draft"
    assert Decimal(vm["total_amount"]) == Decimal("100.00")

    # 2. Calculate draft statement
    calc_resp = client.post(
        "/api/v2/common-charges/calculate",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "year": 2026,
            "month": 10,
            "due_date": "2026-10-31",
            "notes": "Εκκαθάριση Οκτωβρίου",
        },
    )
    assert calc_resp.status_code == 200
    stmt = calc_resp.json()
    stmt_uuid = stmt["public_uuid"]
    assert stmt["status"] == "draft"
    assert Decimal(stmt["total_amount"]) == Decimal("100.00")
    assert len(stmt["assessments"]) == 2
    assert "id" not in stmt

    # 3. Issue statement -> draft -> issued
    issue_resp = client.post(
        f"/api/v2/common-charges/{stmt_uuid}/issue",
        headers=admin_headers,
        json={"notes": "Εκδόθηκε"},
    )
    assert issue_resp.status_code == 200
    assert issue_resp.json()["status"] == "issued"
    assert issue_resp.json()["issued_at"] is not None

    # Re-calculating an already issued statement returns HTTP 409 Conflict
    recalc_conflict = client.post(
        "/api/v2/common-charges/calculate",
        headers=admin_headers,
        json={"building_uuid": building.public_uuid, "year": 2026, "month": 10},
    )
    assert recalc_conflict.status_code == 409

    # 4. Add a late expense to issued month 2026-10 -> adjustment_preview appears & recalculate-adjustment transfers to 2026-11
    late_bill = client.post(
        "/api/v2/expenses",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "allocation_profile_uuid": profile.public_uuid,
            "title": "Εκπρόθεσμη ΕΥΔΑΠ Οκτωβρίου",
            "category": "water",
            "billing_year": 2026,
            "billing_month": 10,
            "bill_date": "2026-10-20",
            "amount_base": "40.00",
            "payer_responsibility": "tenant",
            "bill_type": "common_charge",
            "include_in_monthly_sheet": True,
        },
    )
    assert late_bill.status_code == 201

    preview_vm = client.get(
        f"/api/v2/common-charges?building_uuid={building.public_uuid}&year=2026&month=10",
        headers=admin_headers,
    ).json()
    assert preview_vm["has_adjustment_deltas"] is True
    assert len(preview_vm["adjustment_preview"]) >= 1

    adj_resp = client.post(
        "/api/v2/common-charges/recalculate-adjustment",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "source_year": 2026,
            "source_month": 10,
            "target_year": 2026,
            "target_month": 11,
        },
    )
    assert adj_resp.status_code == 200
    adj = adj_resp.json()
    assert adj["transferred_count"] >= 1
    assert any(ln["transfer_kind"] == "debit_expense" for ln in adj["lines"])

    # Original issued 2026-10 assessments remain untouched (still total 100.00)
    oct_after = client.get(
        f"/api/v2/common-charges?building_uuid={building.public_uuid}&year=2026&month=10",
        headers=admin_headers,
    ).json()
    assert Decimal(oct_after["total_amount"]) == Decimal("100.00")

    # 5. Manual adjustment on open target month 2026-11 (debit & credit)
    man_debit = client.post(
        "/api/v2/common-charges/manual-adjustment",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "apartment_uuid": apt_a.public_uuid,
            "year": 2026,
            "month": 11,
            "payer_responsibility": "tenant",
            "amount": "15.50",
            "reason": "Χρέωση κλειδιού",
        },
    )
    assert man_debit.status_code == 201
    assert man_debit.json()["transfer_kind"] == "debit_expense"

    man_credit = client.post(
        "/api/v2/common-charges/manual-adjustment",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "apartment_uuid": apt_b.public_uuid,
            "year": 2026,
            "month": 11,
            "payer_responsibility": "owner",
            "amount": "-10.00",
            "reason": "Πίστωση επισκευής",
        },
    )
    assert man_credit.status_code == 201
    assert man_credit.json()["transfer_kind"] == "credit_payment"

    # Manual adjustment against issued month 2026-10 returns 409 Conflict
    man_conflict = client.post(
        "/api/v2/common-charges/manual-adjustment",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "apartment_uuid": apt_a.public_uuid,
            "year": 2026,
            "month": 10,
            "payer_responsibility": "tenant",
            "amount": "5.00",
            "reason": "Κλειστός μήνας",
        },
    )
    assert man_conflict.status_code == 409

    # 6. 3-Silo RBAC: Unit Owner & Accountant are strictly Read-Only, Tenant & other org -> 404
    for ro_headers in (owner_a_headers, accountant_headers):
        ro_get = client.get(
            f"/api/v2/common-charges?building_uuid={building.public_uuid}&year=2026&month=10",
            headers=ro_headers,
        )
        assert ro_get.status_code == 200
        assert ro_get.json()["can_write"] is False
        assert (
            client.post(
                "/api/v2/common-charges/calculate",
                headers=ro_headers,
                json={"building_uuid": building.public_uuid, "year": 2026, "month": 11},
            ).status_code
            == 404
        )
        assert client.post(f"/api/v2/common-charges/{stmt_uuid}/issue", headers=ro_headers).status_code == 404
        assert (
            client.post(
                "/api/v2/common-charges/recalculate-adjustment",
                headers=ro_headers,
                json={
                    "building_uuid": building.public_uuid,
                    "source_year": 2026,
                    "source_month": 10,
                    "target_year": 2026,
                    "target_month": 11,
                },
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/api/v2/common-charges/manual-adjustment",
                headers=ro_headers,
                json={
                    "building_uuid": building.public_uuid,
                    "apartment_uuid": apt_a.public_uuid,
                    "year": 2026,
                    "month": 11,
                    "payer_responsibility": "tenant",
                    "amount": "5.00",
                    "reason": "Read only check",
                },
            ).status_code
            == 404
        )

    assert client.get(f"/api/v2/common-charges?building_uuid={building.public_uuid}", headers=tenant_headers).status_code == 404
    assert client.get(f"/api/v2/common-charges?building_uuid={building.public_uuid}", headers=other_org_headers).status_code == 404


def test_expense_allocations_and_lease_uuid_api(client: TestClient, db_session: Session, default_org) -> None:
    """Verify GET/POST/PATCH /expenses expose lease_uuid, origin/direction/override & per-payer allocations."""
    org = default_org
    assert org.id is not None
    world = _seed_building_world(db_session, org_id=org.id, org_uuid=org.public_uuid)
    building = world["building"]
    apt_a = world["apt_a"]
    lease_a = world["lease_a"]
    assert isinstance(building, BuildingRecord)
    assert isinstance(apt_a, ApartmentRecord)
    assert isinstance(lease_a, LeaseRecord) and lease_a.id is not None

    # Replace single payer with 2 roommates (60% / 40%)
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    for lp in bld_repo.list_lease_payers(lease_a.id, organization_id=org.id):
        if lp.id is not None:
            bld_repo.delete_lease_payer(lp.public_uuid, organization_id=org.id)
    payer_1 = bld_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org.id,
            lease_id=lease_a.id,
            payer_name="Συγκάτοικος 1",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("60.00"),
        )
    )
    payer_2 = bld_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org.id,
            lease_id=lease_a.id,
            payer_name="Συγκάτοικος 2",
            payer_role="co_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("40.00"),
        )
    )
    db_session.commit()

    owner_headers = _bearer(str(world["owner_a_token"]))

    # POST /expenses with explicit lease_uuid
    create_resp = client.post(
        "/api/v2/expenses",
        headers=owner_headers,
        json={
            "building_uuid": building.public_uuid,
            "apartment_uuid": apt_a.public_uuid,
            "lease_uuid": lease_a.public_uuid,
            "title": "Λογαριασμός Ρεύματος",
            "category": "electricity",
            "billing_year": 2026,
            "billing_month": 5,
            "bill_date": "2026-05-10",
            "amount_base": "100.00",
            "payer_responsibility": "tenant",
            "bill_type": "specific_bill",
            "include_in_monthly_sheet": False,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    created = create_resp.json()
    assert created["lease_uuid"] == lease_a.public_uuid
    assert created["entry_direction"] == "charge"
    assert created["origin_type"] == "manual"
    assert created["manual_override"] is False
    assert created["desync_warning"] is None
    assert len(created["allocations"]) == 2
    by_payer = {a["lease_payer_uuid"]: a for a in created["allocations"]}
    assert set(by_payer.keys()) == {payer_1.public_uuid, payer_2.public_uuid}
    assert by_payer[payer_1.public_uuid]["payer_name"] == "Συγκάτοικος 1"
    assert Decimal(by_payer[payer_1.public_uuid]["share_pct"]) == Decimal("60.00")
    assert Decimal(by_payer[payer_1.public_uuid]["amount_due"]) == Decimal("60.00")
    assert Decimal(by_payer[payer_1.public_uuid]["paid_amount"]) == Decimal("0.00")
    assert Decimal(by_payer[payer_1.public_uuid]["balance_due"]) == Decimal("60.00")
    assert Decimal(by_payer[payer_2.public_uuid]["amount_due"]) == Decimal("40.00")

    # GET /expenses/{uuid}
    get_resp = client.get(f"/api/v2/expenses/{created['public_uuid']}", headers=owner_headers)
    assert get_resp.status_code == 200
    assert get_resp.json()["lease_uuid"] == lease_a.public_uuid
    assert len(get_resp.json()["allocations"]) == 2

    # PATCH /expenses/{uuid} updates amount and recalculates allocations
    patch_resp = client.patch(
        f"/api/v2/expenses/{created['public_uuid']}",
        headers=owner_headers,
        json={"amount_base": "200.00"},
    )
    assert patch_resp.status_code == 200
    patched = patch_resp.json()
    by_payer_2 = {a["lease_payer_uuid"]: a for a in patched["allocations"]}
    assert Decimal(by_payer_2[payer_1.public_uuid]["amount_due"]) == Decimal("120.00")
    assert Decimal(by_payer_2[payer_2.public_uuid]["balance_due"]) == Decimal("80.00")

    # Tenant cannot read /expenses/{uuid} (Zero Enumeration 404)
    tenant_headers = _bearer(str(world["tenant_token"]))
    assert client.get(f"/api/v2/expenses/{created['public_uuid']}", headers=tenant_headers).status_code == 404


def test_oil_purchase_allocation_profile_selection_api(client: TestClient, db_session: Session, default_org) -> None:
    """Verify POST/PATCH oil-purchases accept allocation_profile_uuid and update allocations."""
    org = default_org
    assert org.id is not None
    world = _seed_building_world(db_session, org_id=org.id, org_uuid=org.public_uuid)
    building = world["building"]
    apt_a = world["apt_a"]
    apt_b = world["apt_b"]
    assert isinstance(building, BuildingRecord) and building.id is not None
    assert isinstance(apt_a, ApartmentRecord) and apt_a.id is not None
    assert isinstance(apt_b, ApartmentRecord) and apt_b.id is not None

    bld_repo = SQLAlchemyBuildingRepository(db_session)
    heating_profile = bld_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org.id,
            building_id=building.id,
            name="Θέρμανση Ειδική",
            code="heating",
            allocation_method="per_mill",
            closed_unit_owner_pct=Decimal("30.0000"),
            is_default=False,
            shares=(
                AllocationProfileShareRecord(apartment_id=apt_a.id, share_value=Decimal("700.0000")),
                AllocationProfileShareRecord(apartment_id=apt_b.id, share_value=Decimal("300.0000")),
            ),
        )
    )
    db_session.commit()

    admin_headers = _bearer(str(world["admin_token"]))
    enable_oil = client.patch(
        f"/api/v2/buildings/{building.public_uuid}",
        headers=admin_headers,
        json={
            "has_oil_tank": True,
            "oil_tank_capacity_liters": "2000.00",
            "oil_tank_height_cm": "100.00",
        },
    )
    assert enable_oil.status_code == 200, enable_oil.text
    create_resp = client.post(
        f"/api/v2/buildings/{building.public_uuid}/oil-purchases",
        headers=admin_headers,
        json={
            "purchase_date": "2026-05-15",
            "liters": "100.00",
            "price_per_liter": "1.50",
            "allocation_profile_uuid": heating_profile.public_uuid,
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    purchase_uuid = create_resp.json()["public_uuid"]

    allocs = bld_repo.list_oil_purchase_allocations(
        bld_repo.get_oil_purchase_by_uuid(purchase_uuid, organization_id=org.id).id,  # type: ignore[union-attr]
        organization_id=org.id,
    )
    by_apt = {a.apartment_id: a for a in allocs}
    assert by_apt[apt_a.id].allocation_profile_id == heating_profile.id
    assert by_apt[apt_a.id].share_pct == Decimal("91.0000")
    assert by_apt[apt_b.id].share_pct == Decimal("9.0000")

    # Switch to default profile (50/50) via PATCH
    default_profile = world["profile"]
    assert isinstance(default_profile, AllocationProfileRecord)
    patch_resp = client.patch(
        f"/api/v2/buildings/{building.public_uuid}/oil-purchases/{purchase_uuid}",
        headers=admin_headers,
        json={"allocation_profile_uuid": default_profile.public_uuid},
    )
    assert patch_resp.status_code == 200, patch_resp.text
    allocs_after = bld_repo.list_oil_purchase_allocations(
        bld_repo.get_oil_purchase_by_uuid(purchase_uuid, organization_id=org.id).id,  # type: ignore[union-attr]
        organization_id=org.id,
    )
    by_apt_after = {a.apartment_id: a for a in allocs_after}
    assert by_apt_after[apt_a.id].allocation_profile_id == default_profile.id
    assert by_apt_after[apt_a.id].share_pct == Decimal("85.0000")
    assert by_apt_after[apt_b.id].share_pct == Decimal("15.0000")


def test_finance_schemas_validate_exclusive_fields_and_bounds() -> None:
    """§9 finance schemas enforce extra='forbid', positive amounts and mutually exclusive targets."""
    from pydantic import ValidationError

    from app.schemas.finance import (
        AdvanceCollectionCreate,
        AdvanceRequestCreate,
        AdvanceSettlementPreviewRequest,
        AdvanceSettlementRequest,
        CreditApplyRequest,
        CreditRefundRequest,
        ExpenseCorrectionRequest,
        InterSiloSettlementCreate,
        LedgerReversalCreate,
        MeterReadingInput,
        ProviderPaymentCreate,
    )

    # Meter rollover requires rollover_max
    with pytest.raises(ValidationError):
        MeterReadingInput(
            apartment_uuid="apt-1",
            submeter_uuid="sm-1",
            current_reading=Decimal("5"),
            reading_date=date(2026, 6, 1),
            is_rollover=True,
        )

    # ExpenseCorrectionRequest requires adjusted_amount_base or replacement_readings
    with pytest.raises(ValidationError):
        ExpenseCorrectionRequest(reason="fix")

    # ProviderPaymentCreate enforces gt=0 and exclusive unit_owner/lease_payer
    with pytest.raises(ValidationError):
        ProviderPaymentCreate(amount_base=Decimal("0"), payment_date=date(2026, 6, 1))
    with pytest.raises(ValidationError):
        ProviderPaymentCreate(
            amount_base=Decimal("70"),
            payment_date=date(2026, 6, 1),
            unit_owner_uuid="own-1",
            lease_payer_uuid="lp-1",
        )

    # AdvanceRequestCreate requires exactly one of allocation_profile_uuid or apartment_uuids
    with pytest.raises(ValidationError):
        AdvanceRequestCreate(
            building_uuid="bld-1",
            title="Oil",
            billing_year=2026,
            billing_month=6,
            amount_base=Decimal("1000"),
        )
    with pytest.raises(ValidationError):
        AdvanceRequestCreate(
            building_uuid="bld-1",
            allocation_profile_uuid="prof-1",
            apartment_uuids=["apt-1"],
            title="Oil",
            billing_year=2026,
            billing_month=6,
            amount_base=Decimal("1000"),
        )

    # AdvanceCollectionCreate requires exactly one payer
    with pytest.raises(ValidationError):
        AdvanceCollectionCreate(
            apartment_uuid="apt-1",
            amount_base=Decimal("100"),
            payment_date=date(2026, 6, 1),
        )

    # AdvanceSettlementPreviewRequest / Request require exactly one source
    with pytest.raises(ValidationError):
        AdvanceSettlementPreviewRequest()
    with pytest.raises(ValidationError):
        AdvanceSettlementRequest(
            expense_bill_uuid="bill-1",
            oil_purchase_uuid="oil-1",
            settlement_date=date(2026, 6, 2),
        )

    # Valid credit, inter-silo, refund, reversal & extra='forbid' check
    CreditApplyRequest(
        credit_source_uuid="cs-1",
        target_type="common_charge_assessment",
        target_uuid="cca-1",
        amount_base=Decimal("12.00"),
        entry_date=date(2026, 6, 2),
    )
    CreditRefundRequest(
        credit_source_uuid="cs-1",
        amount_base=Decimal("18.00"),
        refund_date=date(2026, 6, 2),
    )
    InterSiloSettlementCreate(
        credit_source_uuid="cs-1",
        target_type="rent_charge_payer",
        target_uuid="rcp-1",
        amount_base=Decimal("15.00"),
        settlement_date=date(2026, 6, 2),
    )
    rev = LedgerReversalCreate(
        entity_type="provider_payment",
        entity_uuid="pp-1",
        reason="wrong amount",
        reversal_date=date(2026, 6, 3),
    )
    assert rev.entity_type == "provider_payment"
    with pytest.raises(ValidationError):
        LedgerReversalCreate(
            entity_type="provider_payment",
            entity_uuid="pp-1",
            reason="wrong amount",
            reversal_date=date(2026, 6, 3),
            extra_field="boom",  # type: ignore[call-arg]
        )


def test_expense_provider_payments_issue_and_correction_endpoints(
    client: TestClient,
    db_session: Session,
    default_org,
) -> None:
    """Step 36: partial provider payments (70+30), reversal, idempotency, issue/correct & 404 isolation."""
    # Unauthenticated guards
    assert client.post("/api/v2/expenses/x/issue").status_code == 401
    assert client.post("/api/v2/expenses/x/correct", json={}).status_code == 401
    assert client.get("/api/v2/expenses/x/provider-payments").status_code == 401
    assert client.post("/api/v2/expenses/x/provider-payments", json={}).status_code == 401
    assert client.post("/api/v2/expenses/x/provider-payments/y/reverse", json={}).status_code == 401

    world = _seed_building_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    building = world["building"]
    profile = world["profile"]
    admin_headers = _bearer(world["admin_token"])
    owner_b_headers = _bearer(world["owner_b_token"])

    create_resp = client.post(
        "/api/v2/expenses",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "allocation_profile_uuid": profile.public_uuid,
            "title": "Συντήρηση Ανελκυστήρα",
            "category": "elevator",
            "billing_year": 2026,
            "billing_month": 12,
            "amount_base": "100.00",
            "currency": "EUR",
            "payer_responsibility": "tenant",
            "bill_type": "common_charge",
            "include_in_monthly_sheet": True,
            "bill_date": "2026-12-01",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    expense_uuid = create_resp.json()["public_uuid"]

    # Already issued -> 409
    assert client.post(f"/api/v2/expenses/{expense_uuid}/issue", headers=admin_headers).status_code == 409

    # Non-metered bill cannot use metered correction -> 422
    bad_corr = client.post(
        f"/api/v2/expenses/{expense_uuid}/correct",
        headers=admin_headers,
        json={
            "reason": "test correction",
            "reading_bill_type": "settlement",
            "reading_date": "2026-12-05",
            "amount_base": "110.00",
            "readings_by_apartment_uuid": {world["apt_a"].public_uuid: "10.00"},
        },
    )
    assert bad_corr.status_code == 422, bad_corr.text

    # Initial summary: 0 paid / 100 outstanding
    s0 = client.get(f"/api/v2/expenses/{expense_uuid}/provider-payments", headers=admin_headers)
    assert s0.status_code == 200, s0.text
    assert Decimal(s0.json()["bill_amount"]) == Decimal("100.00")
    assert Decimal(s0.json()["paid_amount"]) == Decimal("0.00")
    assert Decimal(s0.json()["outstanding_amount"]) == Decimal("100.00")
    assert s0.json()["status"] == "unpaid"

    # Partial payment 1: 70.00 (with idempotency key)
    p1 = client.post(
        f"/api/v2/expenses/{expense_uuid}/provider-payments",
        headers={**admin_headers, "Idempotency-Key": "pp-70-key"},
        json={
            "payment_date": "2026-12-02",
            "amount": "70.00",
            "funding_source": "building_bank",
            "payment_method": "bank_transfer",
        },
    )
    assert p1.status_code == 201, p1.text
    p1_uuid = p1.json()["public_uuid"]

    # Idempotent replay returns same UUID
    p1_replay = client.post(
        f"/api/v2/expenses/{expense_uuid}/provider-payments",
        headers={**admin_headers, "Idempotency-Key": "pp-70-key"},
        json={
            "payment_date": "2026-12-02",
            "amount": "70.00",
            "funding_source": "building_bank",
            "payment_method": "bank_transfer",
        },
    )
    assert p1_replay.status_code == 201, p1_replay.text
    assert p1_replay.json()["public_uuid"] == p1_uuid

    # Partial payment 2: 30.00 (manager_personal) -> fully paid
    p2 = client.post(
        f"/api/v2/expenses/{expense_uuid}/provider-payments",
        headers=admin_headers,
        json={
            "payment_date": "2026-12-03",
            "amount": "30.00",
            "funding_source": "manager_personal",
            "payment_method": "cash",
        },
    )
    assert p2.status_code == 201, p2.text
    p2_uuid = p2.json()["public_uuid"]

    s1 = client.get(f"/api/v2/expenses/{expense_uuid}/provider-payments", headers=admin_headers)
    assert s1.status_code == 200
    assert Decimal(s1.json()["paid_amount"]) == Decimal("100.00")
    assert Decimal(s1.json()["outstanding_amount"]) == Decimal("0.00")
    assert s1.json()["status"] == "paid"

    # Overpayment rejected -> 422
    over = client.post(
        f"/api/v2/expenses/{expense_uuid}/provider-payments",
        headers=admin_headers,
        json={
            "payment_date": "2026-12-04",
            "amount": "1.00",
            "funding_source": "building_cash",
        },
    )
    assert over.status_code == 422, over.text

    # Reverse the 30.00 payment -> outstanding becomes 30.00
    rev = client.post(
        f"/api/v2/expenses/{expense_uuid}/provider-payments/{p2_uuid}/reverse",
        headers=admin_headers,
        json={"reason": "Λάθος καταχώρηση", "payment_date": "2026-12-04"},
    )
    assert rev.status_code == 201, rev.text
    assert rev.json()["is_reversal"] is True
    assert rev.json()["reverses_payment_uuid"] == p2_uuid

    s2 = client.get(f"/api/v2/expenses/{expense_uuid}/provider-payments", headers=admin_headers)
    assert s2.status_code == 200
    assert Decimal(s2.json()["paid_amount"]) == Decimal("70.00")
    assert Decimal(s2.json()["outstanding_amount"]) == Decimal("30.00")
    assert s2.json()["status"] == "unpaid"

    # Unauthorized actors get 404 (Zero Enumeration)
    # unit_owner has read-only BUILDING_SILO transparency on common-charge expenses,
    # cannot write (404), while tenant is completely denied (404).
    tenant_headers = _bearer(world["tenant_token"])
    assert client.post(f"/api/v2/expenses/{expense_uuid}/issue", headers=owner_b_headers).status_code == 404
    assert client.post(
        f"/api/v2/expenses/{expense_uuid}/provider-payments",
        headers=owner_b_headers,
        json={"payment_date": "2026-12-04", "amount": "10.00", "funding_source": "building_bank"},
    ).status_code == 404
    assert client.get(
        f"/api/v2/expenses/{expense_uuid}/provider-payments",
        headers=owner_b_headers,
    ).status_code == 200
    assert client.get(
        f"/api/v2/expenses/{expense_uuid}/provider-payments",
        headers=tenant_headers,
    ).status_code == 404


def test_metered_expense_preview_issue_rollover_and_correct_api(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
) -> None:
    """Step 35: metered preview/issue (rollover 9998->5), stale fingerprint 409, correction & 404 isolation."""
    world = _seed_building_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    building = world["building"]
    apt_a = world["apt_a"]
    apt_b = world["apt_b"]
    admin_headers = _bearer(world["admin_token"])
    owner_a_headers = _bearer(world["owner_a_token"])
    tenant_headers = _bearer(world["tenant_token"])
    _, other_org_token = _create_user_with_session(
        db_session,
        org_id=second_org.id,
        org_uuid=second_org.public_uuid,
        email="org2-metered@example.com",
        role="org_admin",
    )
    other_org_headers = _bearer(other_org_token)

    prof = client.post(
        f"/api/v2/buildings/{building.public_uuid}/allocation-profiles",
        headers=admin_headers,
        json={
            "name": "Ωρομετρητές Αερίου",
            "allocation_method": "submeter",
            "default_collection_mode": "standalone",
            "closed_unit_owner_pct": None,
            "participants": [
                {"apartment_uuid": apt_a.public_uuid, "is_active": True},
                {"apartment_uuid": apt_b.public_uuid, "is_active": True},
            ],
        },
    )
    assert prof.status_code == 201, prof.text
    prof_uuid = prof.json()["public_uuid"]

    submeters_url = f"/api/v2/buildings/{building.public_uuid}/allocation-profiles/{prof_uuid}/submeters"
    assert (
        client.post(
            submeters_url,
            headers=admin_headers,
            json={
                "apartment_uuid": apt_a.public_uuid,
                "meter_code": "M-A",
                "unit": "hours",
                "initial_reading": "9998",
                "initial_reading_date": "2026-01-01",
                "rollover_max": "9999",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            submeters_url,
            headers=admin_headers,
            json={
                "apartment_uuid": apt_b.public_uuid,
                "meter_code": "M-B",
                "unit": "hours",
                "initial_reading": "100",
                "initial_reading_date": "2026-01-01",
            },
        ).status_code
        == 201
    )

    preview_payload = {
        "building_uuid": building.public_uuid,
        "allocation_profile_uuid": prof_uuid,
        "bill_type": "settlement",
        "reading_date": "2026-02-01",
        "amount_base": "100.00",
        "readings_by_apartment_uuid": {
            apt_a.public_uuid: "5",
            apt_b.public_uuid: "103",
        },
        "currency": "EUR",
    }
    prev = client.post("/api/v2/expenses/metered/preview", headers=admin_headers, json=preview_payload)
    assert prev.status_code == 200, prev.text
    pv = prev.json()
    # (9999 - 9998) + 5 = 6 (66.67%), 103 - 100 = 3 (33.33%), total = 9
    assert Decimal(pv["total_delta"]) == Decimal("9")
    by_apt = {ln["apartment_uuid"]: ln for ln in pv["lines"]}
    assert Decimal(by_apt[apt_a.public_uuid]["consumption_delta"]) == Decimal("6")
    assert by_apt[apt_a.public_uuid]["rolled_over"] is True
    assert Decimal(by_apt[apt_a.public_uuid]["allocated_amount"]) == Decimal("66.67")
    assert Decimal(by_apt[apt_b.public_uuid]["consumption_delta"]) == Decimal("3")
    assert Decimal(by_apt[apt_b.public_uuid]["allocated_amount"]) == Decimal("33.33")

    issue_payload = {
        "building_uuid": building.public_uuid,
        "allocation_profile_uuid": prof_uuid,
        "title": "Αέριο Φεβρουαρίου",
        "billing_year": 2026,
        "billing_month": 2,
        "amount_base": "100.00",
        "reading_bill_type": "settlement",
        "reading_date": "2026-02-01",
        "readings_by_apartment_uuid": {
            apt_a.public_uuid: "5",
            apt_b.public_uuid: "103",
        },
        "preview_fingerprint": "stale-fingerprint",
    }
    # Stale preview fingerprint rejected with 409
    assert (
        client.post("/api/v2/expenses/metered/issue", headers=admin_headers, json=issue_payload).status_code
        == 409
    )

    # Valid fingerprint issues standalone expense + frozen allocations
    issue_payload["preview_fingerprint"] = pv["preview_fingerprint"]
    issued = client.post("/api/v2/expenses/metered/issue", headers=admin_headers, json=issue_payload)
    assert issued.status_code == 201, issued.text
    exp = issued.json()["expense"]
    exp_uuid = exp["public_uuid"]
    from app.repositories import SQLAlchemyLedgerRepository

    exp_rec = SQLAlchemyLedgerRepository(db_session).get_expense_bill_by_uuid(exp_uuid, organization_id=default_org.id)
    assert exp_rec is not None
    assert exp_rec.collection_mode == "standalone"
    assert exp_rec.status == "issued"
    assert exp["bill_type"] == "specific_bill"
    assert exp["include_in_monthly_sheet"] is False
    assert len(exp["allocations"]) == 2
    assert sum(Decimal(a["amount_due"]) for a in exp["allocations"]) == Decimal("100.00")

    # Explicit correction creates a linked correction bill without mutating the original
    corr = client.post(
        f"/api/v2/expenses/{exp_uuid}/correct",
        headers=admin_headers,
        json={
            "reason": "Διόρθωση ένδειξης Μ-Β",
            "reading_bill_type": "settlement",
            "reading_date": "2026-02-02",
            "amount_base": "120.00",
            "readings_by_apartment_uuid": {
                apt_a.public_uuid: "5",
                apt_b.public_uuid: "105",
            },
        },
    )
    assert corr.status_code == 201, corr.text
    assert corr.json()["expense"]["public_uuid"] != exp_uuid
    assert corr.json()["expense"]["origin_type"] == "correction"
    monthly = client.post("/api/v2/expenses/metered/issue", headers=admin_headers, json={
        **issue_payload, "collection_mode": "common_charges", "reading_date": "2026-03-01",
        "readings_by_apartment_uuid": {apt_a.public_uuid: "15", apt_b.public_uuid: "125"},
        "preview_fingerprint": None,
    })
    assert monthly.status_code == 201, monthly.text
    assert monthly.json()["expense"]["collection_mode"] == "common_charges"
    assert not monthly.json()["expense"]["allocations"]

    # Zero Enumeration 404 for unauthorized roles
    assert client.post("/api/v2/expenses/metered/preview", headers=tenant_headers, json=preview_payload).status_code == 404
    assert client.post("/api/v2/expenses/metered/preview", headers=other_org_headers, json=preview_payload).status_code == 404
    assert client.post("/api/v2/expenses/metered/issue", headers=owner_a_headers, json=issue_payload).status_code == 404


def test_advances_full_lifecycle_and_cancellation_api(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
) -> None:
    """Step 39: static /advances routes, draft->issue->collect->purchase->settle & cancel->free credit."""
    world = _seed_building_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    building = world["building"]
    profile = world["profile"]
    admin_headers = _bearer(world["admin_token"])
    owner_a_headers = _bearer(world["owner_a_token"])
    tenant_headers = _bearer(world["tenant_token"])
    _, other_org_token = _create_user_with_session(
        db_session,
        org_id=second_org.id,
        org_uuid=second_org.public_uuid,
        email="org2-adv@example.com",
        role="org_admin",
    )
    other_org_headers = _bearer(other_org_token)

    def future_expense(title, **changes):
        created = client.post("/api/v2/expenses", headers=admin_headers, json={
            "building_uuid": building.public_uuid, "title": title,
            "billing_month": 6, "billing_year": 2026, "amount_base": "1000.00",
            "allocation_profile_uuid": profile.public_uuid, "payer_responsibility": "tenant",
            "collection_mode": "standalone", "status": "draft", "bill_date": None, **changes,
        })
        assert created.status_code == 201, created.text
        return created.json()["public_uuid"]

    bill_target = future_expense("Επισκευή")
    second_target = future_expense("Εξοπλισμός")
    dated = future_expense("Ημερομηνία", bill_date="2026-06-05")
    monthly = future_expense("Μηνιαία", collection_mode="common_charges")
    payload = {"building_uuid": building.public_uuid, "title": "Δοκιμή", "total_requested": "200.00"}
    for fields in ({}, {"expense_bill_uuid": dated}, {"expense_bill_uuid": monthly}):
        assert client.post("/api/v2/expenses/advances", headers=admin_headers,
                           json={**payload, **fields}).status_code == 422
    temp = client.post("/api/v2/expenses/advances", headers=admin_headers,
                       json={**payload, "expense_bill_uuid": second_target})
    assert temp.status_code == 201, temp.text
    temp_path = "/api/v2/expenses/advances/" + temp.json()["public_uuid"]
    assert temp.json()["can_delete"]
    assert client.delete(temp_path, headers=owner_a_headers).status_code == 404
    assert client.delete(temp_path, headers=other_org_headers).status_code == 404
    assert client.delete(temp_path, headers=admin_headers).status_code == 204
    assert client.get(temp_path, headers=admin_headers).status_code == 404

    # 1. Create draft advance (1000.00 EUR across 50/50 profile -> 500 each)
    draft = client.post(
        "/api/v2/expenses/advances",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "expense_bill_uuid": second_target,
            "title": "Προκαταβολή",
            "total_requested": "1000.00",
        },
    )
    assert draft.status_code == 201, draft.text
    adv_uuid = draft.json()["public_uuid"]
    assert draft.json()["status"] == "draft"

    # Draft hidden from read-only unit_owner; tenant & other org get 404
    ro_list = client.get(f"/api/v2/expenses/advances?building_uuid={building.public_uuid}", headers=owner_a_headers)
    assert ro_list.status_code == 200
    assert ro_list.json() == []
    assert client.get(f"/api/v2/expenses/advances/{adv_uuid}", headers=owner_a_headers).status_code == 404
    assert client.get(f"/api/v2/expenses/advances?building_uuid={building.public_uuid}", headers=tenant_headers).status_code == 404
    assert client.get(f"/api/v2/expenses/advances?building_uuid={building.public_uuid}", headers=other_org_headers).status_code == 404

    # 2. Update draft then issue
    upd = client.patch(
        f"/api/v2/expenses/advances/{adv_uuid}",
        headers=admin_headers,
        json={"title": "Προκαταβολή Επισκευής", "expense_bill_uuid": bill_target},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["title"] == "Προκαταβολή Επισκευής"
    assert upd.json()["expense_bill_uuid"] == bill_target
    assert upd.json()["settled_expense_bill_uuid"] is None
    assert upd.json()["allocation_profile_uuid"] == profile.public_uuid
    assert client.post("/api/v2/expenses/advances", headers=admin_headers,
                       json={**payload, "expense_bill_uuid": bill_target}).status_code == 409
    bill_path = f"/api/v2/expenses/{bill_target}"
    assert client.delete(bill_path, headers=admin_headers).status_code == 409
    assert client.post(bill_path + "/issue", headers=admin_headers, json={}).status_code == 409
    assert client.patch(bill_path, headers=admin_headers, json={"amount_base": "50.00"}).status_code == 409

    issued = client.post(f"/api/v2/expenses/advances/{adv_uuid}/issue", headers=admin_headers, json={})
    assert issued.status_code == 200, issued.text
    assert issued.json()["status"] == "issued"
    assert len(issued.json()["commitments"]) == 2
    assert not issued.json()["can_delete"]
    assert client.delete(f"/api/v2/expenses/advances/{adv_uuid}", headers=admin_headers).status_code == 409
    assert client.post(f"/api/v2/expenses/advances/{adv_uuid}/settle", headers=admin_headers,
                       json={"expense_bill_uuid": second_target}).status_code == 409
    by_apt = {c["apartment_uuid"]: c for c in issued.json()["commitments"]}
    c_a = by_apt[world["apt_a"].public_uuid]

    # 3. Record partial collection on apartment A (500.00)
    col = client.post(
        f"/api/v2/expenses/advances/{adv_uuid}/collections",
        headers={**admin_headers, "Idempotency-Key": "adv-col-a"},
        json={
            "commitment_uuid": c_a["public_uuid"],
            "amount": "400.00",
            "payment_date": "2026-06-05",
            "payment_method": "bank_transfer",
        },
    )
    assert col.status_code == 201, col.text
    assert Decimal(col.json()["advance"]["total_collected"]) == Decimal("400.00")

    # 4. Record purchase (auto_settle=False) -> preview -> settle
    purch = client.post(
        f"/api/v2/expenses/advances/{adv_uuid}/purchase",
        headers=admin_headers,
        json={
            "purchase_kind": "expense_bill",
            "purchase_date": "2026-06-10",
            "title": "Πραγματική Επισκευή",
            "total_cost": "700.00",
            "auto_settle": False,
        },
    )
    assert purch.status_code == 201, purch.text
    bill_uuid = purch.json()["expense_bill_uuid"]
    assert bill_uuid == bill_target
    assert client.get(bill_path, headers=admin_headers).json()["status"] == "draft"

    prev = client.post(
        f"/api/v2/expenses/advances/{adv_uuid}/settle/preview",
        headers=admin_headers,
        json={"expense_bill_uuid": bill_uuid, "actual_total_amount": "700.00", "settlement_date": "2026-06-10"},
    )
    assert prev.status_code == 200, prev.text
    assert Decimal(prev.json()["actual_total_amount"]) == Decimal("700.00")
    assert Decimal(prev.json()["total_collected"]) == Decimal("400.00")

    settled = client.post(
        f"/api/v2/expenses/advances/{adv_uuid}/settle",
        headers=admin_headers,
        json={"expense_bill_uuid": bill_uuid, "actual_total_amount": "700.00", "settlement_date": "2026-06-10"},
    )
    assert settled.status_code == 200, settled.text
    assert settled.json()["advance"]["status"] == "settled"
    assert settled.json()["advance"]["settled_expense_bill_uuid"] == bill_target
    settled_bill = client.get(bill_path, headers=admin_headers).json()
    assert settled_bill["status"] == "issued" and settled_bill["bill_date"] == "2026-06-10"
    assert Decimal(settled_bill["amount_base"]) == Decimal("700.00")
    # B is vacant. Its 30% rule leaves A's share above the 400 already collected.
    remaining = sum(Decimal(row["amount_due"]) for row in settled_bill["allocations"])
    assert remaining == Decimal(prev.json()["total_receivables"]) == Decimal("300.00")
    assert remaining + Decimal(prev.json()["total_collected"]) == Decimal(settled_bill["amount_base"])
    assert client.patch(bill_path, headers=admin_headers, json={"title": "Διπλή χρέωση"}).status_code == 409

    # Double settle rejected with 409
    assert (
        client.post(
            f"/api/v2/expenses/advances/{adv_uuid}/settle",
            headers=admin_headers,
            json={"expense_bill_uuid": bill_uuid, "settlement_date": "2026-06-11"},
        ).status_code
        == 409
    )

    # 5. Second advance: issue, collect partially, cancel -> releases funds as free credit
    draft2 = client.post(
        "/api/v2/expenses/advances",
        headers=admin_headers,
        json={
            "building_uuid": building.public_uuid,
            "expense_bill_uuid": second_target,
            "title": "Προκαταβολή προς Ακύρωση",
            "total_requested": "200.00",
        },
    ).json()
    issued2 = client.post(f"/api/v2/expenses/advances/{draft2['public_uuid']}/issue", headers=admin_headers, json={}).json()
    first_c = issued2["commitments"][0]
    assert (
        client.post(
            f"/api/v2/expenses/advances/{draft2['public_uuid']}/collections",
            headers=admin_headers,
            json={
                "commitment_uuid": first_c["public_uuid"],
                "amount": "50.00",
                "payment_date": "2026-06-12",
            },
        ).status_code
        == 201
    )
    cancelled = client.post(
        f"/api/v2/expenses/advances/{draft2['public_uuid']}/cancel",
        headers=admin_headers,
        json={"reason": "Ακυρώθηκε η εργασία", "cancel_date": "2026-06-13"},
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["advance"]["status"] == "cancelled"
    assert len(cancelled.json()["released_credit_source_uuids"]) == 1
    assert Decimal(cancelled.json()["total_released_credit"]) == Decimal("50.00")
    assert cancelled.json()["advance"]["expense_bill_uuid"] is None
    assert client.delete(f"/api/v2/expenses/advances/{draft2['public_uuid']}", headers=admin_headers).status_code == 409

