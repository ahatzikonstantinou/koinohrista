"""Unit, 3-Silo security, and AST purity tests for PaymentsPresenter & ReportsPresenter."""

from __future__ import annotations

import ast
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines._common import EngineValidationError
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters import (
    CommonChargesPresenter,
    ExpensesPresenter,
    PaymentsPresenter,
    PaymentsViewModel,
    ReportsPresenter,
    ReportsViewModel,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository

MAX_LINES = 500

def _setup(db_session: Session):
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    policy_engine = SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
    payments_presenter = PaymentsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
    )
    reports_presenter = ReportsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
    )
    return iam_repo, building_repo, ledger_repo, payments_presenter, reports_presenter


def _make_user_actor(
    iam_repo: SQLAlchemyIAMRepository,
    *,
    org_id: int,
    org_uuid: str,
    email: str,
    role: str,
    scope_type: str,
    scope_id: int | None,
    is_read_only: bool = False,
) -> ActorContext:
    user = iam_repo.create_user(
        IamUserRecord(
            email=email,
            password_hash="not-used-in-presenter-tests",
        )
    )
    assert user.id is not None
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=user.id,
            role=role,
            scope_type=scope_type,
            scope_id=scope_id,
            is_read_only=is_read_only,
        )
    )
    return ActorContext(
        organization_uuid=org_uuid,
        user_uuid=user.public_uuid,
        active_role=role,
    )


