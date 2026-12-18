"""Unit, 3-Silo security, adjustment debit/credit, manual adjustment & AST purity tests for ``CommonChargesService``."""

from __future__ import annotations

import ast
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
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
from app.domain.ledger import ExpenseBillRecord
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
    CommonChargesConflictError,
    CommonChargesNotFoundError,
    CommonChargesService,
    CommonChargesValidationError,
    ExpenseService,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SERVICES_DIR = PROJECT_ROOT / "app" / "services"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette")
FIXED_NOW = datetime(2026, 12, 14, 10, 0, 0, tzinfo=timezone.utc)


def _make_services(
    db_session: Session,
    *,
    data_dir: Path,
) -> tuple[
    CommonChargesService,
    ExpenseService,
    SQLAlchemyLedgerRepository,
    SQLAlchemyBuildingRepository,
    SQLAlchemyIAMRepository,
    Argon2PasswordService,
]:
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    iam_repo = SQLAlchemyIAMRepository(db_session)
    pwd_svc = Argon2PasswordService(
        time_cost=TEST_ARGON2_TIME_COST,
        memory_cost=TEST_ARGON2_MEMORY_COST,
        parallelism=TEST_ARGON2_PARALLELISM,
    )
    cc_svc = CommonChargesService(
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        now_fn=lambda: FIXED_NOW,
    )
    exp_svc = ExpenseService(
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        data_dir=data_dir,
        now_fn=lambda: FIXED_NOW,
    )
    return cc_svc, exp_svc, ledger_repo, building_repo, iam_repo, pwd_svc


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


def _seed_two_unit_building(
    building_repo: SQLAlchemyBuildingRepository,
    *,
    org_id: int,
) -> tuple[
    BuildingRecord,
    ApartmentRecord,
    ApartmentRecord,
    AllocationProfileRecord,
    LeaseRecord,
    LeasePayerRecord,
    UnitOwnerRecord,
]:
    """Seed 1 building with 2 equal-mill (500/500) apartments: Α1 (open/tenant) and Β1 (closed/owner)."""
    bld = building_repo.create_building(
        BuildingRecord(organization_id=org_id, name="Ευδόξου 26", country_code="GR", base_currency="EUR")
    )
    assert bld.id is not None
    apt1 = building_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id, building_id=bld.id, name="Α1", floor="1",
            sqm=Decimal("80"),
        )
    )
    apt2 = building_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id, building_id=bld.id, name="Β1", floor="2",
            sqm=Decimal("80"),
        )
    )
    assert apt1.id is not None and apt2.id is not None
    prof_gen = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="Γενικά",
            code="general",
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=apt1.id, share_value=Decimal("500.0000")),
                AllocationProfileShareRecord(apartment_id=apt2.id, share_value=Decimal("500.0000")),
            ),
        )
    )
    lease1 = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id, apartment_id=apt1.id, tenant_name="Μαρία Παπαδοπούλου",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("600.00"), is_active=True,
        )
    )
    assert lease1.id is not None
    payer1 = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id, lease_id=lease1.id, payer_name="Μαρία Παπαδοπούλου",
            charge_category="all", split_type="percentage", split_value=Decimal("100.00"), is_active=True,
        )
    )
    owner2 = building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id, apartment_id=apt2.id, owner_name="Γιάννης Ιδιοκτήτης",
            ownership_type="full_ownership", ownership_share_pct=Decimal("100.00"), is_active=True,
        )
    )
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id, apartment_id=apt1.id, owner_name="Ιδιοκτήτης Α1",
            ownership_type="full_ownership", ownership_share_pct=Decimal("100.00"), is_active=True,
        )
    )
    return bld, apt1, apt2, prof_gen, lease1, payer1, owner2


def test_common_charges_service_ast_purity_and_size() -> None:
    """CommonChargesService modules must have zero SQLAlchemy/FastAPI/Starlette imports and stay < 450 lines."""
    for filename in ("common_charges_service.py", "_common_charges_helpers.py", "_common_charges_adjustments.py"):
        path = SERVICES_DIR / filename
        lines = path.read_text(encoding="utf-8").splitlines()
        assert len(lines) < 450, f"{filename} has {len(lines)} lines (limit 450)"
        tree = ast.parse("\n".join(lines))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(FORBIDDEN_PREFIXES), f"{filename}: forbidden import {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(FORBIDDEN_PREFIXES), f"{filename}: forbidden import {node.module}"


