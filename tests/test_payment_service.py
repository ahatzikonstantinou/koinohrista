"""Unit, 3-Silo security, idempotency, verify/reject & AST purity tests for ``PaymentService``."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
from app.domain.building import ApartmentRecord, BuildingRecord, LeasePayerRecord, LeaseRecord, UnitOwnerRecord
from app.domain.iam import IamEmergencyDelegationRecord, IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    ActualPayerRef,
    CommonChargeAssessmentRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.domain.rent import RentChargeBeneficiaryRecord, RentChargePayerRecord, RentChargeRecord, RentSettlementRecord
from app.engines._common import EngineValidationError
from app.engines.split_ledger_engine import PaymentTargetBalance, allocate_payment, resolve_rent_installment_label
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
    SQLAlchemyRentRepository,
)
from app.services import (
    PaymentConflictError,
    PaymentService,
    PaymentValidationError,
    normalize_idempotency_key,
)
from app.services._payment_allocations import plan_rent_target
from app.services._payment_auth import PaymentActorScope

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
        rent_repo=SQLAlchemyRentRepository(db_session),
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
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            user_id=user.id,
            organization_id=org.id,
            role=role,
            scope_type=scope_type,
            scope_id=scope_id,
            is_read_only=is_read_only,
        )
    )
    return user, ActorContext(user_uuid=user.public_uuid, organization_uuid=org.public_uuid, active_role=role)


def _issue_rent(
    repo: SQLAlchemyRentRepository, payer: LeasePayerRecord, month: int, *,
    currency: str = "EUR", amount: Decimal = Decimal("600"),
    beneficiaries: tuple[tuple[int, Decimal], ...] | None = None,
) -> tuple[RentChargeRecord, RentChargePayerRecord]:
    charge = repo.create_rent_charge(RentChargeRecord(
        organization_id=payer.organization_id, lease_id=payer.lease_id,
        period_start=date(2026, month, 1), period_end=date(2026 + month // 12, month % 12 + 1, 1),
        contractual_amount=amount, amount_due=amount, currency=currency, issued_at=FIXED_NOW,
    ))
    assert charge.id and payer.id
    share = repo.create_charge_payer(RentChargePayerRecord(
        organization_id=payer.organization_id, rent_charge_id=charge.id, payer_id=payer.id,
        amount_responsible=amount,
    ))
    if beneficiaries is None:
        buildings = SQLAlchemyBuildingRepository(repo.session)
        lease = buildings.get_lease_by_id(payer.lease_id, organization_id=payer.organization_id)
        owners = buildings.list_unit_owners_for_apartment(lease.apartment_id, organization_id=payer.organization_id)
        beneficiaries = ((owners[0].id, amount),) if owners else ()
    for owner_id, expected in beneficiaries:
        repo.create_charge_beneficiary(RentChargeBeneficiaryRecord(
            organization_id=payer.organization_id, rent_charge_id=charge.id, beneficiary_id=owner_id,
            amount_expected=expected, ownership_right="full_ownership", share_percentage=100 * expected / amount,
        ))
    return charge, share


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
            collection_mode="standalone", status="issued", issued_at=FIXED_NOW,
            silo="ownership", beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner1_rec.id,
            billing_year=2026, billing_month=12, amount_base=Decimal("45.00"),
        )
    )
    specific_owner = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id, building_id=bld1.id, apartment_id=apt1.id,
            title="ΕΝΦΙΑ Διαμερίσματος", category="tax", payer_responsibility="owner",
            collection_mode="standalone", status="issued", issued_at=FIXED_NOW,
            silo="ownership", beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner1_rec.id,
            billing_year=2026, billing_month=12, amount_base=Decimal("80.00"),
        )
    )
    charge, share = _issue_rent(SQLAlchemyRentRepository(l_repo.session), lp1, 12)
    return {
        "charge": charge, "share": share,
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
    for filename in ("payment_service.py", "_payment_recording.py", "_payment_replay.py", "_payment_auth.py", "_payment_allocations.py", "_payment_reconcile.py"):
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
    # A settled bill cannot absorb another payment. Delegation covers building charges only.
    with pytest.raises(PaymentValidationError):
        svc.record_payment(
            tenant1, apartment_uuid=apt1.public_uuid, amount="10.00",
            target_type="specific_bill", target_uuid=specific_shared.public_uuid,
        )
    next_stmt = l_repo.get_or_create_statement(bld1.id, 2027, 1, organization_id=default_org.id, currency="EUR")
    l_repo.update_statement_status(next_stmt.public_uuid, "issued", organization_id=default_org.id)
    next_assessment = l_repo.create_assessment(CommonChargeAssessmentRecord(
        organization_id=default_org.id, statement_id=next_stmt.id, apartment_id=apt1.id,
        lease_id=assess_tenant.lease_id, lease_payer_id=assess_tenant.lease_payer_id,
        payer_responsibility="tenant", amount_due=Decimal("10"),
    ))
    t_extra = svc.record_payment(
        tenant1,
        apartment_uuid=apt1.public_uuid,
        amount="10.00",
        payment_date=date(2026, 12, 14),
        target_type="common_charge_assessment",
        target_uuid=next_assessment.public_uuid,
    )
    verified_by_delegate = svc.verify_payment(delegate_actor, t_extra.payment.public_uuid)
    assert verified_by_delegate.payment.verification_status == "verified"

    verify_logs = iam_repo.list_audit_logs(default_org.id, action="payment_verified")
    reject_logs = iam_repo.list_audit_logs(default_org.id, action="payment_rejected")
    assert len(verify_logs) == 3
    assert len(reject_logs) == 1
    assert reject_logs[0].new_value_json["reason"] == "Transfer not received"


@pytest.fixture
def payment_world(db_session: Session, default_org: IamOrganization):
    service, ledger, buildings, iam, passwords = _make_services(db_session)
    world = _seed_payment_world(buildings, ledger, iam, passwords, org=default_org)
    return service, ledger, SQLAlchemyRentRepository(db_session), world


def _plan_rent(ledger, rent, world, amount, **kwargs):
    lease, payer = world["lease1"], world["lp1"]
    return plan_rent_target(
        ledger_repo=ledger, building_id=world["bld1"].id, rent_repo=rent, org_id=lease.organization_id,
        scope=PaymentActorScope(False, True, False, (lease,), frozenset()), leases=(lease,),
        target_uuid=kwargs.pop("target_uuid", None), lease_payer_id=payer.id,
        period_start=date(2026, 12, 1), period_end=date(2026, 12, 31),
        currency="EUR", amount=Decimal(amount), **kwargs,
    )


def _rent_request(w, **extra):
    return dict(lease_uuid=w["lease1"].public_uuid, target_type="rent", target_uuid=w["charge"].public_uuid, **extra)


@pytest.mark.parametrize("kind, target, amount", [
    ("common_charge_assessment", "assess_tenant", 100),
    ("specific_bill", "specific_shared", 45),
    ("rent", "charge", 600),
])
def test_review_rechecks_original_targets_and_reversal_restores_balance(payment_world, kind, target, amount):
    service, ledger, _, w = payment_world
    request = dict(apartment_uuid=w["apt1"].public_uuid, target_type=kind, target_uuid=w[target].public_uuid)
    pending = service.record_payment(w["tenant1"], amount=amount, **request)
    other = service.record_payment(w["org_admin"], amount=1, **request)
    admin = w["org_admin"]
    key = pending.payment.public_uuid
    with pytest.raises(PaymentConflictError):
        service.verify_payment(admin, key)
    assert ledger.get_payment_by_uuid(key, organization_id=w["apt1"].organization_id).verification_status == "pending_review"
    service.reverse_payment(admin, other.payment.public_uuid, reason="Duplicate")
    confirmed = service.verify_payment(admin, key)
    assert confirmed.allocations[0].target_uuid == w[target].public_uuid
    with pytest.raises(PaymentConflictError):
        service.update_payment(admin, key, amount=amount + 1)
    with pytest.raises(PaymentValidationError):
        service.reverse_payment(admin, key, reason="  ")
    with pytest.raises(SiloAccessDeniedError):
        service.reverse_payment(w["tenant1"], key, reason="Forbidden")
    reversed_view = service.reverse_payment(admin, key, reason="Refund")
    assert reversed_view.payment.verification_status == "rejected"
    assert reversed_view.allocations == confirmed.allocations
    with pytest.raises(PaymentConflictError):
        service.reverse_payment(admin, key, reason="Again")
    with pytest.raises(PaymentConflictError):
        service.remove_payment_allocation(admin, key, confirmed.allocations[0].allocation.public_uuid)
    replacement = service.record_payment(admin, amount=amount, **request)
    assert replacement.payment.verification_status == "verified"


def test_installment_beneficiaries_rounding_credit_reversal_and_replay(payment_world):
    service, ledger, rent, w = payment_world
    payer, owner = w["lp1"], w["owner1_rec"]
    second = SQLAlchemyBuildingRepository(ledger.session).create_unit_owner(replace(
        owner, id=None, public_uuid=str(uuid4()), owner_name="Second owner", user_id=None,
        ownership_share_pct=Decimal(50),
    ))
    charge, _ = _issue_rent(rent, payer, 11, amount=Decimal("10"), beneficiaries=(
        (owner.id, Decimal("5")), (second.id, Decimal("5")),
    ))
    rights = rent.list_charge_beneficiaries(charge.id, organization_id=payer.organization_id)
    request = dict(lease_uuid=w["lease1"].public_uuid, target_type="rent", target_uuid=charge.public_uuid)

    def split(receipt):
        snapshot = ledger.payment_snapshot(receipt.payment.public_uuid, organization_id=payer.organization_id)
        return snapshot["allocations"][0].get("beneficiary_amounts", {})

    tenant, reviewer = w["tenant1"], w["owner1"]
    submission = dict(**request, amount="1.01", credit_amount="1", idempotency_key="tiny")
    pending = service.record_payment(tenant, **submission)
    assert split(pending) == {}
    rejected = service.record_payment(tenant, amount=10, **request)
    service.reject_payment(reviewer, rejected.payment.public_uuid, reason="No transfer")
    assert split(rejected) == {}
    first = service.verify_payment(reviewer, pending.payment.public_uuid)
    assert split(first) == {rights[0].public_uuid: "0.01", rights[1].public_uuid: "0.00"}
    replay = service.record_payment(tenant, **submission)
    assert replay.idempotent_replay and replay.payment.verification_status == "verified"
    last = service.record_payment(reviewer, amount="9.99", **request)
    assert split(last) == {rights[0].public_uuid: "4.99", rights[1].public_uuid: "5.00"}
    service.reverse_payment(reviewer, first.payment.public_uuid, reason="Refunded")
    assert split(first) == {}
    reversal, = SQLAlchemyIAMRepository(ledger.session).list_audit_logs(payer.organization_id, action="payment_reversed")
    assert reversal.old_value_json["allocations"][0]["beneficiary_amounts"][rights[0].public_uuid] == "0.01"
    assert reversal.old_value_json["credit_amount"] == "1.00"
    assert reversal.new_value_json["reason"] == "Refunded"
    assert service.record_payment(tenant, **submission).payment.verification_status == "rejected"
    final = service.record_payment(reviewer, amount="0.01", **request)
    assert split(final)[rights[0].public_uuid] == "0.01"


def test_patch_unlink_and_delete_preserve_credit_and_reserve_key(payment_world):
    service, ledger, _, w = payment_world
    admin = w["owner1"]
    request = _rent_request(w, amount="120", credit_amount=20, idempotency_key="history")
    receipt = service.record_payment(admin, **request)
    org_id = receipt.payment.organization_id
    key = receipt.payment.public_uuid
    assert receipt.payment.idempotency_key == "history"
    for denied in (w["tenant1"], w["b1_admin"]):
        with pytest.raises(SiloAccessDeniedError):
            service.update_payment(denied, key, amount=30)
        with pytest.raises(SiloAccessDeniedError):
            service.remove_payment_allocation(denied, key, receipt.allocations[0].allocation.public_uuid)
        with pytest.raises(SiloAccessDeniedError):
            service.delete_payment(denied, key)
        with pytest.raises(SiloAccessDeniedError):
            service.reverse_payment(denied, key, reason="Forbidden")
    with pytest.raises(PaymentConflictError):
        service.delete_payment(admin, key)
    with pytest.raises(PaymentConflictError):
        service.update_payment(admin, key, amount=20)
    edited = service.update_payment(admin, key, amount="75.25", notes="Correction")
    assert edited.allocations[0].allocation.allocated_amount == Decimal("55.25")
    snapshot = ledger.payment_snapshot(key, organization_id=org_id)
    assert snapshot["credit_amount"] == "20.00"
    assert list(snapshot["allocations"][0]["beneficiary_amounts"].values()) == ["55.25"]
    with pytest.raises(PaymentConflictError):
        service.record_payment(admin, **request)
    unlinked = service.remove_payment_allocation(admin, key, edited.allocations[0].allocation.public_uuid)
    assert unlinked.allocations == ()
    assert ledger.payment_snapshot(key, organization_id=org_id)["credit_amount"] == "75.25"
    service.delete_payment(admin, key)
    assert ledger.get_payment_by_uuid(key, organization_id=org_id) is None
    with pytest.raises(PaymentConflictError):
        service.record_payment(admin, **request)
    logs = SQLAlchemyIAMRepository(ledger.session).list_audit_logs(org_id, entity_type="payment")
    events = {log.action: log for log in logs}
    assert events["payment_deleted"].old_value_json["credit_amount"] == "75.25"
    assert events["payment_allocation_removed"].old_value_json == snapshot
    assert Decimal(events["payment_updated"].old_value_json["allocations"][0]["allocated_amount"]) == 100
    assert service.record_payment(admin, **_rent_request(w, amount=600)).payment.verification_status == "verified"


def test_switching_roles_cannot_verify_own_submission(payment_world):
    service, ledger, _, w = payment_world
    tenant = w["tenant1"]
    org_id = w["lp1"].organization_id
    SQLAlchemyIAMRepository(ledger.session).grant_user_role(IamUserRoleRecord(
        user_id=w["tenant1_user"].id, organization_id=org_id, role="org_admin", scope_type="organization",
    ))
    receipt = service.record_payment(tenant, **_rent_request(w, amount=50))
    as_admin = ActorContext(user_uuid=tenant.user_uuid, organization_uuid=tenant.organization_uuid, active_role="org_admin")
    with pytest.raises(SiloAccessDeniedError):
        service.verify_payment(as_admin, receipt.payment.public_uuid)
    assert service.verify_payment(w["org_admin"], receipt.payment.public_uuid).payment.verification_status == "verified"


def test_multi_period_review_cannot_reassign_a_settled_target_to_an_open_cycle(payment_world):
    service, ledger, rent, w = payment_world
    earlier, _ = _issue_rent(rent, w["lp1"], 11)
    pending = service.record_payment(
        w["tenant1"], lease_uuid=w["lease1"].public_uuid, target_type="rent", amount=100,
        selected_amounts={earlier.public_uuid: 50, w["charge"].public_uuid: 50},
    )
    service.record_payment(w["owner1"], **_rent_request(w, amount=600))
    with pytest.raises(PaymentConflictError):
        service.verify_payment(w["owner1"], pending.payment.public_uuid)
    assert ledger.get_payment_by_uuid(
        pending.payment.public_uuid, organization_id=earlier.organization_id,
    ).verification_status == "pending_review"
    assert _plan_rent(ledger, rent, w, 600, target_uuid=earlier.public_uuid).lines[0].record.allocated_amount == 600


def test_verify_rollback_and_new_settlement_between_submission_and_review(payment_world, monkeypatch):
    service, ledger, rent, w = payment_world
    org_id = w["lp1"].organization_id
    receipt = service.record_payment(w["tenant1"], **_rent_request(w, amount=600))
    uuid = receipt.payment.public_uuid

    def fail_audit(**kwargs):
        raise RuntimeError("audit failure")

    with monkeypatch.context() as patch:
        patch.setattr(service, "_audit", fail_audit)
        with pytest.raises(RuntimeError, match="audit failure"):
            service.verify_payment(w["owner1"], uuid)
    assert ledger.get_payment_by_uuid(uuid, organization_id=org_id).verification_status == "pending_review"
    rent.create_settlement(RentSettlementRecord(
        organization_id=org_id, rent_charge_payer_id=w["share"].id, amount=Decimal("100"),
        settlement_type="historical", reason="Settled before import", effective_at=FIXED_NOW,
    ))
    with pytest.raises(PaymentConflictError):
        service.verify_payment(w["owner1"], uuid)
    assert ledger.get_payment_by_uuid(uuid, organization_id=org_id).verification_status == "pending_review"
    assert not SQLAlchemyIAMRepository(ledger.session).list_audit_logs(org_id, action="payment_verified")
    service.record_payment(w["owner1"], **_rent_request(w, amount=500))


def test_unresolved_rights_cannot_create_a_partial_receipt(payment_world):
    service, ledger, rent, w = payment_world
    charge, _ = _issue_rent(rent, w["lp1"], 11, beneficiaries=())
    with pytest.raises(PaymentConflictError):
        service.record_payment(
            w["owner1"], lease_uuid=w["lease1"].public_uuid, target_type="rent", amount=10,
            target_uuid=charge.public_uuid, idempotency_key="incomplete",
        )
    assert ledger.list_payments(w["bld1"].id, organization_id=charge.organization_id) == []


def test_reducing_multiple_assessments_removes_zero_lines_and_unlink_reopens_statement(payment_world):
    service, ledger, _, w = payment_world
    apt, payer = w["apt1"], w["lp1"]
    org_id = apt.organization_id
    statement = ledger.get_or_create_statement(apt.building_id, 2026, 11, organization_id=org_id, currency="EUR")
    ledger.update_statement_status(statement.public_uuid, "issued", organization_id=org_id)
    earlier = ledger.create_assessment(CommonChargeAssessmentRecord(
        organization_id=org_id, statement_id=statement.id, apartment_id=apt.id,
        lease_id=payer.lease_id, lease_payer_id=payer.id, amount_due=Decimal("10"),
    ))
    admin = w["b1_admin"]
    receipt = service.record_payment(admin, apartment_uuid=apt.public_uuid, amount=30, lease_payer_uuid=payer.public_uuid)
    key = receipt.payment.public_uuid
    assert len(receipt.allocations) == 2
    revised = service.update_payment(admin, key, amount=8)
    assert len(revised.allocations) == 1
    assert ledger.get_assessment_by_uuid(w["assess_tenant"].public_uuid, organization_id=org_id).amount_paid == 0
    assert ledger.get_assessment_by_uuid(earlier.public_uuid, organization_id=org_id).amount_paid == 8
    service.remove_payment_allocation(admin, key, revised.allocations[0].allocation.public_uuid)
    assert ledger.get_assessment_by_uuid(earlier.public_uuid, organization_id=org_id).status == "unpaid"
    assert ledger.get_statement_by_uuid(statement.public_uuid, organization_id=org_id).status == "issued"


def test_replay_is_scoped_to_creator_and_operation_and_checks_target_payload(payment_world, monkeypatch):
    service, ledger, rent, w = payment_world
    older, _ = _issue_rent(rent, w["lp1"], 11)
    request = dict(
        lease_uuid=w["lease1"].public_uuid, amount=100, target_type="rent", idempotency_key="two-targets",
        selected_amounts={older.public_uuid: 40, w["charge"].public_uuid: 60},
    )
    receipt = service.record_payment(w["owner1"], **request)
    monkeypatch.setattr(service._iam_repo, "list_audit_logs", lambda *args, **kwargs: pytest.fail("unbounded replay"))
    assert service.record_payment(w["owner1"], **request).idempotent_replay
    with pytest.raises(SiloAccessDeniedError):
        service.record_payment(w["org_admin"], **request)
    with pytest.raises(PaymentConflictError):
        service.record_payment(w["owner1"], **dict(
            request, selected_amounts={older.public_uuid: 60, w["charge"].public_uuid: 40},
        ))
    quick = service.record_payment(w["owner1"], **request, audit_action="quick_payment_recorded")
    assert quick.payment.public_uuid != receipt.payment.public_uuid
    assert len(ledger.list_payments(w["bld1"].id, organization_id=older.organization_id)) == 2


@pytest.mark.parametrize("race", ["same_payment", "same_balance", "same_key", "different_payload"])
def test_concurrent_payment_writes_use_one_transaction(tmp_path: Path, race: str):
    engine = create_engine(f"sqlite:///{(tmp_path / 'race.db').as_posix()}", connect_args={"timeout": 15})

    @event.listens_for(engine, "connect")
    def sqlite_settings(connection, _):
        if engine.dialect.name == "sqlite":
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")

    try:
        IamOrganization.metadata.create_all(engine)
        with Session(engine) as session, session.begin():
            org = IamOrganization(name="Payment concurrency")
            session.add(org)
            session.flush()
            service, ledger, buildings, iam, passwords = _make_services(session)
            w = _seed_payment_world(buildings, ledger, iam, passwords, org=org)
            ids = [
                service.record_payment(w["tenant1"], **_rent_request(w, amount=400)).payment.public_uuid
                for _ in range(2 if race == "same_balance" else 1)
            ]
        barrier = Barrier(2, timeout=15)

        def run(index):
            with Session(engine) as session:
                service, ledger, *_ = _make_services(session)
                uuid = ids[index % len(ids)]
                # Both sessions have already observed the old status before the write.
                assert ledger.get_payment_by_uuid(uuid, organization_id=w["lp1"].organization_id).verification_status == "pending_review"
                barrier.wait()
                try:
                    if race in {"same_key", "different_payload"}:
                        amount = 100 + (index if race == "different_payload" else 0)
                        result = service.record_payment(w["owner1"], **_rent_request(w, amount=amount, idempotency_key="race"))
                    else:
                        result = service.verify_payment(w["owner1"], uuid)
                    session.commit()
                    return "replayed" if result.idempotent_replay else "saved"
                except PaymentConflictError:
                    session.rollback()
                    return "conflict"

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = sorted(pool.map(run, range(2)))
        assert outcomes == (["replayed", "saved"] if race == "same_key" else ["conflict", "saved"])
        with Session(engine) as session:
            _, ledger, _, iam, _ = _make_services(session)
            org_id = w["lp1"].organization_id
            verified = ledger.list_payments(w["bld1"].id, organization_id=org_id, verification_status="verified")
            assert len(verified) == 1
            if race in {"same_balance", "same_payment"}:
                assert len(iam.list_audit_logs(org_id, action="payment_verified")) == 1
    finally:
        engine.dispose()


def test_rent_installments_use_only_verified_allocations(payment_world):
    service, ledger, rent, w = payment_world
    charge = w["charge"]
    request = dict(lease_uuid=w["lease1"].public_uuid, target_type="rent", target_uuid=charge.public_uuid)
    pending = service.record_payment(w["tenant1"], amount="600", **request)
    assert pending.payment.verification_status == "pending_review"
    previous = Decimal(0)
    for amount, balance, code in (
        (200, 400, "first_installment"),
        (150, 250, "additional_installment"),
        (250, 0, "final_settlement"),
    ):
        receipt = service.record_payment(w["owner1"], amount=amount, **request)
        line, = receipt.allocations
        assert line.allocation.rent_charge_payer_id == w["share"].id
        label = resolve_rent_installment_label(charge.amount_due, previous, line.allocation.allocated_amount)
        assert (label.code, label.remaining_balance) == (code, balance)
        previous += amount
        with pytest.raises(PaymentValidationError):
            service.record_payment(w["owner1"], amount=balance + 1, **request)
        if balance:
            plan = _plan_rent(ledger, rent, w, balance, target_uuid=charge.public_uuid)
            assert plan.lines[0].record.allocated_amount == balance
    service.reject_payment(w["owner1"], pending.payment.public_uuid, reason="Duplicate declaration")
    with pytest.raises(PaymentValidationError):
        service.record_payment(w["owner1"], amount="0.01", **request)


def test_record_explicit_credit_and_selected_periods_with_replay(payment_world, db_session):
    service, ledger, rent, w = payment_world
    older, _ = _issue_rent(rent, w["lp1"], 11)
    newer = w["charge"]
    request = dict(
        lease_uuid=w["lease1"].public_uuid, target_type="rent", amount="1250",
        selected_amounts={newer.public_uuid: "600", older.public_uuid: "600"},
        idempotency_key="two-cycles",
    )
    with pytest.raises(PaymentValidationError):
        service.record_payment(w["owner1"], **request)
    receipt = service.record_payment(w["owner1"], credit_amount="50", **request)
    payment = receipt.payment
    saved = ledger.list_allocations_for_payment(payment.id, organization_id=payment.organization_id)
    assert payment.amount_base - sum(a.allocated_amount for a in saved) == Decimal("50")
    assert [(a.target_uuid, a.allocation.allocated_amount) for a in receipt.allocations] == [
        (older.public_uuid, 600), (newer.public_uuid, 600),
    ]
    log, = SQLAlchemyIAMRepository(db_session).list_audit_logs(payment.organization_id, action="payment_recorded")
    assert log.new_value_json["credit_amount"] == "50.00"
    replay = service.record_payment(w["owner1"], credit_amount=50, **request)
    assert replay.idempotent_replay and replay.allocations == receipt.allocations
    with pytest.raises(PaymentConflictError):
        service.record_payment(w["owner1"], credit_amount="51", **request)
    with pytest.raises(PaymentValidationError):
        service.record_payment(w["owner1"], lease_uuid=w["lease1"].public_uuid, target_type="rent", amount="0.01")


def test_service_rejects_fractional_minor_units_and_wrong_payer(payment_world):
    service, _, _, w = payment_world
    request = dict(apartment_uuid=w["apt1"].public_uuid, target_type="common_charge_assessment")
    for fields in ({"amount": "1.001"}, {"amount": 1, "credit_amount": "0.001"}, {"amount": 1, "credit_amount": -1}):
        with pytest.raises(PaymentValidationError):
            service.record_payment(w["org_admin"], **request, **fields)
    with pytest.raises(SiloAccessDeniedError):
        service.record_payment(
            w["org_admin"], **request, amount=10, unit_owner_uuid=w["owner1_rec"].public_uuid,
            target_uuid=w["assess_tenant"].public_uuid,
        )
    payment = service.record_payment(
        w["org_admin"], **request, amount=60, unit_owner_uuid=w["owner1_rec"].public_uuid,
    )
    assert [a.target_uuid for a in payment.allocations] == [w["assess_owner"].public_uuid]


def test_common_charge_collection_requires_building_write_for_owner_assessments(payment_world):
    service, ledger, _, w = payment_world
    apartment = w["apt1"]
    assessment = w["assess_owner"]
    request = {
        "apartment_uuid": apartment.public_uuid,
        "amount": "60.00",
        "unit_owner_uuid": w["owner1_rec"].public_uuid,
        "year": 2026,
        "month": 12,
    }
    for allocation in (
        {"target_type": "common_charge_assessment", "target_uuid": assessment.public_uuid},
        {"target_type": "common_charge_assessment", "selected_amounts": {assessment.public_uuid: "60.00"}},
        {"target_type": "mixed", "selected_amounts": {assessment.public_uuid: "60.00"}},
        {"target_type": "mixed"},
    ):
        with pytest.raises(SiloAccessDeniedError):
            service.record_payment(w["owner1"], **request, **allocation)
    assert ledger.list_payments(w["bld1"].id, organization_id=apartment.organization_id) == []

    receipt = service.record_payment(
        w["b1_admin"], **request, target_type="common_charge_assessment", target_uuid=assessment.public_uuid,
    )
    assert receipt.payment.verification_status == "verified"
    assert receipt.allocations[0].target_uuid == assessment.public_uuid


def test_three_decimal_rent_payment_round_trip_and_replay(payment_world, db_session):
    service, ledger, rent, w = payment_world
    building = w["bld1"]
    SQLAlchemyBuildingRepository(db_session).update_building(
        replace(building, base_currency="KWD"), organization_id=building.organization_id,
    )
    charge, _ = _issue_rent(rent, w["lp1"], 11, currency="KWD", amount=Decimal("1.005"))
    request = dict(
        lease_uuid=w["lease1"].public_uuid, target_type="rent", target_uuid=charge.public_uuid, currency="KWD",
    )
    first = service.record_payment(w["owner1"], **request, amount="1.004", idempotency_key="kwd-rent")
    replay = service.record_payment(w["owner1"], **request, amount="1.004", idempotency_key="kwd-rent")
    assert replay.idempotent_replay and replay.allocations == first.allocations
    assert replay.allocations[0].allocation.allocated_amount == Decimal("1.004")
    with pytest.raises(PaymentValidationError):
        service.record_payment(w["owner1"], **request, amount="0.002")
    last = service.record_payment(w["owner1"], **request, amount="0.001")
    payment = ledger.get_payment_by_uuid(last.payment.public_uuid, organization_id=building.organization_id)
    assert payment.amount_base == Decimal("0.001")


def test_fifo_and_exact_amounts_respect_settlements_credit_and_currency(payment_world):
    service, ledger, rent, w = payment_world
    payer = w["lp1"]
    november, share = _issue_rent(rent, payer, 11)
    foreign, _ = _issue_rent(rent, payer, 10, currency="USD")
    rent.create_settlement(RentSettlementRecord(
        organization_id=payer.organization_id, rent_charge_payer_id=share.id, amount=Decimal("100"),
        settlement_type="historical", reason="Settled before import", effective_at=FIXED_NOW,
    ))
    with pytest.raises(PaymentValidationError, match="currenc"):
        _plan_rent(ledger, rent, w, 10, target_uuid=foreign.public_uuid)
    with pytest.raises(PaymentValidationError):
        _plan_rent(ledger, rent, w, 501, target_uuid=november.public_uuid)
    with pytest.raises(PaymentValidationError):
        _plan_rent(ledger, rent, w, 1101)
    plan = _plan_rent(ledger, rent, w, 1125, credit_amount=Decimal("25"))
    assert [line.record.allocated_amount for line in plan.lines] == [500, 600]
    assert sum(line.record.allocated_amount for line in plan.lines) + plan.credit_amount == 1125
    chosen = {w["charge"].public_uuid: Decimal("60"), november.public_uuid: Decimal("40")}
    explicit = _plan_rent(ledger, rent, w, 100, selected_amounts=chosen)
    assert {line.target_uuid: line.record.allocated_amount for line in explicit.lines} == chosen
    with pytest.raises(PaymentValidationError):
        _plan_rent(ledger, rent, w, 101, selected_amounts=chosen)
    with pytest.raises(SiloAccessDeniedError):
        _plan_rent(ledger, rent, w, 100, selected_amounts={w["assess_tenant"].public_uuid: Decimal("100")})
    receipt = service.record_payment(
        w["owner1"], lease_uuid=w["lease1"].public_uuid, target_type="rent", year=2026, month=12, amount=650,
    )
    assert [(a.allocation.billing_month, a.allocation.allocated_amount) for a in receipt.allocations] == [
        (11, 500), (12, 150),
    ]
    assert [line.record.allocated_amount for line in _plan_rent(ledger, rent, w, 450).lines] == [450]


def test_mixed_never_spills_into_bills_rent_or_another_payer(payment_world):
    service, ledger, _, w = payment_world
    apt = w["apt1"]
    for target_type in ("mixed", "common_charge_assessment", "specific_bill"):
        with pytest.raises(PaymentValidationError):
            service.record_payment(w["tenant1"], apartment_uuid=apt.public_uuid, target_type=target_type, amount=101)
    assert ledger.list_payments(apt.building_id, organization_id=apt.organization_id) == []
    payment = service.record_payment(w["tenant1"], apartment_uuid=apt.public_uuid, amount=100)
    assert payment.payment.payment_domain == "common_charges"
    assert [line.target_uuid for line in payment.allocations] == [w["assess_tenant"].public_uuid]


def test_common_charge_fifo_preserves_last_cent_and_month_cutoff(payment_world):
    service, ledger, _, w = payment_world
    apt, payer = w["apt1"], w["lp1"]
    stmt = ledger.get_or_create_statement(
        apt.building_id, 2026, 11, organization_id=apt.organization_id, currency="EUR",
    )
    ledger.update_statement_status(stmt.public_uuid, "issued", organization_id=apt.organization_id)
    earlier = ledger.create_assessment(CommonChargeAssessmentRecord(
        organization_id=apt.organization_id, statement_id=stmt.id, apartment_id=apt.id,
        lease_id=payer.lease_id, lease_payer_id=payer.id, amount_due=Decimal("10.01"),
    ))
    request = dict(apartment_uuid=apt.public_uuid, target_type="common_charge_assessment", year=2026)
    with pytest.raises(PaymentValidationError):
        service.record_payment(w["b1_admin"], month=11, amount=11, **request)
    service.record_payment(w["b1_admin"], month=11, amount=10, **request)
    payment = service.record_payment(w["b1_admin"], month=12, amount=1, **request)
    assert [(a.target_uuid, a.allocation.allocated_amount) for a in payment.allocations] == [
        (earlier.public_uuid, Decimal("0.01")), (w["assess_tenant"].public_uuid, Decimal("0.99")),
    ]


def test_rent_fifo_requires_unambiguous_payer_and_excludes_other_leases(payment_world):
    service, ledger, rent, w = payment_world
    buildings = SQLAlchemyBuildingRepository(ledger.session)
    payer = w["lp1"]
    second = buildings.create_lease_payer(LeasePayerRecord(
        organization_id=payer.organization_id, lease_id=payer.lease_id,
        payer_name="Second payer", payer_role="co_tenant", charge_category="rent",
        split_type="percentage", split_value=Decimal("100"),
    ))
    _issue_rent(rent, second, 11)
    request = dict(lease_uuid=w["lease1"].public_uuid, target_type="rent", month=12, year=2026)
    with pytest.raises(PaymentValidationError):
        service.record_payment(w["owner1"], amount=650, **request)
    with pytest.raises(PaymentValidationError):
        service.record_payment(w["owner1"], amount=650, lease_payer_uuid=payer.public_uuid, **request)
    receipt = service.record_payment(w["tenant1"], amount=100, **request)
    assert [a.target_uuid for a in receipt.allocations] == [w["charge"].public_uuid]
    other, = buildings.list_lease_payers(w["lease2"].id, organization_id=payer.organization_id)
    foreign, _ = _issue_rent(rent, other, 11)
    with pytest.raises(SiloAccessDeniedError):
        _plan_rent(ledger, rent, w, 10, selected_amounts={foreign.public_uuid: Decimal("10")})


@pytest.mark.parametrize("change", [
    {"domain": "private_bill"}, {"lease_id": 2}, {"lease_payer_id": 3}, {"currency": "USD"},
])
def test_fifo_cannot_cross_payment_scope(change):
    target = PaymentTargetBalance("a", date(2026, 11, 1), Decimal("50"), "EUR", "rent", 1, 2)
    other = replace(target, target_uuid="b", **change)
    with pytest.raises(EngineValidationError):
        allocate_payment(Decimal("75"), [target, other], currency="EUR")


@pytest.mark.parametrize(("currency", "unit"), [("JPY", "1"), ("EUR", "0.01"), ("KWD", "0.001")])
def test_payment_precision_and_explicit_credit(currency, unit):
    minor = Decimal(unit)
    target = PaymentTargetBalance("a", date(2026, 11, 1), minor, currency, "rent", 1, 2)
    assert allocate_payment(minor * 2, [target], currency=currency, credit_amount=minor) == {"a": minor}
    for credit in (-minor, minor / 10, minor * 2):
        with pytest.raises(EngineValidationError):
            allocate_payment(minor * 2, [target], currency=currency, credit_amount=credit)
    with pytest.raises(EngineValidationError):
        allocate_payment(minor / 10, [target], currency=currency)


def test_targeted_expense_allocation_payment_for_roommates_and_offset_preservation(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Support targeted expense_allocation_id payments per roommate and preserve prior offsets."""
    from app.services import ExpenseService

    pmt_svc, l_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session)
    exp_svc = ExpenseService(
        ledger_repo=l_repo, building_repo=b_repo, iam_repo=iam_repo, now_fn=lambda: FIXED_NOW
    )
    bld = b_repo.create_building(BuildingRecord(organization_id=default_org.id, name="Πανόρμου 3", base_currency="EUR"))
    assert bld.id is not None
    apt = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1"))
    assert apt.id is not None

    _, org_admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="oa@ea.gr", role="org_admin")
    _, bld_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="ba@ea.gr", role="building_admin", scope_type="building", scope_id=bld.id
    )
    u_a, tenant_a = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="ta@ea.gr", role="tenant", scope_type="unit", scope_id=apt.id
    )
    u_b, tenant_b = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="tb@ea.gr", role="tenant", scope_type="unit", scope_id=apt.id
    )
    lease = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt.id, tenant_name="Συγκάτοικος Α",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("600.00"), is_active=True,
        )
    )
    assert lease.id is not None
    lp_a = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, user_id=u_a.id,
            payer_name="Συγκάτοικος Α", payer_role="primary_tenant", charge_category="all",
            split_type="percentage", split_value=Decimal("60.00"),
        )
    )
    lp_b = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, user_id=u_b.id,
            payer_name="Συγκάτοικος Β", payer_role="co_tenant", charge_category="all",
            split_type="percentage", split_value=Decimal("40.00"),
        )
    )
    owner_u, _ = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="own@ea.gr", role="unit_owner", scope_type="unit", scope_id=apt.id
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt.id, user_id=owner_u.id,
            owner_name="Ιδιοκτήτης Α1", ownership_share_pct=Decimal("100.00"), ownership_type="full_ownership",
        )
    )

    exp_view = exp_svc.create_expense(
        org_admin,
        building_uuid=bld.public_uuid,
        apartment_uuid=apt.public_uuid,
        lease_uuid=lease.public_uuid,
        title="Κοινή επισκευή συγκατοίκων",
        collection_mode="standalone",
        status="issued",
        silo="ownership",
        payer_responsibility="tenant",
        billing_year=2026,
        billing_month=12,
        bill_date=date(2026, 12, 5),
        amount_base=Decimal("100.00"),
    )
    ea_by_payer = {ea.lease_payer_id: ea for ea in exp_view.allocations}
    ea_a, ea_b = ea_by_payer[lp_a.id], ea_by_payer[lp_b.id]
    assert ea_a.amount_due == Decimal("60.00")
    assert ea_b.amount_due == Decimal("40.00")

    # Ambiguous bill-level payment without lease_payer_uuid fails; roommate cannot pay sibling's allocation
    with pytest.raises(PaymentValidationError):
        pmt_svc.record_payment(
            org_admin, apartment_uuid=apt.public_uuid, target_type="specific_bill",
            target_uuid=exp_view.bill.public_uuid, amount="100.00",
        )
    with pytest.raises(SiloAccessDeniedError):
        pmt_svc.record_payment(
            tenant_a, apartment_uuid=apt.public_uuid, target_type="specific_bill",
            target_uuid=ea_b.public_uuid, amount="40.00",
        )
    with pytest.raises(SiloAccessDeniedError):
        pmt_svc.record_payment(
            bld_admin, apartment_uuid=apt.public_uuid, target_type="specific_bill",
            target_uuid=ea_a.public_uuid, amount="60.00",
        )

    # Tenant A pays partial amount against their targeted expense_allocation -> pending_review
    p_a = pmt_svc.record_payment(
        tenant_a,
        apartment_uuid=apt.public_uuid,
        target_type="specific_bill",
        target_uuid=ea_a.public_uuid,
        amount="25.00",
        payment_date=date(2026, 12, 10),
        idempotency_key="ea-a-1",
    )
    assert p_a.payment.verification_status == "pending_review"
    assert p_a.allocations[0].allocation.expense_allocation_id == ea_a.id
    assert p_a.allocations[0].expense_allocation_uuid == ea_a.public_uuid
    assert p_a.allocations[0].expense_bill_uuid == exp_view.bill.public_uuid
    assert l_repo.get_expense_allocation_by_uuid(ea_a.public_uuid, organization_id=default_org.id).status == "unpaid"

    # Org admin verifies -> ea_a becomes partially_paid (25/60); ea_b remains unpaid
    verified_a = pmt_svc.verify_payment(org_admin, p_a.payment.public_uuid)
    assert verified_a.allocations[0].expense_allocation_uuid == ea_a.public_uuid
    ea_a_mid = l_repo.get_expense_allocation_by_uuid(ea_a.public_uuid, organization_id=default_org.id)
    assert ea_a_mid is not None and ea_a_mid.amount_paid == Decimal("25.00") and ea_a_mid.status == "partially_paid"
    assert l_repo.get_expense_allocation_by_uuid(ea_b.public_uuid, organization_id=default_org.id).amount_paid == Decimal("0.00")

    # Tenant A cannot pay more than remaining 35.00 on ea_a
    with pytest.raises(PaymentValidationError):
        pmt_svc.record_payment(
            tenant_a, apartment_uuid=apt.public_uuid, target_type="specific_bill",
            target_uuid=ea_a.public_uuid, amount="36.00",
        )

    # Reverse payment -> ea_a returns to 0.00 / unpaid
    pmt_svc.reverse_payment(org_admin, p_a.payment.public_uuid, reason="Chargeback")
    ea_a_rev = l_repo.get_expense_allocation_by_uuid(ea_a.public_uuid, organization_id=default_org.id)
    assert ea_a_rev is not None and ea_a_rev.amount_paid == Decimal("0.00") and ea_a_rev.status == "unpaid"

    # Simulate an existing Move-Out offset (10.00) on ea_b, then pay remaining 30.00 directly, then edit/unlink
    l_repo.update_expense_allocation_settlement(
        ea_b.public_uuid, amount_paid=Decimal("10.00"), status="partially_paid", organization_id=default_org.id
    )
    with pytest.raises(PaymentValidationError):
        pmt_svc.record_payment(
            org_admin, apartment_uuid=apt.public_uuid, target_type="specific_bill",
            target_uuid=ea_b.public_uuid, amount="31.00",
        )
    p_b = pmt_svc.record_payment(
        org_admin, apartment_uuid=apt.public_uuid, target_type="specific_bill",
        selected_amounts={ea_b.public_uuid: Decimal("30.00")}, amount="30.00",
        payment_date=date(2026, 12, 12),
    )
    ea_b_paid = l_repo.get_expense_allocation_by_uuid(ea_b.public_uuid, organization_id=default_org.id)
    assert ea_b_paid is not None and ea_b_paid.amount_paid == Decimal("40.00") and ea_b_paid.status == "paid"

    # Update payment amount down to 20.00 -> ea_b preserves the 10.00 offset + 20.00 cash = 30.00
    edited = pmt_svc.update_payment(org_admin, p_b.payment.public_uuid, amount="20.00")
    ea_b_edit = l_repo.get_expense_allocation_by_uuid(ea_b.public_uuid, organization_id=default_org.id)
    assert ea_b_edit is not None and ea_b_edit.amount_paid == Decimal("30.00") and ea_b_edit.status == "partially_paid"

    pmt_svc.remove_payment_allocation(org_admin, p_b.payment.public_uuid, edited.allocations[0].allocation.public_uuid)
    ea_b_unlinked = l_repo.get_expense_allocation_by_uuid(ea_b.public_uuid, organization_id=default_org.id)
    assert ea_b_unlinked is not None and ea_b_unlinked.amount_paid == Decimal("10.00") and ea_b_unlinked.status == "partially_paid"


