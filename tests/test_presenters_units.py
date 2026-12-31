"""Unit, 3-Silo isolation, Adaptive Density, Unit Card & AST purity tests for `UnitsPresenter`."""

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
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    OilTankBalanceRecord,
    OilTankSettlementPayerRecord,
    OilTankSettlementRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamEmergencyDelegationRecord, IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.domain.rent import RentChargePayerRecord, RentChargeRecord, RentSettlementRecord
from app.engines import EngineValidationError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.local_provider import LocalBuiltInAuthProvider
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import (
    SpecificBillDueItem,
    StatementExpenseBreakdownLine,
    UnitCardViewModel,
    UnitsListViewModel,
    UnitsPresenter,
    UnitSummaryItem,
    UnpaidPeriodAssessmentItem,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository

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
def test_units_presenter_modules_have_no_forbidden_imports(py_file: Path) -> None:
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
    presenter = UnitsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
        rent_repo=SQLAlchemyRentRepository(db_session),
    )
    auth = LocalBuiltInAuthProvider.for_testing(iam_repo)
    return iam_repo, building_repo, ledger_repo, presenter, auth


def _issue_rent(repo, lease, start, end, amount, *, due_date=None):
    return repo.create_rent_charge(RentChargeRecord(
        organization_id=lease.organization_id, lease_id=lease.id, period_start=start, period_end=end,
        contractual_amount=lease.monthly_rent, amount_due=Decimal(amount), due_date=due_date,
    ))


def _rent_share(repo, charge, payer, amount, *, grace_days=0, due_date=None):
    return repo.create_charge_payer(RentChargePayerRecord(
        organization_id=charge.organization_id, rent_charge_id=charge.id, payer_id=payer.id,
        amount_responsible=Decimal(amount), grace_days=grace_days, due_date=due_date,
    ))


def _allocate_rent(ledger, *, building, lease, payer, shares, status):
    payment = ledger.create_payment(PaymentRecord(
        organization_id=lease.organization_id, building_id=building.id, apartment_id=lease.apartment_id,
        lease_id=lease.id, lease_payer_id=payer.id, payer_type="tenant", payment_date=AS_OF.date(),
        amount_base=sum((amount for _, amount in shares), Decimal("0.00")),
        verification_status=status, payment_domain="rent",
    ))
    for share, amount in shares:
        ledger.create_payment_allocation(PaymentAllocationRecord(
            organization_id=lease.organization_id, payment_id=payment.id, target_type="rent",
            payment_domain="rent", rent_charge_payer_id=share.id, allocated_amount=amount,
        ))


