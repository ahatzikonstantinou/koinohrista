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
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import ExpenseBillRecord, PaymentAllocationRecord, PaymentRecord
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
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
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
    post_issue_correction_mode: str = "reissue",
) -> tuple[
    BuildingRecord,
    ApartmentRecord,
    ApartmentRecord,
    AllocationProfileRecord,
    LeaseRecord,
    LeasePayerRecord,
    UnitOwnerRecord,
]:
    """Seed 1 building with 2 equal-mill (500/500) apartments: Α1 (occupied) and Β1 (vacant/owner)."""
    bld = building_repo.create_building(
        BuildingRecord(
            organization_id=org_id, name="Ευδόξου 26", country_code="GR", base_currency="EUR",
            post_issue_correction_mode=post_issue_correction_mode,
        )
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
    building_repo.create_occupancy_period(
        ApartmentOccupancyPeriodRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=apt1.id,
            status="occupied",
            valid_from=date(2026, 1, 1),
            occupant_display_name="Μαρία Παπαδοπούλου",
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
    for filename in (
        "common_charges_service.py",
        "_common_charges_helpers.py",
        "_common_charges_adjustments.py",
        "_common_charges_credits.py",
    ):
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
    change_date = date(2027, 2, 1)
    b_repo.update_lease_payer(replace(payer1, valid_to=change_date, is_active=False), organization_id=default_org.id)
    b_repo.create_lease_payer(LeasePayerRecord(
        organization_id=default_org.id, lease_id=payer1.lease_id,
        payer_name="Next payer", valid_from=change_date,
    ))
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
    recurring = exp_svc.generate_recurring(
        admin, source_expense_uuid=src_bill.bill.public_uuid, interval_months=1, end_year=2027, end_month=1
    )
    for rec_view in recurring:
        if rec_view.bill.status == "draft":
            exp_svc.issue_expense(admin, rec_view.bill.public_uuid)

    # Add a standalone bill in 2027-01 — must NOT enter the monthly common-charge sheet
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
            collection_mode="standalone",
            status="issued",
            issued_at=FIXED_NOW,
            silo="building",
            beneficiary_type="building",
            bill_date=None,
        )
    )
    # Add a draft common_charges bill in 2027-01 — drafts must NOT create receivables
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            allocation_profile_id=prof_gen.id,
            title="Πρόχειρη δαπάνη",
            billing_year=2027,
            billing_month=1,
            amount_base=Decimal("99.00"),
            amount_original=Decimal("99.00"),
            collection_mode="common_charges",
            status="draft",
            silo="building",
            beneficiary_type="building",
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
    # Closed B1 pays 30% * 0.5 = 15% = 15.00 (owner2); Open A1 pays remaining 85.00 (apartment-level tenant)
    by_apt = {a.apartment_uuid: a for a in calc1.assessments}
    assert by_apt[apt1.public_uuid].assessment.amount_due == Decimal("85.00")
    assert by_apt[apt1.public_uuid].lease_uuid is None
    assert by_apt[apt1.public_uuid].lease_payer_uuid is None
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

    # Issue statement: draft -> issued (v1)
    issued = cc_svc.issue_statement(admin, statement_uuid=calc2.statement.public_uuid, notes="Έκδοση Ιανουαρίου")
    assert issued.statement.status == "issued"
    assert issued.statement.revision_number == 1
    assert issued.post_issue_correction_mode == "reissue"
    assert issued.statement.issued_at == FIXED_NOW

    # Cost-breakdown ExpenseAllocations must be linked to persisted CommonChargeAssessments with zero direct payment
    linked_cost_lines = ledger_repo.list_expense_allocations(
        organization_id=default_org.id,
        common_charge_assessment_ids=[a.assessment.id for a in issued.assessments if a.assessment.id is not None],
    )
    assert len(linked_cost_lines) == 4  # 2 issued bills x 2 apartments
    for line in linked_cost_lines:
        assert (line.category_key, line.statement_revision) == ("general", 1)
        assert line.collection_mode == "common_charges"
        assert line.beneficiary_type == "building"
        assert line.amount_paid == Decimal("0.0000")
        assert line.status == "unpaid"
        assert line.common_charge_assessment_id is not None

    # Issuing again or recalculating issued statement raises 409 Conflict without altering issued_at or links
    with pytest.raises(CommonChargesConflictError):
        cc_svc.issue_statement(admin, statement_uuid=calc2.statement.public_uuid)
    with pytest.raises(CommonChargesConflictError):
        cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2027, month=1)
    reloaded_stmt = ledger_repo.get_statement_by_uuid(issued.statement.public_uuid, organization_id=default_org.id)
    assert reloaded_stmt is not None and reloaded_stmt.issued_at == FIXED_NOW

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

    # Verify 2026-12 bills now include the two correction lines -> calculate 2026-12 reflects A1=170.00, B1=30.00
    dec_bills = ledger_repo.list_expense_bills(bld.id, billing_year=2026, billing_month=12, organization_id=default_org.id)
    adj_debit_bills = [
        b for b in dec_bills
        if b.origin_type == "correction" and b.collection_mode == "common_charges" and b.status == "issued"
    ]
    assert len(adj_debit_bills) == 2
    dec_calc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=12)
    dec_by_apt = {a.apartment_uuid: a.assessment for a in dec_calc.assessments}
    assert dec_by_apt[apt1.public_uuid].amount_due == Decimal("170.00")
    assert dec_by_apt[apt2.public_uuid].amount_due == Decimal("30.00")

    # Case B: Credit transfer (delta < 0) -> test on 2026-10 issued statement where a bill was later reduced
    oct_bill = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, allocation_profile_id=prof_gen.id,
            title="Περιττή δαπάνη Οκτωβρίου", billing_year=2026, billing_month=10,
            collection_mode="common_charges", status="issued", issued_at=FIXED_NOW,
            silo="building", beneficiary_type="building",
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
    for payment in adj_pmts:
        allocations = ledger_repo.list_allocations_for_payment(payment.id, organization_id=default_org.id)
        assert [allocation.common_charge_assessment_id for allocation in allocations] == [
            dec_assess_after[payment.apartment_id].id
        ]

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
    credit = ledger_repo.get_payment_by_uuid(neg.created_record_uuid, organization_id=default_org.id)
    assert credit is not None and credit.id is not None
    credit_targets = ledger_repo.list_allocations_for_payment(credit.id, organization_id=default_org.id)
    assert len(credit_targets) == 1
    assert credit_targets[0].common_charge_assessment_id is not None

    # Now calculate 2026-12: A1 = 85.00 + 12.50 = 97.50, B1 = 15.00 due with 5.00 paid
    calc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2026, month=12)
    by_apt = {a.apartment_uuid: a.assessment for a in calc.assessments}
    assert by_apt[apt1.public_uuid].amount_due == Decimal("97.50")
    assert by_apt[apt2.public_uuid].amount_due == Decimal("15.00")
    assert by_apt[apt2.public_uuid].amount_paid == Decimal("5.0000")
    assert by_apt[apt2.public_uuid].status == "partially_paid"
    assert by_apt[apt2.public_uuid].id == credit_targets[0].common_charge_assessment_id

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