def test_oil_move_in_payment_verify_and_reverse_syncs_reserve_fund_contributions(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Verified oil_move_in payments create ReserveFundEntry(contribution) and reversals remove them."""
    from app.domain.building import AllocationProfileRecord, AllocationProfileShareRecord, OilPurchaseRecord
    from app.services import OilSettlementService

    pmt_svc, l_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session)
    oil_settle_svc = OilSettlementService(
        building_repo=b_repo, ledger_repo=l_repo, iam_repo=iam_repo, now_fn=lambda: FIXED_NOW
    )
    bld = b_repo.create_building(
        BuildingRecord(
            organization_id=default_org.id, name="Λένορμαν 12", country_code="GR", base_currency="EUR",
            module_overrides={"has_oil_tank": True}, initial_reserve_fund=Decimal("100.00"),
        )
    )
    assert bld.id is not None
    apt = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1"))
    assert apt.id is not None
    b_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id, building_id=bld.id, name="Θέρμανση", code="heating", is_default=True,
            shares=(AllocationProfileShareRecord(apartment_id=apt.id, share_value=Decimal("500.0000")),),
        )
    )
    b_repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=default_org.id, building_id=bld.id, purchase_date=date(2026, 11, 1),
            liters=Decimal("500.00"), price_per_liter=Decimal("1.0000"), total_cost=Decimal("500.00"),
            billing_year=2026, billing_month=11, remaining_liters=Decimal("500.00"),
        )
    )

    _, b1_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="b1oil@pay.gr", role="building_admin",
        scope_type="building", scope_id=bld.id,
    )
    owner_u, owner = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="ownoil@pay.gr", role="unit_owner",
        scope_type="unit", scope_id=apt.id,
    )
    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt.id, user_id=owner_u.id,
            owner_name="Ιδιοκτήτης", ownership_share_pct=Decimal("100.00"), ownership_type="full_ownership",
        )
    )
    t1_u, tenant1 = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="t1oil@pay.gr", role="tenant",
        scope_type="unit", scope_id=apt.id,
    )
    t2_u, tenant2 = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="t2oil@pay.gr", role="tenant",
        scope_type="unit", scope_id=apt.id,
    )
    lease = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt.id, tenant_name="Ένοικος Α",
            start_date=date(2026, 12, 1), monthly_rent=Decimal("600.00"), is_active=True,
        )
    )
    assert lease.id is not None
    lp1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, user_id=t1_u.id,
            payer_name="Ένοικος Α", payer_role="primary_tenant", charge_category="all",
            split_type="percentage", split_value=Decimal("50.00"),
        )
    )
    lp2 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, user_id=t2_u.id,
            payer_name="Ένοικος Β", payer_role="co_tenant", charge_category="all",
            split_type="percentage", split_value=Decimal("50.00"),
        )
    )

    preview = oil_settle_svc.preview_move_in(
        b1_admin, bld.public_uuid, lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 1), remaining_liters=Decimal("100.00"), share_pct=Decimal("100.00"),
    )
    move_in = oil_settle_svc.confirm_move_in(
        b1_admin, bld.public_uuid, lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 1), remaining_liters=Decimal("100.00"), share_pct=Decimal("100.00"),
        preview_fingerprint=preview.fingerprint,
    )
    assert move_in.expense_bill_uuid is not None
    move_in_bill = l_repo.get_expense_bill_by_uuid(move_in.expense_bill_uuid, organization_id=default_org.id)
    assert move_in_bill is not None and move_in_bill.id is not None
    if move_in_bill.status != "issued":
        move_in_bill = l_repo.update_expense_bill(
            replace(move_in_bill, status="issued", issued_at=FIXED_NOW), organization_id=default_org.id
        )
        assert move_in_bill is not None and move_in_bill.id is not None
    eas = {
        ea.lease_payer_id: ea
        for ea in l_repo.list_expense_allocations(organization_id=default_org.id, expense_bill_id=move_in_bill.id)
    }
    ea1, ea2 = eas[lp1.id], eas[lp2.id]
    assert ea1.amount_due == Decimal("50.00") and ea2.amount_due == Decimal("50.00")

    # Unit owner without BUILDING_SILO cannot record or verify BUILDING_SILO oil_move_in payments
    with pytest.raises(SiloAccessDeniedError):
        pmt_svc.record_payment(
            owner, apartment_uuid=apt.public_uuid, target_type="specific_bill",
            target_uuid=ea1.public_uuid, amount="50.00",
        )

    # Tenant 1 submits pending_review payment -> no reserve entry yet
    pending = pmt_svc.record_payment(
        tenant1, apartment_uuid=apt.public_uuid, target_type="specific_bill",
        target_uuid=ea1.public_uuid, amount="50.00", payment_date=date(2026, 12, 3),
    )
    assert pending.payment.verification_status == "pending_review"
    assert b_repo.list_reserve_fund_entries(organization_id=default_org.id, building_id=bld.id) == []

    # Unit owner cannot verify BUILDING_SILO oil_move_in payment; building_admin CAN
    with pytest.raises(SiloAccessDeniedError):
        pmt_svc.verify_payment(owner, pending.payment.public_uuid)

    verified = pmt_svc.verify_payment(b1_admin, pending.payment.public_uuid)
    assert verified.payment.verification_status == "verified"
    entries = b_repo.list_reserve_fund_entries(
        organization_id=default_org.id, building_id=bld.id, payment_id=verified.payment.id
    )
    assert len(entries) == 1
    assert entries[0].entry_type == "contribution"
    assert entries[0].source_type == "oil_move_in"
    assert entries[0].party_type == "tenant"
    assert entries[0].amount == Decimal("50.00")
    assert entries[0].entry_date == date(2026, 12, 3)
    assert entries[0].oil_tank_settlement_id == move_in.settlement.id
    assert entries[0].lease_payer_id == lp1.id
    assert oil_settle_svc.get_reserve_fund_summary(b1_admin, bld.public_uuid).balance.closing_balance == Decimal("150.00")

    # Reversing verified payment removes the ReserveFundEntry(contribution) and reopens ea1
    pmt_svc.reverse_payment(b1_admin, verified.payment.public_uuid, reason="Payment bounced")
    assert b_repo.list_reserve_fund_entries(organization_id=default_org.id, building_id=bld.id) == []
    assert l_repo.get_expense_allocation_by_uuid(ea1.public_uuid, organization_id=default_org.id).status == "unpaid"
    assert oil_settle_svc.get_reserve_fund_summary(b1_admin, bld.public_uuid).balance.closing_balance == Decimal("100.00")

    # Direct verified payment by building_admin on ea2 creates ReserveFundEntry immediately; update/unlink syncs it
    direct = pmt_svc.record_payment(
        b1_admin, apartment_uuid=apt.public_uuid, target_type="specific_bill",
        target_uuid=ea2.public_uuid, amount="50.00", payment_date=date(2026, 12, 5),
    )
    assert oil_settle_svc.get_reserve_fund_summary(b1_admin, bld.public_uuid).balance.closing_balance == Decimal("150.00")

    edited = pmt_svc.update_payment(
        b1_admin, direct.payment.public_uuid, amount="35.00", payment_date=date(2026, 12, 6)
    )
    entries_after_edit = b_repo.list_reserve_fund_entries(
        organization_id=default_org.id, payment_id=direct.payment.id
    )
    assert len(entries_after_edit) == 1
    assert entries_after_edit[0].amount == Decimal("35.00")
    assert entries_after_edit[0].entry_date == date(2026, 12, 6)
    assert oil_settle_svc.get_reserve_fund_summary(b1_admin, bld.public_uuid).balance.closing_balance == Decimal("135.00")

    pmt_svc.remove_payment_allocation(b1_admin, direct.payment.public_uuid, edited.allocations[0].allocation.public_uuid)
    assert b_repo.list_reserve_fund_entries(organization_id=default_org.id, payment_id=direct.payment.id) == []
    assert oil_settle_svc.get_reserve_fund_summary(b1_admin, bld.public_uuid).balance.closing_balance == Decimal("100.00")
    assert tenant2 is not None

    # Move-Out refund bill (entry_direction='refund') cannot be targeted as an incoming payment
    prev_out = oil_settle_svc.preview_move_out(
        b1_admin, bld.public_uuid, lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 20), remaining_liters=Decimal("40.00"), allow_offset=False,
    )
    move_out = oil_settle_svc.confirm_move_out(
        b1_admin, bld.public_uuid, lease_uuid=lease.public_uuid,
        settlement_date=date(2026, 12, 20), remaining_liters=Decimal("40.00"), allow_offset=False,
        preview_fingerprint=prev_out.fingerprint,
    )
    assert move_out.expense_bill_uuid is not None
    with pytest.raises(SiloAccessDeniedError):
        pmt_svc.record_payment(
            b1_admin, apartment_uuid=apt.public_uuid, target_type="specific_bill",
            target_uuid=move_out.expense_bill_uuid, amount="10.00",
        )


def test_distinct_actual_payer_and_cross_apartment_denial(payment_world, db_session: Session) -> None:
    """Step 22: distinct actual_payer allowed in scope; cross-apartment obligor/target denied."""
    from app.services._payment_auth import authorize_payment_targets

    service, ledger, rent, w = payment_world
    buildings = SQLAlchemyBuildingRepository(db_session)
    bld1, apt1, apt2 = w["bld1"], w["apt1"], w["apt2"]
    org_id = apt1.organization_id
    lp1, lp2 = w["lp1"], buildings.list_lease_payers(w["lease2"].id, organization_id=org_id, active_only=False)[0]
    assess_tenant = w["assess_tenant"]

    # Third-party agency pays on behalf of lp1 for apt1 assessment -> ALLOWED
    pmt_third_party = ledger.create_payment(PaymentRecord(
        organization_id=org_id, building_id=bld1.id, apartment_id=apt1.id,
        payment_domain="common_charges", idempotency_operation="payment_recorded",
        lease_id=w["lease1"].id, lease_payer_id=lp1.id, payer_type="third_party",
        payment_date=date(2026, 12, 14), amount_base=Decimal("100.00"), base_currency="EUR",
        verification_status="pending_review",
        actual_payer=ActualPayerRef(display_name="Επίδομα Στέγασης", party_kind="benefit_agency", reference="REF-77"),
    ))
    alloc_ok = ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id, payment_id=pmt_third_party.id, target_type="common_charge_assessment",
        payment_domain="common_charges", common_charge_assessment_id=assess_tenant.id,
        lease_payer_id=lp1.id, billing_year=2026, billing_month=12, allocated_amount=Decimal("100.00"),
    ))
    verified = service.verify_payment(w["b1_admin"], pmt_third_party.public_uuid)
    assert verified.payment.verification_status == "verified"
    assert verified.payment.actual_payer is not None
    assert verified.payment.actual_payer.display_name == "Επίδομα Στέγασης"
    assert verified.payment.lease_payer_id == lp1.id

    # Cross-apartment actual_payer.lease_payer_id (lp2 from apt2) -> DENIED
    bad_actual_payer = replace(
        pmt_third_party,
        actual_payer=ActualPayerRef(display_name="Άλλο διαμέρισμα", party_kind="third_party", lease_payer_id=lp2.id),
    )
    with pytest.raises(SiloAccessDeniedError):
        authorize_payment_targets(
            actor=w["b1_admin"], payment=bad_actual_payer, allocations=(alloc_ok,),
            building=bld1, apartment=apt1, policy_engine=service._policy_engine,
            ledger_repo=ledger, building_repo=buildings, rent_repo=rent,
            now=FIXED_NOW, ip_address=None, actor_user_id=None,
        )

    # Mismatched party_kind='obligor' pointing to a different lease_payer -> DENIED
    other_lp1 = buildings.create_lease_payer(LeasePayerRecord(
        organization_id=org_id, lease_id=w["lease1"].id, payer_name="Συγκάτοικος",
        payer_role="co_tenant", charge_category="all", split_type="percentage", split_value=Decimal("0.00"),
    ))
    mismatched_obligor = replace(
        pmt_third_party,
        actual_payer=ActualPayerRef(display_name="Άλλος", party_kind="obligor", lease_payer_id=other_lp1.id),
    )
    with pytest.raises(SiloAccessDeniedError):
        authorize_payment_targets(
            actor=w["b1_admin"], payment=mismatched_obligor, allocations=(alloc_ok,),
            building=bld1, apartment=apt1, policy_engine=service._policy_engine,
            ledger_repo=ledger, building_repo=buildings, rent_repo=rent,
            now=FIXED_NOW, ip_address=None, actor_user_id=None,
        )

    # Allocation targeting apt2 attached to a payment for apt1 -> DENIED atomically
    stmt = w["stmt"]
    assess_apt2 = ledger.create_assessment(CommonChargeAssessmentRecord(
        organization_id=org_id, statement_id=stmt.id, apartment_id=apt2.id,
        lease_id=w["lease2"].id, lease_payer_id=lp2.id, payer_responsibility="tenant",
        amount_due=Decimal("50.00"), status="unpaid",
    ))
    pmt_cross = ledger.create_payment(PaymentRecord(
        organization_id=org_id, building_id=bld1.id, apartment_id=apt1.id,
        payment_domain="common_charges", idempotency_operation="payment_recorded",
        lease_id=w["lease1"].id, lease_payer_id=lp1.id, payer_type="tenant",
        payment_date=date(2026, 12, 14), amount_base=Decimal("50.00"), base_currency="EUR",
        verification_status="pending_review",
    ))
    ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id, payment_id=pmt_cross.id, target_type="common_charge_assessment",
        payment_domain="common_charges", common_charge_assessment_id=assess_apt2.id,
        lease_payer_id=lp2.id, billing_year=2026, billing_month=12, allocated_amount=Decimal("50.00"),
    ))
    with pytest.raises(SiloAccessDeniedError):
        service.verify_payment(w["org_admin"], pmt_cross.public_uuid)
    assert ledger.get_payment_by_uuid(pmt_cross.public_uuid, organization_id=org_id).verification_status == "pending_review"
    assert ledger.get_assessment_by_uuid(assess_apt2.public_uuid, organization_id=org_id).status == "unpaid"


def test_combined_payment_dual_silo_and_expired_role_rejection(payment_world, db_session: Session) -> None:
    """Step 22: combined receipt requires dual-silo rights; expired role rejects entire request atomically."""
    service, ledger, rent, w = payment_world
    iam = SQLAlchemyIAMRepository(db_session)
    bld1, apt1, owner1_user, owner1_rec = w["bld1"], w["apt1"], w["owner1_user"], w["owner1_rec"]
    org_id = apt1.organization_id
    assess_tenant = w["assess_tenant"]
    share = w["share"]
    charge = w["charge"]

    pmt = ledger.create_payment(PaymentRecord(
        organization_id=org_id, building_id=bld1.id, apartment_id=apt1.id,
        payment_domain="combined", idempotency_operation="payment_recorded",
        lease_id=w["lease1"].id, lease_payer_id=w["lp1"].id, payer_type="tenant",
        payment_date=date(2026, 12, 14), amount_base=Decimal("700.00"), base_currency="EUR",
        verification_status="pending_review",
    ))
    ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id, payment_id=pmt.id, target_type="common_charge_assessment",
        payment_domain="common_charges", common_charge_assessment_id=assess_tenant.id,
        lease_payer_id=w["lp1"].id, billing_year=2026, billing_month=12, allocated_amount=Decimal("100.00"),
    ))
    ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id, payment_id=pmt.id, target_type="rent",
        payment_domain="rent", rent_charge_payer_id=share.id,
        lease_payer_id=w["lp1"].id, billing_year=2026, billing_month=12, allocated_amount=Decimal("600.00"),
    ))

    # Single-silo actors & org_admin alone are DENIED on combined BUILDING_SILO + OWNERSHIP_SILO receipt
    for denied in (w["org_admin"], w["b1_admin"], w["owner1"], w["tenant1"], w["ro_admin"]):
        with pytest.raises(SiloAccessDeniedError):
            service.verify_payment(denied, pmt.public_uuid)
    assert ledger.get_payment_by_uuid(pmt.public_uuid, organization_id=org_id).verification_status == "pending_review"
    assert ledger.get_assessment_by_uuid(assess_tenant.public_uuid, organization_id=org_id).status == "unpaid"

    # Grant building_admin to owner1_user, but expired BEFORE FIXED_NOW -> entire verification DENIED
    expired_role = iam.grant_user_role(IamUserRoleRecord(
        user_id=owner1_user.id, organization_id=org_id, role="building_admin",
        scope_type="building", scope_id=bld1.id,
        expires_at=FIXED_NOW,  # exclusive end == now -> expired
    ))
    assert expired_role is not None
    with pytest.raises(SiloAccessDeniedError):
        service.verify_payment(w["owner1"], pmt.public_uuid)
    assert ledger.get_payment_by_uuid(pmt.public_uuid, organization_id=org_id).verification_status == "pending_review"
    assert ledger.get_assessment_by_uuid(assess_tenant.public_uuid, organization_id=org_id).status == "unpaid"
    assert iam.list_audit_logs(org_id, action="payment_verified") == []

    # Active building_admin + active unit_owner -> atomically verifies BOTH targets
    iam.grant_user_role(IamUserRoleRecord(
        user_id=owner1_user.id, organization_id=org_id, role="building_admin",
        scope_type="building", scope_id=bld1.id,
        expires_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
    ))
    with pytest.raises(SiloAccessDeniedError):
        service.verify_payment(w["owner1"], pmt.public_uuid)
    active_dual = w["owner1"].model_copy(update={"active_roles": ("unit_owner", "building_admin")})
    verified = service.verify_payment(active_dual, pmt.public_uuid)
    assert verified.payment.verification_status == "verified"
    assert ledger.get_assessment_by_uuid(assess_tenant.public_uuid, organization_id=org_id).status == "paid"
    assert {a.target_uuid for a in verified.allocations} == {assess_tenant.public_uuid, charge.public_uuid}
    assert owner1_rec.id is not None


def test_beneficiary_recheck_on_confirmation_and_multi_unit_bill(payment_world, db_session: Session) -> None:
    """Step 22: wrong unit_owner beneficiary denied; multi-unit standalone bill requires unit allocation."""
    service, ledger, rent, w = payment_world
    buildings = SQLAlchemyBuildingRepository(db_session)
    iam = SQLAlchemyIAMRepository(db_session)
    bld1, apt1, apt2, owner1_rec = w["bld1"], w["apt1"], w["apt2"], w["owner1_rec"]
    org_id = apt1.organization_id

    # Create a second co-owner on apt1 who owns an exclusive standalone bill & rent charge
    owner2_user = iam.create_user(IamUserRecord(
        email="owner2_ben@pay.gr", phone_e164="+306900000022", password_hash="hash", is_active=True,
    ))
    owner2_rec = buildings.create_unit_owner(UnitOwnerRecord(
        organization_id=org_id, apartment_id=apt1.id, user_id=owner2_user.id,
        owner_name="Δεύτερος Ιδιοκτήτης", ownership_share_pct=Decimal("50.00"), ownership_type="full_ownership",
    ))
    bill_owner2 = ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld1.id, apartment_id=apt1.id,
        title="Ιδιωτική δαπάνη owner2", payer_responsibility="owner",
        collection_mode="standalone", status="issued", issued_at=FIXED_NOW,
        silo="ownership", beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner2_rec.id,
        billing_year=2026, billing_month=12, amount_base=Decimal("50.00"),
    ))
    ea_owner2 = ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, building_id=bld1.id, expense_bill_id=bill_owner2.id, apartment_id=apt1.id,
        unit_owner_id=owner2_rec.id, payer_responsibility="owner",
        payer_name="Δεύτερος Ιδιοκτήτης", amount_due=Decimal("50.00"),
        collection_mode="standalone", beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner2_rec.id,
    ))
    pmt_owner2_bill = ledger.create_payment(PaymentRecord(
        organization_id=org_id, building_id=bld1.id, apartment_id=apt1.id,
        payment_domain="private_bill", idempotency_operation="payment_recorded",
        unit_owner_id=owner2_rec.id, payer_type="owner",
        beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner2_rec.id,
        payment_date=date(2026, 12, 14), amount_base=Decimal("50.00"), base_currency="EUR",
        verification_status="pending_review",
    ))
    ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id, payment_id=pmt_owner2_bill.id, target_type="specific_bill",
        payment_domain="private_bill", expense_bill_id=bill_owner2.id, expense_allocation_id=ea_owner2.id,
        unit_owner_id=owner2_rec.id, billing_year=2026, billing_month=12, allocated_amount=Decimal("50.00"),
    ))
    # owner1 cannot verify a bill whose beneficiary is solely owner2
    with pytest.raises(SiloAccessDeniedError):
        service.verify_payment(w["owner1"], pmt_owner2_bill.public_uuid)
    # org_admin CAN verify when beneficiary matches bill
    assert service.verify_payment(w["org_admin"], pmt_owner2_bill.public_uuid).payment.verification_status == "verified"

    # Explicit beneficiary_unit_owner_id mismatch on common_charges is DENIED
    pmt_bad_ben = ledger.create_payment(PaymentRecord(
        organization_id=org_id, building_id=bld1.id, apartment_id=apt1.id,
        payment_domain="common_charges", idempotency_operation="payment_recorded",
        lease_id=w["lease1"].id, lease_payer_id=w["lp1"].id, payer_type="tenant",
        beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner1_rec.id,
        payment_date=date(2026, 12, 14), amount_base=Decimal("100.00"), base_currency="EUR",
        verification_status="pending_review",
    ))
    ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id, payment_id=pmt_bad_ben.id, target_type="common_charge_assessment",
        payment_domain="common_charges", common_charge_assessment_id=w["assess_tenant"].id,
        lease_payer_id=w["lp1"].id, billing_year=2026, billing_month=12, allocated_amount=Decimal("100.00"),
    ))
    with pytest.raises(SiloAccessDeniedError):
        service.verify_payment(w["org_admin"], pmt_bad_ben.public_uuid)

    # Multi-unit standalone bill (bill.apartment_id=None): requires unit-scoped ExpenseAllocation matching apt1
    multi_bill = ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld1.id, apartment_id=None,
        title="Φυσικό αέριο (πολλές μονάδες)", payer_responsibility="tenant",
        collection_mode="standalone", status="issued", issued_at=FIXED_NOW,
        silo="building", beneficiary_type="building",
        billing_year=2026, billing_month=12, amount_base=Decimal("100.00"),
    ))
    ea_apt1 = ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, building_id=bld1.id, expense_bill_id=multi_bill.id, apartment_id=apt1.id,
        lease_id=w["lease1"].id, lease_payer_id=w["lp1"].id, payer_responsibility="tenant",
        payer_name="Νίκος Ενοικιαστής", amount_due=Decimal("60.00"),
        collection_mode="standalone", beneficiary_type="building",
    ))
    ea_apt2 = ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, building_id=bld1.id, expense_bill_id=multi_bill.id, apartment_id=apt2.id,
        lease_id=w["lease2"].id, payer_responsibility="tenant",
        payer_name="Άλλος Ένοικος", amount_due=Decimal("40.00"),
        collection_mode="standalone", beneficiary_type="building",
    ))
    pmt_multi_ok = ledger.create_payment(PaymentRecord(
        organization_id=org_id, building_id=bld1.id, apartment_id=apt1.id,
        payment_domain="private_bill", idempotency_operation="payment_recorded",
        lease_id=w["lease1"].id, lease_payer_id=w["lp1"].id, payer_type="tenant",
        payment_date=date(2026, 12, 14), amount_base=Decimal("60.00"), base_currency="EUR",
        verification_status="pending_review",
    ))
    ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id, payment_id=pmt_multi_ok.id, target_type="specific_bill",
        payment_domain="private_bill", expense_bill_id=multi_bill.id, expense_allocation_id=ea_apt1.id,
        lease_payer_id=w["lp1"].id, billing_year=2026, billing_month=12, allocated_amount=Decimal("60.00"),
    ))
    assert service.verify_payment(w["org_admin"], pmt_multi_ok.public_uuid).payment.verification_status == "verified"

    pmt_multi_wrong_apt = ledger.create_payment(PaymentRecord(
        organization_id=org_id, building_id=bld1.id, apartment_id=apt1.id,
        payment_domain="private_bill", idempotency_operation="payment_recorded",
        lease_id=w["lease1"].id, lease_payer_id=w["lp1"].id, payer_type="tenant",
        payment_date=date(2026, 12, 14), amount_base=Decimal("40.00"), base_currency="EUR",
        verification_status="pending_review",
    ))
    ledger.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id, payment_id=pmt_multi_wrong_apt.id, target_type="specific_bill",
        payment_domain="private_bill", expense_bill_id=multi_bill.id, expense_allocation_id=ea_apt2.id,
        billing_year=2026, billing_month=12, allocated_amount=Decimal("40.00"),
    ))
    with pytest.raises(SiloAccessDeniedError):
        service.verify_payment(w["org_admin"], pmt_multi_wrong_apt.public_uuid)
    assert ledger.get_payment_by_uuid(pmt_multi_wrong_apt.public_uuid, organization_id=org_id).verification_status == "pending_review"
    assert rent is not None


def test_expired_role_rejects_entire_verification_request(payment_world, db_session: Session) -> None:
    """Step 22: if reviewer's role expires before confirmation, verification is fully aborted."""
    service, ledger, _, w = payment_world
    iam = SQLAlchemyIAMRepository(db_session)
    org_id = w["apt1"].organization_id
    pending = service.record_payment(
        w["tenant1"], apartment_uuid=w["apt1"].public_uuid,
        target_type="common_charge_assessment", target_uuid=w["assess_tenant"].public_uuid,
        amount="100.00", payment_date=date(2026, 12, 14),
    )
    user = iam.create_user(IamUserRecord(
        email="exp_admin@pay.gr", phone_e164="+306900000033", password_hash="hash", is_active=True,
    ))
    iam.grant_user_role(IamUserRoleRecord(
        user_id=user.id, organization_id=org_id, role="building_admin",
        scope_type="building", scope_id=w["bld1"].id,
        expires_at=FIXED_NOW,
    ))
    expired_actor = ActorContext(
        user_uuid=user.public_uuid, organization_uuid=w["b1_admin"].organization_uuid, active_role="building_admin",
    )
    with pytest.raises(SiloAccessDeniedError):
        service.verify_payment(expired_actor, pending.payment.public_uuid)
    assert ledger.get_payment_by_uuid(pending.payment.public_uuid, organization_id=org_id).verification_status == "pending_review"
    assert ledger.get_assessment_by_uuid(w["assess_tenant"].public_uuid, organization_id=org_id).status == "unpaid"
    assert iam.list_audit_logs(org_id, action="payment_verified") == []


def _seed_eudoxou_451_world(db_session: Session, default_org: IamOrganization):
    """Seed the FINANCE_MANUAL §4 451.04 EUR combined receipt scenario (rent 300 + cc 12.50 + gas 138.54)."""
    svc, l_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session)
    rent_repo = SQLAlchemyRentRepository(db_session)
    org_id = default_org.id

    bld = b_repo.create_building(BuildingRecord(organization_id=org_id, name="Ευδόξου", base_currency="EUR"))
    apt_studio = b_repo.create_apartment(ApartmentRecord(organization_id=org_id, building_id=bld.id, name="Γκαρσονιέρα"))
    apt_other = b_repo.create_apartment(ApartmentRecord(organization_id=org_id, building_id=bld.id, name="4ος"))

    dual_user, dual_owner = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="dual451@pay.gr",
        role="unit_owner", scope_type="unit", scope_id=apt_studio.id,
    )
    iam_repo.grant_user_role(IamUserRoleRecord(
        user_id=dual_user.id, organization_id=org_id, role="building_admin",
        scope_type="building", scope_id=bld.id,
    ))
    dual_owner = dual_owner.model_copy(update={"active_roles": ("unit_owner", "building_admin")})
    dual_owner_rec = b_repo.create_unit_owner(UnitOwnerRecord(
        organization_id=org_id, apartment_id=apt_studio.id, user_id=dual_user.id,
        owner_name="Διπλός Διαχειριστής", ownership_share_pct=Decimal("100.00"),
        ownership_type="full_ownership",
    ))
    _, b_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="badmin451@pay.gr",
        role="building_admin", scope_type="building", scope_id=bld.id,
    )
    _, org_admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="oadmin451@pay.gr", role="org_admin")
    tenant_user, tenant = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="tenant451@pay.gr",
        role="tenant", scope_type="unit", scope_id=apt_studio.id,
    )
    lease = b_repo.create_lease(LeaseRecord(
        organization_id=org_id, apartment_id=apt_studio.id, tenant_name="Μισθωτής Γκαρσονιέρας",
        start_date=date(2026, 1, 1), monthly_rent=Decimal("300.00"), is_active=True,
    ))
    lp = b_repo.create_lease_payer(LeasePayerRecord(
        organization_id=org_id, lease_id=lease.id, user_id=tenant_user.id,
        payer_name="Μισθωτής Γκαρσονιέρας", payer_role="primary_tenant", charge_category="all",
        split_type="percentage", split_value=Decimal("100.00"),
    ))
    lease_other = b_repo.create_lease(LeaseRecord(
        organization_id=org_id, apartment_id=apt_other.id, tenant_name="Μισθωτής 4ου",
        start_date=date(2026, 1, 1), monthly_rent=Decimal("400.00"), is_active=True,
    ))

    stmt = l_repo.get_or_create_statement(bld.id, 2026, 12, organization_id=org_id, currency="EUR")
    l_repo.update_statement_status(stmt.public_uuid, "issued", total_amount=Decimal("12.50"), organization_id=org_id)
    assess_cc = l_repo.create_assessment(CommonChargeAssessmentRecord(
        organization_id=org_id, statement_id=stmt.id, apartment_id=apt_studio.id,
        lease_id=lease.id, lease_payer_id=lp.id, payer_responsibility="tenant",
        amount_due=Decimal("12.50"), status="unpaid",
    ))
    gas_bill = l_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=None,
        title="Φυσικό αέριο 18/03/2026", payer_responsibility="tenant",
        collection_mode="standalone", status="issued", issued_at=FIXED_NOW,
        silo="building", beneficiary_type="building",
        billing_year=2026, billing_month=12, amount_base=Decimal("209.40"),
    ))
    ea_gas = l_repo.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, building_id=bld.id, expense_bill_id=gas_bill.id,
        apartment_id=apt_studio.id, lease_id=lease.id, lease_payer_id=lp.id,
        payer_responsibility="tenant", payer_name="Μισθωτής Γκαρσονιέρας",
        amount_due=Decimal("138.54"), collection_mode="standalone", beneficiary_type="building",
    ))
    ea_other = l_repo.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, building_id=bld.id, expense_bill_id=gas_bill.id,
        apartment_id=apt_other.id, lease_id=lease_other.id,
        payer_responsibility="tenant", payer_name="Μισθωτής 4ου",
        amount_due=Decimal("70.86"), collection_mode="standalone", beneficiary_type="building",
    ))
    rent_charge, rent_share = _issue_rent(
        rent_repo, lp, 12, amount=Decimal("300.00"), beneficiaries=((dual_owner_rec.id, Decimal("300.00")),),
    )
    rent_right, = rent_repo.list_charge_beneficiaries(rent_charge.id, organization_id=org_id)
    return {
        "svc": svc, "l_repo": l_repo, "b_repo": b_repo, "iam_repo": iam_repo, "rent_repo": rent_repo,
        "org_id": org_id, "bld": bld, "apt_studio": apt_studio, "apt_other": apt_other,
        "dual_user": dual_user, "dual_owner": dual_owner, "dual_owner_rec": dual_owner_rec,
        "b_admin": b_admin, "org_admin": org_admin, "tenant": tenant, "lease": lease, "lp": lp,
        "stmt": stmt, "assess_cc": assess_cc, "gas_bill": gas_bill, "ea_gas": ea_gas, "ea_other": ea_other,
        "rent_charge": rent_charge, "rent_share": rent_share, "rent_right": rent_right,
    }