def _build_units_scenario(db_session: Session, org_id: int, org_uuid: str):
    iam_repo, b_repo, l_repo, presenter, auth = _setup_repos(db_session)

    building = b_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Ευδόξου 26",
            city="Athens",
            address="Eudoxou 26",
            country_code="GR",
            base_currency="EUR",
            beneficiary_name="Κοινόχρηστα Ευδόξου",
            module_overrides={"has_oil_tank": True},
        )
    )
    assert building.id is not None

    apt1 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Α1",
            floor="1",
            sqm=Decimal("75.00"),
            property_identifiers={"kaek": "05001001"},
        )
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Β1",
            floor="2",
            sqm=Decimal("85.00"),
            property_identifiers={"kaek": "05001002"},
        )
    )
    apt3 = b_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=building.id,
            name="Γ1",
            floor="3",
            sqm=Decimal("60.00"),
            property_identifiers={"kaek": "05001003"},
        )
    )
    assert apt1.id is not None and apt2.id is not None and apt3.id is not None

    # Users
    admin_u = iam_repo.create_user(IamUserRecord(email="u_admin@example.com"))
    owner1_u = iam_repo.create_user(IamUserRecord(email="u_owner1@example.com"))
    co_a_u = iam_repo.create_user(IamUserRecord(email="u_co_a@example.com"))
    co_b_u = iam_repo.create_user(IamUserRecord(email="u_co_b@example.com"))
    pm_u = iam_repo.create_user(IamUserRecord(email="u_pm@example.com"))
    t1_u = iam_repo.create_user(IamUserRecord(email="u_t1@example.com"))
    t2a_u = iam_repo.create_user(IamUserRecord(email="u_t2a@example.com"))
    t2b_u = iam_repo.create_user(IamUserRecord(email="u_t2b@example.com"))
    staff_u = iam_repo.create_user(IamUserRecord(email="u_staff@example.com"))
    agent_u = iam_repo.create_user(IamUserRecord(email="u_agent@example.com"))
    acc_u = iam_repo.create_user(IamUserRecord(email="u_acc@example.com"))
    heir_u = iam_repo.create_user(IamUserRecord(email="u_heir@example.com"))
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

    # Roles (note: acc_u gets building-wide BUILDING_SILO + delegated OWNERSHIP_SILO on apt1 ONLY)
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
        (acc_u.id, "unit", apt1.id, "accountant", owner1_u.id),
    ):
        assert uid is not None
        iam_repo.grant_user_role(
            IamUserRoleRecord(
                organization_id=org_id, user_id=uid, scope_type=stype,
                scope_id=sid, role=role, granted_by_user_id=grantor,
            )
        )

    assert heir_u.id is not None and owner1_u.id is not None
    iam_repo.create_emergency_delegation(
        IamEmergencyDelegationRecord(
            organization_id=org_id, grantor_user_id=owner1_u.id, delegate_email=heir_u.email,
            delegate_user_id=heir_u.id, scope_type="unit", scope_id=apt1.id,
            status="active", activated_at=datetime(2026, 6, 1, tzinfo=timezone.utc),
        )
    )

    # Monthly sheet bills for May (heating + general) and June (general + cleaning + heating)
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, title="Πετρέλαιο Μαΐου",
            origin_type="oil_purchase", billing_year=2026, billing_month=5, amount_base=Decimal("100.00"),
            bill_date=date(2026, 5, 4), provider_name="EKO", provider_paid_date=date(2026, 5, 5),
            receipt_document_path="/docs/may_oil.pdf", collection_mode="common_charges", status="issued",
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, title="Καθαρισμός Μαΐου",
            billing_year=2026, billing_month=5, amount_base=Decimal("100.00"),
            bill_date=date(2026, 5, 8), provider_name="CleanCo", collection_mode="common_charges", status="issued",
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, title="Θέρμανση Ιουνίου",
            origin_type="oil_purchase", billing_year=2026, billing_month=6, amount_base=Decimal("50.00"),
            bill_date=date(2026, 6, 3), collection_mode="common_charges", status="issued",
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, title="ΔΕΗ Κοινοχρήστων",
            billing_year=2026, billing_month=6, amount_base=Decimal("120.00"),
            bill_date=date(2026, 6, 5), provider_paid_date=date(2026, 6, 6),
            receipt_document_path="/docs/jun_dei.pdf", collection_mode="common_charges", status="issued",
        )
    )

    # Statements & Assessments
    stmt_may = l_repo.get_or_create_statement(
        building.id, 2026, 5, organization_id=org_id, due_date=date(2026, 5, 20)
    )
    stmt_jun = l_repo.get_or_create_statement(
        building.id, 2026, 6, organization_id=org_id, due_date=date(2026, 6, 25)
    )
    stmt_void = l_repo.get_or_create_statement(building.id, 2026, 4, organization_id=org_id)
    l_repo.update_statement_status(stmt_void.public_uuid, "void", organization_id=org_id)
    assert stmt_may.id is not None and stmt_jun.id is not None and stmt_void.id is not None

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
    a2b_may = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id, statement_id=stmt_may.id, apartment_id=apt2.id,
            lease_id=lease2.id, lease_payer_id=lp2b.id, payer_responsibility="tenant",
            amount_due=Decimal("50.00"), amount_paid=Decimal("50.00"),
            status="paid", due_date=date(2026, 5, 20),
        )
    )
    # Void assessment (must be ignored!)
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id, statement_id=stmt_void.id, apartment_id=apt1.id,
            lease_id=lease1.id, lease_payer_id=lp1.id, payer_responsibility="tenant",
            amount_due=Decimal("999.00"), status="unpaid", due_date=date(2026, 4, 20),
        )
    )
    # June assessments
    a1_jun = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id, statement_id=stmt_jun.id, apartment_id=apt1.id,
            lease_id=lease1.id, lease_payer_id=lp1.id, payer_responsibility="tenant",
            amount_due=Decimal("70.00"), status="unpaid", due_date=date(2026, 6, 25),
        )
    )
    a3_jun = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id, statement_id=stmt_jun.id, apartment_id=apt3.id,
            unit_owner_id=own1_a3.id, payer_responsibility="owner",
            amount_due=Decimal("30.00"), status="unpaid", due_date=date(2026, 6, 25),
        )
    )

    # Specific bills
    sb_owner_apt1 = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt1.id,
            title="Επισκευή Μπάνιου Α1", payer_responsibility="owner",
            collection_mode="standalone", status="issued",
            billing_year=2026, billing_month=6, bill_date=date(2026, 6, 2),
            due_date=date(2026, 6, 10), amount_base=Decimal("200.00"),
            provider_name="Υδραυλικός ΑΕ", provider_paid_date=date(2026, 6, 4),
            receipt_document_path="/docs/bath_fix.pdf",
        )
    )
    sb_tenant_apt2 = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt2.id,
            title="Καθαρισμός Κουφωμάτων Β1", payer_responsibility="tenant",
            collection_mode="standalone", status="issued",
            billing_year=2026, billing_month=6, bill_date=date(2026, 6, 5),
            due_date=date(2026, 6, 20), amount_base=Decimal("100.00"),
        )
    )
    assert sb_owner_apt1.id is not None and sb_tenant_apt2.id is not None

    # Payments:
    # Verified cash payment (2026-06-06) for sb_owner_apt1 (80 EUR) -> method 'cash'
    pmt_sb_verified = l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt1.id,
            unit_owner_id=own1_a1.id, payer_type="owner", payment_date=date(2026, 6, 6),
            payment_method="cash", amount_base=Decimal("80.00"), verification_status="verified",
        )
    )
    assert pmt_sb_verified.id is not None
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id, payment_id=pmt_sb_verified.id, target_type="specific_bill",
            expense_bill_id=sb_owner_apt1.id, unit_owner_id=own1_a1.id, allocated_amount=Decimal("80.00"),
        )
    )
    # Pending review on sb_owner_apt1 (120 EUR)
    pmt_sb_pending = l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt1.id,
            unit_owner_id=own1_a1.id, payer_type="owner", payment_date=date(2026, 6, 11),
            amount_base=Decimal("120.00"), verification_status="pending_review",
        )
    )
    assert pmt_sb_pending.id is not None
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id, payment_id=pmt_sb_pending.id, target_type="specific_bill",
            expense_bill_id=sb_owner_apt1.id, unit_owner_id=own1_a1.id, allocated_amount=Decimal("120.00"),
        )
    )
    rent = SQLAlchemyRentRepository(db_session)
    june, july = date(2026, 6, 1), date(2026, 7, 1)
    charge1 = _issue_rent(rent, lease1, june, july, "600", due_date=date(2026, 6, 15))
    share1 = _rent_share(rent, charge1, lp1, "600")
    for status in ("pending_review", "rejected"):
        _allocate_rent(
            l_repo, building=building, lease=lease1, payer=lp1,
            shares=[(share1, Decimal("600.00"))], status=status,
        )
    # Pending review CC (50) on a2a_may
    pmt_cc_pending = l_repo.create_payment(
        PaymentRecord(
            organization_id=org_id, building_id=building.id, apartment_id=apt2.id,
            lease_id=lease2.id, lease_payer_id=lp2a.id, payer_type="co_tenant",
            payment_date=date(2026, 6, 13), amount_base=Decimal("50.00"),
            verification_status="pending_review",
        )
    )
    assert pmt_cc_pending.id is not None
    l_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id, payment_id=pmt_cc_pending.id, target_type="common_charge_assessment",
            common_charge_assessment_id=a2a_may.id, lease_payer_id=lp2a.id, allocated_amount=Decimal("50.00"),
        )
    )
    charge2 = _issue_rent(rent, lease2, june, july, "800")
    share2a = _rent_share(rent, charge2, lp2a, "400")
    _rent_share(rent, charge2, lp2b, "400")
    _allocate_rent(
        l_repo, building=building, lease=lease2, payer=lp2a,
        shares=[(share2a, Decimal("400.00"))], status="verified",
    )

    ml_read = auth.resolve_magic_link(
        auth.issue_magic_link(
            organization_uuid=org_uuid, scope_type="lease", scope_id=lease1.id,
            user_uuid=t1_u.public_uuid, permissions={"role": "tenant", "mode": "read"},
        ).raw_token
    )
    ml_write = auth.resolve_magic_link(
        auth.issue_magic_link(
            organization_uuid=org_uuid, scope_type="lease", scope_id=lease1.id,
            user_uuid=t1_u.public_uuid, permissions={"role": "tenant", "mode": "write"},
        ).raw_token
    )

    return {
        "presenter": presenter,
        "iam_repo": iam_repo,
        "building_repo": b_repo,
        "ledger_repo": l_repo,
        "building": building,
        "apts": (apt1, apt2, apt3),
        "leases": (lease1, lease2),
        "users": {"admin": admin_u, "owner1": owner1_u},
        "assessments": {"a1_may": a1_may, "a2a_may": a2a_may, "a2b_may": a2b_may, "a1_jun": a1_jun, "a3_jun": a3_jun},
        "bills": {"sb_owner_apt1": sb_owner_apt1, "sb_tenant_apt2": sb_tenant_apt2},
        "actors": {
            "admin": ActorContext(user_uuid=admin_u.public_uuid, organization_uuid=org_uuid, active_role="building_admin"),
            "owner1": ActorContext(user_uuid=owner1_u.public_uuid, organization_uuid=org_uuid, active_role="unit_owner"),
            "co_a": ActorContext(user_uuid=co_a_u.public_uuid, organization_uuid=org_uuid, active_role="co_owner"),
            "co_b": ActorContext(user_uuid=co_b_u.public_uuid, organization_uuid=org_uuid, active_role="co_owner"),
            "pm": ActorContext(user_uuid=pm_u.public_uuid, organization_uuid=org_uuid, active_role="property_manager"),
            "t1": ActorContext(user_uuid=t1_u.public_uuid, organization_uuid=org_uuid, active_role="tenant"),
            "t2a": ActorContext(user_uuid=t2a_u.public_uuid, organization_uuid=org_uuid, active_role="tenant"),
            "ml_read": ml_read,
            "ml_write": ml_write,
            "staff": ActorContext(user_uuid=staff_u.public_uuid, organization_uuid=org_uuid, active_role="field_staff"),
            "agent": ActorContext(user_uuid=agent_u.public_uuid, organization_uuid=org_uuid, active_role="agent"),
            "acc": ActorContext(user_uuid=acc_u.public_uuid, organization_uuid=org_uuid, active_role="accountant"),
            "heir": ActorContext(user_uuid=heir_u.public_uuid, organization_uuid=org_uuid, active_role="emergency_delegate"),
        },
    }


