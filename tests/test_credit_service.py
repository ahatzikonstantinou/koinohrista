"""Tests for ``CreditService`` and credit reconciliation in ``_payment_reconcile.py``."""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session, sessionmaker

from app.countries.registry import CountryRegistry
from app.db.models import IamOrganization
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    AdvanceRequestRecord,
    AdvanceSettlementRecord,
    CommonChargeAssessmentRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    FinancialRelationshipKey,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.domain.rent import (
    LeaseRentTermRecord,
    RentChargeBeneficiaryRecord,
    RentChargePayerRecord,
    RentChargeRecord,
)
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
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.services import _payment_reconcile as _reconcile
from app.services._payment_auth import PaymentAllocationView, PaymentView
from app.services.common_charges_service import CommonChargesService
from app.services.credit_service import (
    CreditConflictError,
    CreditService,
    CreditValidationError,
)
from app.services.inter_silo_settlement import InterSiloSettlementService
from app.services.rent_billing_service import RentBillingService

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette", "pydantic")
FIXED_NOW = datetime(2026, 12, 24, 10, 0, 0, tzinfo=timezone.utc)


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
) -> tuple[ActorContext, int]:
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            phone_e164="+306900000010",
            password_hash=pwd_svc.hash_password("TestPass123!"),
            is_active=True,
        )
    )
    assert user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=user.id,
            role=role,
            scope_type=scope_type,
            scope_id=scope_id,
            is_read_only=is_read_only,
        )
    )
    return (
        ActorContext(
            organization_uuid=org.public_uuid,
            user_uuid=user.public_uuid,
            active_role=role,
        ),
        user.id,
    )


def _make_env(session: Session, *, currency: str = "EUR") -> dict[str, object]:
    org = IamOrganization(name="Org Credits")
    session.add(org)
    session.flush()

    b_repo = SQLAlchemyBuildingRepository(session)
    l_repo = SQLAlchemyLedgerRepository(session)
    f_repo = SQLAlchemyFinanceRepository(session)
    r_repo = SQLAlchemyRentRepository(session)
    iam_repo = SQLAlchemyIAMRepository(session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    svc = CreditService(
        finance_repo=f_repo,
        ledger_repo=l_repo,
        building_repo=b_repo,
        iam_repo=iam_repo,
        rent_repo=r_repo,
        now_fn=lambda: FIXED_NOW,
    )

    bld = b_repo.create_building(
        BuildingRecord(name="Ευδόξου 26", organization_id=org.id, base_currency=currency)
    )
    bld2 = b_repo.create_building(
        BuildingRecord(name="Ποσειδώνος 10", organization_id=org.id, base_currency=currency)
    )
    assert bld.id is not None and bld2.id is not None
    apt = b_repo.create_apartment(
        ApartmentRecord(building_id=bld.id, organization_id=org.id, name="4ος")
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(building_id=bld.id, organization_id=org.id, name="Γκαρσονιέρα")
    )
    assert apt.id is not None and apt2.id is not None

    owner_actor, owner_user_id = _create_actor(
        iam_repo, pwd_svc, org=org, email="owner@test.local",
        role="unit_owner", scope_type="unit", scope_id=apt.id,
    )
    owner = b_repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt.id,
            organization_id=org.id,
            user_id=owner_user_id,
            owner_name="Ιδιοκτήτης 4ου",
            ownership_share_pct=Decimal("100.0000"),
            ownership_type="full_ownership",
        )
    )
    assert owner.id is not None

    lease = b_repo.create_lease(
        LeaseRecord(
            apartment_id=apt.id,
            organization_id=org.id,
            tenant_name="Μαρία",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("300.0000"),
            currency=currency,
        )
    )
    assert lease.id is not None
    payer1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=lease.id,
            organization_id=org.id,
            payer_name="Μαρία",
            payer_role="primary_tenant",
            split_type="percentage",
            split_value=Decimal("50.0000"),
        )
    )
    payer2 = b_repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=lease.id,
            organization_id=org.id,
            payer_name="Νίκος",
            payer_role="co_tenant",
            split_type="percentage",
            split_value=Decimal("50.0000"),
        )
    )
    assert payer1.id is not None and payer2.id is not None

    admin_actor, admin_id = _create_actor(
        iam_repo, pwd_svc, org=org, email="admin@test.local",
        role="building_admin", scope_type="building", scope_id=bld.id,
    )
    other_admin, _ = _create_actor(
        iam_repo, pwd_svc, org=org, email="admin2@test.local",
        role="building_admin", scope_type="building", scope_id=bld2.id,
    )
    ro_admin, _ = _create_actor(
        iam_repo, pwd_svc, org=org, email="ro@test.local",
        role="building_admin", scope_type="building", scope_id=bld.id, is_read_only=True,
    )
    tenant_actor, _ = _create_actor(
        iam_repo, pwd_svc, org=org, email="tenant@test.local",
        role="tenant", scope_type="lease", scope_id=lease.id,
    )

    rel_b_p1 = FinancialRelationshipKey(
        organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
        payer_responsibility="tenant", payer_role="primary_tenant",
        silo="building", beneficiary_type="building", beneficiary_id=bld.id,
        currency=currency, lease_id=lease.id, lease_payer_id=payer1.id,
    )
    rel_b_p2 = FinancialRelationshipKey(
        organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
        payer_responsibility="tenant", payer_role="co_tenant",
        silo="building", beneficiary_type="building", beneficiary_id=bld.id,
        currency=currency, lease_id=lease.id, lease_payer_id=payer2.id,
    )
    rel_o_p1 = FinancialRelationshipKey(
        organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
        payer_responsibility="tenant", payer_role="primary_tenant",
        silo="ownership", beneficiary_type="unit_owner", beneficiary_id=owner.id,
        currency=currency, lease_id=lease.id, lease_payer_id=payer1.id,
    )

    return {
        "org": org, "bld": bld, "apt": apt, "apt2": apt2, "owner": owner,
        "lease": lease, "payer1": payer1, "payer2": payer2,
        "b_repo": b_repo, "l_repo": l_repo, "f_repo": f_repo, "r_repo": r_repo,
        "iam_repo": iam_repo, "svc": svc, "currency": currency,
        "admin": admin_actor, "admin_id": admin_id,
        "other_admin": other_admin, "ro_admin": ro_admin,
        "owner_actor": owner_actor, "tenant_actor": tenant_actor,
        "rel_b_p1": rel_b_p1, "rel_b_p2": rel_b_p2, "rel_o_p1": rel_o_p1,
    }


def _make_issued_assessment(env: dict[str, object], year: int, month: int, due: Decimal, payer=None):
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = env["apt"]  # type: ignore[assignment]
    lease: LeaseRecord = env["lease"]  # type: ignore[assignment]
    p = payer or env["payer1"]
    currency: str = env["currency"]  # type: ignore[assignment]
    stmt = l_repo.get_or_create_statement(bld.id, year, month, organization_id=org.id, currency=currency)
    assert stmt.id is not None
    l_repo.update_statement_status(stmt.public_uuid, "issued", total_amount=due, organization_id=org.id)
    assess = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org.id, statement_id=stmt.id, apartment_id=apt.id,
            lease_id=lease.id, lease_payer_id=p.id, payer_responsibility="tenant",
            currency=currency, amount_due=due,
        )
    )
    return stmt, assess


def _make_verified_payment(env: dict[str, object], amount: Decimal, *, status: str = "verified", alloc_assess=None, alloc_amt: Decimal | None = None, payment_date: date = date(2026, 1, 15)):
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = env["apt"]  # type: ignore[assignment]
    lease: LeaseRecord = env["lease"]  # type: ignore[assignment]
    payer1: LeasePayerRecord = env["payer1"]  # type: ignore[assignment]
    currency: str = env["currency"]  # type: ignore[assignment]
    pmt = l_repo.create_payment(
        PaymentRecord(
            organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
            payment_domain="common_charges", lease_id=lease.id, lease_payer_id=payer1.id,
            payment_date=payment_date, amount_base=amount, base_currency=currency,
            amount_original=amount, currency_original=currency,
            verification_status=status, recorded_by_user_id=env["admin_id"],  # type: ignore[arg-type]
        )
    )
    allocs = ()
    if alloc_assess is not None and alloc_amt is not None:
        alloc = l_repo.create_payment_allocation(
            PaymentAllocationRecord(
                organization_id=org.id, payment_id=pmt.id, target_type="common_charge_assessment",
                payment_domain="common_charges", common_charge_assessment_id=alloc_assess.id,
                lease_payer_id=payer1.id, allocated_amount=alloc_amt,
            )
        )
        allocs = (PaymentAllocationView(allocation=alloc, target_uuid=alloc_assess.public_uuid),)
        if status == "verified":
            _reconcile.reconcile_assessments_and_statements(
                ledger_repo=l_repo, building_id=bld.id, org_id=org.id,
                touched_assessments={alloc_assess.id: alloc_assess},
                finance_repo=env["f_repo"],  # type: ignore[arg-type]
            )
    view = PaymentView(
        payment=pmt, building_uuid=bld.public_uuid, apartment_uuid=apt.public_uuid, allocations=allocs,
    )
    return pmt, view


