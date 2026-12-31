"""Integration & 3-Silo security tests for Payments & Reports FastAPI v2 routers."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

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
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.rent import RentChargeBeneficiaryRecord, RentChargePayerRecord, RentChargeRecord
from app.iam import LocalBuiltInAuthProvider
from app.iam._auth_helpers import (
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
)
from app.repositories import SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository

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
    bld_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
        organization_id=org_id, building_id=apt_a.building_id, apartment_id=apt_a.id,
        valid_from=date(2026, 1, 1),
    ))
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
            "actual_payer_name": "Family member",
        },
    )
    assert tenant_pay.status_code == 201, tenant_pay.text
    pmt_uuid = tenant_pay.json()["public_uuid"]
    assert tenant_pay.json()["verification_status"] == "pending_review"
    assert tenant_pay.json()["actual_payer_name"] == "Family member"
    receipt_path = f"/api/v2/payments/{pmt_uuid}/pdf/receipt?format=html"
    assert client.get(receipt_path, headers=tenant_a_headers).status_code == 404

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
            "actual_payer_name": "Family member",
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
            "amount_base": "100.00",
            "currency": "EUR",
            "payment_date": "2026-04-10",
            "payment_method": "bank_transfer",
            "reference_code": "RF-100",
            "actual_payer_name": "Different payer",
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
    assert client.get(
        f"/api/v2/payments/{pmt2_uuid}/pdf/receipt?format=html", headers=tenant_a_headers,
    ).status_code == 404

    # The owner pays their share of a vacant apartment's common charges.
    owner_pay = client.post(
        "/api/v2/payments",
        headers=owner_b_headers,
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_b.public_uuid,
            "unit_owner_uuid": owner_b.public_uuid,
            "amount_base": "30.00",
            "currency": "EUR",
            "payment_date": "2026-04-12",
            "payment_method": "bank_transfer",
        },
    )
    assert owner_pay.status_code == 201, owner_pay.text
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


def test_rent_installment_history_and_mutations(
    client: TestClient, db_session: Session, default_org, second_org,
) -> None:
    world = _seed_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    building = world["building"]
    apartment = world["apt_a"]
    lease = world["lease_a"]
    payer = world["lease_payer_a"]
    rent_repo = SQLAlchemyRentRepository(db_session)
    charges = []
    for month in (10, 11):
        charge = rent_repo.create_rent_charge(RentChargeRecord(
            organization_id=default_org.id, lease_id=lease.id,
            period_start=date(2026, month, 1), period_end=date(2026, month + 1, 1),
            contractual_amount=Decimal("600"), amount_due=Decimal("600"), currency="EUR",
        ))
        rent_repo.create_charge_payer(RentChargePayerRecord(
            organization_id=default_org.id, rent_charge_id=charge.id, payer_id=payer.id,
            amount_responsible=Decimal("600"),
        ))
        rent_repo.create_charge_beneficiary(RentChargeBeneficiaryRecord(
            organization_id=default_org.id, rent_charge_id=charge.id, beneficiary_id=world["owner_a"].id,
            amount_expected=Decimal("600"), ownership_right="full_ownership", share_percentage=Decimal("100"),
        ))
        charges.append(charge.public_uuid)
    db_session.commit()
    _, manager_token = _create_user_with_session(
        db_session, org_id=default_org.id, org_uuid=default_org.public_uuid,
        email="manager@payrep.gr", role="org_admin",
    )
    _, foreign_token = _create_user_with_session(
        db_session, org_id=second_org.id, org_uuid=second_org.public_uuid,
        email="foreign@payrep.gr", role="org_admin",
    )
    manager = _bearer(manager_token)
    foreign = _bearer(foreign_token)
    tenant = _bearer(str(world["tenant_a_token"]))
    admin = _bearer(str(world["admin_token"]))
    endpoint = "/api/v2/payments"
    selected = {charges[0]: "200", charges[1]: "150"}
    payload = {
        "building_uuid": building.public_uuid,
        "apartment_uuid": apartment.public_uuid,
        "lease_uuid": lease.public_uuid,
        "lease_payer_uuid": payer.public_uuid,
        "target_type": "rent",
        "selected_amounts": selected,
        "credit_amount": "10",
        "amount_base": "360",
        "payment_date": "2026-12-10",
        "payment_method": "bank_transfer",
    }

    assert client.post(endpoint, headers=foreign, json=payload).status_code == 404
    assert client.post(endpoint, headers=admin, json=payload).status_code == 404
    assert client.post(endpoint, headers=tenant, json={**payload, "credit_amount": "0"}).status_code == 422
    assert client.post(endpoint, headers=tenant, json={
        **payload, "selected_amounts": {charges[0]: "200", world["apt_b"].public_uuid: "150"},
    }).status_code == 404

    headers = {**tenant, "Idempotency-Key": "two-rent-cycles"}
    recorded = client.post(endpoint, headers=headers, json=payload)
    assert recorded.status_code == 201, recorded.text
    payment = recorded.json()
    assert payment["payment_domain"] == "rent"
    assert payment["verification_status"] == "pending_review"
    assert {a["target_uuid"]: (a["billing_month"], Decimal(a["allocated_amount"])) for a in payment["allocations"]} == {
        charges[0]: (10, Decimal("200")), charges[1]: (11, Decimal("150")),
    }
    replay = client.post(endpoint, headers=headers, json={**payload, "selected_amounts": dict(reversed(selected.items()))})
    assert replay.status_code == 201
    assert replay.json() == payment
    assert client.post(endpoint, headers=headers, json={
        **payload, "selected_amounts": {charges[0]: "150", charges[1]: "200"},
    }).status_code == 409

    history = {"building_uuid": building.public_uuid, "apartment_uuid": apartment.public_uuid, "scope": "all"}
    matched = client.get(endpoint, headers=manager, params={
        **history, "date_from": "2026-12-10", "date_to": "2026-12-10", "billing_year": 2026, "billing_month": 10,
        "verification_status": "pending_review",
    })
    assert matched.status_code == 200, matched.text
    item, = matched.json()["items"]
    assert item["public_uuid"] == payment["public_uuid"]
    assert item["receipt_pdf_url"] is None
    assert item["is_pending"] and item["capabilities"]["can_verify"]
    assert {line["target_uuid"] for line in item["allocations"]} == set(charges)
    for filters in (
        {"date_to": "2026-11-30", "billing_year": 2026, "billing_month": 10},
        {"date_from": "2026-12-01", "billing_year": 2026, "billing_month": 12},
        {"verification_status": "verified"},
        {"apartment_uuid": world["apt_b"].public_uuid},
    ):
        response = client.get(endpoint, headers=manager, params={**history, **filters})
        assert response.status_code == 200, response.text
        assert response.json()["items"] == []
    assert client.get(endpoint, headers=foreign, params=history).status_code == 404
    assert client.get(endpoint, headers=admin, params=history).json()["items"] == []

    path = f"{endpoint}/{payment['public_uuid']}"
    allocation_paths = [f"{path}/allocations/{a['public_uuid']}" for a in payment["allocations"]]
    for method, url, body in (
        ("POST", f"{path}/verify", {}), ("POST", f"{path}/reject", {"reason": "Duplicate"}),
        ("PATCH", path, {"notes": "Updated"}), ("DELETE", path, None), ("DELETE", allocation_paths[0], None),
    ):
        assert client.request(method, url, headers=foreign, json=body).status_code == 404
    assert client.post(f"{path}/verify", headers=tenant).status_code == 404
    verified = client.post(f"{path}/verify", headers=manager)
    assert verified.status_code == 200, verified.text
    assert verified.json()["verification_status"] == "verified"
    assert client.post(f"{path}/verify", headers=manager).status_code == 409
    assert client.delete(path, headers=manager).status_code == 409
    patched = client.patch(path, headers=manager, json={"amount_base": "310", "payment_date": "2026-12-11"})
    assert patched.status_code == 200, patched.text
    assert patched.json()["payment_date"] == "2026-12-11"
    assert sum(Decimal(a["allocated_amount"]) for a in patched.json()["allocations"]) == Decimal("300")
    assert client.delete(f"{path}/allocations/{charges[0]}", headers=manager).status_code == 404
    for allocation_path, remaining in zip(allocation_paths, (1, 0), strict=True):
        unlinked = client.delete(allocation_path, headers=manager)
        assert unlinked.status_code == 200, unlinked.text
        assert len(unlinked.json()["allocations"]) == remaining
    assert client.get(endpoint, headers=admin, params=history).json()["items"] == []
    assert client.delete(path, headers=manager).status_code == 204
    assert client.post(endpoint, headers=headers, json=payload).status_code == 409
    fifo = client.post(endpoint, headers=tenant, json={
        **payload, "selected_amounts": None, "credit_amount": "0", "amount_base": "200",
        "year": 2026, "month": 10,
    })
    assert fifo.status_code == 201, fifo.text
    assert [a["target_uuid"] for a in fifo.json()["allocations"]] == [charges[0]]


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


def test_credits_inter_silo_reverse_and_zero_enumeration_api(
    client: TestClient,
    db_session: Session,
    default_org,
    second_org,
) -> None:
    """Verify credits, refunds, inter-silo settlements, payment reverse, RBAC & 404 Zero Enumeration."""
    from app.domain.ledger import (
        CommonChargeAssessmentRecord,
        CommonChargeStatementRecord,
        CreditSourceRecord,
        FinancialRelationshipKey,
    )
    from app.repositories.finance_repo import SQLAlchemyFinanceRepository
    from app.repositories.ledger_repo import SQLAlchemyLedgerRepository

    world = _seed_world(db_session, org_id=default_org.id, org_uuid=default_org.public_uuid)
    bld: BuildingRecord = world["building"]  # type: ignore[assignment]
    apt_a: ApartmentRecord = world["apt_a"]  # type: ignore[assignment]
    apt_b: ApartmentRecord = world["apt_b"]  # type: ignore[assignment]
    owner_a: UnitOwnerRecord = world["owner_a"]  # type: ignore[assignment]
    lease_a: LeaseRecord = world["lease_a"]  # type: ignore[assignment]
    lp_a: LeasePayerRecord = world["lease_payer_a"]  # type: ignore[assignment]

    iam_repo = SQLAlchemyIAMRepository(db_session)
    bld_repo = SQLAlchemyBuildingRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    finance_repo = SQLAlchemyFinanceRepository(db_session)
    rent_repo = SQLAlchemyRentRepository(db_session)

    # Create a dual-silo user: give owner_a's user a concrete building_admin grant on bld
    owner_a_user = iam_repo.get_user_by_email("owner_a@payrep.gr")
    assert owner_a_user is not None and owner_a_user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=owner_a_user.id,
            role="building_admin",
            scope_type="building",
            scope_id=bld.id,
        )
    )
    dual_session = LocalBuiltInAuthProvider(iam_repo).create_session_for_user(
        user_uuid=owner_a_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="building_admin",
    )

    # Create an issued common-charge assessment for tenant lp_a (100.00 EUR)
    stmt = ledger_repo.get_or_create_statement(
        bld.id, 2026, 6, organization_id=default_org.id, currency="EUR", due_date=date(2026, 6, 30),
    )
    stmt = ledger_repo.update_statement_status(
        stmt.public_uuid, "issued", total_amount=Decimal("100.00"), organization_id=default_org.id,
    ) or stmt
    assert stmt.id is not None
    assess = ledger_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id,
            statement_id=stmt.id,
            apartment_id=apt_a.id,
            lease_id=lease_a.id,
            lease_payer_id=lp_a.id,
            payer_responsibility="tenant",
            amount_due=Decimal("100.00"),
            amount_paid=Decimal("0.00"),
            currency="EUR",
            status="unpaid",
            due_date=date(2026, 6, 30),
        )
    )
    # Create an issued common-charge assessment for apt_a (2026-07) to test apply + reverse
    stmt2 = ledger_repo.get_or_create_statement(
        bld.id, 2026, 7, organization_id=default_org.id, currency="EUR", due_date=date(2026, 7, 31),
    )
    stmt2 = ledger_repo.update_statement_status(
        stmt2.public_uuid, "issued", total_amount=Decimal("60.00"), organization_id=default_org.id,
    ) or stmt2
    assert stmt2.id is not None
    assess2 = ledger_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id,
            statement_id=stmt2.id,
            apartment_id=apt_a.id,
            lease_id=lease_a.id,
            lease_payer_id=lp_a.id,
            payer_responsibility="tenant",
            amount_due=Decimal("60.00"),
            amount_paid=Decimal("0.00"),
            currency="EUR",
            status="unpaid",
            due_date=date(2026, 7, 31),
        )
    )
    # Building-silo free credit source for lp_a (50.00 EUR)
    bld_rel = FinancialRelationshipKey(
        organization_id=default_org.id,
        building_id=bld.id,
        apartment_id=apt_a.id,
        payer_responsibility="tenant",
        payer_role="primary_tenant",
        lease_id=lease_a.id,
        lease_payer_id=lp_a.id,
        silo="building",
        beneficiary_type="building",
        beneficiary_id=bld.id,
        currency="EUR",
    )
    bld_src = finance_repo.create_credit_source(
        CreditSourceRecord(
            organization_id=default_org.id,
            relationship=bld_rel,
            source_type="opening_balance",
            original_amount=Decimal("50.00"),
            currency="EUR",
            effective_date=date(2026, 6, 1),
            notes="Opening credit for tenant A1",
        )
    )
    # Rent charge (ownership silo) for same tenant lp_a with beneficiary owner_a (200.00 EUR)
    rent_charge = rent_repo.create_rent_charge(
        RentChargeRecord(
            organization_id=default_org.id,
            lease_id=lease_a.id,
            period_start=date(2026, 6, 1),
            period_end=date(2026, 7, 1),
            contractual_amount=Decimal("200.00"),
            amount_due=Decimal("200.00"),
            currency="EUR",
            due_date=date(2026, 6, 5),
        )
    )
    rcp = rent_repo.create_charge_payer(
        RentChargePayerRecord(
            organization_id=default_org.id,
            rent_charge_id=rent_charge.id,
            payer_id=lp_a.id,
            amount_responsible=Decimal("200.00"),
            due_date=date(2026, 6, 5),
        )
    )
    rent_repo.create_charge_beneficiary(
        RentChargeBeneficiaryRecord(
            organization_id=default_org.id,
            rent_charge_id=rent_charge.id,
            beneficiary_id=owner_a.id,
            amount_expected=Decimal("200.00"),
            ownership_right="full_ownership",
            share_percentage=Decimal("100.00"),
        )
    )
    # Org admin ONLY (no concrete building_admin + owner dual grant) must get 404 on inter-silo
    _, org_admin_only_token = _create_user_with_session(
        db_session, org_id=default_org.id, org_uuid=default_org.public_uuid,
        email="orgonly@payrep.gr", role="org_admin",
    )
    _, other_org_token = _create_user_with_session(
        db_session, org_id=second_org.id, org_uuid=second_org.public_uuid,
        email="foreign2@payrep.gr", role="org_admin",
    )
    db_session.commit()

    admin_h = _bearer(str(world["admin_token"]))
    acc_h = _bearer(str(world["accountant_token"]))
    tenant_h = _bearer(str(world["tenant_a_token"]))
    org_only_h = _bearer(org_admin_only_token)
    other_h = _bearer(other_org_token)
    dual_h = _bearer(dual_session.raw_token)

    # Extra-field rejection (422)
    assert client.post(
        "/api/v2/payments/credits/apply",
        headers=admin_h,
        json={
            "credit_source_uuid": bld_src.public_uuid,
            "target_type": "common_charge_assessment",
            "target_uuid": assess.public_uuid,
            "amount_base": "10.00",
            "currency": "EUR",
            "entry_date": "2026-06-10",
            "rogue_field": 123,
        },
    ).status_code == 422

    # Zero Enumeration (404) for unauth/foreign/tenant/read-only accountant (even on currency mismatch!)
    for headers in (other_h, tenant_h, acc_h):
        assert client.post(
            "/api/v2/payments/credits/apply",
            headers=headers,
            json={
                "credit_source_uuid": bld_src.public_uuid,
                "target_type": "common_charge_assessment",
                "target_uuid": assess.public_uuid,
                "amount_base": "10.00",
                "currency": "USD",
                "entry_date": "2026-06-10",
            },
        ).status_code == 404
    assert client.get(
        f"/api/v2/payments/credits/sources/{apt_b.public_uuid}", headers=admin_h
    ).status_code == 404

    # Authorized currency mismatch -> 422
    assert client.post(
        "/api/v2/payments/credits/apply",
        headers=admin_h,
        json={
            "credit_source_uuid": bld_src.public_uuid,
            "target_type": "common_charge_assessment",
            "target_uuid": assess.public_uuid,
            "amount_base": "10.00",
            "currency": "USD",
            "entry_date": "2026-06-10",
        },
    ).status_code == 422

    # Check source summary before use (UUID-only, no internal DB ids)
    sum_resp = client.get(f"/api/v2/payments/credits/sources/{bld_src.public_uuid}", headers=admin_h)
    assert sum_resp.status_code == 200
    assert Decimal(sum_resp.json()["available_amount"]) == Decimal("50.00")
    assert "id" not in sum_resp.json()

    # Apply 20.00 EUR credit to assess (2026-06) with idempotency replay
    apply_payload = {
        "credit_source_uuid": bld_src.public_uuid,
        "target_type": "common_charge_assessment",
        "target_uuid": assess.public_uuid,
        "amount_base": "20.00",
        "currency": "EUR",
        "entry_date": "2026-06-10",
        "notes": "Apply credit",
    }
    applied = client.post(
        "/api/v2/payments/credits/apply",
        headers={**admin_h, "Idempotency-Key": "apply-credit-1"},
        json=apply_payload,
    )
    assert applied.status_code == 201, applied.text
    entry_uuid = applied.json()["public_uuid"]
    assert "id" not in applied.json()
    replay = client.post(
        "/api/v2/payments/credits/apply",
        headers={**admin_h, "Idempotency-Key": "apply-credit-1"},
        json=apply_payload,
    )
    assert replay.status_code == 201 and replay.json()["public_uuid"] == entry_uuid

    # Reverse the credit application entry
    rev_entry = client.post(
        f"/api/v2/payments/credits/entries/{entry_uuid}/reverse",
        headers=admin_h,
        json={"reason": "Applied in error"},
    )
    assert rev_entry.status_code == 201, rev_entry.text
    assert rev_entry.json()["reverses_entry_uuid"] == entry_uuid

    # Refund 10.00 EUR of available credit (50.00 -> 40.00 remaining)
    refunded = client.post(
        "/api/v2/payments/credits/refund",
        headers=admin_h,
        json={
            "credit_source_uuid": bld_src.public_uuid,
            "amount_base": "10.00",
            "currency": "EUR",
            "refund_date": "2026-06-12",
            "payment_method": "bank_transfer",
        },
    )
    assert refunded.status_code == 201, refunded.text

    # Inter-silo settlement: org_admin alone & building_admin alone -> 404 Zero Enumeration
    is_payload = {
        "credit_source_uuid": bld_src.public_uuid,
        "target_type": "rent_charge_payer",
        "target_uuid": rcp.public_uuid,
        "amount_base": "15.00",
        "currency": "EUR",
        "settlement_date": "2026-06-15",
        "beneficiary_unit_owner_uuid": owner_a.public_uuid,
        "notes": "Manual building->ownership offset",
    }
    assert client.post("/api/v2/payments/inter-silo-settlements", headers=org_only_h, json=is_payload).status_code == 404
    assert client.post("/api/v2/payments/inter-silo-settlements", headers=admin_h, json=is_payload).status_code == 404

    # Dual-silo actor succeeds -> pending cash status
    created_is = client.post(
        "/api/v2/payments/inter-silo-settlements",
        headers={**dual_h, "Idempotency-Key": "is-offset-1"},
        json=is_payload,
    )
    assert created_is.status_code == 201, created_is.text
    st_uuid = created_is.json()["public_uuid"]
    assert created_is.json()["cash_status"] == "pending"
    assert created_is.json()["from_silo"] == "building"
    assert created_is.json()["to_silo"] == "ownership"

    # List & fetch gated by dual-silo
    assert client.get(f"/api/v2/payments/inter-silo-settlements/{st_uuid}", headers=dual_h).status_code == 200
    assert client.get(f"/api/v2/payments/inter-silo-settlements/{st_uuid}", headers=admin_h).status_code == 404
    listed_dual = client.get(f"/api/v2/payments/inter-silo-settlements?building_uuid={bld.public_uuid}", headers=dual_h)
    assert listed_dual.status_code == 200 and len(listed_dual.json()) == 1

    # Reverse the unsettled inter-silo settlement (credit restores 40.00)
    rev_is = client.post(
        f"/api/v2/payments/inter-silo-settlements/{st_uuid}/reverse",
        headers=dual_h,
        json={"reason": "Offset entered in wrong period"},
    )
    assert rev_is.status_code == 200 and rev_is.json()["cash_status"] == "reversed"

    # Create a second inter-silo settlement and record actual cash settlement
    created_is2 = client.post(
        "/api/v2/payments/inter-silo-settlements",
        headers={**dual_h, "Idempotency-Key": "is-offset-2"},
        json={**is_payload, "amount_base": "5.00"},
    )
    assert created_is2.status_code == 201, created_is2.text
    st2_uuid = created_is2.json()["public_uuid"]
    cash_ok = client.post(
        f"/api/v2/payments/inter-silo-settlements/{st2_uuid}/cash",
        headers=dual_h,
        json={"settlement_date": "2026-06-16", "payment_method": "bank_transfer", "reference_code": "CLR-1"},
    )
    assert cash_ok.status_code == 200 and cash_ok.json()["cash_status"] == "settled"
    # Cash-settled inter-silo settlement cannot be reversed (409)
    assert client.post(
        f"/api/v2/payments/inter-silo-settlements/{st2_uuid}/reverse",
        headers=dual_h,
        json={"reason": "Should fail"},
    ).status_code == 409

    # Multi-target payment with surplus credit + reverse endpoint
    multi_pay = client.post(
        "/api/v2/payments",
        headers={**admin_h, "Idempotency-Key": "multi-pay-1"},
        json={
            "building_uuid": bld.public_uuid,
            "apartment_uuid": apt_a.public_uuid,
            "lease_uuid": lease_a.public_uuid,
            "lease_payer_uuid": lp_a.public_uuid,
            "target_type": "mixed",
            "selected_amounts": {assess.public_uuid: "100.00", assess2.public_uuid: "60.00"},
            "credit_amount": "15.00",
            "amount_base": "175.00",
            "currency": "EUR",
            "payment_date": "2026-07-05",
            "payment_method": "bank_transfer",
        },
    )
    assert multi_pay.status_code == 201, multi_pay.text
    mp_uuid = multi_pay.json()["public_uuid"]
    assert multi_pay.json()["verification_status"] == "verified"
    assert len(multi_pay.json()["allocations"]) == 2
    reversed_pmt = client.post(
        f"/api/v2/payments/{mp_uuid}/reverse",
        headers=admin_h,
        json={"reason": "Bank transfer bounced"},
    )
    assert reversed_pmt.status_code == 200 and reversed_pmt.json()["verification_status"] == "rejected"

    # Reverse remaining available credit source balance
    rev_src = client.post(
        f"/api/v2/payments/credits/sources/{bld_src.public_uuid}/reverse",
        headers=admin_h,
        json={"reason": "Close unused opening balance"},
    )
    assert rev_src.status_code == 201, rev_src.text

    # Revoke admin's role mid-flight -> session fails closed (401); downgraded to read-only -> 404
    admin_user = iam_repo.get_user_by_email("admin@payrep.gr")
    assert admin_user is not None and admin_user.id is not None
    iam_repo.revoke_all_user_roles(
        admin_user.id, organization_id=default_org.id, revocation_reason="Revoked mid-flight",
    )
    db_session.commit()
    assert client.get(f"/api/v2/payments/credits/sources/{bld_src.public_uuid}", headers=admin_h).status_code == 401
    assert client.post(
        "/api/v2/payments/credits/refund",
        headers=admin_h,
        json={
            "credit_source_uuid": bld_src.public_uuid,
            "amount_base": "1.00",
            "currency": "EUR",
            "refund_date": "2026-07-06",
        },
    ).status_code == 401
    # Downgrade to read-only role on a fresh session -> 404 Zero Enumeration on writes
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id,
            user_id=admin_user.id,
            role="accountant",
            scope_type="organization",
        )
    )
    downgraded = LocalBuiltInAuthProvider(iam_repo).create_session_for_user(
        user_uuid=admin_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="accountant",
    )
    db_session.commit()
    assert client.post(
        "/api/v2/payments/credits/refund",
        headers=_bearer(downgraded.raw_token),
        json={
            "credit_source_uuid": bld_src.public_uuid,
            "amount_base": "1.00",
            "currency": "EUR",
            "refund_date": "2026-07-06",
        },
    ).status_code == 404