def test_units_list_adaptive_density_sorting_overdue_filter_and_quick_action(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_units_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: UnitsPresenter = sc["presenter"]
    bld: BuildingRecord = sc["building"]
    apt1, apt2, apt3 = sc["apts"]

    # 1. Default 3 apartments -> bento_cards + overdue_first sorting + smart_prefill_amount
    vm = presenter.present_units_list(
        sc["actors"]["admin"], building_uuid=bld.public_uuid, year=2026, month=6, sort="overdue_first", as_of=AS_OF
    )
    assert isinstance(vm, UnitsListViewModel)
    assert vm.density == "bento_cards"
    assert vm.apartment_count == 3
    assert vm.displayed_count == 3
    assert vm.overdue_units_count == 2
    assert vm.total_rent_due is None  # BUILDING_SILO never exposes rent!
    assert vm.total_common_charges_due == Decimal("190.00")
    assert vm.total_specific_bills_due == Decimal("100.00")
    assert vm.total_balance_due == Decimal("290.00")

    # apt2 overdue 50 (total 150) comes before apt1 overdue 40 (total 110), then apt3 (0 overdue, 30 due)
    assert [it.apartment_uuid for it in vm.items] == [apt2.public_uuid, apt1.public_uuid, apt3.public_uuid]
    by_uuid = {it.apartment_uuid: it for it in vm.items}

    # Building admin never gets lease_uuid or rent_balance_due; smart_prefill_amount is exact unpaid balance
    assert by_uuid[apt1.public_uuid].lease_uuid is None
    assert by_uuid[apt1.public_uuid].rent_balance_due is None
    assert by_uuid[apt1.public_uuid].common_charges_balance_due == Decimal("110.00")
    assert by_uuid[apt1.public_uuid].specific_bills_balance_due == Decimal("0.00")  # owner private bill hidden!
    assert by_uuid[apt1.public_uuid].pending_review_amount == Decimal("0.00")  # rent/owner pending hidden!
    assert by_uuid[apt1.public_uuid].quick_action is not None
    assert by_uuid[apt1.public_uuid].quick_action.smart_prefill_amount == Decimal("110.00")
    assert by_uuid[apt1.public_uuid].quick_action.smart_prefill_target_type == "common_charge_assessment"

    assert by_uuid[apt2.public_uuid].common_charges_balance_due == Decimal("50.00")
    assert by_uuid[apt2.public_uuid].specific_bills_balance_due == Decimal("100.00")
    assert by_uuid[apt2.public_uuid].pending_review_amount == Decimal("50.00")
    assert by_uuid[apt2.public_uuid].quick_action is not None
    assert by_uuid[apt2.public_uuid].quick_action.smart_prefill_amount == Decimal("150.00")
    assert by_uuid[apt2.public_uuid].quick_action.smart_prefill_target_type == "mixed"

    assert by_uuid[apt3.public_uuid].occupancy_status == "Κ"
    assert by_uuid[apt3.public_uuid].display_payer_name == "Owner 1"
    assert by_uuid[apt3.public_uuid].quick_action is not None
    assert by_uuid[apt3.public_uuid].quick_action.smart_prefill_amount == Decimal("30.00")
    assert by_uuid[apt3.public_uuid].quick_action.smart_prefill_target_uuid == sc["assessments"]["a3_jun"].public_uuid

    # 2. overdue_only filter keeps apartment_count=3 (density stable!) & displayed_count=2
    vm_od = presenter.present_units_list(
        sc["actors"]["admin"], building_uuid=bld.public_uuid, year=2026, month=6,
        sort="overdue_first", overdue_only=True, as_of=AS_OF,
    )
    assert vm_od.apartment_count == 3
    assert vm_od.displayed_count == 2
    assert [it.apartment_uuid for it in vm_od.items] == [apt2.public_uuid, apt1.public_uuid]

    # 3. name & balance_desc sorts
    vm_name = presenter.present_units_list(
        sc["actors"]["admin"], building_uuid=bld.public_uuid, year=2026, month=6, sort="name", as_of=AS_OF
    )
    assert [it.apartment_name for it in vm_name.items] == ["Α1", "Β1", "Γ1"]
    vm_bal = presenter.present_units_list(
        sc["actors"]["admin"], building_uuid=bld.public_uuid, year=2026, month=6, sort="balance_desc", as_of=AS_OF
    )
    assert [it.apartment_name for it in vm_bal.items] == ["Β1", "Α1", "Γ1"]

    # 4. 5+ apartments -> compact_grid; user preference override per building flips back to bento_cards
    b_repo: SQLAlchemyBuildingRepository = sc["building_repo"]
    b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Δ1"))
    b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Ε1"))
    vm_compact = presenter.present_units_list(
        sc["actors"]["admin"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_compact.apartment_count == 5
    assert vm_compact.density == "compact_grid"
    assert next(item for item in vm_compact.items if item.apartment_uuid == apt1.public_uuid).has_linked_owner
    assert not next(item for item in vm_compact.items if item.apartment_name == "Δ1").has_linked_owner

    admin_u = sc["users"]["admin"]
    sc["iam_repo"].update_user(
        IamUserRecord(
            id=admin_u.id,
            public_uuid=admin_u.public_uuid,
            email=admin_u.email,
            ui_preferences_json={"density": {"units": {bld.public_uuid: "bento_cards"}}},
        )
    )
    vm_override = presenter.present_units_list(
        sc["actors"]["admin"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert vm_override.density == "bento_cards"


def test_unit_card_strict_two_section_separation_and_read_only_breakdown(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_units_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: UnitsPresenter = sc["presenter"]
    apt1, apt2, _ = sc["apts"]

    # Owner1 viewing apt1 card
    card = presenter.present_unit_card(
        sc["actors"]["owner1"], apartment_uuid=apt1.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert isinstance(card, UnitCardViewModel)
    assert card.occupancy_status == "Κ"
    assert card.property_identifiers == {"kaek": "05001001"}
    assert not card.can_view_oil_settlements
    assert not hasattr(card, "general_mills")
    assert not hasattr(card, "heating_mills")
    assert not hasattr(card, "elevator_mills")
    assert len(card.owners) == 1 and card.owners[0].is_operational is True
    assert card.owners[0].can_manage_payment_profile is True

    # Section 1: unpaid_period_assessments (May 40 FIFO before June 70, void 999 excluded)
    assert [(a.year, a.month, a.status, a.balance_due) for a in card.unpaid_period_assessments] == [
        (2026, 5, "partially_paid", Decimal("40.00")),
        (2026, 6, "unpaid", Decimal("70.00")),
    ]
    may_assess, jun_assess = card.unpaid_period_assessments
    assert may_assess.allows_per_bill_settlement is False
    assert may_assess.is_overdue is True and may_assess.days_overdue == 26
    assert may_assess.is_read_only is True and may_assess.can_record_payment is False  # tenant CC is read-only for owner!
    assert not card.can_collect_common_charges
    assert not any(assessment.can_record_payment for assessment in card.unpaid_period_assessments)
    assert jun_assess.is_overdue is False and jun_assess.days_overdue is None

    # Read-only breakdown remains in the allocation-profile domain, not on the unit card.
    assert [ln.title for ln in may_assess.expense_breakdown] == [
        "Καθαρισμός Μαΐου",
        "Πετρέλαιο Μαΐου",
    ]
    assert all(isinstance(ln, StatementExpenseBreakdownLine) and ln.is_read_only is True for ln in may_assess.expense_breakdown)
    assert [ln.title for ln in jun_assess.expense_breakdown] == [
        "ΔΕΗ Κοινοχρήστων",
        "Θέρμανση Ιουνίου",
    ]
    assert jun_assess.expense_breakdown[0].is_provider_paid is True
    assert jun_assess.expense_breakdown[0].provider_paid_date == date(2026, 6, 6)
    assert jun_assess.expense_breakdown[0].has_receipt_document is True

    # Section 2: specific_bills (sb_owner_apt1: 200 total, 80 verified paid, 120 pending_review -> 120 balance due)
    assert len(card.specific_bills) == 1
    sb = card.specific_bills[0]
    assert isinstance(sb, SpecificBillDueItem)
    assert sb.bill_uuid == sc["bills"]["sb_owner_apt1"].public_uuid
    assert sb.status == "partially_paid"
    assert sb.amount_due == Decimal("200.00")
    assert sb.amount_paid == Decimal("80.00")
    assert sb.pending_review_amount == Decimal("120.00")
    assert sb.balance_due == Decimal("120.00")
    assert sb.provider_paid_date == date(2026, 6, 4)
    assert sb.is_provider_paid is True
    assert sb.has_receipt_document is True
    assert sb.can_record_payment is True
    assert len(sb.payer_settlements) == 1
    assert sb.payer_settlements[0].payer_name == "Owner 1"
    assert sb.payer_settlements[0].balance_due == Decimal("120.00")

    # Rent summary: 600 pending_review + 600 rejected -> 0 paid, 600 pending_review, 600 balance_due
    assert card.rent_summary is not None
    assert card.rent_summary.amount_due == Decimal("600.00")
    assert card.rent_summary.amount_paid == Decimal("0.00")
    assert card.rent_summary.pending_review_amount == Decimal("600.00")
    assert card.rent_summary.balance_due == Decimal("600.00")
    assert card.rent_summary.status == "unpaid"
    assert len(card.rent_cycles) == 1
    assert card.rent_cycles[0].charge_uuid == card.quick_rent_targets[0].charge_uuid
    assert card.rent_cycles[0].lease_uuid == card.rent_summary.lease_uuid
    assert card.capabilities.can_view_lease is True
    assert card.capabilities.can_view_ownership is True
    assert [item.category for item in card.category_breakdown] == [
        "rent", "common_charges", "specific_bills",
    ]
    assert card.category_breakdown[2].can_record_payment is True

    # The generic action covers the owner bill and rent has its own charge/payer target.
    assert card.quick_action is not None
    assert card.quick_action.smart_prefill_amount == Decimal("120.00")
    assert card.quick_action.smart_prefill_target_type == "specific_bill"
    target, = card.quick_rent_targets
    assert target.charge_uuid != target.lease_uuid
    assert target.balance_due == Decimal("600.00")
    assert card.quick_action.smart_prefill_method == "cash"  # inferred from verified payment on apt1!

    # Admin viewing apt2 card: sees unpaid a2a_may + settled a2b_may, §2.3.3 general-before-heating order, NO rent/owners
    admin_card = presenter.present_unit_card(
        sc["actors"]["admin"], apartment_uuid=apt2.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert admin_card.owners == ()
    assert admin_card.rent_summary is None
    assert not admin_card.can_view_rent and not admin_card.can_collect_rent
    assert admin_card.can_collect_common_charges
    assert admin_card.can_view_oil_settlements
    assert admin_card.property_identifiers == {}
    assert [a.assessment_uuid for a in admin_card.unpaid_period_assessments] == [sc["assessments"]["a2a_may"].public_uuid]
    assert [a.assessment_uuid for a in admin_card.settled_period_assessments] == [sc["assessments"]["a2b_may"].public_uuid]
    assert admin_card.settled_period_assessments[0].status == "paid"
    # §2.3.3: general comes BEFORE heating even though heating bill was created first!
    assert [ln.display_group for ln in admin_card.unpaid_period_assessments[0].expense_breakdown] == ["general", "heating"]


def test_usufruct_vs_bare_ownership_exclusion_and_read_only_enforcement(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    iam_repo, b_repo, l_repo, presenter, _ = _setup_repos(db_session)

    bld = b_repo.create_building(BuildingRecord(organization_id=default_org.id, name="Usufruct Bldg"))
    assert bld.id is not None
    apt = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1"))
    assert apt.id is not None

    u_usu = iam_repo.create_user(IamUserRecord(email="usufruct@example.com"))
    u_full = iam_repo.create_user(IamUserRecord(email="full_co@example.com"))
    u_bare = iam_repo.create_user(IamUserRecord(email="bare@example.com"))
    assert u_usu.id is not None and u_full.id is not None and u_bare.id is not None

    o_usu = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt.id, owner_name="Usufruct Holder",
            user_id=u_usu.id, ownership_share_pct=Decimal("50.00"), ownership_type="usufruct",
        )
    )
    o_full = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt.id, owner_name="Full Co-Owner",
            user_id=u_full.id, ownership_share_pct=Decimal("50.00"), ownership_type="full_ownership",
        )
    )
    o_bare = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt.id, owner_name="Bare Child",
            user_id=u_bare.id, ownership_share_pct=Decimal("50.00"), ownership_type="bare_ownership",
        )
    )
    assert o_usu.id is not None and o_full.id is not None and o_bare.id is not None

    for uid in (u_usu.id, u_full.id, u_bare.id):
        iam_repo.grant_user_role(
            IamUserRoleRecord(organization_id=default_org.id, user_id=uid, scope_type="unit", scope_id=apt.id, role="co_owner")
        )

    stmt = l_repo.get_or_create_statement(bld.id, 2026, 6, organization_id=default_org.id, due_date=date(2026, 6, 25))
    assert stmt.id is not None
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id, statement_id=stmt.id, apartment_id=apt.id,
            unit_owner_id=o_usu.id, payer_responsibility="owner", amount_due=Decimal("50.00"),
        )
    )
    # Even if an invalid assessment were attached to a bare_ownership record, presenter must exclude it
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id, statement_id=stmt.id, apartment_id=apt.id,
            unit_owner_id=o_bare.id, payer_responsibility="owner", amount_due=Decimal("999.00"),
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id,
            title="Επισκευή Στέγης", payer_responsibility="owner",
            collection_mode="standalone", status="issued",
            billing_year=2026, billing_month=6, bill_date=date(2026, 6, 2), amount_base=Decimal("100.00"),
        )
    )

    usu_actor = ActorContext(user_uuid=u_usu.public_uuid, organization_uuid=default_org.public_uuid, active_role="co_owner")
    bare_actor = ActorContext(user_uuid=u_bare.public_uuid, organization_uuid=default_org.public_uuid, active_role="co_owner")

    card_usu = presenter.present_unit_card(usu_actor, apartment_uuid=apt.public_uuid, year=2026, month=6, as_of=AS_OF)
    assert card_usu.actor_is_bare_owner is False
    assert card_usu.bare_ownership_excluded is True
    assert card_usu.is_read_only is False
    assert card_usu.can_edit_ownership_fields is True
    assert card_usu.can_view_ownership_fields is True
    assert [o.is_operational for o in card_usu.owners] == [True, True, False]
    assert [o.owner_name for o in card_usu.owners if o.can_manage_payment_profile] == ["Usufruct Holder"]
    assert [a.amount_due for a in card_usu.unpaid_period_assessments] == [Decimal("50.00")]
    assert len(card_usu.specific_bills) == 1
    # Specific bill splits 50/50 across usufruct + full_ownership; bare_ownership is completely excluded!
    sb_payers = card_usu.specific_bills[0].payer_settlements
    assert [(p.payer_name, p.ownership_type, p.amount_due) for p in sb_payers] == [
        ("Usufruct Holder", "usufruct", Decimal("50.00")),
        ("Full Co-Owner", "full_ownership", Decimal("50.00")),
    ]
    assert card_usu.quick_action is not None
    assert card_usu.quick_action.smart_prefill_amount == Decimal("100.00")

    card_bare = presenter.present_unit_card(bare_actor, apartment_uuid=apt.public_uuid, year=2026, month=6, as_of=AS_OF)
    assert card_bare.actor_is_bare_owner is True
    assert card_bare.is_read_only is True
    assert card_bare.can_edit_ownership_fields is False
    assert card_bare.can_view_ownership_fields is True
    assert all(not owner.can_manage_payment_profile for owner in card_bare.owners)
    assert all(a.is_read_only is True and a.can_record_payment is False for a in card_bare.unpaid_period_assessments)
    assert all(b.is_read_only is True and b.can_record_payment is False for b in card_bare.specific_bills)
    assert card_bare.quick_action is None