def _seed_scenario(
    iam_repo: SQLAlchemyIAMRepository,
    building_repo: SQLAlchemyBuildingRepository,
    ledger_repo: SQLAlchemyLedgerRepository,
    *,
    org_id: int,
    org_uuid: str,
):
    bld = building_repo.create_building(
        BuildingRecord(
            organization_id=org_id,
            name="Eudoxou 26",
            city="Athens",
            address="Eudoxou 26",
            country_code="GR",
        )
    )
    assert bld.id is not None

    a1 = building_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="A1",
            floor="1",
        )
    )
    a2 = building_repo.create_apartment(
        ApartmentRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="A2",
            floor="2",
        )
    )
    assert a1.id is not None and a2.id is not None

    owner1_user = iam_repo.create_user(
        IamUserRecord(email="owner1@example.com", password_hash="not-used-in-presenter-tests")
    )
    assert owner1_user.id is not None

    owner1 = building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=a1.id,
            user_id=owner1_user.id,
            owner_name="Owner One",
            ownership_share_pct=Decimal("100.0000"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
        )
    )
    owner2 = building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=a2.id,
            owner_name="Owner Two",
            ownership_share_pct=Decimal("100.0000"),
            ownership_type="full_ownership",
            valid_from=date(2025, 1, 1),
        )
    )
    assert owner1.id is not None and owner2.id is not None

    lease1 = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=a1.id,
            tenant_name="Tenant One",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("600.00"),
            is_active=True,
        )
    )
    lease2 = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=a2.id,
            tenant_name="Tenant Two",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("700.00"),
            is_active=True,
        )
    )
    assert lease1.id is not None and lease2.id is not None

    payer1 = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=org_id,
            lease_id=lease1.id,
            payer_name="Tenant One Payer",
            payer_role="primary_tenant",
            split_value=Decimal("100.0000"),
        )
    )
    assert payer1.id is not None

    # Bills: 2 common-charge bills (Jan & Feb 2026) + 1 private specific_bill on A1 (Jan 2026)
    bill_jan_elec = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id,
            building_id=bld.id,
            title="DEI Common Jan",
            category="electricity",
            billing_year=2026,
            billing_month=1,
            bill_date=date(2026, 1, 10),
            amount_base=Decimal("200.00"),
            include_in_monthly_sheet=True,
            track_settlement=False,
        )
    )
    bill_feb_clean = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id,
            building_id=bld.id,
            title="Cleaning Feb",
            category="cleaning",
            billing_year=2026,
            billing_month=2,
            bill_date=date(2026, 2, 10),
            amount_base=Decimal("100.00"),
            include_in_monthly_sheet=True,
            track_settlement=False,
        )
    )
    bill_a1_private = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=a1.id,
            title="A1 Plumbing Repair",
            category="maintenance",
            billing_year=2026,
            billing_month=1,
            bill_date=date(2026, 1, 15),
            amount_base=Decimal("80.00"),
            include_in_monthly_sheet=False,
            track_settlement=True,
        )
    )
    assert bill_jan_elec.id and bill_feb_clean.id and bill_a1_private.id

    # Statements & Assessments (Jan 2026: A1=100, A2=100; Feb 2026: A1=50, A2=50)
    stmt_jan = ledger_repo.get_or_create_statement(bld.id, 2026, 1, organization_id=org_id)
    assert stmt_jan.id is not None
    assess_jan_a1 = ledger_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id,
            statement_id=stmt_jan.id,
            apartment_id=a1.id,
            lease_id=lease1.id,
            lease_payer_id=payer1.id,
            payer_responsibility="tenant",
            amount_due=Decimal("100.00"),
            amount_paid=Decimal("100.00"),
            status="paid",
        )
    )
    assess_jan_a2 = ledger_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id,
            statement_id=stmt_jan.id,
            apartment_id=a2.id,
            lease_id=lease2.id,
            payer_responsibility="tenant",
            amount_due=Decimal("100.00"),
            amount_paid=Decimal("0.00"),
            status="unpaid",
        )
    )
    stmt_feb = ledger_repo.get_or_create_statement(bld.id, 2026, 2, organization_id=org_id)
    assert stmt_feb.id is not None
    ledger_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id,
            statement_id=stmt_feb.id,
            apartment_id=a1.id,
            lease_id=lease1.id,
            lease_payer_id=payer1.id,
            payer_responsibility="tenant",
            amount_due=Decimal("50.00"),
            amount_paid=Decimal("0.00"),
            status="unpaid",
        )
    )
    ledger_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id,
            statement_id=stmt_feb.id,
            apartment_id=a2.id,
            lease_id=lease2.id,
            payer_responsibility="tenant",
            amount_due=Decimal("50.00"),
            amount_paid=Decimal("0.00"),
            status="unpaid",
        )
    )
    assert assess_jan_a1.id and assess_jan_a2.id

    # Payments:
    # 1) A1 common-charge payment (verified, paid Feb 2 for Jan 2026 assessment)
    pmt_cc_a1 = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=a1.id,
            lease_id=lease1.id,
            lease_payer_id=payer1.id,
            payer_type="tenant",
            payment_date=date(2026, 2, 2),
            payment_method="bank_transfer",
            amount_base=Decimal("100.00"),
            amount_original=Decimal("100.00"),
            verification_status="verified",
            reference_code="REF-CC-A1",
        )
    )
    assert pmt_cc_a1.id is not None
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id,
            payment_id=pmt_cc_a1.id,
            target_type="common_charge_assessment",
            common_charge_assessment_id=assess_jan_a1.id,
            billing_year=2026,
            billing_month=1,
            allocated_amount=Decimal("100.00"),
        )
    )

    # 2) A2 common-charge payment (pending_review, Jan 2026)
    pmt_cc_a2_pending = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=a2.id,
            lease_id=lease2.id,
            payer_type="tenant",
            payment_date=date(2026, 1, 20),
            payment_method="bank_transfer",
            amount_base=Decimal("60.00"),
            amount_original=Decimal("60.00"),
            verification_status="pending_review",
            reference_code="REF-CC-A2",
        )
    )
    assert pmt_cc_a2_pending.id is not None
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id,
            payment_id=pmt_cc_a2_pending.id,
            target_type="common_charge_assessment",
            common_charge_assessment_id=assess_jan_a2.id,
            billing_year=2026,
            billing_month=1,
            allocated_amount=Decimal("60.00"),
        )
    )

    # 3) A1 private RENT payment (OWNERSHIP_SILO — invisible to building_admin!)
    pmt_rent_a1 = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=a1.id,
            lease_id=lease1.id,
            lease_payer_id=payer1.id,
            payer_type="tenant",
            payment_date=date(2026, 1, 5),
            payment_method="bank_transfer",
            amount_base=Decimal("600.00"),
            amount_original=Decimal("600.00"),
            verification_status="verified",
            reference_code="REF-RENT-A1",
        )
    )
    assert pmt_rent_a1.id is not None
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id,
            payment_id=pmt_rent_a1.id,
            target_type="rent",
            billing_year=2026,
            billing_month=1,
            allocated_amount=Decimal("600.00"),
        )
    )

    # 4) A1 private specific_bill payment (OWNERSHIP_SILO — pending_review)
    pmt_spec_a1 = ledger_repo.create_payment(
        PaymentRecord(
            organization_id=org_id,
            building_id=bld.id,
            apartment_id=a1.id,
            unit_owner_id=owner1.id,
            payer_type="owner",
            payment_date=date(2026, 1, 18),
            payment_method="cash",
            amount_base=Decimal("80.00"),
            amount_original=Decimal("80.00"),
            verification_status="pending_review",
        )
    )
    assert pmt_spec_a1.id is not None
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id,
            payment_id=pmt_spec_a1.id,
            target_type="specific_bill",
            expense_bill_id=bill_a1_private.id,
            billing_year=2026,
            billing_month=1,
            allocated_amount=Decimal("80.00"),
        )
    )

    # Actors
    admin_actor = _make_user_actor(
        iam_repo,
        org_id=org_id,
        org_uuid=org_uuid,
        email="badmin@example.com",
        role="building_admin",
        scope_type="building",
        scope_id=bld.id,
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=owner1_user.id,
            role="unit_owner",
            scope_type="unit",
            scope_id=a1.id,
        )
    )
    owner1_actor = ActorContext(
        organization_uuid=org_uuid,
        user_uuid=owner1_user.public_uuid,
        active_role="unit_owner",
    )
    accountant_actor = _make_user_actor(
        iam_repo,
        org_id=org_id,
        org_uuid=org_uuid,
        email="acc@example.com",
        role="accountant",
        scope_type="building",
        scope_id=bld.id,
        is_read_only=True,
    )
    tenant_actor = _make_user_actor(
        iam_repo,
        org_id=org_id,
        org_uuid=org_uuid,
        email="tenant1@example.com",
        role="tenant",
        scope_type="lease",
        scope_id=lease1.id,
    )

    return {
        "building": bld,
        "a1": a1,
        "a2": a2,
        "pmt_cc_a1": pmt_cc_a1,
        "pmt_cc_a2_pending": pmt_cc_a2_pending,
        "pmt_rent_a1": pmt_rent_a1,
        "pmt_spec_a1": pmt_spec_a1,
        "admin": admin_actor,
        "owner1": owner1_actor,
        "accountant": accountant_actor,
        "tenant": tenant_actor,
    }