def test_credit_service_and_reconcile_have_no_framework_imports() -> None:
    for rel_path in (
        "app/services/credit_service.py",
        "app/services/inter_silo_settlement.py",
        "app/services/_payment_reconcile.py",
        "app/services/common_charges_service.py",
        "app/services/rent_billing_service.py",
    ):
        tree = ast.parse((PROJECT_ROOT / rel_path).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(FORBIDDEN_PREFIXES), f"{rel_path}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(FORBIDDEN_PREFIXES), f"{rel_path}: {node.module}"


def test_create_credit_from_all_six_sources_and_validations(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = env["apt"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    f_repo: SQLAlchemyFinanceRepository = env["f_repo"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    rel_b: FinancialRelationshipKey = env["rel_b_p1"]  # type: ignore[assignment]
    rel_o: FinancialRelationshipKey = env["rel_o_p1"]  # type: ignore[assignment]

    _, a_jan = _make_issued_assessment(env, 2026, 1, Decimal("32.00"))
    pmt_over, _ = _make_verified_payment(env, Decimal("50.00"), alloc_assess=a_jan, alloc_amt=Decimal("32.00"))
    pmt_pre, _ = _make_verified_payment(env, Decimal("40.00"))
    pmt_pending, _ = _make_verified_payment(env, Decimal("25.00"), status="pending_review")

    # 1. overpayment
    s_over = svc.create_credit_source(
        admin, relationship=rel_b, source_type="overpayment", amount=Decimal("18.00"),
        effective_date=date(2026, 1, 15), payment_uuid=pmt_over.public_uuid, idempotency_key="idem-over",
    )
    assert s_over.original_amount == Decimal("18.00")
    # Replay succeeds idempotently
    assert svc.create_credit_source(
        admin, relationship=rel_b, source_type="overpayment", amount=Decimal("18.00"),
        effective_date=date(2026, 1, 15), payment_uuid=pmt_over.public_uuid, idempotency_key="idem-over",
    ).public_uuid == s_over.public_uuid
    # Different payload with same key -> 409
    with pytest.raises(CreditConflictError):
        svc.create_credit_source(
            admin, relationship=rel_b, source_type="overpayment", amount=Decimal("10.00"),
            effective_date=date(2026, 1, 15), payment_uuid=pmt_over.public_uuid, idempotency_key="idem-over",
        )
    # Over-crediting the same payment fails
    with pytest.raises(CreditValidationError):
        svc.create_credit_source(
            admin, relationship=rel_b, source_type="overpayment", amount=Decimal("0.01"),
            effective_date=date(2026, 1, 15), payment_uuid=pmt_over.public_uuid,
        )
    # Pending payment rejected
    with pytest.raises(CreditValidationError):
        svc.create_credit_source(
            admin, relationship=rel_b, source_type="overpayment", amount=Decimal("25.00"),
            effective_date=date(2026, 1, 15), payment_uuid=pmt_pending.public_uuid,
        )

    # 2. prepayment
    s_pre = svc.create_credit_source(
        admin, relationship=rel_b, source_type="prepayment", amount=Decimal("40.00"),
        effective_date=date(2026, 1, 16), payment_uuid=pmt_pre.public_uuid,
    )
    assert s_pre.source_type == "prepayment"

    # 3. advance_settlement
    adv_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id, building_id=bld.id,
            title="Αγορά πετρελαίου", billing_year=2026, billing_month=1,
            currency_original="EUR", amount_original=Decimal("285.00"),
            base_currency="EUR", amount_base=Decimal("285.00"),
            payer_responsibility="tenant", collection_mode="standalone", status="issued",
            silo="building", beneficiary_type="building", origin_type="oil_purchase",
        )
    )
    adv_req = f_repo.create_advance_request(
        AdvanceRequestRecord(
            organization_id=org.id, building_id=bld.id, title="Πετρέλαιο",
            purpose_type="oil_purchase", total_requested=Decimal("300.00"),
            currency="EUR", status="issued",
        )
    )
    assert adv_req.id is not None and adv_bill.id is not None
    adv_st = f_repo.create_advance_settlement(
        AdvanceSettlementRecord(
            organization_id=org.id, building_id=bld.id, advance_request_id=adv_req.id,
            expense_bill_id=adv_bill.id,
            actual_total_amount=Decimal("285.00"), collected_total_amount=Decimal("300.00"),
            currency="EUR", settled_at=FIXED_NOW,
        )
    )
    s_adv = svc.create_credit_source(
        admin, relationship=rel_b, source_type="advance_settlement", amount=Decimal("15.00"),
        effective_date=date(2026, 1, 20), advance_settlement_uuid=adv_st.public_uuid,
    )
    assert s_adv.advance_settlement_id == adv_st.id

    # 4. third_party_expense (ownership silo)
    owner_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
            title="Επισκευή υδραυλικού", billing_year=2026, billing_month=1,
            currency_original="EUR", amount_original=Decimal("100.00"),
            base_currency="EUR", amount_base=Decimal("100.00"),
            payer_responsibility="owner", collection_mode="standalone", status="issued",
            silo="ownership", beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=env["owner"].id,  # type: ignore[attr-defined]
        )
    )
    owner_actor: ActorContext = env["owner_actor"]  # type: ignore[assignment]
    s_3p = svc.create_credit_source(
        owner_actor, relationship=rel_o, source_type="third_party_expense", amount=Decimal("100.00"),
        effective_date=date(2026, 1, 22), expense_bill_uuid=owner_bill.public_uuid,
    )
    assert s_3p.expense_bill_id == owner_bill.id

    # 5. correction (requires notes)
    with pytest.raises(CreditValidationError):
        svc.create_credit_source(
            admin, relationship=rel_b, source_type="correction", amount=Decimal("5.00"),
            effective_date=date(2026, 1, 25),
        )
    s_corr = svc.create_credit_source(
        admin, relationship=rel_b, source_type="correction", amount=Decimal("5.00"),
        effective_date=date(2026, 1, 25), notes="Διόρθωση χρέωσης Ιανουαρίου",
    )
    assert s_corr.source_type == "correction"

    # 6. opening_balance (requires notes)
    with pytest.raises(CreditValidationError):
        svc.create_credit_source(
            admin, relationship=rel_b, source_type="opening_balance", amount=Decimal("12.00"),
            effective_date=date(2026, 1, 1), notes="   ",
        )
    s_open = svc.create_credit_source(
        admin, relationship=rel_b, source_type="opening_balance", amount=Decimal("12.00"),
        effective_date=date(2026, 1, 1), notes="Μεταφορά από παλαιό καθολικό",
    )
    assert s_open.source_type == "opening_balance"


def test_manual_50_minus_32_credit_lifecycle_and_reconcile(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    f_repo: SQLAlchemyFinanceRepository = env["f_repo"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    rel_b: FinancialRelationshipKey = env["rel_b_p1"]  # type: ignore[assignment]

    _, a_jan = _make_issued_assessment(env, 2026, 1, Decimal("32.00"))
    _, a_feb = _make_issued_assessment(env, 2026, 2, Decimal("12.00"))
    _, a_mar = _make_issued_assessment(env, 2026, 3, Decimal("20.00"))

    _, pmt_view = _make_verified_payment(env, Decimal("50.00"), alloc_assess=a_jan, alloc_amt=Decimal("32.00"))
    credit = _reconcile.sync_payment_surplus_credit_source(
        finance_repo=f_repo, org_id=org.id, user_id=env["admin_id"],  # type: ignore[arg-type]
        payment_view=pmt_view, relationship=rel_b, credit_amount=Decimal("18.00"),
        idempotency_key="surplus-50-32",
    )
    assert credit is not None and credit.original_amount == Decimal("18.00")
    # Duplicate surplus rejected
    with pytest.raises(Exception):
        _reconcile.sync_payment_surplus_credit_source(
            finance_repo=f_repo, org_id=org.id, user_id=env["admin_id"],  # type: ignore[arg-type]
            payment_view=pmt_view, relationship=rel_b, credit_amount=Decimal("1.00"),
        )

    # Apply 12 EUR to February (12 EUR due -> paid, 6 EUR left)
    e1 = svc.apply_credit(
        admin, credit_source_uuid=credit.public_uuid,
        target_type="common_charge_assessment", target_uuid=a_feb.public_uuid,
        amount=Decimal("12.00"), effective_date=date(2026, 2, 1), idempotency_key="app-feb",
    )
    assert e1.amount == Decimal("12.00")
    feb_after = l_repo.get_assessment_by_uuid(a_feb.public_uuid, organization_id=org.id)
    assert feb_after is not None and feb_after.amount_paid == Decimal("12.00") and feb_after.status == "paid"

    s1 = svc.get_credit_source_summary(admin, credit.public_uuid)
    assert s1.original_amount == s1.applied_amount + s1.refunded_amount + s1.available_amount
    assert s1.available_amount == Decimal("6.00")

    # Apply remaining 6 EUR to March (20 EUR due -> 14 EUR open)
    svc.apply_credit(
        admin, credit_source_uuid=credit.public_uuid,
        target_type="common_charge_assessment", target_uuid=a_mar.public_uuid,
        amount=Decimal("6.00"), effective_date=date(2026, 3, 1), idempotency_key="app-mar",
    )
    mar_after = l_repo.get_assessment_by_uuid(a_mar.public_uuid, organization_id=org.id)
    assert mar_after is not None and mar_after.amount_paid == Decimal("6.00")
    assert mar_after.status == "partially_paid" and mar_after.balance_due == Decimal("14.00")

    # Double spend rejected
    with pytest.raises(CreditValidationError):
        svc.apply_credit(
            admin, credit_source_uuid=credit.public_uuid,
            target_type="common_charge_assessment", target_uuid=a_mar.public_uuid,
            amount=Decimal("1.00"), effective_date=date(2026, 3, 1), idempotency_key="app-mar-extra",
        )
    # Exact idempotent replay succeeds even after balance hits 0.00
    replay = svc.apply_credit(
        admin, credit_source_uuid=credit.public_uuid,
        target_type="common_charge_assessment", target_uuid=a_feb.public_uuid,
        amount=Decimal("12.00"), effective_date=date(2026, 2, 1), idempotency_key="app-feb",
    )
    assert replay.public_uuid == e1.public_uuid

    # Verify reconciling payment on March preserves the 6 EUR credit application
    _make_verified_payment(env, Decimal("14.00"), alloc_assess=mar_after, alloc_amt=Decimal("14.00"))
    mar_paid = l_repo.get_assessment_by_uuid(a_mar.public_uuid, organization_id=org.id)
    assert mar_paid is not None and mar_paid.amount_paid == Decimal("20.00") and mar_paid.status == "paid"

    # Reconciling again keeps 20.00
    _reconcile.reconcile_assessments_and_statements(
        ledger_repo=l_repo, building_id=bld.id, org_id=org.id,
        touched_assessments={mar_paid.id: mar_paid}, finance_repo=f_repo,
    )
    mar_final = l_repo.get_assessment_by_uuid(a_mar.public_uuid, organization_id=org.id)
    assert mar_final is not None and mar_final.amount_paid == Decimal("20.00")


def test_zero_net_balance_keeps_open_debt_and_excludes_restricted_credit(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = env["apt"]  # type: ignore[assignment]
    lease: LeaseRecord = env["lease"]  # type: ignore[assignment]
    payer1: LeasePayerRecord = env["payer1"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    rel_b: FinancialRelationshipKey = env["rel_b_p1"]  # type: ignore[assignment]

    # Standalone bill 20 EUR open
    bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id, building_id=bld.id, title="Φυσικό αέριο",
            billing_year=2026, billing_month=4, currency_original="EUR",
            amount_original=Decimal("20.00"), base_currency="EUR", amount_base=Decimal("20.00"),
            payer_responsibility="tenant", collection_mode="standalone", status="issued",
            silo="building", beneficiary_type="building",
        )
    )
    ea = l_repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=org.id, expense_bill_id=bill.id, building_id=bld.id,
            apartment_id=apt.id, lease_id=lease.id, lease_payer_id=payer1.id,
            payer_responsibility="tenant", payer_name="Μαρία", currency="EUR",
            amount_due=Decimal("20.00"), collection_mode="standalone", beneficiary_type="building",
        )
    )
    # 20 EUR free credit + 100 EUR restricted (earmarked) credit
    svc.create_credit_source(
        admin, relationship=rel_b, source_type="opening_balance", amount=Decimal("20.00"),
        effective_date=date(2026, 4, 1), notes="Ελεύθερο υπόλοιπο",
    )
    restricted = svc.create_credit_source(
        admin, relationship=rel_b, source_type="opening_balance", amount=Decimal("100.00"),
        effective_date=date(2026, 4, 1), is_restricted=True, notes="Δεσμευμένο ποσό",
    )

    summary = svc.get_relationship_balance_summary(admin, rel_b)
    assert summary.open_receivables == Decimal("20.00")
    assert summary.available_credit == Decimal("20.00")
    assert summary.restricted_credit == Decimal("100.00")
    assert summary.net_balance == Decimal("0.00")
    assert summary.has_open_receivables is True
    assert len(summary.receivables) == 1
    assert summary.receivables[0].target_uuid == ea.public_uuid
    assert summary.receivables[0].open_balance == Decimal("20.00")

    # Restricted credit cannot be applied or refunded as free credit
    with pytest.raises(CreditValidationError):
        svc.apply_credit(
            admin, credit_source_uuid=restricted.public_uuid,
            target_type="expense_allocation", target_uuid=ea.public_uuid,
            amount=Decimal("20.00"), effective_date=date(2026, 4, 2),
        )
    with pytest.raises(CreditValidationError):
        svc.refund_credit(
            admin, credit_source_uuid=restricted.public_uuid,
            amount=Decimal("10.00"), effective_date=date(2026, 4, 2),
        )

    # Extra free credit yields negative net balance while open debt still exists
    svc.create_credit_source(
        admin, relationship=rel_b, source_type="correction", amount=Decimal("15.00"),
        effective_date=date(2026, 4, 2), notes="Επιπλέον πίστωση",
    )
    summary2 = svc.get_relationship_balance_summary(admin, rel_b)
    assert summary2.net_balance == Decimal("-15.00")
    assert summary2.has_open_receivables is True