def test_combined_451_04_receipt_replay_pending_verify_and_reversal(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Step 23: single 451.04 EUR receipt (300 + 12.50 + 138.54) with replay, pending review, and reversal."""
    w = _seed_eudoxou_451_world(db_session, default_org)
    svc: PaymentService = w["svc"]
    l_repo: SQLAlchemyLedgerRepository = w["l_repo"]
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    rent_repo: SQLAlchemyRentRepository = w["rent_repo"]
    org_id: int = w["org_id"]
    selected = {
        w["rent_charge"].public_uuid: "300.00",
        w["assess_cc"].public_uuid: "12.50",
        w["ea_gas"].public_uuid: "138.54",
    }

    # Single-silo building_admin and org_admin alone are DENIED on cross-silo 451.04 EUR receipt
    for denied in (w["b_admin"], w["org_admin"]):
        with pytest.raises(SiloAccessDeniedError):
            svc.record_payment(
                denied, apartment_uuid=w["apt_studio"].public_uuid,
                target_type="mixed", selected_amounts=selected,
                amount="451.04", payment_date=date(2026, 12, 14),
            )
    assert l_repo.list_payments(w["bld"].id, organization_id=org_id) == []

    # Cross-silo surplus without explicit surplus_relationship is rejected (zero silent silo guessing)
    with pytest.raises(PaymentValidationError):
        svc.record_payment(
            w["dual_owner"], apartment_uuid=w["apt_studio"].public_uuid,
            target_type="mixed", selected_amounts=selected,
            credit_amount="10.00", amount="461.04", payment_date=date(2026, 12, 14),
        )
    assert l_repo.list_payments(w["bld"].id, organization_id=org_id) == []

    # 1. Dual-silo actor records verified 451.04 EUR combined receipt covering all three targets
    req = dict(
        apartment_uuid=w["apt_studio"].public_uuid,
        target_type="mixed",
        selected_amounts=selected,
        amount="451.04",
        payment_date=date(2026, 12, 14),
        idempotency_key="eudoxou-45104",
    )
    receipt = svc.record_payment(w["dual_owner"], **req)
    assert receipt.idempotent_replay is False
    assert receipt.payment.payment_domain == "combined"
    assert receipt.payment.amount_base == Decimal("451.04")
    assert receipt.payment.verification_status == "verified"
    assert receipt.payment.recorded_by_user_id == w["dual_user"].id
    assert receipt.payment.beneficiary_type == "building"
    assert receipt.payment.beneficiary_unit_owner_id is None
    assert len(receipt.allocations) == 3
    assert {a.allocation.payment_domain: (a.target_uuid, a.allocation.allocated_amount) for a in receipt.allocations} == {
        "common_charges": (w["assess_cc"].public_uuid, Decimal("12.50")),
        "private_bill": (w["ea_gas"].public_uuid, Decimal("138.54")),
        "rent": (w["rent_charge"].public_uuid, Decimal("300.00")),
    }
    gas_line = next(a for a in receipt.allocations if a.allocation.payment_domain == "private_bill")
    assert gas_line.expense_bill_uuid == w["gas_bill"].public_uuid
    assert gas_line.expense_allocation_uuid == w["ea_gas"].public_uuid

    assert l_repo.get_assessment_by_uuid(w["assess_cc"].public_uuid, organization_id=org_id).status == "paid"
    assert l_repo.get_statement_by_uuid(w["stmt"].public_uuid, organization_id=org_id).status == "paid"
    assert l_repo.get_expense_allocation_by_uuid(w["ea_gas"].public_uuid, organization_id=org_id).status == "paid"
    assert l_repo.get_expense_allocation_by_uuid(w["ea_other"].public_uuid, organization_id=org_id).status == "unpaid"

    snapshot = l_repo.payment_snapshot(receipt.payment.public_uuid, organization_id=org_id)
    assert snapshot["payment_domain"] == "combined"
    assert snapshot["amount_base"] == "451.04"
    assert snapshot["credit_amount"] == "0.00"
    rent_snap = next(item for item in snapshot["allocations"] if item["payment_domain"] == "rent")
    assert rent_snap["rent_previous_verified_paid"] == "0.00"
    assert rent_snap["beneficiary_amounts"] == {w["rent_right"].public_uuid: "300.00"}

    # Replay returns identical receipt & per-allocation domains without duplicating DB rows
    replay = svc.record_payment(w["dual_owner"], **req)
    assert replay.idempotent_replay is True
    assert replay.payment.public_uuid == receipt.payment.public_uuid
    assert {a.allocation.payment_domain for a in replay.allocations} == {"common_charges", "private_bill", "rent"}
    assert len(l_repo.list_payments(w["bld"].id, organization_id=org_id)) == 1

    # Payload mismatch with same Idempotency-Key -> 409 Conflict
    with pytest.raises(PaymentConflictError):
        svc.record_payment(
            w["dual_owner"], **dict(req, amount="450.04", selected_amounts={**selected, w["assess_cc"].public_uuid: "11.50"}),
        )

    # Reverse restores all three targets while retaining links & prior beneficiary snapshot in audit
    reversed_view = svc.reverse_payment(w["dual_owner"], receipt.payment.public_uuid, reason="Returned transfer")
    assert reversed_view.payment.verification_status == "rejected"
    assert len(reversed_view.allocations) == 3
    assert l_repo.get_assessment_by_uuid(w["assess_cc"].public_uuid, organization_id=org_id).status == "unpaid"
    assert l_repo.get_statement_by_uuid(w["stmt"].public_uuid, organization_id=org_id).status == "issued"
    assert l_repo.get_expense_allocation_by_uuid(w["ea_gas"].public_uuid, organization_id=org_id).status == "unpaid"
    assert l_repo.verified_rent_splits(
        w["rent_charge"].id, organization_id=org_id, exclude_payment=str(uuid4()),
    ) == []
    rev_log, = iam_repo.list_audit_logs(org_id, action="payment_reversed")
    old_rent_snap = next(item for item in rev_log.old_value_json["allocations"] if item["payment_domain"] == "rent")
    assert old_rent_snap["beneficiary_amounts"] == {w["rent_right"].public_uuid: "300.00"}

    # 2. Tenant submits pending_review combined 451.04 EUR -> nothing settles until dual-silo verification
    pending = svc.record_payment(
        w["tenant"], apartment_uuid=w["apt_studio"].public_uuid,
        target_type="mixed", selected_amounts=selected,
        amount="451.04", payment_date=date(2026, 12, 15), idempotency_key="tenant-45104",
    )
    assert pending.payment.payment_domain == "combined"
    assert pending.payment.verification_status == "pending_review"
    assert l_repo.get_assessment_by_uuid(w["assess_cc"].public_uuid, organization_id=org_id).status == "unpaid"
    assert l_repo.get_expense_allocation_by_uuid(w["ea_gas"].public_uuid, organization_id=org_id).status == "unpaid"
    pending_snap = l_repo.payment_snapshot(pending.payment.public_uuid, organization_id=org_id)
    pending_rent_snap = next(item for item in pending_snap["allocations"] if item["payment_domain"] == "rent")
    assert "beneficiary_amounts" not in pending_rent_snap
    assert "rent_previous_verified_paid" not in pending_rent_snap
    assert l_repo.verified_rent_splits(
        w["rent_charge"].id, organization_id=org_id, exclude_payment=str(uuid4()),
    ) == []

    for denied in (w["b_admin"], w["org_admin"]):
        with pytest.raises(SiloAccessDeniedError):
            svc.verify_payment(denied, pending.payment.public_uuid)

    verified = svc.verify_payment(w["dual_owner"], pending.payment.public_uuid)
    assert verified.payment.verification_status == "verified"
    assert l_repo.get_assessment_by_uuid(w["assess_cc"].public_uuid, organization_id=org_id).status == "paid"
    assert l_repo.get_expense_allocation_by_uuid(w["ea_gas"].public_uuid, organization_id=org_id).status == "paid"
    verified_snap = l_repo.payment_snapshot(verified.payment.public_uuid, organization_id=org_id)
    verified_rent_snap = next(item for item in verified_snap["allocations"] if item["payment_domain"] == "rent")
    assert verified_rent_snap["rent_previous_verified_paid"] == "0.00"
    assert verified_rent_snap["beneficiary_amounts"] == {w["rent_right"].public_uuid: "300.00"}
    assert rent_repo.list_open_payer_balances((w["rent_charge"].id,), organization_id=org_id)[w["rent_share"].id] == Decimal("300.00")


def test_combined_building_receipt_with_credit_replay_and_reversal(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Step 23: verified multi-target receipt with credit remainder reconciles, replays, and reverses."""
    w = _seed_eudoxou_451_world(db_session, default_org)
    svc: PaymentService = w["svc"]
    l_repo: SQLAlchemyLedgerRepository = w["l_repo"]
    b_repo: SQLAlchemyBuildingRepository = w["b_repo"]
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    org_id: int = w["org_id"]

    req = dict(
        apartment_uuid=w["apt_studio"].public_uuid,
        target_type="mixed",
        selected_amounts={
            w["assess_cc"].public_uuid: "12.50",
            w["ea_gas"].public_uuid: "138.54",
        },
        credit_amount="10.00",
        amount="161.04",
        payment_date=date(2026, 12, 14),
        idempotency_key="bld-credit-16104",
    )
    receipt = svc.record_payment(w["b_admin"], **req)
    assert receipt.payment.payment_domain == "combined"
    assert receipt.payment.verification_status == "verified"
    assert receipt.payment.amount_base == Decimal("161.04")
    assert sum((a.allocation.allocated_amount for a in receipt.allocations), Decimal(0)) == Decimal("151.04")
    assert l_repo.get_assessment_by_uuid(w["assess_cc"].public_uuid, organization_id=org_id).status == "paid"
    assert l_repo.get_expense_allocation_by_uuid(w["ea_gas"].public_uuid, organization_id=org_id).status == "paid"

    snap = l_repo.payment_snapshot(receipt.payment.public_uuid, organization_id=org_id)
    assert snap["credit_amount"] == "10.00"
    assert snap["payment_domain"] == "combined"
    rec_log, = iam_repo.list_audit_logs(org_id, action="payment_recorded")
    assert rec_log.new_value_json["credit_amount"] == "10.00"

    replay = svc.record_payment(w["b_admin"], **req)
    assert replay.idempotent_replay is True
    assert replay.payment.public_uuid == receipt.payment.public_uuid
    assert {a.allocation.payment_domain for a in replay.allocations} == {"common_charges", "private_bill"}

    with pytest.raises(PaymentConflictError):
        svc.record_payment(w["b_admin"], **dict(req, credit_amount="11.00", amount="162.04"))

    svc.reverse_payment(w["b_admin"], receipt.payment.public_uuid, reason="Overpayment cancelled")
    assert l_repo.get_assessment_by_uuid(w["assess_cc"].public_uuid, organization_id=org_id).status == "unpaid"
    assert l_repo.get_expense_allocation_by_uuid(w["ea_gas"].public_uuid, organization_id=org_id).status == "unpaid"
    rev_log, = iam_repo.list_audit_logs(org_id, action="payment_reversed")
    assert rev_log.old_value_json["credit_amount"] == "10.00"

    # Unrelated co-owner private bills for the same obligor cannot be combined without a common eligible collector
    second_owner = b_repo.create_unit_owner(UnitOwnerRecord(
        organization_id=org_id, apartment_id=w["apt_studio"].id,
        owner_name="Άλλος Ιδιοκτήτης", ownership_share_pct=Decimal("50.00"), ownership_type="full_ownership",
    ))
    b_own1 = l_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=w["bld"].id, apartment_id=w["apt_studio"].id,
        title="Επισκευή Α", payer_responsibility="tenant",
        collection_mode="standalone", status="issued", issued_at=FIXED_NOW,
        silo="ownership", beneficiary_type="unit_owner", beneficiary_unit_owner_id=w["dual_owner_rec"].id,
        billing_year=2026, billing_month=12, amount_base=Decimal("20.00"),
    ))
    ea_own1 = l_repo.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, building_id=w["bld"].id, expense_bill_id=b_own1.id,
        apartment_id=w["apt_studio"].id, lease_id=w["lease"].id, lease_payer_id=w["lp"].id,
        payer_responsibility="tenant", payer_name="Μισθωτής Γκαρσονιέρας",
        amount_due=Decimal("20.00"), collection_mode="standalone",
        beneficiary_type="unit_owner", beneficiary_unit_owner_id=w["dual_owner_rec"].id,
    ))
    b_own2 = l_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=w["bld"].id, apartment_id=w["apt_studio"].id,
        title="Επισκευή Β", payer_responsibility="tenant",
        collection_mode="standalone", status="issued", issued_at=FIXED_NOW,
        silo="ownership", beneficiary_type="unit_owner", beneficiary_unit_owner_id=second_owner.id,
        billing_year=2026, billing_month=12, amount_base=Decimal("30.00"),
    ))
    ea_own2 = l_repo.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, building_id=w["bld"].id, expense_bill_id=b_own2.id,
        apartment_id=w["apt_studio"].id, lease_id=w["lease"].id, lease_payer_id=w["lp"].id,
        payer_responsibility="tenant", payer_name="Μισθωτής Γκαρσονιέρας",
        amount_due=Decimal("30.00"), collection_mode="standalone",
        beneficiary_type="unit_owner", beneficiary_unit_owner_id=second_owner.id,
    ))
    with pytest.raises(PaymentValidationError, match="collector"):
        svc.record_payment(
            w["org_admin"], apartment_uuid=w["apt_studio"].public_uuid, target_type="mixed",
            selected_amounts={ea_own1.public_uuid: "20.00", ea_own2.public_uuid: "30.00"},
            amount="50.00", payment_date=date(2026, 12, 14),
        )