def test_payments_presenter_building_admin_silo_and_filters(db_session: Session, default_org):
    iam_repo, building_repo, ledger_repo, payments_presenter, _ = _setup(db_session)
    data = _seed_scenario(
        iam_repo, building_repo, ledger_repo, org_id=default_org.id, org_uuid=default_org.public_uuid
    )
    now = datetime(2026, 1, 25, 12, 0, tzinfo=timezone.utc)

    vm = payments_presenter.present(
        data["admin"],
        building_uuid=data["building"].public_uuid,
        year=2026,
        month=1,
        as_of=now,
    )

    assert isinstance(vm, PaymentsViewModel)
    assert vm.can_write is True
    assert vm.can_verify is True
    assert vm.pending_review_count == 1
    assert vm.total_verified_amount == Decimal("100.00")
    assert vm.total_pending_amount == Decimal("60.00")

    # Building admin MUST see both common-charge payments (including Feb-dated one allocated to Jan),
    # and MUST NOT see A1's private rent or specific_bill payments!
    seen_uuids = {item.public_uuid for item in vm.items}
    assert seen_uuids == {data["pmt_cc_a1"].public_uuid, data["pmt_cc_a2_pending"].public_uuid}
    assert data["pmt_rent_a1"].public_uuid not in seen_uuids
    assert data["pmt_spec_a1"].public_uuid not in seen_uuids

    by_uuid = {item.public_uuid: item for item in vm.items}
    assert by_uuid[data["pmt_cc_a1"].public_uuid].receipt_pdf_url == f"/api/v2/payments/{data['pmt_cc_a1'].public_uuid}/pdf/receipt"
    assert by_uuid[data["pmt_cc_a1"].public_uuid].can_verify is False
    assert by_uuid[data["pmt_cc_a2_pending"].public_uuid].can_verify is True
    assert len(vm.apartments) == 2
    assert all(len(apt.payers) >= 2 for apt in vm.apartments)

    # Filter by verification_status="verified" keeps pending_review_count == 1
    vm_verified = payments_presenter.present(
        data["admin"],
        building_uuid=data["building"].public_uuid,
        year=2026,
        month=1,
        verification_status="verified",
        as_of=now,
    )
    assert [i.public_uuid for i in vm_verified.items] == [data["pmt_cc_a1"].public_uuid]
    assert vm_verified.pending_review_count == 1

    with pytest.raises(EngineValidationError):
        payments_presenter.present(
            data["admin"],
            building_uuid=data["building"].public_uuid,
            year=2026,
            month=1,
            verification_status="bogus",
            as_of=now,
        )


