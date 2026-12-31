"""Unit, 3-Silo isolation, Zero Dead UI, Decimal KPI, and AST purity tests for `DashboardPresenter`."""

from __future__ import annotations

import ast
import uuid
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilPurchaseRecord,
    OilTankBalanceRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamEmergencyDelegationRecord, IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    AdvanceCommitmentRecord,
    AdvanceRequestRecord,
    CommonChargeAssessmentRecord,
    CreditSourceRecord,
    ExpenseBillRecord,
    FinancialRelationshipKey,
    PaymentAllocationRecord,
    PaymentRecord,
    ProviderPaymentRecord,
)
from app.domain.rent import RentChargePayerRecord, RentChargeRecord, RentSettlementRecord
from app.engines import EngineValidationError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.local_provider import LocalBuiltInAuthProvider
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import (
    DashboardKpiCard,
    DashboardPresenter,
    DashboardViewModel,
    OilSummaryCard,
)
from app.presenters.rent_presenter import RentPresenter
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository
from app.schemas.rent import RentWindow

ROOT_DIR = Path(__file__).resolve().parent.parent
PRESENTERS_DIR = ROOT_DIR / "app" / "presenters"
FORBIDDEN_PREFIXES = ("sqlalchemy", "fastapi", "starlette", "app.db", "app.database")
AS_OF = datetime(2026, 6, 15, 10, 0, tzinfo=timezone.utc)


def _iter_presenter_files() -> list[Path]:
    assert PRESENTERS_DIR.is_dir()
    files = sorted(PRESENTERS_DIR.rglob("*.py"))
    assert files
    return files


@pytest.mark.parametrize(
    "py_file",
    _iter_presenter_files(),
    ids=lambda p: p.relative_to(ROOT_DIR).as_posix(),
)
def test_dashboard_presenter_modules_have_no_forbidden_imports(py_file: Path) -> None:
    """Every module in app/presenters must stay free of SQLAlchemy and FastAPI."""
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imports: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.append((node.lineno, alias.name))
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.append((node.lineno, node.module))

    rel_path = py_file.relative_to(ROOT_DIR).as_posix()
    for lineno, module_name in imports:
        for forbidden in FORBIDDEN_PREFIXES:
            assert not (
                module_name == forbidden or module_name.startswith(f"{forbidden}.")
            ), f"{rel_path}:{lineno} imports forbidden module '{module_name}'"


def _setup_repos(db_session: Session):
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    policy_engine = SiloPolicyEngine(iam_repo, building_repo)
    presenter = DashboardPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
        rent_repo=SQLAlchemyRentRepository(db_session),
        finance_repo=SQLAlchemyFinanceRepository(db_session),
    )
    auth = LocalBuiltInAuthProvider.for_testing(iam_repo)
    return iam_repo, building_repo, ledger_repo, presenter, auth


def _issue_rent(repo, lease, start, end, splits, *, currency="EUR", grace=0):
    amount = sum((Decimal(value) for _, value in splits), Decimal(0))
    charge = repo.create_rent_charge(RentChargeRecord(
        organization_id=lease.organization_id, lease_id=lease.id,
        period_start=start, period_end=end, contractual_amount=amount, amount_due=amount,
        currency=currency, due_date=start,
    ))
    return tuple(repo.create_charge_payer(RentChargePayerRecord(
        organization_id=lease.organization_id, rent_charge_id=charge.id, payer_id=payer.id,
        amount_responsible=Decimal(value), grace_days=grace,
    )) for payer, value in splits)


