"""Unit, 3-Silo security, idempotency, verify/reject & AST purity tests for ``PaymentService``."""

from __future__ import annotations

import ast
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
from app.domain.building import ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.iam import IamEmergencyDelegationRecord, IamUserRecord, IamUserRoleRecord
from app.domain.ledger import CommonChargeAssessmentRecord, ExpenseBillRecord
from app.iam._auth_helpers import (
    TEST_ARGON2_MEMORY_COST,
    TEST_ARGON2_PARALLELISM,
    TEST_ARGON2_TIME_COST,
    Argon2PasswordService,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    SQLAlchemyLedgerRepository,
)
from app.services import (
    PaymentConflictError,
    PaymentService,
    PaymentValidationError,
    normalize_idempotency_key,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SERVICES_DIR = PROJECT_ROOT / "app" / "services"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette", "pydantic")
FIXED_NOW = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)


def _make_services(
    db_session: Session,
) -> tuple[PaymentService, SQLAlchemyLedgerRepository, SQLAlchemyBuildingRepository, SQLAlchemyIAMRepository, Argon2PasswordService]:
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    pmt_svc = PaymentService(
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        now_fn=lambda: FIXED_NOW,
    )
    return pmt_svc, ledger_repo, building_repo, iam_repo, pwd_svc


def _create_actor(
    iam_repo: SQLAlchemyIAMRepository,
    pwd_svc: Argon2PasswordService,
    *,
    org: IamOrganization,
    email: str,
    role: str,
    scope_type: str = "organization",
    scope_id: int | None = None,
    is_read_only: bool = False,
) -> tuple[IamUserRecord, ActorContext]:
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            phone_e164="+306900000010",
            password_hash=pwd_svc.hash_password("SecretPass!123"),
            is_active=True,
        )
    )
    assert user.id is not None
    db_role = "building_admin" if role == "org_admin" else role
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=user.id,
            organization_id=org.id,
            role=db_role,
            scope_type=scope_type,
            scope_id=scope_id,
            is_read_only=is_read_only,
        )
    )
    return user, ActorContext(user_uuid=user.public_uuid, organization_uuid=org.public_uuid, active_role=role)