def test_combined_receipt_last_allocation_failure_rolls_back_atomically(
    db_session: Session, default_org: IamOrganization, monkeypatch
) -> None:
    """Step 23: failure while writing the last allocation line rolls back the entire receipt."""
    w = _seed_eudoxou_451_world(db_session, default_org)
    svc: PaymentService = w["svc"]
    l_repo: SQLAlchemyLedgerRepository = w["l_repo"]
    iam_repo: SQLAlchemyIAMRepository = w["iam_repo"]
    org_id: int = w["org_id"]
    selected = {
        w["rent_charge"].public_uuid: "300.00",
        w["assess_cc"].public_uuid: "12.50",
        w["ea_gas"].public_uuid: "138.54",
    }

    real_create_alloc = l_repo.create_payment_allocation
    calls = 0

    def fail_on_third(record: PaymentAllocationRecord) -> PaymentAllocationRecord:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise RuntimeError("last allocation write failed")
        return real_create_alloc(record)

    with monkeypatch.context() as patch:
        patch.setattr(l_repo, "create_payment_allocation", fail_on_third)
        with pytest.raises(RuntimeError, match="last allocation write failed"):
            svc.record_payment(
                w["dual_owner"], apartment_uuid=w["apt_studio"].public_uuid,
                target_type="mixed", selected_amounts=selected,
                amount="451.04", payment_date=date(2026, 12, 14), idempotency_key="atomic-last-line",
            )

    assert calls == 3
    assert l_repo.list_payments(w["bld"].id, organization_id=org_id) == []
    assert l_repo.get_assessment_by_uuid(w["assess_cc"].public_uuid, organization_id=org_id).status == "unpaid"
    assert l_repo.get_statement_by_uuid(w["stmt"].public_uuid, organization_id=org_id).status == "issued"
    assert l_repo.get_expense_allocation_by_uuid(w["ea_gas"].public_uuid, organization_id=org_id).status == "unpaid"
    assert iam_repo.list_audit_logs(org_id, action="payment_recorded") == []

    # Same idempotency key remains usable after full rollback
    recovered = svc.record_payment(
        w["dual_owner"], apartment_uuid=w["apt_studio"].public_uuid,
        target_type="mixed", selected_amounts=selected,
        amount="451.04", payment_date=date(2026, 12, 14), idempotency_key="atomic-last-line",
    )
    assert recovered.payment.verification_status == "verified"
    assert len(recovered.allocations) == 3