def test_refund_and_reversals_reopen_receivables_accurately(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    r_repo: SQLAlchemyRentRepository = env["r_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = env["apt"]  # type: ignore[assignment]
    lease: LeaseRecord = env["lease"]  # type: ignore[assignment]
    payer1: LeasePayerRecord = env["payer1"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    owner_actor: ActorContext = env["owner_actor"]  # type: ignore[assignment]
    rel_b: FinancialRelationshipKey = env["rel_b_p1"]  # type: ignore[assignment]
    rel_o: FinancialRelationshipKey = env["rel_o_p1"]  # type: ignore[assignment]

    _, assess = _make_issued_assessment(env, 2026, 5, Decimal("20.00"))
    src = svc.create_credit_source(
        admin, relationship=rel_b, source_type="opening_balance", amount=Decimal("30.00"),
        effective_date=date(2026, 5, 1), notes="Αρχική πίστωση",
    )
    # Apply 12 EUR credit + pay 8 EUR cash -> total 20 EUR paid
    app_entry = svc.apply_credit(
        admin, credit_source_uuid=src.public_uuid,
        target_type="common_charge_assessment", target_uuid=assess.public_uuid,
        amount=Decimal("12.00"), effective_date=date(2026, 5, 2),
    )
    _make_verified_payment(env, Decimal("8.00"), alloc_assess=assess, alloc_amt=Decimal("8.00"))
    refund_entry = svc.refund_credit(
        admin, credit_source_uuid=src.public_uuid, amount=Decimal("10.00"),
        effective_date=date(2026, 5, 3),
    )
    s_mid = svc.get_credit_source_summary(admin, src.public_uuid)
    assert s_mid.applied_amount == Decimal("12.00")
    assert s_mid.refunded_amount == Decimal("10.00")
    assert s_mid.available_amount == Decimal("8.00")

    # Cannot reverse more than available (8 EUR) while entries remain active
    with pytest.raises(CreditConflictError):
        svc.reverse_credit_source(
            admin, credit_source_uuid=src.public_uuid, reason="Υπερβολικός αντιλογισμός",
            amount=Decimal("20.00"),
        )

    # Reverse credit application -> assessment reopens to 8 EUR paid (cash preserved!), 12 EUR open
    rev_app = svc.reverse_credit_entry(
        admin, credit_entry_uuid=app_entry.public_uuid, reason="Λάθος μήνας",
    )
    assert rev_app.entry_type == "reversal"
    assess_after = l_repo.get_assessment_by_uuid(assess.public_uuid, organization_id=org.id)
    assert assess_after is not None
    assert assess_after.amount_paid == Decimal("8.00")
    assert assess_after.status == "partially_paid"
    assert assess_after.balance_due == Decimal("12.00")

    # Double reversal of same entry rejected
    with pytest.raises(CreditConflictError):
        svc.reverse_credit_entry(
            admin, credit_entry_uuid=app_entry.public_uuid, reason="Δεύτερη φορά",
        )

    # Reverse refund -> available becomes 30 EUR again
    svc.reverse_credit_entry(admin, credit_entry_uuid=refund_entry.public_uuid, reason="Ακύρωση επιστροφής")
    rev_src = svc.reverse_credit_source(admin, credit_source_uuid=src.public_uuid, reason="Λάθος εγγραφή")
    assert rev_src.reverses_source_id == src.id
    assert svc.get_credit_source_summary(admin, src.public_uuid).available_amount == Decimal("0.00")
    with pytest.raises(CreditConflictError):
        svc.reverse_credit_source(admin, credit_source_uuid=src.public_uuid, reason="Ξανά")

    # Rent charge payer credit application & reversal
    rc = r_repo.create_rent_charge(
        RentChargeRecord(
            organization_id=org.id, lease_id=lease.id,
            period_start=date(2026, 6, 1), period_end=date(2026, 7, 1),
            contractual_amount=Decimal("300.00"), amount_due=Decimal("300.00"), currency="EUR",
        )
    )
    r_repo.create_charge_beneficiary(
        RentChargeBeneficiaryRecord(
            organization_id=org.id, rent_charge_id=rc.id,
            beneficiary_id=env["owner"].id,  # type: ignore[attr-defined]
            ownership_right="full_ownership", share_percentage=Decimal("100.0000"),
            amount_expected=Decimal("300.00"),
        )
    )
    rcp = r_repo.create_charge_payer(
        RentChargePayerRecord(
            organization_id=org.id, rent_charge_id=rc.id, payer_id=payer1.id,
            amount_responsible=Decimal("300.00"),
        )
    )
    rent_src = svc.create_credit_source(
        owner_actor, relationship=rel_o, source_type="opening_balance", amount=Decimal("50.00"),
        effective_date=date(2026, 6, 1), notes="Πίστωση ενοικίου",
    )
    rent_app = svc.apply_credit(
        owner_actor, credit_source_uuid=rent_src.public_uuid,
        target_type="rent_charge_payer", target_uuid=rcp.public_uuid,
        amount=Decimal("50.00"), effective_date=date(2026, 6, 2),
    )
    rent_sum = svc.get_relationship_balance_summary(owner_actor, rel_o)
    assert rent_sum.open_receivables == Decimal("250.00")
    assert rent_sum.available_credit == Decimal("0.00")

    svc.reverse_credit_entry(owner_actor, credit_entry_uuid=rent_app.public_uuid, reason="Διόρθωση")
    rent_sum2 = svc.get_relationship_balance_summary(owner_actor, rel_o)
    assert rent_sum2.open_receivables == Decimal("300.00")
    assert rent_sum2.available_credit == Decimal("50.00")


def test_isolation_rbac_and_kwd_precision(db_session: Session) -> None:
    env = _make_env(db_session, currency="KWD")
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    other_admin: ActorContext = env["other_admin"]  # type: ignore[assignment]
    ro_admin: ActorContext = env["ro_admin"]  # type: ignore[assignment]
    tenant_actor: ActorContext = env["tenant_actor"]  # type: ignore[assignment]
    rel_p1: FinancialRelationshipKey = env["rel_b_p1"]  # type: ignore[assignment]
    rel_p2: FinancialRelationshipKey = env["rel_b_p2"]  # type: ignore[assignment]

    # KWD supports 3 decimals, rejects 4
    src = svc.create_credit_source(
        admin, relationship=rel_p1, source_type="opening_balance", amount=Decimal("10.125"),
        effective_date=date(2026, 6, 1), notes="KWD credit",
    )
    assert src.original_amount == Decimal("10.125")
    with pytest.raises(CreditValidationError):
        svc.create_credit_source(
            admin, relationship=rel_p1, source_type="opening_balance", amount=Decimal("1.1234"),
            effective_date=date(2026, 6, 1), notes="Too precise",
        )

    # Roommate isolation: payer1 credit cannot apply to payer2 assessment
    _, p2_assess = _make_issued_assessment(env, 2026, 6, Decimal("5.000"), payer=env["payer2"])
    with pytest.raises(CreditValidationError):
        svc.apply_credit(
            admin, credit_source_uuid=src.public_uuid,
            target_type="common_charge_assessment", target_uuid=p2_assess.public_uuid,
            amount=Decimal("5.000"), effective_date=date(2026, 6, 2),
        )
    assert svc.get_relationship_balance_summary(admin, rel_p2).available_credit == Decimal("0.000")

    # Zero Enumeration / 3-Silo RBAC denials
    for denied in (other_admin, ro_admin, tenant_actor):
        with pytest.raises(SiloAccessDeniedError):
            svc.create_credit_source(
                denied, relationship=rel_p1, source_type="opening_balance", amount=Decimal("1.000"),
                effective_date=date(2026, 6, 1), notes="Denied",
            )
    with pytest.raises(SiloAccessDeniedError):
        svc.get_credit_source_summary(other_admin, src.public_uuid)


def test_concurrent_credit_application_prevents_double_spend(db_engine: Engine) -> None:
    session_factory = sessionmaker(bind=db_engine, autoflush=False, expire_on_commit=False)

    with session_factory() as seed_session:
        env = _make_env(seed_session)
        svc: CreditService = env["svc"]  # type: ignore[assignment]
        admin: ActorContext = env["admin"]  # type: ignore[assignment]
        rel_b: FinancialRelationshipKey = env["rel_b_p1"]  # type: ignore[assignment]
        _, a1 = _make_issued_assessment(env, 2026, 7, Decimal("12.00"))
        _, a2 = _make_issued_assessment(env, 2026, 8, Decimal("12.00"))
        src = svc.create_credit_source(
            admin, relationship=rel_b, source_type="opening_balance", amount=Decimal("18.00"),
            effective_date=date(2026, 7, 1), notes="Race source",
        )
        seed_session.commit()
        src_uuid, a1_uuid, a2_uuid = src.public_uuid, a1.public_uuid, a2.public_uuid

    barrier = Barrier(2)

    def _worker(target_uuid: str, idem: str) -> str:
        with session_factory() as worker_session:
            worker_svc = CreditService(
                finance_repo=SQLAlchemyFinanceRepository(worker_session),
                ledger_repo=SQLAlchemyLedgerRepository(worker_session),
                building_repo=SQLAlchemyBuildingRepository(worker_session),
                iam_repo=SQLAlchemyIAMRepository(worker_session),
                rent_repo=SQLAlchemyRentRepository(worker_session),
                now_fn=lambda: FIXED_NOW,
            )
            barrier.wait()
            try:
                worker_svc.apply_credit(
                    admin, credit_source_uuid=src_uuid,
                    target_type="common_charge_assessment", target_uuid=target_uuid,
                    amount=Decimal("12.00"), effective_date=date(2026, 7, 5),
                    idempotency_key=idem,
                )
                worker_session.commit()
                return "ok"
            except CreditValidationError:
                worker_session.rollback()
                return "rejected"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_worker, a1_uuid, "race-1")
        f2 = pool.submit(_worker, a2_uuid, "race-2")
        outcomes = sorted((f1.result(), f2.result()))

    assert outcomes == ["ok", "rejected"]
    with session_factory() as check_session:
        check_svc = CreditService(
            finance_repo=SQLAlchemyFinanceRepository(check_session),
            ledger_repo=SQLAlchemyLedgerRepository(check_session),
            building_repo=SQLAlchemyBuildingRepository(check_session),
            iam_repo=SQLAlchemyIAMRepository(check_session),
            rent_repo=SQLAlchemyRentRepository(check_session),
            now_fn=lambda: FIXED_NOW,
        )
        summary = check_svc.get_credit_source_summary(admin, src_uuid)
        assert summary.applied_amount == Decimal("12.00")
        assert summary.available_amount == Decimal("6.00")


def _rent_config() -> object:
    return CountryRegistry.resolve("GR", contract_category="residential", reference_date=date(2026, 1, 1))


def _rent_open_balance(
    r_repo: SQLAlchemyRentRepository,
    f_repo: SQLAlchemyFinanceRepository,
    l_repo: SQLAlchemyLedgerRepository,
    *,
    org_id: int,
    charge_id: int,
    rcp_id: int,
    currency: str = "EUR",
) -> Decimal:
    base = r_repo.list_open_payer_balances((charge_id,), organization_id=org_id).get(rcp_id, Decimal("0.00"))
    cash = sum(
        (
            alloc.allocated_amount
            for pmt, alloc in r_repo.list_payments_by_charge_ids((charge_id,), organization_id=org_id)
            if pmt.verification_status == "verified"
            and alloc.payment_domain == "rent"
            and alloc.rent_charge_payer_id == rcp_id
        ),
        Decimal("0.00"),
    )
    cred = _reconcile.compute_target_credit_applied(
        finance_repo=f_repo,
        org_id=org_id,
        target_type="rent_charge_payer",
        target_id=rcp_id,
        currency=currency,
        ledger_repo=l_repo,
    )
    return max(Decimal("0.00"), base - cash - cred)


def test_automatic_common_charges_fifo_18_minus_12_minus_6_and_multi_source_fifo(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    b_repo: SQLAlchemyBuildingRepository = env["b_repo"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    f_repo: SQLAlchemyFinanceRepository = env["f_repo"]  # type: ignore[assignment]
    iam_repo: SQLAlchemyIAMRepository = env["iam_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = env["apt"]  # type: ignore[assignment]
    lease: LeaseRecord = env["lease"]  # type: ignore[assignment]
    payer1: LeasePayerRecord = env["payer1"]  # type: ignore[assignment]
    payer2: LeasePayerRecord = env["payer2"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    rel_p1: FinancialRelationshipKey = env["rel_b_p1"]  # type: ignore[assignment]

    # Single active tenant (100%) on apt for clean 32 -> 12 -> 20 manual walkthrough
    b_repo.update_lease_payer(
        LeasePayerRecord(
            id=payer1.id, public_uuid=payer1.public_uuid, lease_id=lease.id, organization_id=org.id,
            payer_name=payer1.payer_name, payer_role="primary_tenant",
            split_type="percentage", split_value=Decimal("100.0000"), is_active=True,
        ),
        organization_id=org.id,
    )
    b_repo.update_lease_payer(
        LeasePayerRecord(
            id=payer2.id, public_uuid=payer2.public_uuid, lease_id=lease.id, organization_id=org.id,
            payer_name=payer2.payer_name, payer_role="co_tenant",
            split_type="percentage", split_value=Decimal("0.0000"), is_active=False,
        ),
        organization_id=org.id,
    )

    cc_svc = CommonChargesService(
        ledger_repo=l_repo, building_repo=b_repo, iam_repo=iam_repo,
        finance_repo=f_repo, now_fn=lambda: FIXED_NOW,
    )

    def _create_cc_bill(year: int, month: int, amount: Decimal) -> None:
        l_repo.create_expense_bill(
            ExpenseBillRecord(
                organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
                title=f"Κοινόχρηστα {year}-{month:02d}",
                billing_year=year, billing_month=month, bill_date=date(year, month, 5),
                currency_original="EUR", amount_original=amount,
                base_currency="EUR", amount_base=amount,
                payer_responsibility="tenant", collection_mode="common_charges",
                status="issued", issued_at=FIXED_NOW,
                silo="building", beneficiary_type="building",
            )
        )

    # January: 32 EUR common charges, 50 EUR verified payment -> 18 EUR overpayment credit
    _create_cc_bill(2026, 1, Decimal("32.00"))
    jan_draft = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=1)
    jan_issued = cc_svc.issue_statement(admin, statement_uuid=jan_draft.statement.public_uuid)
    jan_assess = jan_issued.assessments[0].assessment
    assert jan_assess.amount_due == Decimal("32.00")

    _, pmt_view = _make_verified_payment(env, Decimal("50.00"), alloc_assess=jan_assess, alloc_amt=Decimal("32.00"))
    credit = _reconcile.sync_payment_surplus_credit_source(
        finance_repo=f_repo, org_id=org.id, user_id=env["admin_id"],  # type: ignore[arg-type]
        payment_view=pmt_view, relationship=rel_p1, credit_amount=Decimal("18.00"),
    )
    assert credit is not None

    # February: 12 EUR common charges -> draft MUST NOT consume credit; issue auto-applies 12 EUR, leaving 6 EUR
    _create_cc_bill(2026, 2, Decimal("12.00"))
    feb_draft = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=2)
    assert feb_draft.assessments[0].assessment.amount_paid == Decimal("0.00")
    assert svc.get_credit_source_summary(admin, credit.public_uuid).available_amount == Decimal("18.00")

    feb_issued = cc_svc.issue_statement(admin, statement_uuid=feb_draft.statement.public_uuid)
    feb_assess = feb_issued.assessments[0].assessment
    assert feb_issued.statement.status == "paid"
    assert feb_assess.amount_paid == Decimal("12.00")
    assert feb_assess.status == "paid"
    assert feb_assess.balance_due == Decimal("0.00")
    assert svc.get_credit_source_summary(admin, credit.public_uuid).available_amount == Decimal("6.00")

    # March: 20 EUR common charges -> issue auto-applies remaining 6 EUR, leaving 14 EUR payable and 0 EUR credit
    _create_cc_bill(2026, 3, Decimal("20.00"))
    mar_draft = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=3)
    mar_issued = cc_svc.issue_statement(admin, statement_uuid=mar_draft.statement.public_uuid)
    mar_assess = mar_issued.assessments[0].assessment
    assert mar_issued.statement.status == "partially_paid"
    assert mar_assess.amount_paid == Decimal("6.00")
    assert mar_assess.status == "partially_paid"
    assert mar_assess.balance_due == Decimal("14.00")
    assert svc.get_credit_source_summary(admin, credit.public_uuid).available_amount == Decimal("0.00")

    # Multi-source & chronological-charge FIFO:
    # March still has 14 EUR open! Add two free common-charge credits (10 EUR on Mar 10 + 8 EUR on Mar 20 = 18 EUR).
    # When April (10 EUR) is issued, chronological FIFO MUST pay older March (14 EUR) FIRST (10 from s1 + 4 from s2),
    # and apply the remaining 4 EUR of s2 to April (leaving 6 EUR open on April)!
    s_older = svc.create_credit_source(
        admin, relationship=rel_p1, source_type="correction", amount=Decimal("10.00"),
        effective_date=date(2026, 3, 10), notes="Παλαιότερη διόρθωση κοινοχρήστων",
    )
    s_newer = svc.create_credit_source(
        admin, relationship=rel_p1, source_type="opening_balance", amount=Decimal("8.00"),
        effective_date=date(2026, 3, 20), notes="Νεότερο υπόλοιπο κοινοχρήστων",
    )
    _create_cc_bill(2026, 4, Decimal("10.00"))
    apr_draft = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=4)
    apr_issued = cc_svc.issue_statement(admin, statement_uuid=apr_draft.statement.public_uuid)

    mar_reloaded = l_repo.get_assessment_by_uuid(mar_assess.public_uuid, organization_id=org.id)
    assert mar_reloaded is not None and mar_reloaded.amount_paid == Decimal("20.00") and mar_reloaded.status == "paid"
    apr_assess = apr_issued.assessments[0].assessment
    assert apr_assess.amount_paid == Decimal("4.00") and apr_assess.balance_due == Decimal("6.00")
    assert svc.get_credit_source_summary(admin, s_older.public_uuid).available_amount == Decimal("0.00")
    assert svc.get_credit_source_summary(admin, s_newer.public_uuid).available_amount == Decimal("0.00")


def test_automatic_rent_fifo_18_minus_12_minus_6_same_lease_and_beneficiary(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    b_repo: SQLAlchemyBuildingRepository = env["b_repo"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    f_repo: SQLAlchemyFinanceRepository = env["f_repo"]  # type: ignore[assignment]
    r_repo: SQLAlchemyRentRepository = env["r_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = env["apt"]  # type: ignore[assignment]
    owner: UnitOwnerRecord = env["owner"]  # type: ignore[assignment]
    owner_actor: ActorContext = env["owner_actor"]  # type: ignore[assignment]

    # Dedicated lease with versioned terms 32 EUR (Jan), 12 EUR (Feb), 20 EUR (Mar)
    lease = b_repo.create_lease(
        LeaseRecord(
            apartment_id=apt.id, organization_id=org.id, tenant_name="Ελένη",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("32.00"), currency="EUR",
        )
    )
    assert lease.id is not None and bld.id is not None and apt.id is not None and owner.id is not None
    payer = b_repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=lease.id, organization_id=org.id, payer_name="Ελένη",
            payer_role="primary_tenant", split_type="percentage", split_value=Decimal("100.0000"),
        )
    )
    assert payer.id is not None
    for start, end, amt in (
        (date(2026, 1, 1), date(2026, 2, 1), Decimal("32.00")),
        (date(2026, 2, 1), date(2026, 3, 1), Decimal("12.00")),
        (date(2026, 3, 1), None, Decimal("20.00")),
    ):
        r_repo.create_rent_term(
            LeaseRentTermRecord(
                organization_id=org.id, lease_id=lease.id, monthly_amount=amt,
                valid_from=start, valid_to=end, coverage_from=start, coverage_to=end,
                currency="EUR", due_day=10,
            )
        )

    rel_rent = FinancialRelationshipKey(
        organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
        payer_responsibility="tenant", payer_role="primary_tenant",
        silo="ownership", beneficiary_type="unit_owner", beneficiary_id=owner.id,
        currency="EUR", lease_id=lease.id, lease_payer_id=payer.id,
    )
    rent_svc = RentBillingService(r_repo, b_repo, finance_repo=f_repo, ledger_repo=l_repo)
    cfg = _rent_config()

    # Issue January rent (32 EUR), pay 50 EUR verified rent -> 18 EUR overpayment credit
    jan_res = rent_svc.generate_missing(
        org.id, lease.public_uuid, config=cfg,  # type: ignore[arg-type]
        now=datetime(2026, 1, 15, tzinfo=timezone.utc), window_end=date(2026, 2, 1),
    )
    assert len(jan_res.created) == 1
    jan_charge = jan_res.created[0]
    assert jan_charge.id is not None
    jan_rcp = r_repo.list_charge_payers(jan_charge.id, organization_id=org.id)[0]
    assert jan_rcp.id is not None

    rent_pmt = l_repo.create_payment(
        PaymentRecord(
            organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
            payment_domain="rent", lease_id=lease.id, lease_payer_id=payer.id,
            payment_date=date(2026, 1, 15), amount_base=Decimal("50.00"), base_currency="EUR",
            amount_original=Decimal("50.00"), currency_original="EUR",
            verification_status="verified", beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner.id,
        )
    )
    assert rent_pmt.id is not None
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org.id, payment_id=rent_pmt.id, target_type="rent",
            payment_domain="rent", rent_charge_payer_id=jan_rcp.id,
            lease_payer_id=payer.id, allocated_amount=Decimal("32.00"),
        )
    )
    rent_credit = svc.create_credit_source(
        owner_actor, relationship=rel_rent, source_type="overpayment", amount=Decimal("18.00"),
        effective_date=date(2026, 1, 15), payment_uuid=rent_pmt.public_uuid,
    )

    # Dry-run preview of February (12 EUR) MUST NOT consume credit
    feb_preview = rent_svc.generate_missing(
        org.id, lease.public_uuid, config=cfg, dry_run=True,  # type: ignore[arg-type]
        now=datetime(2026, 2, 15, tzinfo=timezone.utc), window_end=date(2026, 3, 1),
    )
    assert len(feb_preview.drafts) == 1 and feb_preview.created == ()
    assert svc.get_credit_source_summary(owner_actor, rent_credit.public_uuid).available_amount == Decimal("18.00")

    # Issue February (12 EUR) -> auto-applies 12 EUR, leaving 6 EUR credit and 0 EUR open on Jan & Feb
    feb_res = rent_svc.generate_missing(
        org.id, lease.public_uuid, config=cfg,  # type: ignore[arg-type]
        now=datetime(2026, 2, 15, tzinfo=timezone.utc), window_end=date(2026, 3, 1),
    )
    assert len(feb_res.created) == 1
    feb_charge = feb_res.created[0]
    assert feb_charge.id is not None
    feb_rcp = r_repo.list_charge_payers(feb_charge.id, organization_id=org.id)[0]
    assert feb_rcp.id is not None
    assert _rent_open_balance(r_repo, f_repo, l_repo, org_id=org.id, charge_id=jan_charge.id, rcp_id=jan_rcp.id) == Decimal("0.00")
    assert _rent_open_balance(r_repo, f_repo, l_repo, org_id=org.id, charge_id=feb_charge.id, rcp_id=feb_rcp.id) == Decimal("0.00")
    assert svc.get_credit_source_summary(owner_actor, rent_credit.public_uuid).available_amount == Decimal("6.00")

    # Issue March (20 EUR) -> auto-applies remaining 6 EUR, leaving 14 EUR open on March and 0 EUR credit
    mar_res = rent_svc.generate_missing(
        org.id, lease.public_uuid, config=cfg,  # type: ignore[arg-type]
        now=datetime(2026, 3, 15, tzinfo=timezone.utc), window_end=date(2026, 4, 1),
    )
    assert len(mar_res.created) == 1
    mar_charge = mar_res.created[0]
    assert mar_charge.id is not None
    mar_rcp = r_repo.list_charge_payers(mar_charge.id, organization_id=org.id)[0]
    assert mar_rcp.id is not None
    assert _rent_open_balance(r_repo, f_repo, l_repo, org_id=org.id, charge_id=mar_charge.id, rcp_id=mar_rcp.id) == Decimal("14.00")
    assert svc.get_credit_source_summary(owner_actor, rent_credit.public_uuid).available_amount == Decimal("0.00")


def test_automatic_offsets_isolate_roommates_leases_beneficiaries_domains_and_restricted(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    b_repo: SQLAlchemyBuildingRepository = env["b_repo"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    f_repo: SQLAlchemyFinanceRepository = env["f_repo"]  # type: ignore[assignment]
    r_repo: SQLAlchemyRentRepository = env["r_repo"]  # type: ignore[assignment]
    iam_repo: SQLAlchemyIAMRepository = env["iam_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = env["apt"]  # type: ignore[assignment]
    owner: UnitOwnerRecord = env["owner"]  # type: ignore[assignment]
    lease: LeaseRecord = env["lease"]  # type: ignore[assignment]
    maria: LeasePayerRecord = env["payer1"]  # type: ignore[assignment]
    nikos: LeasePayerRecord = env["payer2"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    owner_actor: ActorContext = env["owner_actor"]  # type: ignore[assignment]
    rel_b_maria: FinancialRelationshipKey = env["rel_b_p1"]  # type: ignore[assignment]
    rel_b_nikos: FinancialRelationshipKey = env["rel_b_p2"]  # type: ignore[assignment]
    rel_o_maria: FinancialRelationshipKey = env["rel_o_p1"]  # type: ignore[assignment]
    assert bld.id is not None and apt.id is not None and lease.id is not None
    assert maria.id is not None and nikos.id is not None and owner.id is not None

    # 1. Roommates (Μαρία & Νίκος 50/50) + exclusions on Common Charges:
    # - Maria has 20 EUR eligible free common-charges credit.
    # - Nikos has 100 EUR RESTRICTED credit, 40 EUR standalone private_bill overpayment, 30 EUR unverified payment credit,
    #   and 50 EUR ownership-silo rent credit -> NONE of Nikos's credits may auto-apply to common charges!
    maria_cc_credit = svc.create_credit_source(
        admin, relationship=rel_b_maria, source_type="opening_balance", amount=Decimal("20.00"),
        effective_date=date(2026, 1, 10), notes="Πίστωση Μαρίας (50 - 30)",
    )
    nikos_restricted = svc.create_credit_source(
        admin, relationship=rel_b_nikos, source_type="opening_balance", amount=Decimal("100.00"),
        effective_date=date(2026, 1, 10), is_restricted=True, notes="Δεσμευμένο Νίκου",
    )
    nikos_standalone_pmt = l_repo.create_payment(
        PaymentRecord(
            organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
            payment_domain="private_bill", lease_id=lease.id, lease_payer_id=nikos.id,
            payment_date=date(2026, 1, 11), amount_base=Decimal("40.00"), base_currency="EUR",
            amount_original=Decimal("40.00"), currency_original="EUR", verification_status="verified",
        )
    )
    nikos_standalone_credit = svc.create_credit_source(
        admin, relationship=rel_b_nikos, source_type="prepayment", amount=Decimal("40.00"),
        effective_date=date(2026, 1, 11), payment_uuid=nikos_standalone_pmt.public_uuid,
    )
    rel_o_nikos = FinancialRelationshipKey(
        organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
        payer_responsibility="tenant", payer_role="co_tenant",
        silo="ownership", beneficiary_type="unit_owner", beneficiary_id=owner.id,
        currency="EUR", lease_id=lease.id, lease_payer_id=nikos.id,
    )
    nikos_rent_credit = svc.create_credit_source(
        owner_actor, relationship=rel_o_nikos, source_type="opening_balance", amount=Decimal("10.00"),
        effective_date=date(2026, 1, 12), notes="Πίστωση ενοικίου Νίκου",
    )

    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
            title="Κοινόχρηστα Φεβρουαρίου (30 + 30)",
            billing_year=2026, billing_month=2, bill_date=date(2026, 2, 1),
            currency_original="EUR", amount_original=Decimal("60.00"),
            base_currency="EUR", amount_base=Decimal("60.00"),
            payer_responsibility="tenant", collection_mode="common_charges",
            status="issued", issued_at=FIXED_NOW, silo="building", beneficiary_type="building",
        )
    )
    cc_svc = CommonChargesService(
        ledger_repo=l_repo, building_repo=b_repo, iam_repo=iam_repo,
        finance_repo=f_repo, now_fn=lambda: FIXED_NOW,
    )
    cc_draft = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=2)
    cc_issued = cc_svc.issue_statement(admin, statement_uuid=cc_draft.statement.public_uuid)
    by_payer = {a.assessment.lease_payer_id: a.assessment for a in cc_issued.assessments}
    # Maria's 30 EUR charge gets her 20 EUR credit (10 EUR remaining); Nikos's 30 EUR charge stays 0 EUR paid!
    assert by_payer[maria.id].amount_paid == Decimal("20.00")
    assert by_payer[maria.id].balance_due == Decimal("10.00")
    assert by_payer[nikos.id].amount_paid == Decimal("0.00")
    assert by_payer[nikos.id].balance_due == Decimal("30.00")
    assert svc.get_credit_source_summary(admin, maria_cc_credit.public_uuid).available_amount == Decimal("0.00")
    assert svc.get_credit_source_summary(admin, nikos_restricted.public_uuid).available_amount == Decimal("100.00")
    assert svc.get_credit_source_summary(admin, nikos_standalone_credit.public_uuid).available_amount == Decimal("40.00")
    assert svc.get_credit_source_summary(owner_actor, nikos_rent_credit.public_uuid).available_amount == Decimal("10.00")

    # 2. Rent isolation: co-owners (50/50 beneficiary cap), roommates, restricted, third_party_expense, and other lease
    b_repo.update_unit_owner(
        UnitOwnerRecord(
            id=owner.id, public_uuid=owner.public_uuid, apartment_id=apt.id, organization_id=org.id,
            user_id=owner.user_id, owner_name=owner.owner_name,
            ownership_share_pct=Decimal("50.0000"), ownership_type="full_ownership", is_active=True,
        ),
        organization_id=org.id,
    )
    co_owner = b_repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt.id, organization_id=org.id, owner_name="Συνιδιοκτήτης 50%",
            ownership_share_pct=Decimal("50.0000"), ownership_type="full_ownership", is_active=True,
        )
    )
    assert co_owner.id is not None

    # Maria has:
    # - 100 EUR eligible rent credit with owner 1 (whose 50% share of Maria's 150 EUR half-rent is at most 75 EUR!)
    # - 80 EUR RESTRICTED credit with owner 1 (must be ignored)
    # - 60 EUR third_party_expense credit with owner 1 (must require manual settlement, NOT auto-applied!)
    maria_rent_credit = svc.create_credit_source(
        owner_actor, relationship=rel_o_maria, source_type="opening_balance", amount=Decimal("100.00"),
        effective_date=date(2026, 1, 5), notes="Ελεύθερη πίστωση ενοικίου Μαρίας προς Ιδιοκτήτη 1",
    )
    maria_rent_restricted = svc.create_credit_source(
        owner_actor, relationship=rel_o_maria, source_type="opening_balance", amount=Decimal("80.00"),
        effective_date=date(2026, 1, 6), is_restricted=True, notes="Δεσμευμένο στην ιδιοκτησία",
    )
    repair_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
            title="Επισκευή θερμοσίφωνα", billing_year=2026, billing_month=1,
            currency_original="EUR", amount_original=Decimal("60.00"),
            base_currency="EUR", amount_base=Decimal("60.00"),
            payer_responsibility="owner", collection_mode="standalone", status="issued",
            silo="ownership", beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner.id,
        )
    )
    maria_3p_credit = svc.create_credit_source(
        owner_actor, relationship=rel_o_maria, source_type="third_party_expense", amount=Decimal("60.00"),
        effective_date=date(2026, 1, 7), expense_bill_uuid=repair_bill.public_uuid,
    )

    r_repo.create_rent_term(
        LeaseRentTermRecord(
            organization_id=org.id, lease_id=lease.id, monthly_amount=Decimal("300.00"),
            valid_from=date(2026, 1, 1), coverage_from=date(2026, 1, 1), currency="EUR", due_day=10,
        )
    )
    rent_svc = RentBillingService(r_repo, b_repo, finance_repo=f_repo, ledger_repo=l_repo)
    cfg = _rent_config()
    rent_res = rent_svc.generate_missing(
        org.id, lease.public_uuid, config=cfg,  # type: ignore[arg-type]
        now=datetime(2026, 1, 15, tzinfo=timezone.utc), window_end=date(2026, 2, 1),
    )
    assert len(rent_res.created) == 1
    rc = rent_res.created[0]
    assert rc.id is not None
    rc_payers = {p.payer_id: p for p in r_repo.list_charge_payers(rc.id, organization_id=org.id)}
    maria_rcp, nikos_rcp = rc_payers[maria.id], rc_payers[nikos.id]
    assert maria_rcp.id is not None and nikos_rcp.id is not None

    # Maria owed 150 EUR total (75 EUR to owner 1, 75 EUR to co_owner 2):
    # Only 75 EUR is auto-applied from maria_rent_credit (leaving 25 EUR credit with owner 1, and 75 EUR open for co_owner 2).
    # Nikos owed 150 EUR and had 10 EUR nikos_rent_credit with owner 1 -> 10 EUR applied to Nikos, 140 EUR open!
    assert _rent_open_balance(r_repo, f_repo, l_repo, org_id=org.id, charge_id=rc.id, rcp_id=maria_rcp.id) == Decimal("75.00")
    assert _rent_open_balance(r_repo, f_repo, l_repo, org_id=org.id, charge_id=rc.id, rcp_id=nikos_rcp.id) == Decimal("140.00")
    assert svc.get_credit_source_summary(owner_actor, maria_rent_credit.public_uuid).available_amount == Decimal("25.00")
    assert svc.get_credit_source_summary(owner_actor, maria_rent_restricted.public_uuid).available_amount == Decimal("80.00")
    assert svc.get_credit_source_summary(owner_actor, maria_3p_credit.public_uuid).available_amount == Decimal("60.00")
    assert svc.get_credit_source_summary(owner_actor, nikos_rent_credit.public_uuid).available_amount == Decimal("0.00")

    # 3. Cross-lease isolation: a new lease on the same apartment & same owner MUST NOT consume Maria's 25 EUR credit from old lease
    lease2 = b_repo.create_lease(
        LeaseRecord(
            apartment_id=apt.id, organization_id=org.id, tenant_name="Μαρία",
            start_date=date(2027, 1, 1), monthly_rent=Decimal("300.00"), currency="EUR",
        )
    )
    assert lease2.id is not None
    maria_new = b_repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=lease2.id, organization_id=org.id, payer_name="Μαρία",
            payer_role="primary_tenant", split_type="percentage", split_value=Decimal("100.0000"),
        )
    )
    assert maria_new.id is not None
    r_repo.create_rent_term(
        LeaseRentTermRecord(
            organization_id=org.id, lease_id=lease2.id, monthly_amount=Decimal("300.00"),
            valid_from=date(2027, 1, 1), coverage_from=date(2027, 1, 1), currency="EUR", due_day=10,
        )
    )
    res_l2 = rent_svc.generate_missing(
        org.id, lease2.public_uuid, config=cfg,  # type: ignore[arg-type]
        now=datetime(2027, 1, 15, tzinfo=timezone.utc), window_end=date(2027, 2, 1),
    )
    assert len(res_l2.created) == 1
    rc2 = res_l2.created[0]
    assert rc2.id is not None
    rcp2 = r_repo.list_charge_payers(rc2.id, organization_id=org.id)[0]
    assert rcp2.id is not None
    assert _rent_open_balance(r_repo, f_repo, l_repo, org_id=org.id, charge_id=rc2.id, rcp_id=rcp2.id) == Decimal("300.00")
    assert svc.get_credit_source_summary(owner_actor, maria_rent_credit.public_uuid).available_amount == Decimal("25.00")