def _seed_payment_world(
    b_repo: SQLAlchemyBuildingRepository,
    l_repo: SQLAlchemyLedgerRepository,
    iam_repo: SQLAlchemyIAMRepository,
    pwd_svc: Argon2PasswordService,
    *,
    org: IamOrganization,
) -> dict[str, object]:
    bld1 = b_repo.create_building(BuildingRecord(organization_id=org.id, name="Αθηνάς 10", base_currency="EUR"))
    bld2 = b_repo.create_building(BuildingRecord(organization_id=org.id, name="Κηφισίας 5", base_currency="EUR"))
    assert bld1.id is not None and bld2.id is not None

    apt1 = b_repo.create_apartment(ApartmentRecord(organization_id=org.id, building_id=bld1.id, name="Α1"))
    apt2 = b_repo.create_apartment(ApartmentRecord(organization_id=org.id, building_id=bld1.id, name="Β1"))
    apt_b2 = b_repo.create_apartment(ApartmentRecord(organization_id=org.id, building_id=bld2.id, name="Γ1"))
    assert apt1.id is not None and apt2.id is not None and apt_b2.id is not None

    owner1_user, owner1 = _create_actor(
        iam_repo, pwd_svc, org=org, email="owner1@pay.gr", role="unit_owner", scope_type="unit", scope_id=apt1.id
    )
    owner1_rec = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org.id, apartment_id=apt1.id, user_id=owner1_user.id,
            owner_name="Μαρία Ιδιοκτήτρια", ownership_share_pct=Decimal("100.00"), ownership_type="full_ownership",
        )
    )
    tenant1_user, tenant1 = _create_actor(
        iam_repo, pwd_svc, org=org, email="tenant1@pay.gr", role="tenant", scope_type="unit", scope_id=apt1.id
    )
    lease1 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org.id, apartment_id=apt1.id, tenant_name="Νίκος Ενοικιαστής",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("600.00"), is_active=True,
        )
    )
    assert lease1.id is not None
    lp1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org.id, lease_id=lease1.id, user_id=tenant1_user.id,
            payer_name="Νίκος Ενοικιαστής", payer_role="primary_tenant", charge_category="all",
            split_type="percentage", split_value=Decimal("100.00"),
        )
    )
    _, tenant2 = _create_actor(
        iam_repo, pwd_svc, org=org, email="tenant2@pay.gr", role="tenant", scope_type="unit", scope_id=apt2.id
    )
    lease2 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org.id, apartment_id=apt2.id, tenant_name="Άλλος Ένοικος",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("500.00"), is_active=True,
        )
    )
    assert lease2.id is not None
    b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org.id, lease_id=lease2.id, user_id=None,
            payer_name="Άλλος Ένοικος", payer_role="primary_tenant", charge_category="all",
            split_type="percentage", split_value=Decimal("100.00"),
        )
    )

    _, org_admin = _create_actor(iam_repo, pwd_svc, org=org, email="orgadmin@pay.gr", role="org_admin")
    _, b1_admin = _create_actor(
        iam_repo, pwd_svc, org=org, email="b1admin@pay.gr", role="building_admin", scope_type="building", scope_id=bld1.id
    )
    _, ro_admin = _create_actor(
        iam_repo, pwd_svc, org=org, email="roadmin@pay.gr", role="org_admin", is_read_only=True
    )
    _, acct = _create_actor(iam_repo, pwd_svc, org=org, email="acct@pay.gr", role="accountant")
    _, staff = _create_actor(iam_repo, pwd_svc, org=org, email="staff@pay.gr", role="field_staff")

    stmt = l_repo.get_or_create_statement(bld1.id, 2026, 12, organization_id=org.id, currency="EUR")
    assert stmt.id is not None
    l_repo.update_statement_status(stmt.public_uuid, "issued", total_amount=Decimal("160.00"), organization_id=org.id)
    assess_tenant = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org.id, statement_id=stmt.id, apartment_id=apt1.id,
            lease_id=lease1.id, lease_payer_id=lp1.id, payer_responsibility="tenant",
            amount_due=Decimal("100.00"), status="unpaid",
        )
    )
    assess_owner = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org.id, statement_id=stmt.id, apartment_id=apt1.id,
            unit_owner_id=owner1_rec.id, payer_responsibility="owner",
            amount_due=Decimal("60.00"), status="unpaid",
        )
    )
    specific_shared = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id, building_id=bld1.id, apartment_id=apt1.id,
            title="Επισκευή βρύσης", category="maintenance", payer_responsibility="tenant",
            include_in_monthly_sheet=False, track_settlement=True,
            billing_year=2026, billing_month=12, amount_base=Decimal("45.00"),
        )
    )
    specific_owner = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id, building_id=bld1.id, apartment_id=apt1.id,
            title="ΕΝΦΙΑ Διαμερίσματος", category="tax", payer_responsibility="owner",
            include_in_monthly_sheet=False, track_settlement=True,
            billing_year=2026, billing_month=12, amount_base=Decimal("80.00"),
        )
    )
    return {
        "bld1": bld1, "bld2": bld2, "apt1": apt1, "apt2": apt2, "apt_b2": apt_b2,
        "owner1": owner1, "owner1_rec": owner1_rec, "owner1_user": owner1_user,
        "tenant1": tenant1, "tenant1_user": tenant1_user, "tenant2": tenant2,
        "lease1": lease1, "lp1": lp1, "lease2": lease2,
        "org_admin": org_admin, "b1_admin": b1_admin, "ro_admin": ro_admin, "acct": acct, "staff": staff,
        "stmt": stmt, "assess_tenant": assess_tenant, "assess_owner": assess_owner,
        "specific_shared": specific_shared, "specific_owner": specific_owner,
    }