def test_tenant_co_tenant_third_party_and_magic_link_isolation(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_units_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: UnitsPresenter = sc["presenter"]
    apt1, apt2, apt3 = sc["apts"]

    # Co-tenant 2A sees only their 50% share on apt2 (never co-tenant 2B's paid assessment or share)
    card_t2a = presenter.present_unit_card(
        sc["actors"]["t2a"], apartment_uuid=apt2.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert card_t2a.display_payer_name == "Co-Tenant 2A"
    assert card_t2a.owners == ()
    assert [a.assessment_uuid for a in card_t2a.unpaid_period_assessments] == [sc["assessments"]["a2a_may"].public_uuid]
    assert card_t2a.settled_period_assessments == ()  # a2b_may belongs to 2B!
    assert len(card_t2a.specific_bills) == 1
    assert card_t2a.specific_bills[0].total_bill_amount == Decimal("100.00")
    assert card_t2a.specific_bills[0].amount_due == Decimal("50.00")
    assert [ps.payer_name for ps in card_t2a.specific_bills[0].payer_settlements] == ["Co-Tenant 2A"]
    assert card_t2a.rent_summary is not None
    assert card_t2a.rent_summary.amount_due == Decimal("400.00")
    assert card_t2a.rent_summary.amount_paid == Decimal("400.00")
    assert card_t2a.rent_summary.balance_due == Decimal("0.00")
    assert card_t2a.quick_action is not None
    assert card_t2a.quick_action.smart_prefill_amount == Decimal("100.00")  # 50 CC + 50 specific_bill

    # Read-only magic link vs writable magic link
    card_ml_ro = presenter.present_unit_card(
        sc["actors"]["ml_read"], apartment_uuid=apt1.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert card_ml_ro.is_read_only is True
    assert card_ml_ro.quick_action is None
    assert card_ml_ro.specific_bills == ()  # owner private bill hidden from tenant!

    card_ml_rw = presenter.present_unit_card(
        sc["actors"]["ml_write"], apartment_uuid=apt1.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert card_ml_rw.is_read_only is False
    assert card_ml_rw.quick_action is not None
    assert card_ml_rw.quick_action.smart_prefill_amount == Decimal("110.00")
    assert card_ml_rw.quick_rent_targets == ()

    # Tenant cannot view other apartments (Zero Enumeration)
    with pytest.raises(SiloAccessDeniedError):
        presenter.present_unit_card(sc["actors"]["t1"], apartment_uuid=apt2.public_uuid, year=2026, month=6)
    with pytest.raises(SiloAccessDeniedError):
        presenter.present_unit_card(sc["actors"]["t1"], apartment_uuid=apt3.public_uuid, year=2026, month=6)


def test_accountant_hybrid_field_staff_agent_and_break_glass(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    sc = _build_units_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: UnitsPresenter = sc["presenter"]
    bld: BuildingRecord = sc["building"]
    apt1, apt2, apt3 = sc["apts"]

    # 1. Accountant: OWNERSHIP_SILO delegated on apt1 ONLY; apt2 has BUILDING_SILO ONLY!
    acc_list = presenter.present_units_list(
        sc["actors"]["acc"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    acc_by_id = {it.apartment_uuid: it for it in acc_list.items}
    assert acc_by_id[apt1.public_uuid].rent_balance_due == Decimal("600.00")
    assert acc_by_id[apt1.public_uuid].quick_action is None
    assert acc_by_id[apt1.public_uuid].is_read_only is True
    assert acc_by_id[apt2.public_uuid].rent_balance_due is None  # no OWNERSHIP_SILO on apt2!
    assert acc_by_id[apt2.public_uuid].lease_uuid is None

    acc_card_apt2 = presenter.present_unit_card(
        sc["actors"]["acc"], apartment_uuid=apt2.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert acc_card_apt2.visible_silos == ("BUILDING_SILO",)
    assert acc_card_apt2.rent_summary is None
    assert acc_card_apt2.owners == ()

    # 2. Field Staff & Agent: non-financial Zero Dead UI
    staff_list = presenter.present_units_list(
        sc["actors"]["staff"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert staff_list.show_financials is False
    assert staff_list.total_balance_due is None
    assert all(it.total_balance_due is None and it.quick_action is None and it.display_payer_name is None for it in staff_list.items)
    staff_card = presenter.present_unit_card(
        sc["actors"]["staff"], apartment_uuid=apt1.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert staff_card.show_financials is False and staff_card.property_identifiers == {}

    agent_list = presenter.present_units_list(
        sc["actors"]["agent"], building_uuid=bld.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert [it.apartment_uuid for it in agent_list.items] == [apt3.public_uuid]
    agent_card = presenter.present_unit_card(
        sc["actors"]["agent"], apartment_uuid=apt3.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert agent_card.show_financials is False
    assert agent_card.property_identifiers == {"kaek": "05001003"}
    with pytest.raises(SiloAccessDeniedError):
        presenter.present_unit_card(sc["actors"]["agent"], apartment_uuid=apt1.public_uuid)

    # 3. Break-Glass Emergency Delegate on apt1
    heir_card = presenter.present_unit_card(
        sc["actors"]["heir"], apartment_uuid=apt1.public_uuid, year=2026, month=6, as_of=AS_OF
    )
    assert heir_card.effective_role == "unit_owner"
    assert heir_card.rent_balance_due == Decimal("600.00")
    assert len(sc["iam_repo"].list_audit_logs(default_org.id, action="break_glass_access")) >= 1
    with pytest.raises(SiloAccessDeniedError):
        presenter.present_unit_card(sc["actors"]["heir"], apartment_uuid=apt2.public_uuid)


def test_units_bulk_rent_balances_cover_successive_leases_and_grace(
    db_session: Session, default_org, monkeypatch: pytest.MonkeyPatch,
) -> None:
    sc = _build_units_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter = sc["presenter"]
    building = sc["building"]
    apt1, _, apt3 = sc["apts"]
    current, _ = sc["leases"]
    building_repo = sc["building_repo"]
    ledger = sc["ledger_repo"]
    rent = SQLAlchemyRentRepository(db_session)
    may, june, july, august = (date(2026, month, 1) for month in range(5, 9))
    building_repo.update_lease(
        replace(current, start_date=june, monthly_rent=Decimal("950")), organization_id=default_org.id,
    )
    former = building_repo.create_lease(LeaseRecord(
        organization_id=default_org.id, apartment_id=apt1.id, tenant_name="Former tenant",
        start_date=may, end_date=date(2026, 5, 31), is_active=False, monthly_rent=Decimal("500"),
    ))
    former_payer = building_repo.create_lease_payer(LeasePayerRecord(
        organization_id=default_org.id, lease_id=former.id, payer_name="Former payer",
        is_active=False, valid_to=june,
    ))
    old_charge = _issue_rent(rent, former, may, june, "500", due_date=may)
    old_share = _rent_share(rent, old_charge, former_payer, "500", grace_days=5, due_date=date(2026, 5, 4))
    _allocate_rent(
        ledger, building=building, lease=former, payer=former_payer,
        shares=[(old_share, Decimal("200"))], status="verified",
    )
    rent.create_settlement(RentSettlementRecord(
        organization_id=default_org.id, rent_charge_payer_id=old_share.id, amount=Decimal("50"),
        settlement_type="historical", reason="Prior settlement", effective_at=AS_OF,
    ))
    rent.create_settlement(RentSettlementRecord(
        organization_id=default_org.id, rent_charge_payer_id=old_share.id, amount=Decimal("-10"),
        settlement_type="correction", reason="Correct prior settlement", effective_at=AS_OF,
    ))

    lease3 = building_repo.create_lease(LeaseRecord(
        organization_id=default_org.id, apartment_id=apt3.id, tenant_name="New tenant",
        start_date=june, monthly_rent=Decimal("999"),
    ))
    payer3 = building_repo.create_lease_payer(LeasePayerRecord(
        organization_id=default_org.id, lease_id=lease3.id, payer_name="New payer",
    ))
    charge3 = _issue_rent(rent, lease3, june, july, "70", due_date=date(2026, 6, 10))
    _rent_share(rent, charge3, payer3, "70", grace_days=5)
    _rent_share(rent, _issue_rent(rent, lease3, july, august, "999"), payer3, "999")

    calls = []
    for method in (
        "list_rent_charges", "list_charge_payers_by_charge_ids", "list_payments_by_charge_ids",
        "list_settlements_by_charge_ids",
    ):
        original = getattr(SQLAlchemyRentRepository, method)

        def track(repo, *args, _method=method, _original=original, **kwargs):
            calls.append((_method, kwargs.get("lease_ids", args[0])))
            assert repo.session is db_session
            return _original(repo, *args, **kwargs)

        monkeypatch.setattr(SQLAlchemyRentRepository, method, track)

    owner = sc["actors"]["owner1"]
    listing = presenter.present_units_list(
        owner, building_uuid=building.public_uuid, year=2026, month=6, as_of=AS_OF,
    )
    assert [name for name, _ in calls] == [
        "list_rent_charges", "list_payments_by_charge_ids", "list_settlements_by_charge_ids",
        "list_charge_payers_by_charge_ids",
    ]
    assert set(calls[0][1]) == {former.id, current.id, lease3.id}
    assert listing.total_rent_due == Decimal("930")
    assert listing.can_collect_rent and not listing.can_collect_common_charges
    units = {unit.apartment_uuid: unit for unit in listing.items}
    assert units[apt1.public_uuid].rent_balance_due == Decimal("860")
    assert next(part for part in units[apt1.public_uuid].category_breakdown if part.category == "rent").can_record_payment
    assert units[apt1.public_uuid].max_days_overdue == (AS_OF.date() - date(2026, 5, 9)).days
    assert units[apt3.public_uuid].rent_balance_due == Decimal("70")
    assert units[apt3.public_uuid].has_overdue is False

    card = presenter.present_unit_card(owner, apartment_uuid=apt1.public_uuid, year=2026, month=6, as_of=AS_OF)
    assert card.rent_summary.monthly_rent == Decimal("600")
    assert card.rent_summary.amount_due == Decimal("600")
    assert card.rent_summary.amount_paid == Decimal("0")
    assert card.rent_summary.balance_due == Decimal("600")
    assert card.rent_balance_due == Decimal("860")
    assert card.rent_summary.pending_review_amount == Decimal("600")
    earlier = next(cycle for cycle in card.rent_cycles if cycle.lease_uuid == former.public_uuid)
    assert (earlier.payer_name, earlier.balance_due, earlier.can_record_payment) == ("Former payer", Decimal("260"), True)
    target, = card.quick_rent_targets
    assert target.lease_uuid == current.public_uuid
    assert target.balance_due == Decimal("600")

    after_grace = presenter.present_unit_card(
        owner, apartment_uuid=apt3.public_uuid, year=2026, month=6, as_of=AS_OF.replace(day=16),
    )
    assert after_grace.overdue_amount == Decimal("70")
    assert after_grace.has_overdue is True
    assert after_grace.quick_action is None
    assert after_grace.quick_rent_targets[0].charge_uuid == charge3.public_uuid


def test_cross_org_bad_uuids_validation_and_frozen_models(
    db_session: Session, default_org, second_org
) -> None:
    assert default_org.id is not None and second_org.id is not None
    sc = _build_units_scenario(db_session, default_org.id, default_org.public_uuid)
    presenter: UnitsPresenter = sc["presenter"]
    b_repo: SQLAlchemyBuildingRepository = sc["building_repo"]

    b_org2 = b_repo.create_building(BuildingRecord(organization_id=second_org.id, name="Org2 Bldg"))
    assert b_org2.id is not None
    a_org2 = b_repo.create_apartment(ApartmentRecord(organization_id=second_org.id, building_id=b_org2.id, name="Z1"))

    with pytest.raises(SiloAccessDeniedError):
        presenter.present_units_list(sc["actors"]["admin"], building_uuid=b_org2.public_uuid)
    with pytest.raises(SiloAccessDeniedError):
        presenter.present_unit_card(sc["actors"]["admin"], apartment_uuid=a_org2.public_uuid)
    with pytest.raises(SiloAccessDeniedError):
        presenter.present_unit_card(sc["actors"]["admin"], apartment_uuid=str(uuid.uuid4()))
    with pytest.raises(SiloAccessDeniedError):
        presenter.present_unit_card(sc["actors"]["admin"], apartment_uuid="bad-uuid")
    with pytest.raises(SiloAccessDeniedError):
        presenter.present_unit_card(sc["actors"]["owner1"], apartment_uuid=sc["apts"][1].public_uuid)
    with pytest.raises(SiloAccessDeniedError):
        presenter.present_unit_card(sc["actors"]["pm"], apartment_uuid=sc["apts"][2].public_uuid)

    with pytest.raises(EngineValidationError):
        presenter.present_units_list(
            sc["actors"]["admin"], building_uuid=sc["building"].public_uuid, sort="invalid"  # type: ignore[arg-type]
        )
    with pytest.raises(EngineValidationError):
        presenter.present_unit_card(
            sc["actors"]["admin"], apartment_uuid=sc["apts"][0].public_uuid, year=2026, month=13
        )

    vm = presenter.present_units_list(
        sc["actors"]["admin"], building_uuid=sc["building"].public_uuid, year=2026, month=6, as_of=AS_OF
    )
    with pytest.raises(ValidationError):
        vm.displayed_count = 99  # type: ignore[misc]
    with pytest.raises(ValidationError):
        UnitSummaryItem(
            apartment_uuid="u", apartment_name="A", occupancy_status="Α",
            is_occupied=True, route="#u", unknown="bad",  # type: ignore[call-arg]
        )
    with pytest.raises(ValidationError):
        UnpaidPeriodAssessmentItem(
            assessment_uuid="a", statement_uuid="s", year=2026, month=6,
            statement_status="issued", payer_responsibility="tenant",
            status="unpaid", amount_due=Decimal("10.00"), amount_paid=Decimal("0.00"),
            balance_due=Decimal("10.00"), allows_per_bill_settlement=True,  # type: ignore[arg-type]
        )


def test_shared_specific_bill_and_fallback_breakdown_without_mills(
    db_session: Session, default_org
) -> None:
    assert default_org.id is not None
    iam_repo, b_repo, l_repo, presenter, _ = _setup_repos(db_session)

    bld = b_repo.create_building(BuildingRecord(organization_id=default_org.id, name="Fallback Bldg"))
    assert bld.id is not None
    # Units without legacy mill fields still use the clean profile-based fallback.
    apt = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1"))
    assert apt.id is not None

    own_u = iam_repo.create_user(IamUserRecord(email="fb_owner@example.com"))
    t_u = iam_repo.create_user(IamUserRecord(email="fb_tenant@example.com"))
    assert own_u.id is not None and t_u.id is not None

    b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt.id, owner_name="FB Owner",
            user_id=own_u.id, ownership_share_pct=Decimal("100.00"), ownership_type="full_ownership",
        )
    )
    lease = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt.id, tenant_name="FB Tenant",
            start_date=date(2026, 1, 1), monthly_rent=Decimal("500.00"),
        )
    )
    assert lease.id is not None
    lp_util = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, payer_name="FB Tenant",
            user_id=t_u.id, payer_role="primary_tenant", charge_category="common_charges",
            split_value=Decimal("100.00"),
        )
    )
    b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=lease.id, payer_name="ΟΠΕΚΑ",
            payer_role="third_party", charge_category="rent",
            split_value=Decimal("100.00"),
        )
    )
    assert lp_util.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=default_org.id, user_id=own_u.id, scope_type="unit", scope_id=apt.id, role="unit_owner")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=default_org.id, user_id=t_u.id, scope_type="lease", scope_id=lease.id, role="tenant")
    )

    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, title="Πετρέλαιο",
            origin_type="oil_purchase", billing_year=2026, billing_month=6, amount_base=Decimal("90.00"),
            bill_date=date(2026, 6, 3), collection_mode="common_charges", status="issued",
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, title="Καθαριότητα",
            billing_year=2026, billing_month=6, amount_base=Decimal("40.00"),
            bill_date=date(2026, 6, 4), collection_mode="common_charges", status="issued",
        )
    )
    stmt = l_repo.get_or_create_statement(bld.id, 2026, 6, organization_id=default_org.id, due_date=date(2026, 6, 25))
    assert stmt.id is not None
    l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id, statement_id=stmt.id, apartment_id=apt.id,
            lease_id=lease.id, lease_payer_id=lp_util.id, payer_responsibility="tenant",
            amount_due=Decimal("45.00"), due_date=date(2026, 6, 25),
        )
    )
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id,
            title="Κοινή Επισκευή 50/50", payer_responsibility="shared",
            collection_mode="standalone", status="issued",
            billing_year=2026, billing_month=6, bill_date=date(2026, 6, 5), amount_base=Decimal("100.00"),
        )
    )

    t_actor = ActorContext(user_uuid=t_u.public_uuid, organization_uuid=default_org.public_uuid, active_role="tenant")
    o_actor = ActorContext(user_uuid=own_u.public_uuid, organization_uuid=default_org.public_uuid, active_role="unit_owner")

    t_card = presenter.present_unit_card(t_actor, apartment_uuid=apt.public_uuid, year=2026, month=6, as_of=AS_OF)
    # Fallback breakdown orders general before heating even with 0 mills
    assert [ln.display_group for ln in t_card.unpaid_period_assessments[0].expense_breakdown] == ["general", "heating"]
    assert all(ln.effective_share_pct is None and ln.is_read_only is True for ln in t_card.unpaid_period_assessments[0].expense_breakdown)
    # Without an issued rent share the contract alone does not create debt.
    assert t_card.rent_summary is None
    assert t_card.rent_balance_due == Decimal("0.00")
    # Shared specific bill exposes ONLY tenant share (50.00) to tenant, never owner share!
    assert len(t_card.specific_bills) == 1
    assert t_card.specific_bills[0].amount_due == Decimal("50.00")
    assert [p.payer_responsibility for p in t_card.specific_bills[0].payer_settlements] == ["tenant"]

    o_card = presenter.present_unit_card(o_actor, apartment_uuid=apt.public_uuid, year=2026, month=6, as_of=AS_OF)
    assert o_card.specific_bills[0].amount_due == Decimal("100.00")
    assert [p.payer_responsibility for p in o_card.specific_bills[0].payer_settlements] == ["owner", "tenant"]