def _make_dual_role_actor(
    env: dict[str, object],
    *,
    email: str = "dual@test.local",
    active_role: str = "building_admin",
    ownership_apt: ApartmentRecord | None = None,
    ownership_type: str = "full_ownership",
    building_ro: bool = False,
    owner_ro: bool = False,
    link_existing_owner: UnitOwnerRecord | None = None,
) -> tuple[ActorContext, UnitOwnerRecord]:
    iam_repo: SQLAlchemyIAMRepository = env["iam_repo"]  # type: ignore[assignment]
    b_repo: SQLAlchemyBuildingRepository = env["b_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = ownership_apt or env["apt"]  # type: ignore[assignment]
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            phone_e164="+306900000099",
            password_hash=pwd_svc.hash_password("TestPass123!"),
            is_active=True,
        )
    )
    assert user.id is not None and bld.id is not None and apt.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=user.id,
            role="building_admin",
            scope_type="building",
            scope_id=bld.id,
            is_read_only=building_ro,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org.id,
            user_id=user.id,
            role="unit_owner",
            scope_type="unit",
            scope_id=apt.id,
            is_read_only=owner_ro,
        )
    )
    if link_existing_owner is not None:
        updated_owner = b_repo.update_unit_owner(
            UnitOwnerRecord(
                id=link_existing_owner.id,
                public_uuid=link_existing_owner.public_uuid,
                apartment_id=link_existing_owner.apartment_id,
                organization_id=org.id,
                user_id=user.id,
                owner_name=link_existing_owner.owner_name,
                ownership_share_pct=link_existing_owner.ownership_share_pct,
                ownership_type=ownership_type,
                is_active=True,
            ),
            organization_id=org.id,
        )
        assert updated_owner is not None
        owner_rec = updated_owner
    else:
        owner_rec = b_repo.create_unit_owner(
            UnitOwnerRecord(
                apartment_id=apt.id,
                organization_id=org.id,
                user_id=user.id,
                owner_name=f"Owner {email}",
                ownership_share_pct=Decimal("100.0000"),
                ownership_type=ownership_type,
                is_active=True,
            )
        )
    actor = ActorContext(
        organization_uuid=org.public_uuid,
        user_uuid=user.public_uuid,
        active_role=active_role,
    )
    return actor, owner_rec