def _build_full_scenario(db_session: Session, org_id: int, org_uuid: str):
    iam_repo, b_repo, l_repo, presenter, auth = _setup_repos(db_session)

    building = b_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Ευδόξου 26",
            city="Athens",
            address="Eudoxou 26",
            country_code="GR",
            base_currency="EUR",
            module_overrides={"has_oil_tank": True},
            oil_tank_length_cm=Decimal("200.00"),
            oil_tank_width_cm=Decimal("100.00"),
            oil_tank_height_cm=Decimal("150.00"),
            oil_cm_to_liters=Decimal("20.0000"),
        )
    )
    assert building.id is not None

    apt1 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Α1",
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Β1",
        )
    )
    apt3 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Γ1",
        )
    )
    assert apt1.id is not None and apt2.id is not None and apt3.id is not None

    # Users & roles
    admin_u = iam_repo.create_user(IamUserRecord(email="admin@example.com"))
    owner1_u = iam_repo.create_user(IamUserRecord(email="owner1@example.com"))
    co_a_u = iam_repo.create_user(IamUserRecord(email="co_a@example.com"))
    co_b_u = iam_repo.create_user(IamUserRecord(email="co_b@example.com"))
    pm_u = iam_repo.create_user(IamUserRecord(email="pm@example.com"))
    t1_u = iam_repo.create_user(IamUserRecord(email="t1@example.com"))
    t2a_u = iam_repo.create_user(IamUserRecord(email="t2a@example.com"))
    t2b_u = iam_repo.create_user(IamUserRecord(email="t2b@example.com"))
    staff_u = iam_repo.create_user(IamUserRecord(email="staff@example.com"))
    agent_u = iam_repo.create_user(IamUserRecord(email="agent@example.com"))
    acc_u = iam_repo.create_user(IamUserRecord(email="acc@example.com"))
    heir_u = iam_repo.create_user(IamUserRecord(email="heir@example.com"))
    assert all(
        u.id is not None
        for u in (admin_u, owner1_u, co_a_u, co_b_u, pm_u, t1_u, t2a_u, t2b_u, staff_u, agent_u, acc_u, heir_u)
    )

    # Owners
    own1_a1 = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id, apartment_id=apt1.id, owner_name="Owner 1",
            user_id=owner1_u.id, ownership_share_pct=Decimal("100.00"), ownership_type="full_ownership",
        )
    )
    own1_a3 = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id, apartment_id=apt3.id, owner_name="Owner 1",
            user_id=owner1_u.id, ownership_share_pct=Decimal("100.00"), ownership_type="full_ownership",
        )
    )
    co_own_a = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id, apartment_id=apt2.id, owner_name="Co-Owner A",
            user_id=co_a_u.id, ownership_share_pct=Decimal("60.00"), ownership_type="full_ownership",
        )
    )
    co_own_b = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id, apartment_id=apt2.id, owner_name="Co-Owner B (Bare)",
            user_id=co_b_u.id, ownership_share_pct=Decimal("40.00"), ownership_type="bare_ownership",
        )
    )
    assert own1_a1.id and own1_a3.id and co_own_a.id and co_own_b.id

    # Leases & Payers
    for apartment in (apt1, apt2):
        b_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
            organization_id=org_id, building_id=apartment.building_id, apartment_id=apartment.id,
            valid_from=date(2026, 1, 1),
        ))
    lease1 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org_id, apartment_id=apt1.id, tenant_name="Tenant 1",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("600.00"),
        )
    )
    lease2 = b_repo.create_lease(
        LeaseRecord(
            organization_id=org_id, apartment_id=apt2.id, tenant_name="Co-Tenants 2",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("800.00"),
        )
    )
    assert lease1.id is not None and lease2.id is not None

    lp1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id, lease_id=lease1.id, payer_name="Tenant 1",
            user_id=t1_u.id, payer_role="primary_tenant", split_value=Decimal("100.00"),
        )
    )
    lp2a = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id, lease_id=lease2.id, payer_name="Co-Tenant 2A",
            user_id=t2a_u.id, payer_role="co_tenant", split_value=Decimal("50.00"),
        )
    )
    lp2b = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id, lease_id=lease2.id, payer_name="Co-Tenant 2B",
            user_id=t2b_u.id, payer_role="co_tenant", split_value=Decimal("50.00"),
        )
    )
    assert lp1.id is not None and lp2a.id is not None and lp2b.id is not None

    # Role grants
    for uid, stype, sid, role, grantor in (
        (admin_u.id, "building", building.id, "building_admin", None),
        (owner1_u.id, "unit", apt1.id, "unit_owner", None),
        (owner1_u.id, "unit", apt3.id, "unit_owner", None),
        (co_a_u.id, "unit", apt2.id, "co_owner", None),
        (co_b_u.id, "unit", apt2.id, "co_owner", None),
        (pm_u.id, "unit", apt1.id, "property_manager", owner1_u.id),
        (t1_u.id, "lease", lease1.id, "tenant", None),
        (t2a_u.id, "lease", lease2.id, "tenant", None),
        (t2b_u.id, "lease", lease2.id, "tenant", None),
        (staff_u.id, "building", building.id, "field_staff", None),
        (agent_u.id, "unit", apt3.id, "agent", owner1_u.id),
        (acc_u.id, "building", building.id, "accountant", None),
    ):
        assert uid is not None
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org_id, user_id=uid, scope_type=stype,
                scope_id=sid, role=role, granted_by_user_id=grantor,
            )
        )

    # Active Break-Glass delegation from owner1 -> heir on apt1
    assert heir_u.id is not None and owner1_u.id is not None
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org_id, grantor_user_id=owner1_u.id, delegate_email=heir_u.email,
            delegate_user_id=heir_u.id, scope_type="unit", scope_id=apt1.id,
            status="active", activated_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
        )
    )

    # Bills: 2026-06 monthly sheet (120 + 80 = 200)
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, title="ΔΕΗ Κοινοχρήστων",
            billing_year=2026, billing_month=6, amount_base=Decimal("120.00"),
            bill_date=date(2026, 6, 5), collection_mode="common_charges", status="issued", silo="building",
            issued_at=AS_OF,
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, title="Καθαρισμός Ιουνίου",
            billing_year=2026, billing_month=6, amount_base=Decimal("80.00"),
            bill_date=date(2026, 6, 8), collection_mode="common_charges", status="issued", silo="building",
            issued_at=AS_OF,
        )
    )

    # Upcoming reminder bills
    rem_active = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, title="Ασφάλεια Κτηρίου Ιουλίου",
            billing_year=2026, billing_month=7, amount_base=Decimal("300.00"),
            bill_date=None, due_date=date(2026, 7, 15), reminder_start_date=date(2026, 6, 10),
            include_in_monthly_sheet=True,
        )
    )
    rem_future = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, title="Συντήρηση Αυγούστου",
            billing_year=2026, billing_month=8, amount_base=Decimal("150.00"),
            bill_date=None, due_date=date(2026, 8, 15), reminder_start_date=date(2026, 7, 1),
            include_in_monthly_sheet=True,
        )
    )
    rem_paid = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, title="Προπληρωμένο Τιμολόγιο",
            billing_year=2026, billing_month=7, amount_base=Decimal("90.00"),
            bill_date=None, due_date=date(2026, 7, 10), reminder_start_date=date(2026, 6, 5),
            provider_paid_date=date(2026, 6, 12), include_in_monthly_sheet=True,
        )
    )

    # Statements & Assessments (2026-05 overdue + 2026-06 not yet due)
    stmt_may = l_repo.get_or_create_statement(
        building.id, 2026, 5, organization_id=org_id, due_date=date(2026, 5, 20)
    )
    stmt_jun = l_repo.get_or_create_statement(
        building.id, 2026, 6, organization_id=org_id, due_date=date(2026, 6, 25)
    )
    stmt_void = l_repo.get_or_create_statement(building.id, 2026, 4, organization_id=org_id)
    l_repo.update_statement_status(stmt_void.public_uuid, "void", organization_id=org_id)
    assert stmt_may.id is not None and stmt_jun.id is not None and stmt_void.id is not None

    # May assessments: apt1 owes 40 (60 - 20), apt2a owes 50, apt2b paid 50
    a1_may = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id, statement_id=stmt_may.id, apartment_id=apt1.id,
            lease_id=lease1.id, lease_payer_id=lp1.id, payer_responsibility="tenant",
            amount_due=Decimal("60.00"), amount_paid=Decimal("20.00"),
            status="partially_paid", due_date=date(2026, 5, 20),
        )
    )
    a2a_may = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id, statement_id=stmt_may.id, apartment_id=apt2.id,
            lease_id=lease2.id, lease_payer_id=lp2a.id, payer_responsibility="tenant",
            amount_due=Decimal("50.00"), amount_paid=Decimal("0.00"),
            status="unpaid", due_date=date(2026, 5, 20),
        )
    )
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id, statement_id=stmt_may.id, apartment_id=apt2.id,
            lease_id=lease2.id, lease_payer_id=lp2b.id, payer_responsibility="tenant",
            amount_due=Decimal("50.00"), amount_paid=Decimal("50.00"),
            status="paid", due_date=date(2026, 5, 20),
        )
    )
    # Void statement assessment (must be ignored!)
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id, statement_id=stmt_void.id, apartment_id=apt1.id,
            lease_id=lease1.id, lease_payer_id=lp1.id, payer_responsibility="tenant",
            amount_due=Decimal("999.00"), status="unpaid", due_date=date(2026, 4, 20),
        )
    )

    # June assessments (not overdue yet on 2026-06-15): apt1 tenant 70, apt3 owner 30
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id, statement_id=stmt_jun.id, apartment_id=apt1.id,
            lease_id=lease1.id, lease_payer_id=lp1.id, payer_responsibility="tenant",
            amount_due=Decimal("70.00"), status="unpaid", due_date=date(2026, 6, 25),
        )
    )
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id, statement_id=stmt_jun.id, apartment_id=apt3.id,
            unit_owner_id=own1_a3.id, payer_responsibility="owner",
            amount_due=Decimal("30.00"), status="unpaid", due_date=date(2026, 6, 25),
        )
    )

    # Specific bills:
    # 1. Owner private bill on apt1 (200 EUR, 80 verified + 120 pending_review -> 120 still unpaid!)
    sb_owner_apt1 = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt1.id,
            title="Επισκευή Μπάνιου Α1", payer_responsibility="owner",
            collection_mode="standalone", status="issued", silo="ownership",
            beneficiary_type="unit_owner", beneficiary_unit_owner_id=own1_a1.id,
            billing_year=2026, billing_month=6, bill_date=date(2026, 6, 2),
            due_date=date(2026, 6, 10), amount_base=Decimal("200.00"), issued_at=AS_OF,
        )
    )
    # 2. Tenant specific bill on apt2 (100 EUR unpaid, split 50/50 between lp2a and lp2b)
    sb_tenant_apt2 = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt2.id,
            title="Καθαρισμός Κουφωμάτων Β1", payer_responsibility="tenant",
            collection_mode="standalone", status="issued", silo="building",
            billing_year=2026, billing_month=6, bill_date=date(2026, 6, 5),
            due_date=date(2026, 6, 20), amount_base=Decimal("100.00"), issued_at=AS_OF,
        )
    )
    assert sb_owner_apt1.id is not None and sb_tenant_apt2.id is not None

    # Payments:
    # A. Verified partial payment (80 EUR) on sb_owner_apt1
    pmt_sb_verified = l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt1.id,
            unit_owner_id=own1_a1.id, payer_type="owner", payment_date=date(2026, 6, 6),
            amount_base=Decimal("80.00"), verification_status="verified", reference_code="OWN-SB-1",
        )
    )
    assert pmt_sb_verified.id is not None
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id, payment_id=pmt_sb_verified.id, target_type="specific_bill",
            expense_bill_id=sb_owner_apt1.id, unit_owner_id=own1_a1.id, allocated_amount=Decimal("80.00"),
        )
    )
    # B. Pending review payment (120 EUR) on sb_owner_apt1 -> OWNERSHIP_SILO only
    pmt_sb_pending = l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt1.id,
            unit_owner_id=own1_a1.id, payer_type="owner", payment_date=date(2026, 6, 11),
            amount_base=Decimal("120.00"), verification_status="pending_review", reference_code="OWN-SB-PEND",
        )
    )
    assert pmt_sb_pending.id is not None
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id, payment_id=pmt_sb_pending.id, target_type="specific_bill",
            expense_bill_id=sb_owner_apt1.id, unit_owner_id=own1_a1.id, allocated_amount=Decimal("120.00"),
        )
    )
    rent_repo = SQLAlchemyRentRepository(db_session)
    june, july = date(2026, 6, 1), date(2026, 7, 1)
    rent_a1, = _issue_rent(rent_repo, lease1, june, july, [(lp1, "600")])
    rent_b1 = _issue_rent(rent_repo, lease2, june, july, [(lp2a, "400"), (lp2b, "400")])

    # C. Pending review rent payment (600 EUR) on apt1 -> OWNERSHIP_SILO only!
    pmt_rent_pending = l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt1.id,
            lease_id=lease1.id, lease_payer_id=lp1.id, payer_type="tenant",
            payment_date=date(2026, 6, 12), amount_base=Decimal("600.00"),
            verification_status="pending_review", reference_code="RENT-A1-PEND", payment_domain="rent",
        )
    )
    assert pmt_rent_pending.id is not None
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id, payment_id=pmt_rent_pending.id, target_type="rent",
            payment_domain="rent", rent_charge_payer_id=rent_a1.id, allocated_amount=Decimal("600.00"),
        )
    )
    # D. Pending review common-charge payment (50 EUR) on apt2 -> BUILDING_SILO only!
    pmt_cc_pending = l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt2.id,
            lease_id=lease2.id, lease_payer_id=lp2a.id, payer_type="co_tenant",
            payment_date=date(2026, 6, 13), amount_base=Decimal("50.00"),
            verification_status="pending_review", reference_code="CC-B1-PEND",
        )
    )
    assert pmt_cc_pending.id is not None
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id, payment_id=pmt_cc_pending.id, target_type="common_charge_assessment",
            common_charge_assessment_id=a2a_may.id, lease_payer_id=lp2a.id, allocated_amount=Decimal("50.00"),
        )
    )
    # E. Verified rent payments (800 EUR) on apt2 for 2026-06
    for rent_share in rent_b1:
        pmt_rent_verified = l_repo.create_payment(PaymentRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt2.id,
            lease_id=lease2.id, lease_payer_id=rent_share.payer_id,
            payer_type="co_tenant", payment_date=date(2026, 6, 3),
            amount_base=Decimal("400.00"), verification_status="verified", payment_domain="rent",
        ))
        l_repo.create_payment_allocation(PaymentAllocationRecord(
            organization_id=org_id, payment_id=pmt_rent_verified.id, target_type="rent",
            payment_domain="rent", rent_charge_payer_id=rent_share.id, allocated_amount=Decimal("400.00"),
        ))

    # Oil purchase + tank balance
    b_repo.create_oil_purchase(
        OilPurchaseRecord(
            organization_id=org_id, building_id=building.id, purchase_date=date(2026, 6, 2),
            liters=Decimal("500.00"), price_per_liter=Decimal("1.4000"), total_cost=Decimal("700.00"),
            billing_year=2026, billing_month=6, supplier_name="EKO",
        )
    )
    b_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=org_id, building_id=building.id,
            measured_at=datetime(2026, 6, 10, 9, 0, tzinfo=timezone.utc),
            level_cm=Decimal("20.00"), liters=Decimal("400.00"), measurement_type="periodic",
        )
    )

    magic_link_t1 = auth.issue_magic_link(
        organization_uuid=org_uuid, scope_type="lease", scope_id=lease1.id,
        user_uuid=t1_u.public_uuid, permissions={"role": "tenant", "mode": "read"},
    )
    ml_actor = auth.resolve_magic_link(magic_link_t1.raw_token)

    return {
        "presenter": presenter,
        "iam_repo": iam_repo,
        "building_repo": b_repo,
        "ledger_repo": l_repo,
        "building": building,
        "apts": (apt1, apt2, apt3),
        "leases": (lease1, lease2),
        "payers": (lp1, lp2a, lp2b),
        "rent_a1": rent_a1,
        "bills": {
            "rem_active": rem_active, "rem_future": rem_future, "rem_paid": rem_paid,
            "sb_owner_apt1": sb_owner_apt1, "sb_tenant_apt2": sb_tenant_apt2,
        },
        "assessments": {"a1_may": a1_may, "a2a_may": a2a_may},
        "payments": {
            "pmt_sb_pending": pmt_sb_pending, "pmt_rent_pending": pmt_rent_pending, "pmt_cc_pending": pmt_cc_pending
        },
        "actors": {
            "admin": ActorContext(user_uuid=admin_u.public_uuid, organization_uuid=org_uuid, active_role="building_admin"),
            "owner1": ActorContext(user_uuid=owner1_u.public_uuid, organization_uuid=org_uuid, active_role="unit_owner"),
            "co_a": ActorContext(user_uuid=co_a_u.public_uuid, organization_uuid=org_uuid, active_role="co_owner"),
            "co_b": ActorContext(user_uuid=co_b_u.public_uuid, organization_uuid=org_uuid, active_role="co_owner"),
            "pm": ActorContext(user_uuid=pm_u.public_uuid, organization_uuid=org_uuid, active_role="property_manager"),
            "t1": ActorContext(user_uuid=t1_u.public_uuid, organization_uuid=org_uuid, active_role="tenant"),
            "t2a": ActorContext(user_uuid=t2a_u.public_uuid, organization_uuid=org_uuid, active_role="tenant"),
            "ml_t1": ml_actor,
            "staff": ActorContext(user_uuid=staff_u.public_uuid, organization_uuid=org_uuid, active_role="field_staff"),
            "agent": ActorContext(user_uuid=agent_u.public_uuid, organization_uuid=org_uuid, active_role="agent"),
            "acc": ActorContext(user_uuid=acc_u.public_uuid, organization_uuid=org_uuid, active_role="accountant"),
            "heir": ActorContext(user_uuid=heir_u.public_uuid, organization_uuid=org_uuid, active_role="emergency_delegate"),
        },
    }