def test_partial_payment_8_of_20_and_prior_period_balance_preserved(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """Manual scenario §4: paying 8 EUR against a 20 EUR monthly charge leaves 12 EUR open; next month keeps prior balance."""
    cc_svc, exp_svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, apt1, _, prof_gen, lease1, payer1, _ = _seed_two_unit_building(b_repo, org_id=default_org.id)
    assert bld.id is not None and apt1.id is not None and lease1.id is not None and payer1.id is not None
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="org@partial.gr", role="org_admin")

    # January: create bill so A1's 85% share equals exactly 20.00 EUR (20.00 / 0.85 ≈ not exact; use manual adjustment on 0 base)
    exp_svc.create_expense(
        admin, building_uuid=bld.public_uuid, apartment_uuid=apt1.public_uuid,
        title="Κοινόχρηστα Ιανουαρίου Α1", collection_mode="common_charges", status="issued",
        billing_year=2027, billing_month=1, amount_base=Decimal("20.00"), bill_date=date(2027, 1, 5),
    )
    jan_calc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2027, month=1)
    jan_issued = cc_svc.issue_statement(admin, statement_uuid=jan_calc.statement.public_uuid)
    jan_a1 = next(a.assessment for a in jan_issued.assessments if a.apartment_uuid == apt1.public_uuid)
    assert jan_a1.amount_due == Decimal("20.00")
    assert jan_a1.id is not None

    # Record 8.00 EUR payment against the consolidated January assessment (NOT against cost-breakdown line)
    pmt = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
            lease_id=lease1.id, lease_payer_id=payer1.id, payer_type="tenant",
            payment_domain="common_charges", beneficiary_type="building",
            payment_date=date(2027, 1, 10), payment_method="bank_transfer",
            currency_original="EUR", amount_original=Decimal("8.00"),
            base_currency="EUR", amount_base=Decimal("8.00"), verification_status="verified",
        )
    )
    assert pmt.id is not None
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=default_org.id, payment_id=pmt.id, payment_domain="common_charges",
            target_type="common_charge_assessment", common_charge_assessment_id=jan_a1.id,
            lease_payer_id=payer1.id, billing_year=2027, billing_month=1, allocated_amount=Decimal("8.00"),
        )
    )
    ledger_repo.update_assessment_settlement(
        jan_a1.public_uuid, amount_paid=Decimal("8.00"), status="partially_paid", organization_id=default_org.id
    )

    # Calculate and issue February; January's 12.00 EUR balance and unpaid cost-breakdown line must remain intact
    exp_svc.create_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof_gen.public_uuid,
        title="Καθαρισμός Φεβρουαρίου", collection_mode="common_charges", status="issued",
        billing_year=2027, billing_month=2, amount_base=Decimal("100.00"), bill_date=date(2027, 2, 1),
    )
    feb_calc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2027, month=2)
    feb_issued = cc_svc.issue_statement(admin, statement_uuid=feb_calc.statement.public_uuid)
    feb_a1 = next(a.assessment for a in feb_issued.assessments if a.apartment_uuid == apt1.public_uuid)
    assert feb_a1.amount_due == Decimal("85.00")

    jan_after = ledger_repo.get_assessment_by_uuid(jan_a1.public_uuid, organization_id=default_org.id)
    assert jan_after is not None
    assert jan_after.amount_due == Decimal("20.0000")
    assert jan_after.amount_paid == Decimal("8.0000")
    assert jan_after.amount_due - jan_after.amount_paid == Decimal("12.0000")
    assert jan_after.status == "partially_paid"

    jan_cost_lines = ledger_repo.list_expense_allocations(
        organization_id=default_org.id, common_charge_assessment_id=jan_a1.id
    )
    assert len(jan_cost_lines) == 1
    assert jan_cost_lines[0].amount_paid == Decimal("0.0000")
    assert jan_cost_lines[0].status == "unpaid"

    jan_open = ledger_repo.list_assessments_for_statement(jan_issued.statement.id, organization_id=default_org.id)
    feb_open = ledger_repo.list_assessments_for_statement(feb_issued.statement.id, organization_id=default_org.id)
    open_a1_uuids = {
        a.public_uuid
        for a in (*jan_open, *feb_open)
        if a.apartment_id == apt1.id and a.status in ("unpaid", "partially_paid")
    }
    assert open_a1_uuids == {jan_a1.public_uuid, feb_a1.public_uuid}