def test_payment_replay_helpers_preserve_currency_precision_and_domain() -> None:
    """Step 23: replay helpers preserve KWD precision, per-allocation domains, and canonical fingerprints."""
    from app.services._payment_auth import PaymentAllocationView, PaymentView
    from app.services._payment_replay import (
        compute_request_fingerprint, deserialize_replay_view, serialize_payment_view,
    )

    base = dict(
        apartment_uuid="apt-1", amount=Decimal("10"), effective_date=date(2026, 12, 14),
        payment_method="bank_transfer", target_type="mixed", target_uuid=None,
        year=2026, month=12, payer_type="tenant", lease_payer_uuid="lp-1",
        unit_owner_uuid=None, reference_code=None, notes=None, lease_uuid="ls-1",
        currency="KWD", selected_amounts={"a": Decimal("4"), "b": Decimal("5")},
        credit_amount=Decimal("1"),
    )
    fp1 = compute_request_fingerprint(**base)
    fp2 = compute_request_fingerprint(
        **{**base, "amount": Decimal("10.000"), "credit_amount": Decimal("1.000"),
           "selected_amounts": {"b": Decimal("5.000"), "a": Decimal("4.000")}}
    )
    assert fp1 == fp2
    assert compute_request_fingerprint(**{**base, "use_default_date": True}) != fp1
    assert compute_request_fingerprint(**{**base, "currency": "EUR"}) != fp1

    pmt = PaymentRecord(
        id=7, organization_id=1, building_id=1, apartment_id=1,
        payment_domain="combined", payment_date=date(2026, 12, 14),
        amount_base=Decimal("1.004"), base_currency="KWD", verification_status="verified",
        idempotency_operation="payment_recorded", idempotency_key="kwd-comb",
    )
    alloc_cc = PaymentAllocationRecord(
        id=1, organization_id=1, payment_id=7, payment_domain="common_charges",
        target_type="common_charge_assessment", allocated_amount=Decimal("0.400"),
    )
    alloc_rent = PaymentAllocationRecord(
        id=2, organization_id=1, payment_id=7, payment_domain="rent",
        target_type="rent", allocated_amount=Decimal("0.600"),
    )
    view = PaymentView(
        payment=pmt, building_uuid="bld-1", apartment_uuid="apt-1",
        idempotency_key="kwd-comb",
        allocations=(
            PaymentAllocationView(allocation=alloc_cc, target_uuid="cc-1", assessment_uuid="cc-1"),
            PaymentAllocationView(allocation=alloc_rent, target_uuid="rent-1"),
        ),
    )
    snap = serialize_payment_view(view)
    assert snap["amount_base"] == "1.004"
    assert snap["credit_amount"] == "0.004"
    assert snap["payment_domain"] == "combined"
    assert [a["allocated_amount"] for a in snap["allocations"]] == ["0.400", "0.600"]
    assert [a["payment_domain"] for a in snap["allocations"]] == ["common_charges", "rent"]

    replayed = deserialize_replay_view(payment=pmt, snapshot=snap, idempotency_key="kwd-comb")
    assert replayed.idempotent_replay is True
    assert [a.allocation.payment_domain for a in replayed.allocations] == ["common_charges", "rent"]
    assert [a.allocation.allocated_amount for a in replayed.allocations] == [Decimal("0.400"), Decimal("0.600")]


