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