def test_calculate_and_issue_statement_with_future_recurring_and_409_guard(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """Calculate includes future/recurring bills, excludes specific_bill, issues draft -> issued, and enforces 409."""
    cc_svc, exp_svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, apt1, apt2, prof_gen, _, payer1, owner2 = _seed_two_unit_building(b_repo, org_id=default_org.id)
    assert bld.id is not None and apt1.id is not None and apt2.id is not None
    _, admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="admin@cc.gr",
        role="building_admin", scope_type="building", scope_id=bld.id,
    )

    # 1. Create a recurring monthly bill starting in 2026-12 and generate future 2027-01 (bill_date=None)
    src_bill = exp_svc.create_expense(
        admin,
        building_uuid=bld.public_uuid,
        allocation_profile_uuid=prof_gen.public_uuid,
        title="Καθαρισμός",
        category="general",
        billing_year=2026,
        billing_month=12,
        amount_base=Decimal("100.00"),
        bill_date=date(2026, 12, 1),
    )
    exp_svc.generate_recurring(admin, source_expense_uuid=src_bill.bill.public_uuid, interval_months=1, end_year=2027, end_month=1)

    # Add a tracked specific_bill in 2027-01 — must NOT enter the monthly common-charge sheet
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=apt1.id,
            title="Βλάβη Α1",
            billing_year=2027,
            billing_month=1,
            amount_base=Decimal("50.00"),
            amount_original=Decimal("50.00"),
            include_in_monthly_sheet=False,
            track_settlement=True,
            bill_date=None,
        )
    )

    # Calculate 2027-01 (includes future bill with bill_date=None!)
    calc1 = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2027, month=1)
    assert calc1.statement.status == "draft"
    assert calc1.total_amount == Decimal("100.00")
    assert calc1.bill_count == 1
    assert len(calc1.assessments) == 2

    # With 500/500 mills and closed-unit 30% rule on B1:
    # Closed B1 pays 30% * 0.5 = 15% = 15.00 (owner2); Open A1 pays remaining 85.00 (payer1)
    by_apt = {a.apartment_uuid: a for a in calc1.assessments}
    assert by_apt[apt1.public_uuid].assessment.amount_due == Decimal("85.00")
    assert by_apt[apt1.public_uuid].lease_payer_uuid == payer1.public_uuid
    assert by_apt[apt2.public_uuid].assessment.amount_due == Decimal("15.00")
    assert by_apt[apt2.public_uuid].unit_owner_uuid == owner2.public_uuid

    # Recalculating a draft replaces assessments cleanly after adding a bill
    exp_svc.create_expense(
        admin,
        building_uuid=bld.public_uuid,
        allocation_profile_uuid=prof_gen.public_uuid,
        title="Κοινόχρηστο Ρεύμα",
        category="general",
        billing_year=2027,
        billing_month=1,
        amount_base=Decimal("100.00"),
        bill_date=None,
    )
    calc2 = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2027, month=1)
    assert calc2.total_amount == Decimal("200.00")
    assert len(calc2.assessments) == 2
    by_apt2 = {a.apartment_uuid: a for a in calc2.assessments}
    assert by_apt2[apt1.public_uuid].assessment.amount_due == Decimal("170.00")
    assert by_apt2[apt2.public_uuid].assessment.amount_due == Decimal("30.00")

    # Issue statement: draft -> issued
    issued = cc_svc.issue_statement(admin, statement_uuid=calc2.statement.public_uuid, notes="Έκδοση Ιανουαρίου")
    assert issued.statement.status == "issued"
    assert issued.statement.issued_at == FIXED_NOW

    # Issuing again or recalculating issued statement raises 409 Conflict
    with pytest.raises(CommonChargesConflictError):
        cc_svc.issue_statement(admin, statement_uuid=calc2.statement.public_uuid)
    with pytest.raises(CommonChargesConflictError):
        cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2027, month=1)

    logs = iam_repo.list_audit_logs(default_org.id)
    actions = {log.action for log in logs}
    assert {"common_charges_statement_calculated", "common_charges_statement_issued"} <= actions