def test_mixed_selected_amounts_matches_unlinked_tenant_assessment(payment_world):
    """Occupancy-based tenant assessments (no lease/payer FK) must match mixed payments when a tenant payer is selected."""
    service, ledger, _, w = payment_world
    apt, bld, lease, payer = w["apt1"], w["bld1"], w["lease1"], w["lp1"]
    org_id = apt.organization_id
    stmt = ledger.get_or_create_statement(bld.id, 2027, 2, organization_id=org_id, currency="EUR")
    ledger.update_statement_status(stmt.public_uuid, "issued", organization_id=org_id)
    unlinked = ledger.create_assessment(CommonChargeAssessmentRecord(
        organization_id=org_id, statement_id=stmt.id, apartment_id=apt.id,
        lease_id=None, lease_payer_id=None, payer_responsibility="tenant",
        amount_due=Decimal("42.50"),
    ))
    with pytest.raises(SiloAccessDeniedError):
        service.record_payment(
            w["org_admin"], building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid,
            unit_owner_uuid=w["owner1_rec"].public_uuid, amount="42.50", target_type="mixed",
            selected_amounts={unlinked.public_uuid: "42.50"},
        )
    receipt = service.record_payment(
        w["org_admin"], building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid,
        lease_uuid=lease.public_uuid, lease_payer_uuid=payer.public_uuid,
        amount="42.50", target_type="mixed",
        selected_amounts={unlinked.public_uuid: "42.50"},
    )
    assert receipt.payment.verification_status == "verified"
    assert receipt.payment.payment_domain == "common_charges"
    assert [(a.target_uuid, a.allocation.allocated_amount) for a in receipt.allocations] == [
        (unlinked.public_uuid, Decimal("42.50")),
    ]