def test_payment_service_modules_ast_purity() -> None:
    """All payment service modules must stay free of SQLAlchemy, FastAPI, Starlette & Pydantic."""
    for filename in ("payment_service.py", "_payment_auth.py", "_payment_allocations.py"):
        tree = ast.parse((SERVICES_DIR / filename).read_text(encoding="utf-8"), filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(FORBIDDEN_PREFIXES), f"{filename}: forbidden import {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(FORBIDDEN_PREFIXES), f"{filename}: forbidden import {node.module}"


def test_record_payment_validation_idempotency_and_3_silo_rbac(
    db_session: Session, default_org: IamOrganization, second_org: IamOrganization
) -> None:
    """Validate strict Decimal/key checks, idempotency replay/409 conflict, and 3-Silo boundaries."""
    svc, l_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session)
    w = _seed_payment_world(b_repo, l_repo, iam_repo, pwd_svc, org=default_org)
    _, cross_org_admin = _create_actor(iam_repo, pwd_svc, org=second_org, email="xorg@pay.gr", role="org_admin")
    magic = ActorContext(user_uuid=None, organization_uuid=default_org.public_uuid, active_role="magic_link", is_magic_link=True)
    apt1: ApartmentRecord = w["apt1"]  # type: ignore[assignment]
    bld1: BuildingRecord = w["bld1"]  # type: ignore[assignment]
    bld2: BuildingRecord = w["bld2"]  # type: ignore[assignment]
    apt2: ApartmentRecord = w["apt2"]  # type: ignore[assignment]
    apt_b2: ApartmentRecord = w["apt_b2"]  # type: ignore[assignment]
    lease1: LeaseRecord = w["lease1"]  # type: ignore[assignment]
    b1_admin: ActorContext = w["b1_admin"]  # type: ignore[assignment]
    owner1: ActorContext = w["owner1"]  # type: ignore[assignment]
    tenant1: ActorContext = w["tenant1"]  # type: ignore[assignment]

    # Validation checks (422)
    with pytest.raises(PaymentValidationError):
        normalize_idempotency_key("   ")
    for kwargs in (
        {"amount": "0.00"},
        {"amount": "-10.00"},
        {"amount": True},
        {"amount": "bad"},
        {"amount": "10.00", "payment_method": "crypto"},
        {"amount": "10.00", "currency": "USD"},
        {"amount": "10.00", "lease_payer_uuid": w["lp1"].public_uuid, "unit_owner_uuid": w["owner1_rec"].public_uuid},  # type: ignore[attr-defined]
    ):
        with pytest.raises(PaymentValidationError):
            svc.record_payment(b1_admin, apartment_uuid=apt1.public_uuid, **kwargs)
    with pytest.raises(PaymentValidationError):
        svc.record_payment(b1_admin, amount=Decimal("10.00"))

    # Cross-building, cross-silo, cross-org & non-financial roles -> SiloAccessDeniedError (404)
    for denied, apt_u, extra in (
        (b1_admin, apt1.public_uuid, {"target_type": "rent"}),
        (b1_admin, apt1.public_uuid, {"target_type": "specific_bill", "target_uuid": w["specific_owner"].public_uuid}),  # type: ignore[attr-defined]
        (b1_admin, apt_b2.public_uuid, {}),
        (owner1, apt2.public_uuid, {}),
        (tenant1, apt1.public_uuid, {"payer_type": "owner"}),
        (tenant1, apt2.public_uuid, {}),
        (w["ro_admin"], apt1.public_uuid, {}),
        (w["acct"], apt1.public_uuid, {}),
        (w["staff"], apt1.public_uuid, {}),
        (cross_org_admin, apt1.public_uuid, {}),
        (magic, apt1.public_uuid, {}),
    ):
        with pytest.raises(SiloAccessDeniedError):
            svc.record_payment(denied, apartment_uuid=apt_u, amount=Decimal("25.00"), **extra)  # type: ignore[arg-type]

    # Mismatched building_uuid -> 404
    with pytest.raises(SiloAccessDeniedError):
        svc.record_payment(w["org_admin"], building_uuid=bld2.public_uuid, apartment_uuid=apt1.public_uuid, amount="10.00")  # type: ignore[arg-type]

    # b1_admin records verified payment via Idempotency-Key -> settles tenant assessment
    first = svc.record_payment(
        b1_admin,
        building_uuid=bld1.public_uuid,
        apartment_uuid=apt1.public_uuid,
        amount="100.00",
        payment_date=date(2026, 12, 14),
        target_type="common_charge_assessment",
        target_uuid=w["assess_tenant"].public_uuid,  # type: ignore[attr-defined]
        idempotency_key="pay-svc-001",
    )
    assert first.idempotent_replay is False
    assert first.payment.verification_status == "verified"
    assess_after = l_repo.get_assessment_by_uuid(w["assess_tenant"].public_uuid, organization_id=default_org.id)  # type: ignore[attr-defined]
    assert assess_after is not None and assess_after.status == "paid"

    # Replay returns identical UUID without creating new DB rows
    replay = svc.record_payment(
        b1_admin,
        building_uuid=bld1.public_uuid,
        apartment_uuid=apt1.public_uuid,
        amount="100.00",
        payment_date=date(2026, 12, 14),
        target_type="common_charge_assessment",
        target_uuid=w["assess_tenant"].public_uuid,  # type: ignore[attr-defined]
        idempotency_key="pay-svc-001",
    )
    assert replay.idempotent_replay is True
    assert replay.payment.public_uuid == first.payment.public_uuid
    assert len(l_repo.list_payments(bld1.id, organization_id=default_org.id)) == 1

    # Different payload with same Idempotency-Key -> 409 Conflict
    with pytest.raises(PaymentConflictError):
        svc.record_payment(
            b1_admin,
            building_uuid=bld1.public_uuid,
            apartment_uuid=apt1.public_uuid,
            amount="110.00",
            payment_date=date(2026, 12, 14),
            target_type="common_charge_assessment",
            target_uuid=w["assess_tenant"].public_uuid,  # type: ignore[attr-defined]
            idempotency_key="pay-svc-001",
        )

    # Record via lease_uuid without apartment_uuid (owner1 records rent)
    rent_pmt = svc.record_payment(
        owner1,
        lease_uuid=lease1.public_uuid,
        amount=Decimal("600.00"),
        payment_date=date(2026, 12, 14),
        target_type="rent",
        year=2026,
        month=12,
    )
    assert rent_pmt.apartment_uuid == apt1.public_uuid
    assert rent_pmt.lease_uuid == lease1.public_uuid
    assert rent_pmt.payment.verification_status == "verified"