def test_payments_presenter_owner_isolation_and_accountant_read_only(db_session: Session, default_org):
    iam_repo, building_repo, ledger_repo, payments_presenter, _ = _setup(db_session)
    data = _seed_scenario(
        iam_repo, building_repo, ledger_repo, org_id=default_org.id, org_uuid=default_org.public_uuid
    )
    now = datetime(2026, 1, 25, 12, 0, tzinfo=timezone.utc)

    # Unit owner of A1 sees A1's rent, specific_bill, and common-charge payments, NEVER A2!
    vm_owner = payments_presenter.present(
        data["owner1"],
        building_uuid=data["building"].public_uuid,
        year=2026,
        month=1,
        as_of=now,
    )
    owner_seen = {i.public_uuid for i in vm_owner.items}
    assert owner_seen == {
        data["pmt_cc_a1"].public_uuid,
        data["pmt_rent_a1"].public_uuid,
        data["pmt_spec_a1"].public_uuid,
    }
    assert data["pmt_cc_a2_pending"].public_uuid not in owner_seen
    assert [a.public_uuid for a in vm_owner.apartments] == [data["a1"].public_uuid]
    assert vm_owner.pending_review_count == 1
    assert vm_owner.can_write is True

    # Filtering by A2 raises 404 Zero Enumeration
    with pytest.raises(SiloAccessDeniedError):
        payments_presenter.present(
            data["owner1"],
            building_uuid=data["building"].public_uuid,
            year=2026,
            month=1,
            apartment_uuid=data["a2"].public_uuid,
            as_of=now,
        )

    # Accountant is strictly read-only
    vm_acc = payments_presenter.present(
        data["accountant"],
        building_uuid=data["building"].public_uuid,
        year=2026,
        month=1,
        as_of=now,
    )
    assert vm_acc.can_write is False
    assert vm_acc.can_verify is False
    assert all(not i.can_verify for i in vm_acc.items)

    # Tenant is blocked from Main Workspace PaymentsPresenter
    with pytest.raises(SiloAccessDeniedError):
        payments_presenter.present(
            data["tenant"],
            building_uuid=data["building"].public_uuid,
            year=2026,
            month=1,
            as_of=now,
        )