def test_mixed_selected_amounts_matches_unlinked_owner_assessment(payment_world):
    """Closed-unit owner assessments (unit_owner_id=None) must match mixed payments when an owner is selected."""
    service, ledger, _, w = payment_world
    apt, bld, owner = w["apt1"], w["bld1"], w["owner1_rec"]
    org_id = apt.organization_id
    stmt = ledger.get_or_create_statement(bld.id, 2027, 3, organization_id=org_id, currency="EUR")
    ledger.update_statement_status(stmt.public_uuid, "issued", organization_id=org_id)
    unlinked_owner = ledger.create_assessment(CommonChargeAssessmentRecord(
        organization_id=org_id, statement_id=stmt.id, apartment_id=apt.id,
        lease_id=None, lease_payer_id=None, unit_owner_id=None,
        payer_responsibility="owner", amount_due=Decimal("31.00"),
    ))
    with pytest.raises(SiloAccessDeniedError):
        service.record_payment(
            w["tenant1"], building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid,
            lease_uuid=w["lease1"].public_uuid, lease_payer_uuid=w["lp1"].public_uuid,
            amount="31.00", target_type="mixed",
            selected_amounts={unlinked_owner.public_uuid: "31.00"},
        )
    receipt = service.record_payment(
        w["b1_admin"], building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid,
        unit_owner_uuid=owner.public_uuid, amount="31.00", target_type="mixed",
        selected_amounts={unlinked_owner.public_uuid: "31.00"},
    )
    assert receipt.payment.verification_status == "verified"
    assert receipt.payment.payment_domain == "common_charges"
    assert receipt.payment.payer_type == "owner"
    assert [(a.target_uuid, a.allocation.allocated_amount) for a in receipt.allocations] == [
        (unlinked_owner.public_uuid, Decimal("31.00")),
    ]