def test_verify_and_reject_pending_review_payments_with_reconciliation_and_silos(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Verify & reject workflow reconciles assessments/bills/statements and enforces 3-Silo guards."""
    svc, l_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session)
    w = _seed_payment_world(b_repo, l_repo, iam_repo, pwd_svc, org=default_org)
    bld1: BuildingRecord = w["bld1"]  # type: ignore[assignment]
    apt1: ApartmentRecord = w["apt1"]  # type: ignore[assignment]
    tenant1: ActorContext = w["tenant1"]  # type: ignore[assignment]
    b1_admin: ActorContext = w["b1_admin"]  # type: ignore[assignment]
    owner1: ActorContext = w["owner1"]  # type: ignore[assignment]
    org_admin: ActorContext = w["org_admin"]  # type: ignore[assignment]
    stmt = w["stmt"]  # type: ignore[attr-defined]
    assess_tenant: CommonChargeAssessmentRecord = w["assess_tenant"]  # type: ignore[assignment]
    specific_shared: ExpenseBillRecord = w["specific_shared"]  # type: ignore[assignment]

    # 1. Tenant submits self-reported common-charge assessment payment -> pending_review (not counted yet)
    t_cc = svc.record_payment(
        tenant1,
        apartment_uuid=apt1.public_uuid,
        amount="100.00",
        payment_date=date(2026, 12, 14),
        target_type="common_charge_assessment",
        target_uuid=assess_tenant.public_uuid,
    )
    assert t_cc.payment.verification_status == "pending_review"
    assert l_repo.get_assessment_by_uuid(assess_tenant.public_uuid, organization_id=default_org.id).status == "unpaid"  # type: ignore[union-attr]

    # Tenant / owner / read-only / non-financial roles cannot verify common-charge tenant assessment
    for denied in (tenant1, owner1, w["ro_admin"], w["acct"], w["staff"]):
        with pytest.raises(SiloAccessDeniedError):
            svc.verify_payment(denied, t_cc.payment.public_uuid)  # type: ignore[arg-type]

    # b1_admin verifies -> assessment becomes paid, statement becomes partially_paid (owner 60 still unpaid)
    verified_cc = svc.verify_payment(b1_admin, t_cc.payment.public_uuid, notes="Confirmed on bank statement")
    assert verified_cc.payment.verification_status == "verified"
    assess_after = l_repo.get_assessment_by_uuid(assess_tenant.public_uuid, organization_id=default_org.id)
    assert assess_after is not None and assess_after.status == "paid" and assess_after.amount_paid == Decimal("100.00")
    stmt_after = l_repo.get_statement_by_uuid(stmt.public_uuid, organization_id=default_org.id)  # type: ignore[attr-defined]
    assert stmt_after is not None and stmt_after.status == "partially_paid"

    # Re-verifying or rejecting an already verified payment -> 409 Conflict
    with pytest.raises(PaymentConflictError):
        svc.verify_payment(b1_admin, t_cc.payment.public_uuid)
    with pytest.raises(PaymentConflictError):
        svc.reject_payment(b1_admin, t_cc.payment.public_uuid, reason="Too late")

    # 2. Tenant submits pending_review rent payment -> b1_admin DENIED (404), owner1 can verify
    t_rent = svc.record_payment(
        tenant1,
        apartment_uuid=apt1.public_uuid,
        amount="300.00",
        payment_date=date(2026, 12, 14),
        target_type="rent",
        year=2026,
        month=12,
    )
    assert t_rent.payment.verification_status == "pending_review"
    with pytest.raises(SiloAccessDeniedError):
        svc.verify_payment(b1_admin, t_rent.payment.public_uuid)
    with pytest.raises(SiloAccessDeniedError):
        svc.reject_payment(b1_admin, t_rent.payment.public_uuid, reason="Cross-silo")

    # Reject requires non-empty reason (422)
    with pytest.raises(PaymentValidationError):
        svc.reject_payment(owner1, t_rent.payment.public_uuid, reason="   ")

    rejected_rent = svc.reject_payment(owner1, t_rent.payment.public_uuid, reason="Transfer not received")
    assert rejected_rent.payment.verification_status == "rejected"
    with pytest.raises(PaymentConflictError):
        svc.verify_payment(owner1, t_rent.payment.public_uuid)

    # 3. Tenant submits specific_bill payment -> bill outstanding remains 45.00 until verified
    assert specific_shared.id is not None
    t_bill = svc.record_payment(
        tenant1,
        apartment_uuid=apt1.public_uuid,
        amount="45.00",
        payment_date=date(2026, 12, 14),
        target_type="specific_bill",
        target_uuid=specific_shared.public_uuid,
    )
    assert l_repo.get_specific_bill_outstanding(specific_shared.id, organization_id=default_org.id) == Decimal("45.00")
    svc.verify_payment(org_admin, t_bill.payment.public_uuid)
    assert l_repo.get_specific_bill_outstanding(specific_shared.id, organization_id=default_org.id) == Decimal("0.00")

    # 4. Break-Glass emergency_delegate inheriting building_admin can verify common charges
    delegate_user = iam_repo.create_user(
        IamUserRecord(
            email="delegate@pay.gr",
            phone_e164="+306900000099",
            password_hash=pwd_svc.hash_password("SecretPass!123"),
            is_active=True,
        )
    )
    assert delegate_user.id is not None
    delegate_actor = ActorContext(
        user_uuid=delegate_user.public_uuid,
        organization_uuid=default_org.public_uuid,
        active_role="emergency_delegate",
    )
    b1_admin_user = iam_repo.get_user_by_uuid(b1_admin.user_uuid or "")
    assert b1_admin_user is not None and b1_admin_user.id is not None
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=default_org.id,
            grantor_user_id=b1_admin_user.id,
            delegate_email="delegate@pay.gr",
            delegate_user_id=delegate_user.id,
            scope_type="building",
            scope_id=bld1.id,
            status="active",
            activated_at=FIXED_NOW,
        )
    )
    # Tenant submits another payment on specific_shared (already settled, overpay test) and delegate verifies
    t_extra = svc.record_payment(
        tenant1,
        apartment_uuid=apt1.public_uuid,
        amount="10.00",
        payment_date=date(2026, 12, 14),
        target_type="specific_bill",
        target_uuid=specific_shared.public_uuid,
    )
    verified_by_delegate = svc.verify_payment(delegate_actor, t_extra.payment.public_uuid)
    assert verified_by_delegate.payment.verification_status == "verified"

    verify_logs = iam_repo.list_audit_logs(default_org.id, action="payment_verified")
    reject_logs = iam_repo.list_audit_logs(default_org.id, action="payment_rejected")
    assert len(verify_logs) == 3
    assert len(reject_logs) == 1
    assert reject_logs[0].new_value_json["reason"] == "Transfer not received"