def _make_inter_silo_svc(env: dict[str, object]) -> InterSiloSettlementService:
    return InterSiloSettlementService(
        finance_repo=env["f_repo"],  # type: ignore[arg-type]
        ledger_repo=env["l_repo"],  # type: ignore[arg-type]
        building_repo=env["b_repo"],  # type: ignore[arg-type]
        iam_repo=env["iam_repo"],  # type: ignore[arg-type]
        rent_repo=env["r_repo"],  # type: ignore[arg-type]
        now_fn=lambda: FIXED_NOW,
    )


def test_inter_silo_manual_walkthrough_and_separate_cash_settlement(db_session: Session) -> None:
    """FINANCE_MANUAL §6: 100 EUR owner repair -> 25 + 30 + 20 + 25 across Jan-Apr, 10 EUR open."""
    env = _make_env(db_session)
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    f_repo: SQLAlchemyFinanceRepository = env["f_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = env["apt"]  # type: ignore[assignment]
    owner: UnitOwnerRecord = env["owner"]  # type: ignore[assignment]
    rel_o: FinancialRelationshipKey = env["rel_o_p1"]  # type: ignore[assignment]
    rel_b: FinancialRelationshipKey = env["rel_b_p1"]  # type: ignore[assignment]

    dual, _ = _make_dual_role_actor(env, link_existing_owner=owner)
    dual_owner = ActorContext(
        organization_uuid=dual.organization_uuid,
        user_uuid=dual.user_uuid,
        active_role="unit_owner",
    )
    is_svc = _make_inter_silo_svc(env)

    repair_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org.id, building_id=bld.id, apartment_id=apt.id,
            title="Επισκευή βλάβης", billing_year=2026, billing_month=1,
            currency_original="EUR", amount_original=Decimal("100.00"),
            base_currency="EUR", amount_base=Decimal("100.00"),
            payer_responsibility="owner", collection_mode="standalone", status="issued",
            silo="ownership", beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner.id,
        )
    )
    src = svc.create_credit_source(
        dual_owner, relationship=rel_o, source_type="third_party_expense", amount=Decimal("100.00"),
        effective_date=date(2026, 1, 2), expense_bill_uuid=repair_bill.public_uuid,
        notes="Πληρώθηκε από τον μισθωτή",
    )

    _, a_jan = _make_issued_assessment(env, 2026, 1, Decimal("25.00"))
    _, a_feb = _make_issued_assessment(env, 2026, 2, Decimal("30.00"))
    _, a_mar = _make_issued_assessment(env, 2026, 3, Decimal("20.00"))
    _, a_apr = _make_issued_assessment(env, 2026, 4, Decimal("35.00"))

    # Optional note omitted on Jan, provided on Feb
    r_jan = svc.settle_inter_silo(
        dual, credit_source_uuid=src.public_uuid,
        target_type="common_charge_assessment", target_uuid=a_jan.public_uuid,
        amount=Decimal("25.00"), effective_date=date(2026, 1, 10),
        idempotency_key="is-jan",
    )
    assert r_jan.from_silo == "ownership" and r_jan.to_silo == "building"
    assert r_jan.cash_status == "pending"
    assert r_jan.settlement.cash_settled_at is None
    assert r_jan.credit_entry.counterpart_ref == r_jan.settlement.counterpart_group_uuid
    assert svc.get_credit_source_summary(dual_owner, src.public_uuid).available_amount == Decimal("75.00")

    r_feb = is_svc.settle_inter_silo(
        dual, credit_source_uuid=src.public_uuid,
        target_type="common_charge_assessment", target_uuid=a_feb.public_uuid,
        amount=Decimal("30.00"), effective_date=date(2026, 2, 10),
        notes="Κατόπιν προφορικής συνεννόησης", idempotency_key="is-feb",
    )
    assert r_feb.settlement.notes == "Κατόπιν προφορικής συνεννόησης"
    assert svc.get_credit_source_summary(dual_owner, src.public_uuid).available_amount == Decimal("45.00")

    is_svc.settle_inter_silo(
        dual, credit_source_uuid=src.public_uuid,
        target_type="common_charge_assessment", target_uuid=a_mar.public_uuid,
        amount=Decimal("20.00"), effective_date=date(2026, 3, 10),
        idempotency_key="is-mar",
    )
    assert svc.get_credit_source_summary(dual_owner, src.public_uuid).available_amount == Decimal("25.00")

    r_apr = is_svc.settle_inter_silo(
        dual, credit_source_uuid=src.public_uuid,
        target_type="common_charge_assessment", target_uuid=a_apr.public_uuid,
        amount=Decimal("25.00"), effective_date=date(2026, 4, 10),
        idempotency_key="is-apr",
    )
    assert svc.get_credit_source_summary(dual_owner, src.public_uuid).available_amount == Decimal("0.00")

    # Verify all four monthly assessments
    for a, exp_paid, exp_status in (
        (a_jan, Decimal("25.00"), "paid"),
        (a_feb, Decimal("30.00"), "paid"),
        (a_mar, Decimal("20.00"), "paid"),
        (a_apr, Decimal("25.00"), "partially_paid"),
    ):
        refreshed = l_repo.get_assessment_by_uuid(a.public_uuid, organization_id=org.id)
        assert refreshed is not None
        assert refreshed.amount_paid == exp_paid
        assert refreshed.status == exp_status
    apr_after = l_repo.get_assessment_by_uuid(a_apr.public_uuid, organization_id=org.id)
    assert apr_after is not None and apr_after.balance_due == Decimal("10.00")
    # Building relationship sees 10 EUR open receivable and 0 EUR building credit
    b_sum = svc.get_relationship_balance_summary(dual, rel_b)
    assert b_sum.open_receivables == Decimal("10.00")
    assert b_sum.available_credit == Decimal("0.00")

    # Idempotent replay succeeds even after available credit hits 0.00
    replay = is_svc.settle_inter_silo(
        dual, credit_source_uuid=src.public_uuid,
        target_type="common_charge_assessment", target_uuid=a_jan.public_uuid,
        amount=Decimal("25.00"), effective_date=date(2026, 1, 10),
        idempotency_key="is-jan",
    )
    assert replay.settlement.public_uuid == r_jan.settlement.public_uuid

    # Mismatched idempotency key -> 409
    with pytest.raises(CreditConflictError):
        is_svc.settle_inter_silo(
            dual, credit_source_uuid=src.public_uuid,
            target_type="common_charge_assessment", target_uuid=a_jan.public_uuid,
            amount=Decimal("15.00"), effective_date=date(2026, 1, 10),
            idempotency_key="is-jan",
        )

    # Separate real cash transfer tracking (does NOT alter credit or assessment balances)
    settled = is_svc.record_cash_settlement(
        dual, settlement_uuid=r_jan.settlement.public_uuid, reference="BANK-TR-001",
    )
    assert settled.cash_status == "settled"
    assert settled.cash_settlement_reference == "BANK-TR-001"
    assert settled.cash_settled_at is not None
    # Idempotent replay of cash settlement
    assert is_svc.record_cash_settlement(
        dual, settlement_uuid=r_jan.settlement.public_uuid, reference="BANK-TR-001",
    ).cash_status == "settled"
    # Mismatched reference -> 409
    with pytest.raises(CreditConflictError):
        is_svc.record_cash_settlement(
            dual, settlement_uuid=r_jan.settlement.public_uuid, reference="BANK-TR-999",
        )
    # Cannot reverse settlement once cash is already transferred
    with pytest.raises(CreditConflictError):
        is_svc.reverse_inter_silo_settlement(
            dual, settlement_uuid=r_jan.settlement.public_uuid, reason="Late reversal",
        )
    assert len(f_repo.list_inter_silo_settlements(organization_id=org.id, cash_status="pending")) == 3
    assert len(f_repo.list_inter_silo_settlements(organization_id=org.id, cash_status="settled")) == 1
    assert r_apr.settlement.cash_status == "pending"