def test_recalculate_adjustment_transfers_debit_and_credit_without_mutating_issued_period(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """recalculate_adjustment leaves issued/paid assessments untouched and transfers +/- deltas to open month."""
    cc_svc, exp_svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, apt1, apt2, prof_gen, _, payer1, owner2 = _seed_two_unit_building(b_repo, org_id=default_org.id)
    assert bld.id is not None and apt1.id is not None and apt2.id is not None
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="org@adj.gr", role="org_admin")

    # 1. Source month 2026-11: initial bill 100.00 -> A1=85.00, B1=15.00 -> calculate & issue & mark paid
    nov_bill = exp_svc.create_expense(
        admin,
        building_uuid=bld.public_uuid,
        allocation_profile_uuid=prof_gen.public_uuid,
        title="ΔΕΗ Νοεμβρίου",
        category="general",
        billing_year=2026,
        billing_month=11,
        amount_base=Decimal("100.00"),
        bill_date=date(2026, 11, 5),
    )
    nov_calc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=11)
    cc_svc.issue_statement(admin, statement_uuid=nov_calc.statement.public_uuid)
    # Mark Nov assessments paid & statement paid to verify immutability of paid periods
    for a in nov_calc.assessments:
        ledger_repo.update_assessment_settlement(
            a.assessment.public_uuid, amount_paid=a.assessment.amount_due, status="paid", organization_id=default_org.id
        )
    ledger_repo.update_statement_status(nov_calc.statement.public_uuid, "paid", organization_id=default_org.id)

    # 2. Target open month 2026-12 already has a base 100.00 bill (A1=85.00, B1=15.00)
    exp_svc.create_expense(
        admin,
        building_uuid=bld.public_uuid,
        allocation_profile_uuid=prof_gen.public_uuid,
        title="ΔΕΗ Δεκεμβρίου",
        category="general",
        billing_year=2026,
        billing_month=12,
        amount_base=Decimal("100.00"),
        bill_date=date(2026, 12, 5),
    )

    # Case A: Debit transfer (delta > 0) -> late bill added to 2026-11 (200.00 total -> A1 +85, B1 +15)
    exp_svc.create_expense(
        admin,
        building_uuid=bld.public_uuid,
        allocation_profile_uuid=prof_gen.public_uuid,
        title="Εκπρόθεσμη δαπάνη Νοεμβρίου",
        category="general",
        billing_year=2026,
        billing_month=11,
        amount_base=Decimal("100.00"),
        bill_date=date(2026, 11, 20),
    )
    res_debit = cc_svc.recalculate_adjustment(
        admin, building_uuid=bld.public_uuid, source_year=2026, source_month=11, target_year=2026, target_month=12
    )
    assert res_debit.transferred_count == 2
    assert {ln.transfer_kind for ln in res_debit.lines} == {"debit_expense"}
    by_apt_debit = {ln.apartment_uuid: ln for ln in res_debit.lines}
    assert by_apt_debit[apt1.public_uuid].delta == Decimal("85.00")
    assert by_apt_debit[apt2.public_uuid].delta == Decimal("15.00")

    # Verify issued/paid 2026-11 assessments were NEVER altered
    nov_assess_after = ledger_repo.list_assessments_for_statement(nov_calc.statement.id, organization_id=default_org.id)
    assert {(a.apartment_id, a.amount_due, a.status) for a in nov_assess_after} == {
        (apt1.id, Decimal("85.0000"), "paid"),
        (apt2.id, Decimal("15.0000"), "paid"),
    }

    # Verify 2026-12 bills now include the two adjustment_debit lines -> calculate 2026-12 reflects A1=170.00, B1=30.00
    dec_bills = ledger_repo.list_expense_bills(bld.id, billing_year=2026, billing_month=12, organization_id=default_org.id)
    adj_debit_bills = [b for b in dec_bills if b.category == "adjustment_debit"]
    assert len(adj_debit_bills) == 2
    dec_calc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=12)
    dec_by_apt = {a.apartment_uuid: a.assessment for a in dec_calc.assessments}
    assert dec_by_apt[apt1.public_uuid].amount_due == Decimal("170.00")
    assert dec_by_apt[apt2.public_uuid].amount_due == Decimal("30.00")

    # Case B: Credit transfer (delta < 0) -> test on 2026-10 issued statement where a bill was later reduced
    oct_bill = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, allocation_profile_id=prof_gen.id,
            title="Περιττή δαπάνη Οκτωβρίου", category="general", billing_year=2026, billing_month=10,
            bill_date=date(2026, 10, 5), amount_base=Decimal("100.00"), amount_original=Decimal("100.00"),
        )
    )
    oct_calc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=10)
    cc_svc.issue_statement(admin, statement_uuid=oct_calc.statement.public_uuid)
    # Reduce the Oct bill from 100.00 to 60.00 (new A1=51.00 -> delta=-34.00, new B1=9.00 -> delta=-6.00)
    ledger_repo.update_expense_bill(
        replace(oct_bill, amount_base=Decimal("60.00"), amount_original=Decimal("60.00")),
        organization_id=default_org.id,
    )
    res_credit = cc_svc.recalculate_adjustment(
        admin, building_uuid=bld.public_uuid, source_year=2026, source_month=10, target_year=2026, target_month=12
    )
    assert res_credit.transferred_count == 2
    assert {ln.transfer_kind for ln in res_credit.lines} == {"credit_payment"}
    by_apt_credit = {ln.apartment_uuid: ln for ln in res_credit.lines}
    assert by_apt_credit[apt1.public_uuid].delta == Decimal("-34.00")
    assert by_apt_credit[apt2.public_uuid].delta == Decimal("-6.00")

    # Verify verified adjustment_credit payments + allocations were created and settled against 2026-12 assessments
    adj_pmts = [
        p for p in ledger_repo.list_payments(bld.id, organization_id=default_org.id)
        if p.payment_method == "adjustment_credit"
    ]
    assert len(adj_pmts) == 2
    assert all(p.verification_status == "verified" for p in adj_pmts)
    dec_assess_after = {
        a.apartment_id: a
        for a in ledger_repo.list_assessments_for_statement(dec_calc.statement.id, organization_id=default_org.id)
    }
    assert dec_assess_after[apt1.id].amount_paid == Decimal("34.0000")
    assert dec_assess_after[apt1.id].status == "partially_paid"
    assert dec_assess_after[apt2.id].amount_paid == Decimal("6.0000")
    assert dec_assess_after[apt2.id].status == "partially_paid"

    # Re-calculating draft 2026-12 preserves the verified adjustment_credit allocations!
    dec_recalc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=12)
    recalc_by_apt = {a.apartment_uuid: a.assessment for a in dec_recalc.assessments}
    assert recalc_by_apt[apt1.public_uuid].amount_paid == Decimal("34.0000")
    assert recalc_by_apt[apt1.public_uuid].status == "partially_paid"

    # Audit log check
    transfer_logs = [
        log for log in iam_repo.list_audit_logs(default_org.id)
        if log.action == "common_charges_adjustment_transferred"
    ]
    assert len(transfer_logs) == 2

    # Validation & conflict guards
    with pytest.raises(CommonChargesValidationError):
        cc_svc.recalculate_adjustment(
            admin, building_uuid=bld.public_uuid, source_year=2026, source_month=11, target_year=2026, target_month=11
        )
    with pytest.raises(CommonChargesNotFoundError):
        cc_svc.recalculate_adjustment(
            admin, building_uuid=bld.public_uuid, source_year=2026, source_month=8, target_year=2026, target_month=12
        )
    # Draft source -> 409; Issued target -> 409
    with pytest.raises(CommonChargesConflictError):
        cc_svc.recalculate_adjustment(
            admin, building_uuid=bld.public_uuid, source_year=2026, source_month=12, target_year=2027, target_month=1
        )
    with pytest.raises(CommonChargesConflictError):
        cc_svc.recalculate_adjustment(
            admin, building_uuid=bld.public_uuid, source_year=2026, source_month=10, target_year=2026, target_month=11
        )