def test_reissue_statement_reconciles_payments_and_creates_overpayment_credits(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """reissue_statement increments revision_number, preserves payments, and emits overpayment credits on surplus."""
    _, exp_svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    finance_repo = SQLAlchemyFinanceRepository(db_session)
    cc_svc = CommonChargesService(
        ledger_repo=ledger_repo,
        building_repo=b_repo,
        iam_repo=iam_repo,
        finance_repo=finance_repo,
        now_fn=lambda: FIXED_NOW,
    )
    bld, apt1, apt2, prof_gen, lease1, payer1, _ = _seed_two_unit_building(b_repo, org_id=default_org.id)
    assert bld.id is not None and apt1.id is not None and apt2.id is not None
    assert lease1.id is not None and payer1.id is not None
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="reissue@cc.gr", role="org_admin")

    # v1: 100.00 -> A1=85.00, B1=15.00
    bill1 = exp_svc.create_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof_gen.public_uuid,
        title="Καθαρισμός", billing_year=2027, billing_month=3, amount_base=Decimal("100.00"),
        bill_date=date(2027, 3, 1),
    )
    calc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2027, month=3)
    v1 = cc_svc.issue_statement(admin, statement_uuid=calc.statement.public_uuid)
    assert v1.statement.status == "issued"
    assert v1.statement.revision_number == 1
    a1_v1 = next(a.assessment for a in v1.assessments if a.apartment_uuid == apt1.public_uuid)
    assert a1_v1.id is not None and a1_v1.amount_due == Decimal("85.00")

    # Tenant on A1 pays 85.00 in full
    pmt = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
            lease_id=lease1.id, lease_payer_id=payer1.id,
            payer_type="tenant", payment_domain="common_charges", beneficiary_type="building",
            payment_date=date(2027, 3, 10), payment_method="bank_transfer",
            currency_original="EUR", amount_original=Decimal("85.00"),
            base_currency="EUR", amount_base=Decimal("85.00"), verification_status="verified",
        )
    )
    assert pmt.id is not None
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=default_org.id, payment_id=pmt.id, payment_domain="common_charges",
            target_type="common_charge_assessment", common_charge_assessment_id=a1_v1.id,
            lease_payer_id=payer1.id,
            billing_year=2027, billing_month=3, allocated_amount=Decimal("85.00"),
        )
    )
    ledger_repo.update_assessment_settlement(
        a1_v1.public_uuid, amount_paid=Decimal("85.00"), status="paid", organization_id=default_org.id
    )
    ledger_repo.update_statement_status(v1.statement.public_uuid, "partially_paid", organization_id=default_org.id)

    # v2: Add 100.00 bill (total 200.00 -> A1=170.00, B1=30.00); A1's 85.00 stays as partial payment
    bill2 = exp_svc.create_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof_gen.public_uuid,
        title="Ρεύμα", billing_year=2027, billing_month=3, amount_base=Decimal("100.00"),
        bill_date=date(2027, 3, 12),
    )
    v2 = cc_svc.reissue_statement(admin, statement_uuid=v1.statement.public_uuid, notes="Προσθήκη ΔΕΗ")
    assert v2.statement.revision_number == 2
    lines = ledger_repo.list_expense_allocations(
        organization_id=default_org.id, common_charge_assessment_ids=[a.assessment.id for a in v2.assessments],
    )
    assert {(line.category_key, line.statement_revision) for line in lines} == {("general", 2)}
    assert v2.statement.status == "partially_paid"
    by_apt_v2 = {a.apartment_uuid: a.assessment for a in v2.assessments}
    assert by_apt_v2[apt1.public_uuid].amount_due == Decimal("170.0000")
    assert by_apt_v2[apt1.public_uuid].amount_paid == Decimal("85.0000")
    assert by_apt_v2[apt1.public_uuid].status == "partially_paid"
    assert by_apt_v2[apt2.public_uuid].amount_due == Decimal("30.0000")
    assert by_apt_v2[apt2.public_uuid].status == "unpaid"

    # v3: Void bill2 and reduce bill1 to 60.00 (A1=51.00, B1=9.00) -> 34.00 overpayment credit for A1
    ledger_repo.update_expense_bill(replace(bill2.bill, status="void"), organization_id=default_org.id)
    ledger_repo.update_expense_bill(
        replace(bill1.bill, amount_base=Decimal("60.00"), amount_original=Decimal("60.00")),
        organization_id=default_org.id,
    )
    v3 = cc_svc.reissue_statement(admin, statement_uuid=v1.statement.public_uuid, notes="Διόρθωση ποσού")
    assert v3.statement.revision_number == 3
    by_apt_v3 = {a.apartment_uuid: a.assessment for a in v3.assessments}
    assert by_apt_v3[apt1.public_uuid].amount_due == Decimal("51.0000")
    assert by_apt_v3[apt1.public_uuid].amount_paid == Decimal("51.0000")
    assert by_apt_v3[apt1.public_uuid].status == "paid"
    credits_v3 = [
        c for c in finance_repo.list_credit_sources(organization_id=default_org.id)
        if c.source_type == "overpayment" and c.relationship.apartment_id == apt1.id
    ]
    assert len(credits_v3) == 1
    assert credits_v3[0].original_amount == Decimal("34.0000")

    # v4: Reduce bill1 further to 40.00 (A1=34.00, B1=6.00) -> incremental 17.00 credit (no double-counting!)
    ledger_repo.update_expense_bill(
        replace(bill1.bill, amount_base=Decimal("40.00"), amount_original=Decimal("40.00")),
        organization_id=default_org.id,
    )
    v4 = cc_svc.reissue_statement(admin, statement_uuid=v1.statement.public_uuid, notes="Δεύτερη διόρθωση")
    assert v4.statement.revision_number == 4
    by_apt_v4 = {a.apartment_uuid: a.assessment for a in v4.assessments}
    assert by_apt_v4[apt1.public_uuid].amount_due == Decimal("34.0000")
    assert by_apt_v4[apt1.public_uuid].amount_paid == Decimal("34.0000")
    assert by_apt_v4[apt1.public_uuid].status == "paid"
    credits_v4 = [
        c for c in finance_repo.list_credit_sources(organization_id=default_org.id)
        if c.source_type == "overpayment" and c.relationship.apartment_id == apt1.id
    ]
    assert len(credits_v4) == 2
    assert sum((c.original_amount for c in credits_v4), Decimal("0")) == Decimal("51.0000")

    # Payment allocation preserved intact
    allocs = ledger_repo.list_allocations_for_payment(pmt.id, organization_id=default_org.id)
    assert len(allocs) == 1 and allocs[0].allocated_amount == Decimal("85.0000")

    reissue_logs = [
        log for log in iam_repo.list_audit_logs(default_org.id)
        if log.action == "common_charges_statement_reissued"
    ]
    assert len(reissue_logs) == 3
    assert sorted(log.new_value_json["revision_number"] for log in reissue_logs) == [2, 3, 4]


