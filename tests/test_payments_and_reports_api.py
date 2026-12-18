"""Integration & 3-Silo security tests for Payments & Reports FastAPI v2 routers."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from fastapi.testclient import TestClient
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


def _seed_world(db_session: Session, *, org_id: int, org_uuid: str) -> dict[str, object]:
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
                AllocationProfileShareRecord(apartment_id=apt_a.id, share_value=Decimal("500.0000")),
                AllocationProfileShareRecord(apartment_id=apt_b.id, share_value=Decimal("500.0000")),
            ),
        )
    )

    _, admin_token = _create_user_with_session(
        db_session, org_id=org_id, org_uuid=org_uuid, email="admin@payrep.gr", role="building_admin"
    )
    _, accountant_token = _create_user_with_session(
        db_session, org_id=org_id, org_uuid=org_uuid, email="acc@payrep.gr", role="accountant"
    )
    owner_a_user, owner_a_token = _create_user_with_session(
        db_session,
        org_id=org_id,
        org_uuid=org_uuid,
        email="owner_a@payrep.gr",
        role="unit_owner",
        scope_type="unit",
        scope_id=apt_a.id,
    )
    owner_b_user, owner_b_token = _create_user_with_session(
        db_session,
        org_id=org_id,
        org_uuid=org_uuid,
        email="owner_b@payrep.gr",
        role="unit_owner",
        scope_type="unit",
        scope_id=apt_b.id,
    )
    owner_a_rec = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apt_a.id,
            user_id=owner_a_user.id,
            owner_name="Ιδιοκτήτης Α1",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
            is_active=True,
        )
    )
    owner_b_rec = bld_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=apt_b.id,
            user_id=owner_b_user.id,
            owner_name="Ιδιοκτήτης Α2",
            ownership_share_pct=Decimal("100.00"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
            is_active=True,
        )
    )
    lease_a = bld_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=apt_a.id,
            tenant_name="Ένοικος Α1",
            monthly_rent=Decimal("600.00"),
            currency="EUR",
            start_date=date(2026, 1, 1),
            end_date=date(2027, 12, 31),
            is_active=True,
        )
    )
    assert lease_a.id is not None
    tenant_a_user, tenant_a_token = _create_user_with_session(
        db_session,
        org_id=org_id,
        org_uuid=org_uuid,
        email="tenant_a@payrep.gr",
        role="tenant",
        scope_type="lease",
        scope_id=lease_a.id,
    )
    lease_payer_a = bld_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=lease_a.id,
            user_id=tenant_a_user.id,
            payer_name="Ένοικος Α1",
            payer_role="primary_tenant",
            charge_category="all",
            split_type="percentage",
            split_value=Decimal("100.00"),
            is_active=True,
        )
    )
    db_session.commit()
    return {
        "building": building,
        "apt_a": apt_a,
        "apt_b": apt_b,
        "profile": profile,
        "owner_a": owner_a_rec,
        "owner_b": owner_b_rec,
        "lease_a": lease_a,
        "lease_payer_a": lease_payer_a,
        "admin_token": admin_token,
        "accountant_token": accountant_token,
        "owner_a_token": owner_a_token,
        "owner_b_token": owner_b_token,
        "tenant_a_token": tenant_a_token,
    }


def test_payments_and_reports_auth_and_zero_enumeration(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
) -> None:
    world = _seed_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    bld: BuildingRecord = world["building"]  # type: ignore[assignment]
    apt_b: ApartmentRecord = world["apt_b"]  # type: ignore[assignment]

    assert client.get(f"/api/v2/payments?building_uuid={bld.public_uuid}").status_code == 401
    assert client.get(f"/api/v2/reports/summary?building_uuid={bld.public_uuid}").status_code == 401

    _, other_admin = _create_user_with_session(
        db_session, org_id=second_org.id, org_uuid=second_org.public_uuid, email="other@org.gr", role="building_admin"
    )
    assert (
        client.get(
            f"/api/v2/payments?building_uuid={bld.public_uuid}", headers=_bearer(other_admin)
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v2/reports/summary?building_uuid={bld.public_uuid}", headers=_bearer(other_admin)
        ).status_code
        == 404
    )

    tenant_headers = _bearer(str(world["tenant_a_token"]))
    assert client.get(f"/api/v2/payments?building_uuid={bld.public_uuid}", headers=tenant_headers).status_code == 404
    assert (
        client.get(f"/api/v2/reports/summary?building_uuid={bld.public_uuid}", headers=tenant_headers).status_code
        == 404
    )

    owner_a_headers = _bearer(str(world["owner_a_token"]))
    assert (
        client.get(
            f"/api/v2/reports/summary?building_uuid={bld.public_uuid}&apartment_uuid={apt_b.public_uuid}",
            headers=owner_a_headers,
        ).status_code
        == 404
    )


def test_payments_record_idempotency_verify_reject_and_receipt_pdf(
    client: TestClient,
    db_session: Session,
    default_org,
) -> None:
    world = _seed_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    bld: BuildingRecord = world["building"]  # type: ignore[assignment]
    apt_a: ApartmentRecord = world["apt_a"]  # type: ignore[assignment]
    apt_b: ApartmentRecord = world["apt_b"]  # type: ignore[assignment]
    profile: AllocationProfileRecord = world["profile"]  # type: ignore[assignment]
    owner_b: UnitOwnerRecord = world["owner_b"]  # type: ignore[assignment]
    lease_a: LeaseRecord = world["lease_a"]  # type: ignore[assignment]

    admin_headers = _bearer(str(world["admin_token"]))
    accountant_headers = _bearer(str(world["accountant_token"]))
    owner_a_headers = _bearer(str(world["owner_a_token"]))
    owner_b_headers = _bearer(str(world["owner_b_token"]))
    tenant_a_headers = _bearer(str(world["tenant_a_token"]))

    # Seed common-charge expense & issue statement for 2026-04
    exp_resp = client.post(
        "/api/v2/expenses",
        headers=admin_headers,
        json={
            "building_uuid": bld.public_uuid,
            "title": "Καθαρισμός",
            "category": "cleaning",
            "amount_base": "200.00",
            "billing_year": 2026,
            "billing_month": 4,
            "allocation_profile_uuid": profile.public_uuid,
            "payer_responsibility": "tenant",
            "include_in_monthly_sheet": True,
            "bill_date": "2026-04-05",
        },
    )
    assert exp_resp.status_code == 201
    calc_resp = client.post(
        "/api/v2/common-charges/calculate",
        headers=admin_headers,
        json={"building_uuid": bld.public_uuid, "year": 2026, "month": 4},
    )
    assert calc_resp.status_code == 200
    stmt_uuid = calc_resp.json()["public_uuid"]
    assert client.post(f"/api/v2/common-charges/{stmt_uuid}/issue", headers=admin_headers).status_code == 200

    # 1) Tenant records a payment -> pending_review
    tenant_pay = client.post(
        "/api/v2/payments",
        headers={**tenant_a_headers, "Idempotency-Key": "tenant-pay-1"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_a.public_uuid,
            "lease_uuid": lease_a.public_uuid,
            "amount_base": "100.00",
            "currency": "EUR",
            "payment_date": "2026-04-10",
            "payment_method": "bank_transfer",
            "reference_code": "RF-100",
        },
    )
    assert tenant_pay.status_code == 201
    pmt_uuid = tenant_pay.json()["public_uuid"]
    assert tenant_pay.json()["verification_status"] == "pending_review"

    # Idempotent replay returns same payment UUID
    replay = client.post(
        "/api/v2/payments",
        headers={**tenant_a_headers, "Idempotency-Key": "tenant-pay-1"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_a.public_uuid,
            "lease_uuid": lease_a.public_uuid,
            "amount_base": "100.00",
            "currency": "EUR",
            "payment_date": "2026-04-10",
            "payment_method": "bank_transfer",
            "reference_code": "RF-100",
        },
    )
    assert replay.status_code == 201
    assert replay.json()["public_uuid"] == pmt_uuid

    # Different payload with same Idempotency-Key -> 409 Conflict
    conflict = client.post(
        "/api/v2/payments",
        headers={**tenant_a_headers, "Idempotency-Key": "tenant-pay-1"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_a.public_uuid,
            "lease_uuid": lease_a.public_uuid,
            "amount_base": "120.00",
            "currency": "EUR",
            "payment_date": "2026-04-10",
            "payment_method": "bank_transfer",
            "reference_code": "RF-100",
        },
    )
    assert conflict.status_code == 409

    # Accountant cannot verify (Read-Only -> 404 Zero Enumeration)
    assert client.post(f"/api/v2/payments/{pmt_uuid}/verify", headers=accountant_headers).status_code == 404

    # Admin verifies pending_review payment
    verified = client.post(
        f"/api/v2/payments/{pmt_uuid}/verify",
        headers=admin_headers,
        json={"notes": "Confirmed bank statement"},
    )
    assert verified.status_code == 200
    assert verified.json()["verification_status"] == "verified"

    # Tenant records a second payment -> admin rejects it
    tenant_pay2 = client.post(
        "/api/v2/payments",
        headers=tenant_a_headers,
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_a.public_uuid,
            "lease_uuid": lease_a.public_uuid,
            "amount_base": "50.00",
            "currency": "EUR",
            "payment_date": "2026-04-11",
            "payment_method": "cash",
        },
    )
    assert tenant_pay2.status_code == 201
    pmt2_uuid = tenant_pay2.json()["public_uuid"]
    rejected = client.post(
        f"/api/v2/payments/{pmt2_uuid}/reject",
        headers=admin_headers,
        json={"reason": "Duplicate transfer"},
    )
    assert rejected.status_code == 200
    assert rejected.json()["verification_status"] == "rejected"

    # Admin records an owner payment for Apt B
    owner_pay = client.post(
        "/api/v2/payments",
        headers=admin_headers,
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_b.public_uuid,
            "unit_owner_uuid": owner_b.public_uuid,
            "amount_base": "100.00",
            "currency": "EUR",
            "payment_date": "2026-04-12",
            "payment_method": "bank_transfer",
        },
    )
    assert owner_pay.status_code == 201
    owner_pmt_uuid = owner_pay.json()["public_uuid"]
    assert owner_pay.json()["verification_status"] == "verified"

    # List payments (Silo-scoped)
    admin_list = client.get(
        f"/api/v2/payments?building_uuid={bld.public_uuid}&year=2026&month=4", headers=admin_headers
    )
    assert admin_list.status_code == 200
    assert len(admin_list.json()["items"]) == 3

    owner_a_list = client.get(
        f"/api/v2/payments?building_uuid={bld.public_uuid}&year=2026&month=4", headers=owner_a_headers
    )
    assert owner_a_list.status_code == 200
    assert all(it["apartment_uuid"] == apt_a.public_uuid for it in owner_a_list.json()["items"])

    # Receipt PDF/HTML Silo checks
    assert (
        client.get(f"/api/v2/payments/{pmt_uuid}/pdf/receipt?format=html", headers=tenant_a_headers).status_code
        == 200
    )
    assert (
        client.get(f"/api/v2/payments/{pmt_uuid}/pdf/receipt?format=html", headers=owner_a_headers).status_code
        == 200
    )
    assert (
        client.get(f"/api/v2/payments/{owner_pmt_uuid}/pdf/receipt?format=html", headers=owner_b_headers).status_code
        == 200
    )
    # Cross-apartment receipt -> 404 Zero Enumeration
    assert (
        client.get(f"/api/v2/payments/{owner_pmt_uuid}/pdf/receipt?format=html", headers=tenant_a_headers).status_code
        == 404
    )
    assert (
        client.get(f"/api/v2/payments/{owner_pmt_uuid}/pdf/receipt?format=html", headers=owner_a_headers).status_code
        == 404
    )


def test_reports_summary_read_only_silo_scoping(
    client: TestClient,
    db_session: Session,
    default_org,
) -> None:
    world = _seed_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    bld: BuildingRecord = world["building"]  # type: ignore[assignment]
    apt_a: ApartmentRecord = world["apt_a"]  # type: ignore[assignment]
    profile: AllocationProfileRecord = world["profile"]  # type: ignore[assignment]

    admin_headers = _bearer(str(world["admin_token"]))
    accountant_headers = _bearer(str(world["accountant_token"]))
    owner_a_headers = _bearer(str(world["owner_a_token"]))

    client.post(
        "/api/v2/expenses",
        headers=admin_headers,
        json={
            "building_uuid": bld.public_uuid,
            "title": "ΔΕΗ Κοινοχρήστων",
            "category": "electricity",
            "amount_base": "120.00",
            "billing_year": 2026,
            "billing_month": 5,
            "allocation_profile_uuid": profile.public_uuid,
            "payer_responsibility": "tenant",
            "include_in_monthly_sheet": True,
            "bill_date": "2026-05-05",
        },
    )

    acc_rep = client.get(
        f"/api/v2/reports/summary?building_uuid={bld.public_uuid}&year=2026&month=5&scope=period",
        headers=accountant_headers,
    )
    assert acc_rep.status_code == 200
    data = acc_rep.json()
    assert data["is_read_only"] is True
    assert data["silo_scope"] == "BUILDING_SILO"
    assert Decimal(data["total_expenses"]) == Decimal("120.00")
    assert len(data["apartment_summaries"]) == 2
    assert "/api/v2/export/xlsx?" in data["export_xlsx_url"]

    own_rep = client.get(
        f"/api/v2/reports/summary?building_uuid={bld.public_uuid}&year=2026&scope=year",
        headers=owner_a_headers,
    )
    assert own_rep.status_code == 200
    own_data = own_rep.json()
    assert own_data["is_read_only"] is True
    assert own_data["silo_scope"] == "OWNERSHIP_SILO"
    assert [a["apartment_uuid"] for a in own_data["apartment_summaries"]] == [apt_a.public_uuid]