def test_inter_silo_reverse_direction_co_owner_and_rollback(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _make_env(db_session)
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    b_repo: SQLAlchemyBuildingRepository = env["b_repo"]  # type: ignore[assignment]
    l_repo: SQLAlchemyLedgerRepository = env["l_repo"]  # type: ignore[assignment]
    f_repo: SQLAlchemyFinanceRepository = env["f_repo"]  # type: ignore[assignment]
    r_repo: SQLAlchemyRentRepository = env["r_repo"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    bld: BuildingRecord = env["bld"]  # type: ignore[assignment]
    apt: ApartmentRecord = env["apt"]  # type: ignore[assignment]
    apt2: ApartmentRecord = env["apt2"]  # type: ignore[assignment]
    lease: LeaseRecord = env["lease"]  # type: ignore[assignment]
    owner: UnitOwnerRecord = env["owner"]  # type: ignore[assignment]
    payer1: LeasePayerRecord = env["payer1"]  # type: ignore[assignment]
    payer2: LeasePayerRecord = env["payer2"]  # type: ignore[assignment]
    rel_b_p1: FinancialRelationshipKey = env["rel_b_p1"]  # type: ignore[assignment]
    rel_o_p1: FinancialRelationshipKey = env["rel_o_p1"]  # type: ignore[assignment]

    dual, owner = _make_dual_role_actor(env, link_existing_owner=owner)
    dual_owner = ActorContext(
        organization_uuid=dual.organization_uuid,
        user_uuid=dual.user_uuid,
        active_role="unit_owner",
    )
    is_svc = _make_inter_silo_svc(env)

    # 50/50 co-ownership on apt: dual controls owner (50%), NOT co_owner (50%)
    b_repo.update_unit_owner(
        UnitOwnerRecord(
            id=owner.id, public_uuid=owner.public_uuid, apartment_id=apt.id, organization_id=org.id,
            user_id=owner.user_id, owner_name=owner.owner_name,
            ownership_share_pct=Decimal("50.0000"), ownership_type="full_ownership", is_active=True,
        ),
        organization_id=org.id,
    )
    co_owner = b_repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt.id, organization_id=org.id, owner_name="Άλλος Συνιδιοκτήτης",
            ownership_share_pct=Decimal("50.0000"), ownership_type="full_ownership", is_active=True,
        )
    )
    b_src = svc.create_credit_source(
        dual, relationship=rel_b_p1, source_type="opening_balance", amount=Decimal("100.00"),
        effective_date=date(2026, 6, 1), notes="Πίστωση κοινοχρήστων",
    )
    rc = r_repo.create_rent_charge(
        RentChargeRecord(
            organization_id=org.id, lease_id=lease.id,
            period_start=date(2026, 6, 1), period_end=date(2026, 7, 1),
            contractual_amount=Decimal("200.00"), amount_due=Decimal("200.00"), currency="EUR",
        )
    )
    r_repo.create_charge_beneficiary(
        RentChargeBeneficiaryRecord(
            organization_id=org.id, rent_charge_id=rc.id, beneficiary_id=owner.id,
            ownership_right="full_ownership", share_percentage=Decimal("50.0000"),
            amount_expected=Decimal("100.00"),
        )
    )
    r_repo.create_charge_beneficiary(
        RentChargeBeneficiaryRecord(
            organization_id=org.id, rent_charge_id=rc.id, beneficiary_id=co_owner.id,
            ownership_right="full_ownership", share_percentage=Decimal("50.0000"),
            amount_expected=Decimal("100.00"),
        )
    )
    rcp = r_repo.create_charge_payer(
        RentChargePayerRecord(
            organization_id=org.id, rent_charge_id=rc.id, payer_id=payer1.id,
            amount_responsible=Decimal("100.00"),
        )
    )

    # Multi-beneficiary rent charge requires explicit beneficiary_unit_owner_uuid
    with pytest.raises(CreditValidationError):
        is_svc.settle_inter_silo(
            dual, credit_source_uuid=b_src.public_uuid,
            target_type="rent_charge_payer", target_uuid=rcp.public_uuid,
            amount=Decimal("30.00"), effective_date=date(2026, 6, 2),
        )
    # Trying to settle against co_owner's share without rights -> 404
    with pytest.raises(SiloAccessDeniedError):
        is_svc.settle_inter_silo(
            dual, credit_source_uuid=b_src.public_uuid,
            target_type="rent_charge_payer", target_uuid=rcp.public_uuid,
            amount=Decimal("30.00"), effective_date=date(2026, 6, 2),
            beneficiary_unit_owner_uuid=co_owner.public_uuid,
        )
    # Exceeding owner's 50% beneficiary cap (50.00 EUR of payer1's 100.00 EUR share) -> 422
    with pytest.raises(CreditValidationError):
        is_svc.settle_inter_silo(
            dual, credit_source_uuid=b_src.public_uuid,
            target_type="rent_charge_payer", target_uuid=rcp.public_uuid,
            amount=Decimal("60.00"), effective_date=date(2026, 6, 2),
            beneficiary_unit_owner_uuid=owner.public_uuid,
        )
    # Valid building -> ownership settlement (40 EUR)
    res_bo = is_svc.settle_inter_silo(
        dual, credit_source_uuid=b_src.public_uuid,
        target_type="rent_charge_payer", target_uuid=rcp.public_uuid,
        amount=Decimal("40.00"), effective_date=date(2026, 6, 2),
        beneficiary_unit_owner_uuid=owner.public_uuid, idempotency_key="is-bo-1",
    )
    assert res_bo.from_silo == "building" and res_bo.to_silo == "ownership"
    assert res_bo.settlement.to_beneficiary_unit_owner_id == owner.id
    assert _rent_open_balance(r_repo, f_repo, l_repo, org_id=org.id, charge_id=rc.id, rcp_id=rcp.id) == Decimal("60.00")

    # Same-silo settlement rejected on inter-silo endpoint
    _, a_same = _make_issued_assessment(env, 2026, 6, Decimal("20.00"))
    with pytest.raises(CreditValidationError):
        is_svc.settle_inter_silo(
            dual, credit_source_uuid=b_src.public_uuid,
            target_type="common_charge_assessment", target_uuid=a_same.public_uuid,
            amount=Decimal("20.00"), effective_date=date(2026, 6, 3),
        )

    # Roommate isolation: payer1's ownership credit cannot settle payer2's assessment
    o_src = svc.create_credit_source(
        dual_owner, relationship=rel_o_p1, source_type="opening_balance", amount=Decimal("50.00"),
        effective_date=date(2026, 6, 1), notes="Πίστωση ιδιοκτησίας",
    )
    _, a_p2 = _make_issued_assessment(env, 2026, 7, Decimal("20.00"), payer=payer2)
    with pytest.raises(CreditValidationError):
        is_svc.settle_inter_silo(
            dual, credit_source_uuid=o_src.public_uuid,
            target_type="common_charge_assessment", target_uuid=a_p2.public_uuid,
            amount=Decimal("20.00"), effective_date=date(2026, 7, 2),
        )

    # Cross-apartment isolation: apt credit cannot settle apt2 assessment
    stmt_aug = l_repo.get_or_create_statement(bld.id, 2026, 8, organization_id=org.id, currency="EUR")
    assert stmt_aug.id is not None
    l_repo.update_statement_status(stmt_aug.public_uuid, "issued", total_amount=Decimal("20.00"), organization_id=org.id)
    a_apt2 = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org.id, statement_id=stmt_aug.id, apartment_id=apt2.id,
            lease_id=lease.id, lease_payer_id=payer1.id, payer_responsibility="tenant",
            currency="EUR", amount_due=Decimal("20.00"),
        )
    )
    with pytest.raises(CreditValidationError):
        is_svc.settle_inter_silo(
            dual, credit_source_uuid=o_src.public_uuid,
            target_type="common_charge_assessment", target_uuid=a_apt2.public_uuid,
            amount=Decimal("20.00"), effective_date=date(2026, 8, 2),
        )

    # Direct reverse_credit_entry blocked on inter-silo credit entry
    with pytest.raises(CreditConflictError):
        svc.reverse_credit_entry(
            dual, credit_entry_uuid=res_bo.credit_entry.public_uuid, reason="Bypass attempt",
        )

    # Atomicity: failure writing InterSiloSettlement rolls back CreditEntry and target assessment
    _, a_fail = _make_issued_assessment(env, 2026, 9, Decimal("25.00"))
    before_avail = svc.get_credit_source_summary(dual_owner, o_src.public_uuid).available_amount
    before_entries = len(f_repo.list_credit_entries(organization_id=org.id, credit_source_id=o_src.id))
    before_settlements = len(f_repo.list_inter_silo_settlements(organization_id=org.id))

    def _boom(_record: object) -> None:
        raise RuntimeError("Simulated persistence failure")

    monkeypatch.setattr(f_repo, "create_inter_silo_settlement", _boom)
    with pytest.raises(RuntimeError, match="Simulated persistence failure"):
        is_svc.settle_inter_silo(
            dual, credit_source_uuid=o_src.public_uuid,
            target_type="common_charge_assessment", target_uuid=a_fail.public_uuid,
            amount=Decimal("25.00"), effective_date=date(2026, 9, 2),
        )
    assert svc.get_credit_source_summary(dual_owner, o_src.public_uuid).available_amount == before_avail
    assert len(f_repo.list_credit_entries(organization_id=org.id, credit_source_id=o_src.id)) == before_entries
    assert len(f_repo.list_inter_silo_settlements(organization_id=org.id)) == before_settlements
    a_fail_after = l_repo.get_assessment_by_uuid(a_fail.public_uuid, organization_id=org.id)
    assert a_fail_after is not None and a_fail_after.amount_paid == Decimal("0.00")

    monkeypatch.undo()

    # Paired reversal of pending inter-silo settlement restores both sides cleanly
    rev_st, rev_entry = is_svc.reverse_inter_silo_settlement(
        dual, settlement_uuid=res_bo.settlement.public_uuid,
        reason="Ακύρωση συμψηφισμού", idempotency_key="rev-bo-1",
    )
    assert rev_st.cash_status == "reversed"
    assert rev_entry.entry_type == "reversal"
    assert _rent_open_balance(r_repo, f_repo, l_repo, org_id=org.id, charge_id=rc.id, rcp_id=rcp.id) == Decimal("100.00")
    assert svc.get_credit_source_summary(dual, b_src.public_uuid).available_amount == Decimal("100.00")
    assert len(f_repo.list_reversal_entries(organization_id=org.id, original_entity_type="inter_silo_settlement")) == 1
    assert len(f_repo.list_reversal_entries(organization_id=org.id, original_entity_type="credit_entry")) == 1
    # Replay succeeds idempotently; different key -> 409
    r_st2, r_en2 = is_svc.reverse_inter_silo_settlement(
        dual, settlement_uuid=res_bo.settlement.public_uuid,
        reason="Ακύρωση συμψηφισμού", idempotency_key="rev-bo-1",
    )
    assert r_st2.public_uuid == rev_st.public_uuid and r_en2.public_uuid == rev_entry.public_uuid
    with pytest.raises(CreditConflictError):
        is_svc.reverse_inter_silo_settlement(
            dual, settlement_uuid=res_bo.settlement.public_uuid, reason="Ξανά",
        )