def test_reissue_blocked_for_carryover_adjustment_mode_and_draft_status(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """Buildings with carryover_adjustment reject reissue (409) and require recalculate_adjustment."""
    cc_svc, exp_svc, _, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, _, _, prof_gen, _, _, _ = _seed_two_unit_building(
        b_repo, org_id=default_org.id, post_issue_correction_mode="carryover_adjustment"
    )
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="carry@cc.gr", role="org_admin")

    exp_svc.create_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof_gen.public_uuid,
        title="Καθαρισμός", billing_year=2027, billing_month=4, amount_base=Decimal("100.00"),
        bill_date=date(2027, 4, 1),
    )
    draft = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2027, month=4)
    assert draft.post_issue_correction_mode == "carryover_adjustment"

    # Reissuing a draft raises 409
    with pytest.raises(CommonChargesConflictError, match="Only issued statements"):
        cc_svc.reissue_statement(admin, statement_uuid=draft.statement.public_uuid)

    # Issuing works, then reissuing is blocked by carryover_adjustment policy
    issued = cc_svc.issue_statement(admin, statement_uuid=draft.statement.public_uuid)
    assert issued.statement.revision_number == 1
    assert issued.post_issue_correction_mode == "carryover_adjustment"
    with pytest.raises(CommonChargesConflictError, match="carryover_adjustment"):
        cc_svc.reissue_statement(admin, statement_uuid=issued.statement.public_uuid)