def test_reports_presenter_building_silo_period_and_year(db_session: Session, default_org):
    iam_repo, building_repo, ledger_repo, _, reports_presenter = _setup(db_session)
    data = _seed_scenario(
        iam_repo, building_repo, ledger_repo, org_id=default_org.id, org_uuid=default_org.public_uuid
    )
    now = datetime(2026, 2, 15, 12, 0, tzinfo=timezone.utc)

    # Period report (Jan 2026) for accountant -> BUILDING_SILO, strictly Read-Only
    vm_jan = reports_presenter.present(
        data["accountant"],
        building_uuid=data["building"].public_uuid,
        year=2026,
        month=1,
        scope="period",
        as_of=now,
    )
    assert isinstance(vm_jan, ReportsViewModel)
    assert vm_jan.is_read_only is True
    assert vm_jan.silo_scope == "BUILDING_SILO"
    assert vm_jan.total_expenses == Decimal("200.00")  # excludes A1's 80 EUR private specific_bill
    assert vm_jan.total_charges_assessed == Decimal("200.00")
    assert vm_jan.total_payments_collected == Decimal("100.00")  # excludes A1's 600 EUR rent & unverified 60 EUR
    assert vm_jan.total_outstanding_balance == Decimal("100.00")
    assert vm_jan.collection_rate_percent == Decimal("50.00")
    assert vm_jan.export_xlsx_url == f"/api/v2/export/xlsx?building_uuid={data['building'].public_uuid}&year=2026&month=1"
    assert [(c.category, c.total_amount, c.share_percent) for c in vm_jan.expenses_by_category] == [
        ("electricity", Decimal("200.00"), Decimal("100.00"))
    ]
    assert len(vm_jan.apartment_summaries) == 2

    # Annual report (2026) for building_admin
    vm_year = reports_presenter.present(
        data["admin"],
        building_uuid=data["building"].public_uuid,
        year=2026,
        scope="year",
        as_of=now,
    )
    assert vm_year.is_read_only is True
    assert vm_year.billing_month is None
    assert vm_year.total_expenses == Decimal("300.00")
    assert vm_year.total_charges_assessed == Decimal("300.00")
    assert vm_year.total_payments_collected == Decimal("100.00")
    assert vm_year.total_outstanding_balance == Decimal("200.00")
    assert vm_year.export_xlsx_url == f"/api/v2/export/xlsx?building_uuid={data['building'].public_uuid}&year=2026"
    assert [m.billing_month for m in vm_year.monthly_breakdown] == [1, 2]
    assert [c.category for c in vm_year.expenses_by_category] == ["electricity", "cleaning"]


def test_reports_presenter_unit_owner_strict_ownership_silo_and_guards(db_session: Session, default_org):
    iam_repo, building_repo, ledger_repo, _, reports_presenter = _setup(db_session)
    data = _seed_scenario(
        iam_repo, building_repo, ledger_repo, org_id=default_org.id, org_uuid=default_org.public_uuid
    )
    now = datetime(2026, 2, 15, 12, 0, tzinfo=timezone.utc)

    vm_owner = reports_presenter.present(
        data["owner1"],
        building_uuid=data["building"].public_uuid,
        year=2026,
        month=1,
        scope="period",
        as_of=now,
    )
    assert vm_owner.is_read_only is True
    assert vm_owner.silo_scope == "OWNERSHIP_SILO"
    assert [a.apartment_uuid for a in vm_owner.apartment_summaries] == [data["a1"].public_uuid]
    # Only A1's private specific_bill (80.00) and A1's Jan assessment (100.00)
    assert vm_owner.total_expenses == Decimal("80.00")
    assert vm_owner.total_charges_assessed == Decimal("100.00")
    # Verified payments on A1 in Jan: 100.00 CC + 600.00 Rent = 700.00
    assert vm_owner.total_payments_collected == Decimal("700.00")
    assert vm_owner.total_outstanding_balance == Decimal("0.00")
    assert vm_owner.collection_rate_percent == Decimal("100.00")

    # Requesting A2 raises 404 Zero Enumeration
    with pytest.raises(SiloAccessDeniedError):
        reports_presenter.present(
            data["owner1"],
            building_uuid=data["building"].public_uuid,
            year=2026,
            month=1,
            apartment_uuid=data["a2"].public_uuid,
            as_of=now,
        )

    # Tenant blocked
    with pytest.raises(SiloAccessDeniedError):
        reports_presenter.present(
            data["tenant"],
            building_uuid=data["building"].public_uuid,
            year=2026,
            month=1,
            as_of=now,
        )

    # Invalid scope
    with pytest.raises(EngineValidationError):
        reports_presenter.present(
            data["admin"],
            building_uuid=data["building"].public_uuid,
            year=2026,
            scope="quarter",  # type: ignore[arg-type]
            as_of=now,
        )


def test_presenters_reexports_and_ast_purity():
    assert PaymentsPresenter is not None
    assert ReportsPresenter is not None
    assert ExpensesPresenter is not None
    assert CommonChargesPresenter is not None

    forbidden = {"sqlalchemy", "fastapi", "starlette"}
    root = Path(__file__).resolve().parents[1] / "app" / "presenters"
    for filename in ("payments_presenter.py", "reports_presenter.py"):
        path = root / filename
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        assert len(lines) <= MAX_LINES, f"{filename} exceeds {MAX_LINES}-line soft limit ({len(lines)} lines)"
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden, f"Forbidden import {alias.name} in {filename}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden, f"Forbidden import {node.module} in {filename}"