def test_tenant_debt_isolation_and_oil_settlements_in_units_and_portal(
    db_session: Session, default_org
) -> None:
    """New tenant never inherits prior tenant's specific_bill/oil debts; roommates see only own share;
    active Move-In charge produces payment instruction; Move-Out refund never inflates balance_due."""
    from app.presenters.portal_tenant import TenantPortalPresenter

    assert default_org.id is not None
    iam_repo, b_repo, l_repo, presenter, _ = _setup_repos(db_session)
    rent_repo = SQLAlchemyRentRepository(db_session)
    policy = SiloPolicyEngine(iam_repo, b_repo)
    portal_presenter = TenantPortalPresenter(
        iam_repo=iam_repo,
        building_repo=b_repo,
        ledger_repo=l_repo,
        policy_engine=policy,
        rent_repo=rent_repo,
    )

    bld = b_repo.create_building(
        BuildingRecord(
            organization_id=default_org.id,
            name="Oil Iso Bldg",
            base_currency="EUR",
            module_overrides={"has_oil_tank": True},
        )
    )
    assert bld.id is not None
    apt = b_repo.create_apartment(
        ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Α1")
    )
    assert apt.id is not None

    old_u = iam_repo.create_user(IamUserRecord(email="old_tenant_iso@example.com"))
    new_a_u = iam_repo.create_user(IamUserRecord(email="new_tenant_a_iso@example.com"))
    new_b_u = iam_repo.create_user(IamUserRecord(email="new_tenant_b_iso@example.com"))
    assert old_u.id and new_a_u.id and new_b_u.id

    old_lease = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt.id, tenant_name="Old Tenant",
            start_date=date(2025, 1, 1), end_date=date(2025, 12, 31),
            monthly_rent=Decimal("500.00"), is_active=False,
        )
    )
    new_lease = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt.id, tenant_name="New Roommates",
            start_date=date(2026, 2, 1), monthly_rent=Decimal("600.00"), is_active=True,
        )
    )
    assert old_lease.id and new_lease.id

    lp_old = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=old_lease.id, payer_name="Old Tenant",
            user_id=old_u.id, payer_role="primary_tenant", split_value=Decimal("100.00"),
        )
    )
    lp_a = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=new_lease.id, payer_name="Roommate A",
            user_id=new_a_u.id, payer_role="co_tenant", split_value=Decimal("60.00"),
        )
    )
    lp_b = b_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id, lease_id=new_lease.id, payer_name="Roommate B",
            user_id=new_b_u.id, payer_role="co_tenant", split_value=Decimal("40.00"),
        )
    )
    assert lp_old.id and lp_a.id and lp_b.id

    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=default_org.id, user_id=new_a_u.id, scope_type="lease", scope_id=new_lease.id, role="tenant")
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(organization_id=default_org.id, user_id=new_b_u.id, scope_type="lease", scope_id=new_lease.id, role="tenant")
    )

    # 1. Old lease pinned oil_purchase bill (MUST NOT leak to new roommates)
    old_oil_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id,
            lease_id=old_lease.id, title="Παλιό Πετρέλαιο",
            origin_type="oil_purchase", entry_direction="charge",
            payer_responsibility="tenant", collection_mode="standalone", status="issued",
            billing_year=2025, billing_month=11, bill_date=date(2025, 11, 10), amount_base=Decimal("180.00"),
        )
    )
    assert old_oil_bill.id is not None
    l_repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id, building_id=bld.id, expense_bill_id=old_oil_bill.id, apartment_id=apt.id,
            lease_id=old_lease.id, lease_payer_id=lp_old.id, payer_responsibility="tenant",
            payer_name="Old Tenant", share_pct=Decimal("100.0000"), currency="EUR",
            amount_due=Decimal("180.00"), amount_paid=Decimal("0.00"), status="unpaid",
        )
    )

    # 2. Legacy unpinned bill dated BEFORE new lease start (MUST NOT leak to new roommates)
    l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id,
            title="Παλιά Χρέωση Χωρίς Μίσθωση",
            payer_responsibility="tenant", collection_mode="standalone", status="issued",
            billing_year=2025, billing_month=12, bill_date=date(2025, 12, 15), amount_base=Decimal("90.00"),
        )
    )

    # 3. Active Move-In oil charge on new_lease split 60/40 via expense_allocations
    move_in_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id,
            lease_id=new_lease.id, title="Πετρέλαιο Move-In",
            origin_type="oil_move_in", entry_direction="charge",
            payer_responsibility="tenant", collection_mode="standalone", status="issued",
            billing_year=2026, billing_month=2, bill_date=date(2026, 2, 1),
            due_date=date(2026, 2, 15), amount_base=Decimal("200.00"),
        )
    )
    assert move_in_bill.id is not None
    l_repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id, building_id=bld.id, expense_bill_id=move_in_bill.id, apartment_id=apt.id,
            lease_id=new_lease.id, lease_payer_id=lp_a.id, payer_responsibility="tenant",
            payer_name="Roommate A", share_pct=Decimal("60.0000"), currency="EUR",
            amount_due=Decimal("120.00"), amount_paid=Decimal("0.00"), status="unpaid",
            due_date=date(2026, 2, 15),
        )
    )
    l_repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id, building_id=bld.id, expense_bill_id=move_in_bill.id, apartment_id=apt.id,
            lease_id=new_lease.id, lease_payer_id=lp_b.id, payer_responsibility="tenant",
            payer_name="Roommate B", share_pct=Decimal("40.0000"), currency="EUR",
            amount_due=Decimal("80.00"), amount_paid=Decimal("0.00"), status="unpaid",
            due_date=date(2026, 2, 15),
        )
    )
    mi_bal = b_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=default_org.id, building_id=bld.id,
            measurement_type="move_in", measured_at=datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc),
            liters=Decimal("400.00"),
        )
    )
    assert mi_bal.id is not None
    mi_settlement = b_repo.create_oil_tank_settlement(
        OilTankSettlementRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id,
            lease_id=new_lease.id, oil_tank_balance_id=mi_bal.id, expense_bill_id=move_in_bill.id,
            settlement_type="move_in", settlement_date=date(2026, 2, 1),
            remaining_liters=Decimal("400.00"), share_pct=Decimal("50.00"),
            gross_amount=Decimal("200.00"), offset_amount=Decimal("0.00"),
            net_amount=Decimal("200.00"), currency="EUR", status="confirmed",
        )
    )
    assert mi_settlement.id is not None
    b_repo.replace_oil_tank_settlement_payers(
        mi_settlement.id,
        (
            OilTankSettlementPayerRecord(
                organization_id=default_org.id, settlement_id=mi_settlement.id,
                lease_payer_id=lp_a.id, payer_name="Roommate A",
                split_pct=Decimal("60.0000"), gross_amount=Decimal("120.00"),
                offset_amount=Decimal("0.00"), net_amount=Decimal("120.00"),
            ),
            OilTankSettlementPayerRecord(
                organization_id=default_org.id, settlement_id=mi_settlement.id,
                lease_payer_id=lp_b.id, payer_name="Roommate B",
                split_pct=Decimal("40.0000"), gross_amount=Decimal("80.00"),
                offset_amount=Decimal("0.00"), net_amount=Decimal("80.00"),
            ),
        ),
        organization_id=default_org.id,
    )

    # 4. Recorded Move-Out refund bill (ONLY for Roommate A to verify roommate isolation & non-debt)
    refund_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id,
            lease_id=new_lease.id, title="Επιστροφή Πετρελαίου Move-Out",
            origin_type="oil_move_out", entry_direction="refund",
            payer_responsibility="tenant", collection_mode="standalone", status="issued",
            billing_year=2026, billing_month=6, bill_date=date(2026, 6, 1), amount_base=Decimal("50.00"),
        )
    )
    assert refund_bill.id is not None
    l_repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id, building_id=bld.id, expense_bill_id=refund_bill.id, apartment_id=apt.id,
            lease_id=new_lease.id, lease_payer_id=lp_a.id, payer_responsibility="tenant",
            payer_name="Roommate A", share_pct=Decimal("100.0000"), currency="EUR",
            amount_due=Decimal("50.00"), amount_paid=Decimal("0.00"), status="unpaid",
        )
    )
    mo_bal = b_repo.record_oil_tank_balance(
        OilTankBalanceRecord(
            organization_id=default_org.id, building_id=bld.id,
            measurement_type="move_out", measured_at=datetime(2026, 6, 1, 10, 0, tzinfo=timezone.utc),
            liters=Decimal("100.00"),
        )
    )
    assert mo_bal.id is not None
    mo_settlement = b_repo.create_oil_tank_settlement(
        OilTankSettlementRecord(
            organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id,
            lease_id=new_lease.id, oil_tank_balance_id=mo_bal.id, expense_bill_id=refund_bill.id,
            settlement_type="move_out", settlement_date=date(2026, 6, 1),
            remaining_liters=Decimal("100.00"), share_pct=Decimal("50.00"),
            gross_amount=Decimal("50.00"), offset_amount=Decimal("0.00"),
            net_amount=Decimal("50.00"), currency="EUR", status="confirmed",
        )
    )
    assert mo_settlement.id is not None
    b_repo.replace_oil_tank_settlement_payers(
        mo_settlement.id,
        (
            OilTankSettlementPayerRecord(
                organization_id=default_org.id, settlement_id=mo_settlement.id,
                lease_payer_id=lp_a.id, payer_name="Roommate A",
                split_pct=Decimal("100.0000"), gross_amount=Decimal("50.00"),
                offset_amount=Decimal("0.00"), net_amount=Decimal("50.00"),
            ),
        ),
        organization_id=default_org.id,
    )

    actor_a = ActorContext(user_uuid=new_a_u.public_uuid, organization_uuid=default_org.public_uuid, active_role="tenant")
    actor_b = ActorContext(user_uuid=new_b_u.public_uuid, organization_uuid=default_org.public_uuid, active_role="tenant")

    # UnitsPresenter card for Roommate A: NO old bills, Move-In = 120, Move-Out refund excluded from debt
    card_a = presenter.present_unit_card(actor_a, apartment_uuid=apt.public_uuid, year=2026, month=6, as_of=AS_OF)
    assert [b.title for b in card_a.specific_bills] == ["Πετρέλαιο Move-In", "Επιστροφή Πετρελαίου Move-Out"]
    assert card_a.specific_bills_balance_due == Decimal("120.00")
    assert card_a.total_balance_due == Decimal("120.00")
    refund_item = next(b for b in card_a.specific_bills if b.entry_direction == "refund")
    assert refund_item.can_record_payment is False
    assert refund_item.is_overdue is False

    # TenantPortalPresenter for Roommate A
    portal_a = portal_presenter.present(actor_a, year=2026, month=6, as_of=AS_OF)
    assert portal_a.specific_bills_balance_due == Decimal("120.00")
    assert len(portal_a.payment_instructions) == 1
    assert portal_a.payment_instructions[0].payment_domain == "private_bill"
    assert portal_a.payment_instructions[0].amount_due == Decimal("120.00")
    assert portal_a.payment_instructions[0].payer_uuid == lp_a.public_uuid
    assert [(s.settlement_type, s.payer_net_amount) for s in portal_a.oil_settlements] == [
        ("move_out", Decimal("50.00")),
        ("move_in", Decimal("120.00")),
    ]

    # TenantPortalPresenter for Roommate B: NO old bills, NO Roommate A refund, Move-In = 80
    portal_b = portal_presenter.present(actor_b, year=2026, month=6, as_of=AS_OF)
    assert [b.title for b in portal_b.specific_bills] == ["Πετρέλαιο Move-In"]
    assert portal_b.specific_bills_balance_due == Decimal("80.00")
    assert len(portal_b.payment_instructions) == 1
    assert portal_b.payment_instructions[0].amount_due == Decimal("80.00")
    assert portal_b.payment_instructions[0].payer_uuid == lp_b.public_uuid
    assert [(s.settlement_type, s.payer_net_amount) for s in portal_b.oil_settlements] == [
        ("move_in", Decimal("80.00")),
    ]