def test_building_admin_pays_closed_unit_owner_building_silo_standalone_bill(payment_world):
    """building_admin must be allowed to collect a building-silo standalone bill (e.g. oil) whose closed-unit share is owner-paid."""
    from app.domain.ledger import ExpenseAllocationRecord, ExpenseBillRecord

    service, ledger, _, w = payment_world
    apt, bld, owner = w["apt1"], w["bld1"], w["owner1_rec"]
    org_id = apt.organization_id
    oil_bill = ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=None,
        title="Oil purchase", billing_year=2027, billing_month=3,
        collection_mode="standalone", status="issued", silo="building",
        beneficiary_type="building", payer_responsibility="tenant",
        amount_base=Decimal("100.00"), base_currency="EUR",
        currency_original="EUR", amount_original=Decimal("100.00"),
    ))
    ea = ledger.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, building_id=bld.id, expense_bill_id=oil_bill.id,
        apartment_id=apt.id, collection_mode="standalone",
        payer_responsibility="owner", unit_owner_id=owner.id,
        beneficiary_type="building", amount_due=Decimal("50.00"), currency="EUR",
    ))
    receipt = service.record_payment(
        w["b1_admin"], building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid,
        unit_owner_uuid=owner.public_uuid, amount="50.00", target_type="mixed",
        selected_amounts={ea.public_uuid: "50.00"},
    )
    assert receipt.payment.verification_status == "verified"
    assert receipt.payment.payment_domain == "private_bill"
    assert receipt.payment.payer_type == "owner"
    assert [(a.target_uuid, a.allocation.allocated_amount) for a in receipt.allocations] == [
        (ea.public_uuid, Decimal("50.00")),
    ]