def test_manual_adjustment_debit_credit_and_validations(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """manual_adjustment applies +/- single-apartment adjustments cleanly without recalculating the building."""
    cc_svc, exp_svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, apt1, apt2, prof_gen, _, _, _ = _seed_two_unit_building(b_repo, org_id=default_org.id)
    assert bld.id is not None and apt1.id is not None and apt2.id is not None
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="org@man.gr", role="org_admin")

    exp_svc.create_expense(
        admin,
        building_uuid=bld.public_uuid,
        allocation_profile_uuid=prof_gen.public_uuid,
        title="Κοινόχρηστα",
        category="general",
        billing_year=2026,
        billing_month=12,
        amount_base=Decimal("100.00"),
        bill_date=date(2026, 12, 1),
    )

    # Positive manual adjustment on A1 (tenant) before calculate_statement
    pos = cc_svc.manual_adjustment(
        admin,
        building_uuid=bld.public_uuid,
        apartment_uuid=apt1.public_uuid,
        year=2026,
        month=12,
        payer_responsibility="tenant",
        amount=Decimal("12.50"),
        reason="Χρέωση καθαρισμού αποθήκης Α1",
    )
    assert pos.transfer_kind == "debit_expense"
    assert pos.amount == Decimal("12.50")

    # Negative manual adjustment on B1 (owner) before calculate_statement
    neg = cc_svc.manual_adjustment(
        admin,
        building_uuid=bld.public_uuid,
        apartment_uuid=apt2.public_uuid,
        year=2026,
        month=12,
        payer_responsibility="owner",
        amount=Decimal("-5.00"),
        reason="Πίστωση διόρθωσης Β1",
    )
    assert neg.transfer_kind == "credit_payment"
    assert neg.amount == Decimal("-5.00")

    # Now calculate 2026-12: A1 = 85.00 + 12.50 = 97.50, B1 = 15.00 due with 5.00 paid
    calc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=12)
    by_apt = {a.apartment_uuid: a.assessment for a in calc.assessments}
    assert by_apt[apt1.public_uuid].amount_due == Decimal("97.50")
    assert by_apt[apt2.public_uuid].amount_due == Decimal("15.00")
    assert by_apt[apt2.public_uuid].amount_paid == Decimal("5.0000")
    assert by_apt[apt2.public_uuid].status == "partially_paid"

    # Validation guards: zero amount, blank reason, tenant adjustment on closed unit B1
    with pytest.raises(CommonChargesValidationError):
        cc_svc.manual_adjustment(
            admin, building_uuid=bld.public_uuid, apartment_uuid=apt1.public_uuid,
            year=2026, month=12, payer_responsibility="tenant", amount=Decimal("0"), reason="Zero",
        )
    with pytest.raises(CommonChargesValidationError):
        cc_svc.manual_adjustment(
            admin, building_uuid=bld.public_uuid, apartment_uuid=apt1.public_uuid,
            year=2026, month=12, payer_responsibility="tenant", amount=Decimal("5.00"), reason="   ",
        )
    with pytest.raises(CommonChargesValidationError):
        cc_svc.manual_adjustment(
            admin, building_uuid=bld.public_uuid, apartment_uuid=apt2.public_uuid,
            year=2026, month=12, payer_responsibility="tenant", amount=Decimal("5.00"), reason="Closed unit",
        )

    # After issuing 2026-12, manual_adjustment raises 409 Conflict
    cc_svc.issue_statement(admin, statement_uuid=calc.statement.public_uuid)
    with pytest.raises(CommonChargesConflictError):
        cc_svc.manual_adjustment(
            admin, building_uuid=bld.public_uuid, apartment_uuid=apt1.public_uuid,
            year=2026, month=12, payer_responsibility="tenant", amount=Decimal("5.00"), reason="Too late",
        )