def test_building_admin_sees_only_building_silo_and_exact_decimal_kpis(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_full_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: DashboardPresenter = sc["presenter"]
    bld: BuildingRecord = sc["building"]

    vm = presenter.present(
        sc["actors"]["admin"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm.visible_silos == ("BUILDING_SILO",)
    assert vm.apartment_count == 3
    assert vm.occupied_apartment_count == 2
    assert vm.density == "bento_cards"
    assert vm.has_oil_tank is True

    kpis = {k.id: k for k in vm.kpis}
    assert "rent_expected" not in kpis
    assert "rent_unpaid" not in kpis
    assert kpis["monthly_common_charges"].value == Decimal("200.00")
    assert kpis["monthly_common_charges"].count == 2
    # Unpaid CC: May a1(40) + a2a(50) + June a1(70) + a3(30) = 190.00 (void 999 ignored, pending_review 50 ignored)
    assert kpis["unpaid_common_charges"].value == Decimal("190.00")
    assert kpis["unpaid_common_charges"].count == 4
    # Specific bills: ONLY sb_tenant_apt2(100), NEVER sb_owner_apt1 (owner-private!)
    assert kpis["unpaid_specific_bills"].value == Decimal("100.00")
    assert kpis["unpaid_specific_bills"].count == 1
    # Pending review: ONLY pmt_cc_pending(50), NEVER rent(600) or owner_sb(120)!
    assert kpis["pending_review_payments"].value == Decimal("50.00")
    assert kpis["pending_review_payments"].count == 1

    action_uuids = {a.entity_uuid for a in vm.pending_actions}
    assert sc["assessments"]["a1_may"].public_uuid in action_uuids
    assert sc["assessments"]["a2a_may"].public_uuid in action_uuids
    assert sc["bills"]["sb_tenant_apt2"].public_uuid in action_uuids
    assert sc["bills"]["rem_active"].public_uuid in action_uuids
    assert sc["payments"]["pmt_cc_pending"].public_uuid in action_uuids
    # Excluded: future reminder, provider-paid reminder, owner private bill, rent/owner pending payments
    assert sc["bills"]["rem_future"].public_uuid not in action_uuids
    assert sc["bills"]["rem_paid"].public_uuid not in action_uuids
    assert sc["bills"]["sb_owner_apt1"].public_uuid not in action_uuids
    assert sc["payments"]["pmt_rent_pending"].public_uuid not in action_uuids
    assert sc["payments"]["pmt_sb_pending"].public_uuid not in action_uuids
    # Building admin never gets tenant lease_uuid exposed
    assert all(a.lease_uuid is None for a in vm.pending_actions)

    # Oil summary populated via inventory_settlement_engine
    assert isinstance(vm.oil_summary, OilSummaryCard)
    assert vm.oil_summary.remaining_liters == Decimal("400.00")
    assert vm.oil_summary.level_cm == Decimal("20.00")
    assert vm.oil_summary.capacity_liters == Decimal("3000.00")
    assert vm.oil_summary.fill_pct == Decimal("13.33")
    assert vm.oil_summary.estimated_value == Decimal("560.00")
    assert vm.oil_summary.effective_unit_price == Decimal("1.4000")
    assert vm.oil_summary.period_purchases_liters == Decimal("500.00")
    assert vm.oil_summary.period_purchases_cost == Decimal("700.00")
    assert vm.oil_summary.is_read_only is False


def test_owner_co_owner_bare_ownership_and_pm_silo_isolation(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_full_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: DashboardPresenter = sc["presenter"]
    bld: BuildingRecord = sc["building"]

    # 1. Owner 1 owns apt1 & apt3 (never sees apt2!)
    vm_o1 = presenter.present(
        sc["actors"]["owner1"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_o1.apartment_count == 2
    assert vm_o1.occupied_apartment_count == 1
    k_o1 = {k.id: k for k in vm_o1.kpis}
    # apt1 rent 600 pending_review -> expected 600, unpaid 600 (apt2's 800 excluded!)
    assert k_o1["rent_expected"].value == Decimal("600.00")
    assert k_o1["rent_expected"].secondary_value == Decimal("0.00")
    assert k_o1["rent_unpaid"].value == Decimal("600.00")
    # Own unpaid CC: May a1(40) + June a1(70) + June a3(30) = 140.00 (apt2's 50 excluded!)
    assert k_o1["unpaid_common_charges"].value == Decimal("140.00")
    # Own unpaid specific_bill: sb_owner_apt1(120) (apt2's 100 excluded!)
    assert k_o1["unpaid_specific_bills"].value == Decimal("120.00")
    # Pending review in OWNERSHIP_SILO for apt1: rent(600) + sb_owner(120) = 720.00 (cc_pending excluded!)
    assert k_o1["pending_review_payments"].value == Decimal("720.00")
    assert k_o1["pending_review_payments"].count == 2
    assert vm_o1.oil_summary is not None and vm_o1.oil_summary.is_read_only is True

    o1_action_uuids = {a.entity_uuid for a in vm_o1.pending_actions}
    assert sc["assessments"]["a1_may"].public_uuid in o1_action_uuids
    assert sc["assessments"]["a2a_may"].public_uuid not in o1_action_uuids
    assert sc["payments"]["pmt_rent_pending"].public_uuid in o1_action_uuids
    assert sc["payments"]["pmt_sb_pending"].public_uuid in o1_action_uuids
    assert sc["payments"]["pmt_cc_pending"].public_uuid not in o1_action_uuids

    # 2. Co-Owner A (full_ownership on apt2 only -> sees apt2 rent 800 collected -> 0 unpaid!)
    vm_ca = presenter.present(
        sc["actors"]["co_a"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_ca.apartment_count == 1
    k_ca = {k.id: k for k in vm_ca.kpis}
    assert k_ca["rent_expected"].value == Decimal("800.00")
    assert k_ca["rent_expected"].secondary_value == Decimal("800.00")
    assert k_ca["rent_unpaid"].value == Decimal("0.00")
    assert k_ca["unpaid_common_charges"].value == Decimal("50.00")
    assert k_ca["unpaid_specific_bills"].value == Decimal("100.00")
    assert k_ca["pending_review_payments"].value == Decimal("0.00")

    # 3. Co-Owner B (bare_ownership -> strictly read-only, no pending_review approval KPI/actions)
    vm_cb = presenter.present(
        sc["actors"]["co_b"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_cb.apartment_count == 1
    k_cb = {k.id: k for k in vm_cb.kpis}
    assert "pending_review_payments" not in k_cb
    assert all(k.is_read_only is True for k in vm_cb.kpis)
    assert all(a.action_type != "pending_review_payment" for a in vm_cb.pending_actions)

    # 4. Property Manager (unit-delegated on apt1 only -> sees apt1, never apt2 or apt3)
    vm_pm = presenter.present(
        sc["actors"]["pm"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_pm.apartment_count == 1
    k_pm = {k.id: k for k in vm_pm.kpis}
    assert k_pm["rent_expected"].value == Decimal("600.00")
    assert k_pm["unpaid_common_charges"].value == Decimal("110.00")  # May 40 + June 70


def test_tenant_co_tenant_and_magic_link_tenancy_silo_isolation(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_full_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: DashboardPresenter = sc["presenter"]
    bld: BuildingRecord = sc["building"]

    # Tenant 1 (lease1 on apt1): pending_review rent does NOT clear rent due!
    vm_t1 = presenter.present(
        sc["actors"]["t1"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_t1.visible_silos == ("TENANCY_SILO",)
    assert vm_t1.apartment_count == 1
    k_t1 = {k.id: k for k in vm_t1.kpis}
    assert k_t1["my_common_charges_due"].value == Decimal("110.00")  # May 40 + June 70
    assert k_t1["my_rent_due"].value == Decimal("600.00")  # pending_review rent does not credit
    assert k_t1["my_specific_bills_due"].value == Decimal("0.00")  # owner bill excluded!
    assert k_t1["my_total_balance_due"].value == Decimal("710.00")
    # Tenant never gets vendor reminders or pending_review admin actions
    assert [a.action_type for a in vm_t1.pending_actions] == ["overdue_assessment"]
    assert vm_t1.pending_actions[0].entity_uuid == sc["assessments"]["a1_may"].public_uuid

    # Magic link for Tenant 1 matches Tenant 1's TENANCY_SILO isolation
    vm_ml = presenter.present(
        sc["actors"]["ml_t1"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_ml.is_magic_link is True
    assert vm_ml.visible_silos == ("TENANCY_SILO",)
    assert {k.id: k.value for k in vm_ml.kpis}["my_total_balance_due"] == Decimal("710.00")

    # Co-tenant 2A (50% share on lease2): sees ONLY their 50% share of specific_bill (50) and own May assessment (50)
    vm_t2a = presenter.present(
        sc["actors"]["t2a"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    k_t2a = {k.id: k for k in vm_t2a.kpis}
    assert k_t2a["my_common_charges_due"].value == Decimal("50.00")
    assert k_t2a["my_specific_bills_due"].value == Decimal("50.00")
    # Verified 800 rent on lease2 covers co-tenant rent
    assert k_t2a["my_rent_due"].value == Decimal("0.00")
    assert k_t2a["my_total_balance_due"].value == Decimal("100.00")


def test_rent_dashboard_matches_lease_history_and_groups_receipts_by_payment_date(
    db_session: Session, default_org,
) -> None:
    sc = _build_full_scenario(db_session, default_org.id, default_org.public_uuid)
    lease, _ = sc["leases"]
    payer, *_ = sc["payers"]
    rent_repo = SQLAlchemyRentRepository(db_session)
    buildings = sc["building_repo"]
    ledger = sc["ledger_repo"]
    apr, may, june, july = (date(2026, month, 1) for month in range(4, 8))
    earlier, = _issue_rent(rent_repo, lease, may, june, [(payer, "500")])
    _issue_rent(rent_repo, lease, apr, may, [(payer, "97.123")], currency="KWD")
    current = sc["rent_a1"]
    for share, kind, amount in ((earlier, "historical", "200"), (current, "historical", "100"),
                                (current, "correction", "-25")):
        rent_repo.create_settlement(RentSettlementRecord(
            organization_id=default_org.id, rent_charge_payer_id=share.id,
            settlement_type=kind, amount=Decimal(amount), reason="Review", effective_at=AS_OF,
        ))
    for verification, splits in (("verified", [(earlier, "40"), (current, "60")]),
                                  ("rejected", [(current, "300")])):
        payment = ledger.create_payment(PaymentRecord(
            organization_id=default_org.id, building_id=sc["building"].id, apartment_id=lease.apartment_id,
            lease_id=lease.id, lease_payer_id=payer.id, payment_date=june.replace(day=10),
            payment_domain="rent", verification_status=verification,
            amount_base=sum((Decimal(amount) for _, amount in splits), Decimal(0)),
        ))
        for share, amount in splits:
            ledger.create_payment_allocation(PaymentAllocationRecord(
                organization_id=default_org.id, payment_id=payment.id, payment_domain="rent",
                target_type="rent", rent_charge_payer_id=share.id, allocated_amount=Decimal(amount),
            ))
    lease = buildings.update_lease(
        replace(lease, monthly_rent=Decimal("950")), organization_id=default_org.id,
    )
    _issue_rent(rent_repo, lease, july, date(2026, 8, 1), [(payer, "950")], grace=4)
    history = RentPresenter(rent_repo, buildings).history(
        lease, as_of=AS_OF.date(), visible_payer_ids=None, can_pay=False,
        window=RentWindow(window_start=june, window_end=july),
    )

    def kpis(actor_key, month):
        view = sc["presenter"].present(
            sc["actors"][actor_key], building_uuid=sc["building"].public_uuid,
            year=2026, month=month, as_of=AS_OF,
        )
        return {card.id: card for card in view.kpis}

    cards = kpis("owner1", 6)
    eur, kwd = history.totals
    assert cards["rent_expected"].value == eur.amount_due == Decimal("600")
    assert cards["rent_expected"].secondary_value == eur.verified_paid == Decimal("60")
    assert cards["rent_cash_received"].value == Decimal("100")
    assert cards["rent_pending"].value == eur.pending_payment == Decimal("600")
    assert cards["rent_settled"].value == eur.settled == Decimal("75")
    assert cards["rent_settled"].secondary_value == Decimal("100")
    assert cards["rent_unpaid"].value == eur.outstanding == Decimal("465")
    assert cards["rent_unpaid"].secondary_value == eur.overdue == Decimal("465")
    assert cards["rent_earlier_outstanding"].value == eur.earlier_outstanding == Decimal("260")
    assert cards["rent_earlier_outstanding"].secondary_value == eur.earlier_overdue
    assert cards["rent_earlier_outstanding:KWD"].currency == "KWD"
    assert cards["rent_earlier_outstanding:KWD"].value == kwd.earlier_outstanding == Decimal("97.123")

    prior = kpis("owner1", 5)
    assert prior["rent_expected"].value == Decimal("500")
    assert prior["rent_expected"].secondary_value == Decimal("40")
    assert prior["rent_cash_received"].value == Decimal("0")
    assert kpis("owner1", 7)["rent_expected"].value == Decimal("950")
    tenant = kpis("t1", 6)
    assert tenant["my_rent_due"].value == eur.outstanding
    assert tenant["my_total_balance_due"].value == (
        tenant["my_common_charges_due"].value + tenant["my_specific_bills_due"].value
        + eur.outstanding + eur.earlier_outstanding
    )
    co_tenant = kpis("t2a", 6)
    assert co_tenant["rent_expected"].value == Decimal("400")
    assert co_tenant["rent_cash_received"].value == Decimal("400")
    assert all(card.currency == "EUR" for card in co_tenant.values())


def test_charge_category_restricted_payer_sees_zero_for_other_category(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    iam_repo, b_repo, l_repo, presenter, _ = _setup_repos(db_session)

    bld = b_repo.create_building(
        BuildingRecord(organization_id=default_org.id, name="Split Category Bldg", country_code="GR")
    )
    assert bld.id is not None
    apt = b_repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1")
    )
    assert apt.id is not None
    lease = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt.id, tenant_name="Main",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("600.00"),
        )
    )
    assert lease.id is not None
    opeka_u = iam_repo.create_user(IamUserRecord(email="opeka@example.com"))
    util_u = iam_repo.create_user(IamUserRecord(email="util_payer@example.com"))
    assert opeka_u.id is not None and util_u.id is not None

    rent_payer = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, payer_name="ΟΠΕΚΑ",
            user_id=opeka_u.id, payer_role="third_party", charge_category="rent",
            split_value=Decimal("100.00"),
        )
    )
    _issue_rent(
        SQLAlchemyRentRepository(db_session), lease, date(2026, 6, 1), date(2026, 7, 1), [(rent_payer, "600")],
    )
    b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, payer_name="Utility Payer",
            user_id=util_u.id, payer_role="co_tenant", charge_category="common_charges",
            split_value=Decimal("100.00"),
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id,
            title="Ειδική Δαπάνη", payer_responsibility="tenant",
            collection_mode="standalone", status="issued", silo="building",
            billing_year=2026, billing_month=6, bill_date=date(2026, 6, 5),
            amount_base=Decimal("90.00"), issued_at=AS_OF,
        )
    )
    for uid in (opeka_u.id, util_u.id):
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=default_org.id, user_id=uid, scope_type="lease", scope_id=lease.id, role="tenant"
            )
        )

    vm_util = presenter.present(
        ActorContext(user_uuid=util_u.public_uuid, organization_uuid=default_org.public_uuid, active_role="tenant"),
        building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF,
    )
    k_util = {k.id: k for k in vm_util.kpis}
    assert k_util["my_rent_due"].value == Decimal("0.00")

    vm_opeka = presenter.present(
        ActorContext(user_uuid=opeka_u.public_uuid, organization_uuid=default_org.public_uuid, active_role="tenant"),
        building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF,
    )
    k_opeka = {k.id: k for k in vm_opeka.kpis}
    assert k_opeka["my_rent_due"].value == Decimal("600.00")


def test_field_staff_agent_accountant_and_break_glass_roles(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_full_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: DashboardPresenter = sc["presenter"]
    bld: BuildingRecord = sc["building"]

    # Field Staff: zero financial KPIs, zero pending actions, oil_summary=None (Zero Dead UI)
    vm_staff = presenter.present(
        sc["actors"]["staff"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_staff.visible_silos == ("BUILDING_SILO",)
    assert [k.id for k in vm_staff.kpis] == ["assigned_units", "occupied_units"]
    assert all(k.value_type == "count" and k.currency is None for k in vm_staff.kpis)
    assert vm_staff.pending_actions == ()
    assert vm_staff.oil_summary is None

    # Agent: delegated apt3 only, zero financials, oil_summary=None (Zero Dead UI)
    vm_agent = presenter.present(
        sc["actors"]["agent"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_agent.visible_silos == ("OWNERSHIP_SILO",)
    assert vm_agent.apartment_count == 1
    assert [k.id for k in vm_agent.kpis] == ["delegated_units", "vacant_units"]
    assert {k.id: k.value for k in vm_agent.kpis}["vacant_units"] == Decimal("1")
    assert vm_agent.pending_actions == ()
    assert vm_agent.oil_summary is None

    # Accountant: read-only BUILDING_SILO KPIs, no pending_review approval tasks
    vm_acc = presenter.present(
        sc["actors"]["acc"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert all(k.is_read_only is True for k in vm_acc.kpis)
    assert "pending_review_payments" not in {k.id for k in vm_acc.kpis}
    assert all(a.action_type != "pending_review_payment" for a in vm_acc.pending_actions)
    assert vm_acc.oil_summary is not None and vm_acc.oil_summary.is_read_only is True

    # Break-Glass Emergency Delegate (inheriting owner1 on apt1): sees apt1 and logs audit!
    vm_heir = presenter.present(
        sc["actors"]["heir"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_heir.active_role == "emergency_delegate"
    assert vm_heir.effective_role == "unit_owner"
    assert vm_heir.apartment_count == 1
    assert {k.id: k.value for k in vm_heir.kpis}["rent_expected"] == Decimal("600.00")
    audit_logs = sc["iam_repo"].list_audit_logs(default_org.id, action="break_glass_access")
    assert len(audit_logs) >= 1


def test_has_oil_tank_false_hides_oil_summary_even_with_oil_records(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    iam_repo, b_repo, _, presenter, _ = _setup_repos(db_session)

    bld = b_repo.create_building(
        BuildingRecord(
            organization_id=default_org.id,
            name="Χωρίς Δεξαμενή",
            country_code="GR",
            module_overrides={"has_oil_tank": False},
        )
    )
    assert bld.id is not None
    b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1"))
    # Even if historical oil records exist, Zero Dead UI MUST return oil_summary=None
    b_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=default_org.id, building_id=bld.id,
            measured_at=datetime(2026, 6, 1, tzinfo=timezone.utc), liters=Decimal("100.00"),
        )
    )
    admin = iam_repo.create_user(IamUserRecord(email="no_oil_admin@example.com"))
    assert admin.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id, user_id=admin.id,
            scope_type="building", scope_id=bld.id, role="building_admin",
        )
    )

    vm = presenter.present(
        ActorContext(user_uuid=admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="building_admin"),
        building_uuid=bld.public_uuid,
        year=2026,
        month=6,
        as_of=AS_OF,
    )
    assert vm.has_oil_tank is False
    assert vm.oil_summary is None


def test_cross_org_unknown_and_unauthorized_raise_silo_denied_and_models_frozen(
    db_session: Session, default_org, second_org
) -> None:
    assert default_org.id is not None and second_org.id is not None
    sc = _build_full_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: DashboardPresenter = sc["presenter"]
    b_repo: SQLAlchemyBuildingRepository = sc["building_repo"]

    b_org2 = b_repo.create_building(BuildingRecord(organization_id=second_org.id, name="Org2 Bldg"))
    outsider = sc["iam_repo"].create_user(IamUserRecord(email="outsider@example.com"))
    assert outsider.id is not None
    sc["iam_repo"].grant_user_role(
        IamUserRoleRecord(
            organization_id=default_org.id, user_id=outsider.id,
            scope_type="building", scope_id=999999, role="building_admin",
        )
    )

    with pytest.raises(SiloAccessDeniedError):
        presenter.present(sc["actors"]["admin"], building_uuid=b_org2.public_uuid)
    with pytest.raises(SiloAccessDeniedError):
        presenter.present(sc["actors"]["admin"], building_uuid=str(uuid.uuid4()))
    with pytest.raises(SiloAccessDeniedError):
        presenter.present(sc["actors"]["admin"], building_uuid="bad-uuid")
    with pytest.raises(SiloAccessDeniedError):
        presenter.present(
            ActorContext(
                user_uuid=outsider.public_uuid,
                organization_uuid=default_org.public_uuid,
                active_role="building_admin",
            ),
            building_uuid=sc["building"].public_uuid,
        )
    with pytest.raises(EngineValidationError):
        presenter.present(
            sc["actors"]["admin"], building_uuid=sc["building"].public_uuid, year=2026, month=13
        )

    vm = presenter.present(
        sc["actors"]["admin"], building_uuid=sc["building"].public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert isinstance(vm, DashboardViewModel)
    with pytest.raises(ValidationError):
        vm.pending_actions_count = 999  # type: ignore[misc]
    with pytest.raises(ValidationError):
        DashboardKpiCard(
            id="x", label_key="k", silo="BUILDING_SILO", value=Decimal("1.00"), unknown="nope"  # type: ignore[call-arg]
        )


def test_dashboard_separates_providers_credits_advances_and_blocks_admin_without_ownership(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_full_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: DashboardPresenter = sc["presenter"]
    bld: BuildingRecord = sc["building"]
    apt1, apt2, _ = sc["apts"]
    lease1, _ = sc["leases"]
    lp1, *_ = sc["payers"]
    l_repo: SQLAlchemyLedgerRepository = sc["ledger_repo"]
    f_repo = SQLAlchemyFinanceRepository(db_session)

    # Bill with partial provider payment (70 paid + 30 paid + 30 reversed -> 130 unpaid on 200 bill)
    provider_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, title="Gas Provider Bill",
            billing_year=2026, billing_month=6, amount_base=Decimal("200.00"),
            collection_mode="common_charges", status="issued", silo="building", issued_at=AS_OF,
        )
    )
    l_repo.record_provider_payment(ProviderPaymentRecord(
        organization_id=default_org.id, building_id=bld.id, expense_bill_id=provider_bill.id,
        payment_date=date(2026, 6, 10), amount=Decimal("70.00"),
    ))
    pp_dup = l_repo.record_provider_payment(ProviderPaymentRecord(
        organization_id=default_org.id, building_id=bld.id, expense_bill_id=provider_bill.id,
        payment_date=date(2026, 6, 11), amount=Decimal("30.00"),
    ))
    l_repo.record_provider_payment(ProviderPaymentRecord(
        organization_id=default_org.id, building_id=bld.id, expense_bill_id=provider_bill.id,
        payment_date=date(2026, 6, 12), amount=Decimal("30.00"), reverses_id=pp_dup.id,
    ))
    # Draft standalone bill MUST be excluded from unpaid_specific_bills
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt2.id,
            title="Draft Hidden Bill", billing_year=2026, billing_month=6,
            amount_base=Decimal("500.00"), collection_mode="standalone", status="draft", silo="building",
        )
    )
    # Combined pending_review payment MUST be hidden from building_admin without ownership AND single-silo owner
    pmt_combined = l_repo.create_payment(PaymentRecord(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
        lease_id=lease1.id, lease_payer_id=lp1.id, payment_date=date(2026, 6, 14),
        payment_domain="combined", amount_base=Decimal("451.04"), verification_status="pending_review",
    ))

    # Free credit (18) vs restricted credit (10) vs unverified-payment credit (99) vs earmarked advance (200)
    rel_bld_p1 = FinancialRelationshipKey(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
        payer_responsibility="tenant", payer_role="primary_tenant", silo="building",
        beneficiary_type="building", beneficiary_id=bld.id, currency="EUR",
        lease_id=lease1.id, lease_payer_id=lp1.id,
    )
    f_repo.create_credit_source(CreditSourceRecord(
        organization_id=default_org.id, relationship=rel_bld_p1, source_type="overpayment",
        original_amount=Decimal("18.00"), effective_date=date(2026, 6, 1), currency="EUR",
    ))
    f_repo.create_credit_source(CreditSourceRecord(
        organization_id=default_org.id, relationship=rel_bld_p1, source_type="opening_balance",
        original_amount=Decimal("10.00"), effective_date=date(2026, 6, 1), currency="EUR", is_restricted=True,
    ))
    unver_pmt = l_repo.create_payment(PaymentRecord(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt1.id,
        lease_id=lease1.id, lease_payer_id=lp1.id, payment_date=date(2026, 6, 2),
        amount_base=Decimal("99.00"), verification_status="verified",
    ))
    f_repo.create_credit_source(CreditSourceRecord(
        organization_id=default_org.id, relationship=rel_bld_p1, source_type="overpayment",
        original_amount=Decimal("99.00"), effective_date=date(2026, 6, 2), currency="EUR",
        payment_id=unver_pmt.id,
    ))
    l_repo.update_payment_verification(unver_pmt.public_uuid, "pending_review", organization_id=default_org.id)
    adv_issued = f_repo.create_advance_request(AdvanceRequestRecord(
        organization_id=default_org.id, building_id=bld.id, title="Oil Advance",
        purpose_type="oil_purchase", total_requested=Decimal("300.00"), status="issued", issued_at=AS_OF,
    ))
    f_repo.upsert_advance_commitment(AdvanceCommitmentRecord(
        organization_id=default_org.id, advance_request_id=adv_issued.id, relationship=rel_bld_p1,
        requested_amount=Decimal("300.00"), collected_amount=Decimal("200.00"),
    ))
    adv_draft = f_repo.create_advance_request(AdvanceRequestRecord(
        organization_id=default_org.id, building_id=bld.id, title="Draft Advance",
        purpose_type="repair", total_requested=Decimal("500.00"), status="draft",
    ))
    f_repo.upsert_advance_commitment(AdvanceCommitmentRecord(
        organization_id=default_org.id, advance_request_id=adv_draft.id, relationship=rel_bld_p1,
        requested_amount=Decimal("500.00"), collected_amount=Decimal("500.00"),
    ))

    # building_admin without ownership
    vm_admin = presenter.present(
        sc["actors"]["admin"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    k_admin = {k.id: k for k in vm_admin.kpis}
    # Provider payable: 120 + 80 + 300(rem_active) + 90(paid)? Wait: existing bills: 120+80+100(sb_tenant_apt2)+130(provider_bill)=430!
    assert k_admin["unpaid_provider_bills"].value == Decimal("430.00")
    # Uncollected receivables stay strictly separate (May 40+50 + Jun 70+30 = 190 CC; sb_tenant_apt2 = 100, draft 500 excluded!)
    assert k_admin["unpaid_common_charges"].value == Decimal("190.00")
    assert k_admin["unpaid_specific_bills"].value == Decimal("100.00")
    assert k_admin["free_credit_available"].value == Decimal("18.00")
    assert k_admin["earmarked_advances"].value == Decimal("200.00")
    assert k_admin["earmarked_advances"].count == 1
    assert pmt_combined.public_uuid not in {a.entity_uuid for a in vm_admin.pending_actions}
    assert sc["bills"]["sb_owner_apt1"].public_uuid not in {a.entity_uuid for a in vm_admin.pending_actions}

    # Single-silo owner also MUST NOT see combined payment
    vm_owner = presenter.present(
        sc["actors"]["owner1"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert pmt_combined.public_uuid not in {a.entity_uuid for a in vm_owner.pending_actions}

    # Tenant sees ONLY their own free credit & earmarked advance (never provider payables!)
    vm_t1 = presenter.present(
        sc["actors"]["t1"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    k_t1 = {k.id: k for k in vm_t1.kpis}
    assert "unpaid_provider_bills" not in k_t1
    assert k_t1["my_free_credit_available"].value == Decimal("18.00")
    assert k_t1["my_earmarked_advances"].value == Decimal("200.00")