def test_units_show_only_their_share_of_building_standalone_oil_bill(db_session, default_org):
    iam, buildings, ledger, presenter, _ = _setup_repos(db_session)
    user = iam.create_user(IamUserRecord(email="oil-building@example.test"))
    iam.grant_user_role(IamUserRoleRecord(
        organization_id=default_org.id, user_id=user.id,
        scope_type="organization", role="org_admin",
    ))
    actor = ActorContext(user_uuid=user.public_uuid, organization_uuid=default_org.public_uuid,
                         active_role="org_admin")
    building = buildings.create_building(BuildingRecord(organization_id=default_org.id, name="Oil"))
    apartments = [
        buildings.create_apartment(ApartmentRecord(
            organization_id=default_org.id, building_id=building.id, name=name,
        )) for name in ("A", "B", "C")
    ]
    bill = ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=default_org.id, building_id=building.id, title="Oil purchase",
        origin_type="oil_purchase", payer_responsibility="owner",
        collection_mode="standalone", status="issued", silo="building",
        billing_year=2026, billing_month=6, amount_base=Decimal("100"),
    ))
    for apartment, amount in zip(apartments, ("30", "70")):
        owner = buildings.create_unit_owner(UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apartment.id,
            owner_name=apartment.name, ownership_share_pct=Decimal("100"),
        ))
        ledger.create_expense_allocation(ExpenseAllocationRecord(
            organization_id=default_org.id, building_id=building.id,
            apartment_id=apartment.id, expense_bill_id=bill.id,
            unit_owner_id=owner.id, payer_responsibility="owner", payer_name=apartment.name,
            collection_mode="standalone", amount_due=Decimal(amount), currency="EUR",
        ))
    vm = presenter.present_units_list(actor, building_uuid=building.public_uuid,
                                      year=2026, month=6, as_of=AS_OF)
    assert {item.apartment_name: item.specific_bills_balance_due for item in vm.items} == {
        "A": Decimal("30"), "B": Decimal("70"), "C": Decimal("0"),
    }
    card = presenter.present_unit_card(actor, apartment_uuid=apartments[0].public_uuid,
                                       year=2026, month=6, as_of=AS_OF)
    assert len(card.specific_bills) == 1
    assert card.specific_bills[0].balance_due == Decimal("30")