def test_inter_silo_dual_authorization_and_zero_enumeration(db_session: Session) -> None:
    env = _make_env(db_session)
    svc: CreditService = env["svc"]  # type: ignore[assignment]
    org: IamOrganization = env["org"]  # type: ignore[assignment]
    apt2: ApartmentRecord = env["apt2"]  # type: ignore[assignment]
    owner: UnitOwnerRecord = env["owner"]  # type: ignore[assignment]
    admin: ActorContext = env["admin"]  # type: ignore[assignment]
    owner_actor: ActorContext = env["owner_actor"]  # type: ignore[assignment]
    tenant_actor: ActorContext = env["tenant_actor"]  # type: ignore[assignment]
    rel_o: FinancialRelationshipKey = env["rel_o_p1"]  # type: ignore[assignment]

    dual, _ = _make_dual_role_actor(env, email="dual-auth@test.local", link_existing_owner=owner)
    dual_ro_b, _ = _make_dual_role_actor(
        env, email="dual-rob@test.local", building_ro=True, link_existing_owner=owner,
    )
    dual_ro_o, _ = _make_dual_role_actor(
        env, email="dual-roo@test.local", owner_ro=True, link_existing_owner=owner,
    )
    # Re-link owner back to dual for write check after testing ro actors
    b_repo: SQLAlchemyBuildingRepository = env["b_repo"]  # type: ignore[assignment]
    iam_repo: SQLAlchemyIAMRepository = env["iam_repo"]  # type: ignore[assignment]
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    org_admin_only, _ = _create_actor(
        iam_repo, pwd_svc, org=org, email="orgadmin@test.local", role="org_admin",
    )
    dual_other_apt, _ = _make_dual_role_actor(
        env, email="dual-other@test.local", ownership_apt=apt2,
    )
    # bare_ownership actor on apt
    bare_actor, _ = _make_dual_role_actor(
        env, email="dual-bare@test.local", ownership_type="bare_ownership",
    )

    # Helper to temporarily bind owner.user_id to test read-only dual-role denials accurately
    def _bind_owner_to(actor_ctx: ActorContext) -> None:
        u = iam_repo.get_user_by_uuid(actor_ctx.user_uuid)
        assert u is not None and u.id is not None
        b_repo.update_unit_owner(
            UnitOwnerRecord(
                id=owner.id, public_uuid=owner.public_uuid, apartment_id=owner.apartment_id,
                organization_id=org.id, user_id=u.id, owner_name=owner.owner_name,
                ownership_share_pct=owner.ownership_share_pct, ownership_type="full_ownership", is_active=True,
            ),
            organization_id=org.id,
        )

    is_svc = _make_inter_silo_svc(env)
    _, assess = _make_issued_assessment(env, 2026, 10, Decimal("20.00"))
    _bind_owner_to(dual)
    dual_owner = ActorContext(
        organization_uuid=dual.organization_uuid,
        user_uuid=dual.user_uuid,
        active_role="unit_owner",
    )
    src = svc.create_credit_source(
        dual_owner, relationship=rel_o, source_type="opening_balance", amount=Decimal("40.00"),
        effective_date=date(2026, 10, 1), notes="Dual-silo test credit",
    )

    # Read-only on either side blocks WRITE (even while linked to owner!)
    for ro_dual in (dual_ro_b, dual_ro_o):
        _bind_owner_to(ro_dual)
        with pytest.raises(SiloAccessDeniedError):
            is_svc.settle_inter_silo(
                ro_dual, credit_source_uuid=src.public_uuid,
                target_type="common_charge_assessment", target_uuid=assess.public_uuid,
                amount=Decimal("20.00"), effective_date=date(2026, 10, 2),
            )

    _bind_owner_to(dual)
    # Denied actors cannot execute inter-silo settlement
    for denied in (admin, owner_actor, org_admin_only, tenant_actor, dual_other_apt, bare_actor):
        with pytest.raises(SiloAccessDeniedError):
            is_svc.settle_inter_silo(
                denied, credit_source_uuid=src.public_uuid,
                target_type="common_charge_assessment", target_uuid=assess.public_uuid,
                amount=Decimal("20.00"), effective_date=date(2026, 10, 2),
            )

    # Authorized dual-role actor succeeds
    res = is_svc.settle_inter_silo(
        dual, credit_source_uuid=src.public_uuid,
        target_type="common_charge_assessment", target_uuid=assess.public_uuid,
        amount=Decimal("20.00"), effective_date=date(2026, 10, 2),
    )

    # Read-only dual-role actors CAN read (but still cannot reverse/settle cash)
    for ro_dual in (dual_ro_b, dual_ro_o):
        _bind_owner_to(ro_dual)
        assert is_svc.get_inter_silo_settlement(ro_dual, res.settlement.public_uuid).public_uuid == res.settlement.public_uuid
        assert len(is_svc.list_inter_silo_settlements(ro_dual)) == 1
        with pytest.raises(SiloAccessDeniedError):
            is_svc.record_cash_settlement(ro_dual, settlement_uuid=res.settlement.public_uuid)
        with pytest.raises(SiloAccessDeniedError):
            is_svc.reverse_inter_silo_settlement(ro_dual, settlement_uuid=res.settlement.public_uuid, reason="RO")

    _bind_owner_to(dual)
    # Zero Enumeration: unauthorized actors see empty list and 404 on get
    for denied in (admin, owner_actor, org_admin_only, tenant_actor, dual_other_apt, bare_actor):
        assert is_svc.list_inter_silo_settlements(denied) == []
        with pytest.raises(SiloAccessDeniedError):
            is_svc.get_inter_silo_settlement(denied, res.settlement.public_uuid)
    assert len(is_svc.list_inter_silo_settlements(dual)) == 1
    assert is_svc.get_inter_silo_settlement(dual, res.settlement.public_uuid).public_uuid == res.settlement.public_uuid

    # Restricted credit source rejected on inter-silo settlement
    restricted = svc.create_credit_source(
        dual_owner, relationship=rel_o, source_type="opening_balance", amount=Decimal("50.00"),
        effective_date=date(2026, 10, 1), is_restricted=True, notes="Restricted",
    )
    _, assess2 = _make_issued_assessment(env, 2026, 11, Decimal("20.00"))
    with pytest.raises(CreditValidationError):
        is_svc.settle_inter_silo(
            dual, credit_source_uuid=restricted.public_uuid,
            target_type="common_charge_assessment", target_uuid=assess2.public_uuid,
            amount=Decimal("20.00"), effective_date=date(2026, 11, 2),
        )