def test_common_charges_router_reissue_route_and_schema_projection(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    """Router registers POST /statements/{statement_uuid}/reissue and projects revision_number & correction mode."""
    from app.routers.common_charges import _statement_view_to_out, router as cc_router

    route_paths = {(r.path, tuple(sorted(r.methods or ()))) for r in cc_router.routes}
    assert ("/api/v2/common-charges/statements/{statement_uuid}/reissue", ("POST",)) in route_paths

    cc_svc, exp_svc, _, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, _, _, prof_gen, _, _, _ = _seed_two_unit_building(b_repo, org_id=default_org.id)
    _, admin = _create_actor(iam_repo, pwd_svc, org=default_org, email="schema@cc.gr", role="org_admin")
    exp_svc.create_expense(
        admin, building_uuid=bld.public_uuid, allocation_profile_uuid=prof_gen.public_uuid,
        title="Καθαρισμός", billing_year=2027, billing_month=5, amount_base=Decimal("100.00"),
        bill_date=date(2027, 5, 1),
    )
    calc = cc_svc.calculate_statement(admin, building_uuid=bld.public_uuid, year=2027, month=5)
    v1 = cc_svc.issue_statement(admin, statement_uuid=calc.statement.public_uuid)
    v2 = cc_svc.reissue_statement(admin, statement_uuid=v1.statement.public_uuid)
    out = _statement_view_to_out(v2)
    assert out.revision_number == 2
    assert out.post_issue_correction_mode == "reissue"
    assert out.status == "issued"


def test_issued_notice_and_quick_collection_use_building_assessments(
    db_session: Session, default_org: IamOrganization, tmp_path: Path
) -> None:
    from fastapi import HTTPException

    from app.iam.policy_engine import SiloPolicyEngine
    from app.pdf_generator import render_utilities_table_html
    from app.presenters.common_charges_presenter import CommonChargesPresenter
    from app.repositories.rent_repo import SQLAlchemyRentRepository
    from app.routers._data_io_pdf import load_utilities_table_document
    from app.routers._ui_payments import QuickPaymentRequest, execute_quick_payment
    from app.routers.data_io import get_common_charge_notice_pdf

    cc_svc, exp_svc, ledger_repo, b_repo, iam_repo, pwd_svc = _make_services(db_session, data_dir=tmp_path)
    bld, tenant_apt, owner_apt, profile, _, _, owner = _seed_two_unit_building(b_repo, org_id=default_org.id)
    _, manager = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="manager@notice.gr",
        role="building_admin", scope_type="building", scope_id=bld.id,
    )
    _, read_only = _create_actor(
        iam_repo, pwd_svc, org=default_org, email="read-only@notice.gr",
        role="building_admin", scope_type="building", scope_id=bld.id, is_read_only=True,
    )
    policy = SiloPolicyEngine(iam_repo=iam_repo, building_repo=b_repo)
    presenter = CommonChargesPresenter(
        iam_repo=iam_repo, building_repo=b_repo, ledger_repo=ledger_repo, policy_engine=policy,
    )
    exp_svc.create_expense(
        manager, building_uuid=bld.public_uuid, allocation_profile_uuid=profile.public_uuid,
        title="Καθαρισμός", billing_year=2026, billing_month=12, amount_base=Decimal("100.00"),
        bill_date=date(2026, 12, 1),
    )
    preview = presenter.present(manager, building_uuid=bld.public_uuid, year=2026, month=12, as_of=FIXED_NOW)
    assert preview.statement_status == "draft"
    assert all(row.notice_pdf_url is None for row in preview.assessments)
    assert {row.occupancy_code for row in preview.apartments} == {"Α", "Κ"}

    draft = cc_svc.calculate_statement(manager, building_uuid=bld.public_uuid, year=2026, month=12)
    tenant_charge = next(a.assessment for a in draft.assessments if a.apartment_uuid == tenant_apt.public_uuid)
    owner_charge = next(a.assessment for a in draft.assessments if a.apartment_uuid == owner_apt.public_uuid)
    pdf_args = dict(
        building_uuid=bld.public_uuid, assessment_uuid=tenant_charge.public_uuid,
        iam_repo=iam_repo, building_repo=b_repo, ledger_repo=ledger_repo, policy_engine=policy,
        year=2026, month=12, lang="el", format="html",
    )
    payment_args = dict(
        actor=manager, iam_repo=iam_repo, building_repo=b_repo, ledger_repo=ledger_repo,
        policy_engine=policy, rent_repo=SQLAlchemyRentRepository(db_session), as_of=FIXED_NOW,
    )
    tenant_payment = QuickPaymentRequest(
        apartment_uuid=tenant_apt.public_uuid, amount=Decimal("8.00"), payment_method="cash",
        target_type="common_charge_assessment", target_uuid=tenant_charge.public_uuid, payer_type="tenant",
        year=2026, month=12,
    )
    with pytest.raises(HTTPException) as draft_notice:
        get_common_charge_notice_pdf(actor=manager, **pdf_args)
    assert draft_notice.value.status_code == 404
    with pytest.raises(SiloAccessDeniedError):
        execute_quick_payment(payload=tenant_payment, **payment_args)

    issued = cc_svc.issue_statement(manager, statement_uuid=draft.statement.public_uuid)
    vm = presenter.present(manager, building_uuid=bld.public_uuid, year=2026, month=12, as_of=FIXED_NOW)
    assert vm.revision_number == 1
    assert vm.post_issue_correction_mode == "reissue"
    assert any(row.notice_pdf_url for row in vm.assessments)
    notice = get_common_charge_notice_pdf(actor=manager, **pdf_args)
    assert "Μαρία Παπαδοπούλου" in notice.body.decode()
    utilities_table = load_utilities_table_document(
        building_uuid=bld.public_uuid, org_id=default_org.id, building_repo=b_repo,
        ledger_repo=ledger_repo, year=2026, month=12, lang="el",
    )
    assert "Μαρία Παπαδοπούλου" in render_utilities_table_html(utilities_table)
    with pytest.raises(HTTPException) as forbidden_notice:
        get_common_charge_notice_pdf(actor=read_only, **pdf_args)
    assert forbidden_notice.value.status_code == 404

    partial = execute_quick_payment(payload=tenant_payment, **payment_args)
    receipt = ledger_repo.get_payment_by_uuid(partial.payment_uuid, organization_id=default_org.id)
    assert receipt is not None
    assert receipt.lease_id is None and receipt.lease_payer_id is None
    owner_payment = QuickPaymentRequest(
        apartment_uuid=owner_apt.public_uuid, amount=owner_charge.amount_due, payment_method="other",
        target_type="common_charge_assessment", target_uuid=owner_charge.public_uuid, payer_type="owner",
        unit_owner_uuid=owner.public_uuid, year=2026, month=12,
    )
    full = execute_quick_payment(payload=owner_payment, idempotency_key="test-settle-in-full", **payment_args)
    retry = execute_quick_payment(payload=owner_payment, idempotency_key="test-settle-in-full", **payment_args)
    assert full.payment_uuid == retry.payment_uuid
    assert retry.idempotent_replay
    settled = ledger_repo.get_assessment_by_uuid(owner_charge.public_uuid, organization_id=default_org.id)
    assert settled is not None and settled.balance_due == 0

    reissued = cc_svc.reissue_statement(manager, statement_uuid=issued.statement.public_uuid)
    assert reissued.statement.revision_number == 2
    assert sum(a.assessment.amount_paid for a in reissued.assessments) == owner_charge.amount_due + Decimal("8.00")