def test_common_charges_3_silo_rbac_and_zero_enumeration(
    db_session: Session, default_org: IamOrganization, second_org: IamOrganization, tmp_path: Path
) -> None:
    """Only org_admin and assigned building_admin can mutate statements; all others fail with SiloAccessDeniedError."""
    cc_svc, exp_svc, _, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld1, apt1, _, prof_gen, _, _, _ = _seed_two_unit_building(b_repo, org_id=default_org.id)
    bld2 = b_repo.create_building(BuildingRecord(organization_id=default_org.id, name="Other Bldg"))
    assert bld1.id is not None and bld2.id is not None and apt1.id is not None

    _, org_admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="org@silo.gr", role="org_admin")
    _, ro_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="ro@silo.gr", role="org_admin", is_read_only=True
    )
    _, other_b_admin = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="b2@silo.gr", role="building_admin", scope_type="building", scope_id=bld2.id
    )
    _, owner_actor = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="owner@silo.gr", role="unit_owner", scope_type="unit", scope_id=apt1.id
    )
    _, acct_actor = _create_actor(iam_repo, pwd_svc, org=default_org, email="acct@silo.gr", role="accountant")
    _, staff_actor = _create_actor(iam_repo, pwd_svc, org=default_org, email="staff@silo.gr", role="field_staff")
    _, tenant_actor = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="ten@silo.gr", role="tenant", scope_type="unit", scope_id=apt1.id
    )
    _, cross_org_admin = _create_actor(iam_repo, pwd_svc, org=second_org, email="xorg@silo.gr", role="org_admin")
    magic_actor = ActorContext(
        user_uuid=None, organization_uuid=default_org.public_uuid, active_role="magic_link", is_magic_link=True
    )

    exp_svc.create_expense(
        org_admin, building_uuid=bld1.public_uuid, allocation_profile_uuid=prof_gen.public_uuid,
        title="Ρεύμα", category="general", billing_year=2026, billing_month=12,
        amount_base=Decimal("50.00"), bill_date=date(2026, 12, 1),
    )

    for denied in (ro_admin, other_b_admin, owner_actor, acct_actor, staff_actor, tenant_actor, cross_org_admin, magic_actor):
        with pytest.raises(SiloAccessDeniedError):
            cc_svc.calculate_statement(denied, building_uuid=bld1.public_uuid, year=2026, month=12)
        with pytest.raises(SiloAccessDeniedError):
            cc_svc.manual_adjustment(
                denied, building_uuid=bld1.public_uuid, apartment_uuid=apt1.public_uuid,
                year=2026, month=12, payer_responsibility="tenant", amount=Decimal("10.00"), reason="Nope",
            )
