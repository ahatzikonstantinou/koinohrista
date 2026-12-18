"""Unit, 3-Silo security, and AST purity tests for ExpensesPresenter & CommonChargesPresenter."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ingestion import BillIngestionJobRecord
from app.domain.ledger import ExpenseBillRecord
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters.common_charges_presenter import CommonChargesPresenter
from app.presenters.expenses_presenter import ExpensesPresenter
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ingestion_repo import SQLAlchemyIngestionRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.services.common_charges_service import CommonChargesService


def _setup_repos(db_session: Session):
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    ingestion_repo = SQLAlchemyIngestionRepository(db_session)
    policy_engine = SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
    expenses_presenter = ExpensesPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        ingestion_repo=ingestion_repo,
        policy_engine=policy_engine,
    )
    charges_presenter = CommonChargesPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        policy_engine=policy_engine,
    )
    charges_service = CommonChargesService(
        ledger_repo=ledger_repo,
        building_repo=building_repo,
        iam_repo=iam_repo,
        policy_engine=policy_engine,
    )
    return (
        iam_repo,
        building_repo,
        ledger_repo,
        ingestion_repo,
        expenses_presenter,
        charges_presenter,
        charges_service,
    )


def _seed_building(
    iam_repo: SQLAlchemyIAMRepository,
    building_repo: SQLAlchemyBuildingRepository,
    *,
    org_id: int,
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

    profile = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="General 50/50",
            allocation_method="per_mill",
            is_default=True,
        )
    )
    assert profile.id is not None
    building_repo.replace_allocation_profile_shares(
        profile.id,
        [
            AllocationProfileShareRecord(profile_id=profile.id, apartment_id=a1.id, share_value=Decimal("500.0000")),
            AllocationProfileShareRecord(profile_id=profile.id, apartment_id=a2.id, share_value=Decimal("500.0000")),
        ],
        organization_id=org_id,
    )

    admin = iam_repo.create_user(IamUserRecord(email="badmin@example.com"))
    owner1 = iam_repo.create_user(IamUserRecord(email="owner1@example.com"))
    accountant = iam_repo.create_user(IamUserRecord(email="acc@example.com"))
    tenant = iam_repo.create_user(IamUserRecord(email="ten@example.com"))
    assert admin.id and owner1.id and accountant.id and tenant.id

    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=a1.id,
            owner_name="Owner One",
            user_id=owner1.id,
            ownership_share_pct=Decimal("100.00"),
        )
    )
    building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=a2.id,
            owner_name="Owner Two",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    # A1 is occupied, A2 is closed (30% owner / 70% redistributed)
    lease_a1 = building_repo.create_lease(
        LeaseRecord(
            organization_id=org_id,
            apartment_id=a1.id,
            tenant_name="Tenant One",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("600.00"),
            is_active=True,
        )
    )
    assert lease_a1.id

    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=admin.id, scope_type="building", scope_id=bld.id, role="building_admin"
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=owner1.id, scope_type="unit", scope_id=a1.id, role="unit_owner"
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id,
            user_id=accountant.id,
            scope_type="building",
            scope_id=bld.id,
            role="accountant",
            granted_by_user_id=admin.id,
        )
    )
    iam_repo.grant_user_role(
        IamUserRoleRecord(
            organization_id=org_id, user_id=tenant.id, scope_type="lease", scope_id=lease_a1.id, role="tenant"
        )
    )
    return bld, a1, a2, profile, lease_a1, admin, owner1, accountant, tenant


def test_expenses_presenter_silo_scoping_counts_and_filters(
    db_session: Session, default_org, second_org
) -> None:
    (
        iam_repo,
        building_repo,
        ledger_repo,
        ingestion_repo,
        expenses_presenter,
        _,
        _,
    ) = _setup_repos(db_session)
    assert default_org.id is not None and second_org.id is not None

    bld, a1, a2, prof, _, admin, owner1, accountant, tenant = _seed_building(
        iam_repo, building_repo, org_id=default_org.id
    )
    assert bld.id and a1.id and a2.id and prof.id

    # Common charge bill (paid to provider)
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            allocation_profile_id=prof.id,
            title="DEI Common",
            category="electricity",
            payer_responsibility="tenant",
            include_in_monthly_sheet=True,
            track_settlement=False,
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 5),
            provider_paid_date=date(2026, 3, 10),
            amount_original=Decimal("100.00"),
            amount_base=Decimal("100.00"),
        )
    )
    # Future common charge bill (bill_date=None, unpaid provider)
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            title="Elevator Maintenance",
            category="elevator",
            payer_responsibility="tenant",
            include_in_monthly_sheet=True,
            track_settlement=False,
            billing_year=2026,
            billing_month=3,
            bill_date=None,
            reminder_start_date=date(2026, 3, 1),
            amount_original=Decimal("60.00"),
            amount_base=Decimal("60.00"),
        )
    )
    # Specific bills for A1 and A2
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=a1.id,
            title="A1 Plumbing",
            category="repairs",
            payer_responsibility="owner",
            include_in_monthly_sheet=False,
            track_settlement=True,
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 8),
            amount_original=Decimal("80.00"),
            amount_base=Decimal("80.00"),
        )
    )
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=a2.id,
            title="A2 Plumbing (Secret)",
            category="repairs",
            payer_responsibility="owner",
            include_in_monthly_sheet=False,
            track_settlement=True,
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 9),
            amount_original=Decimal("90.00"),
            amount_base=Decimal("90.00"),
        )
    )

    # Pending OCR job on building
    ingestion_repo.create_ingestion_job(
        BillIngestionJobRecord(
            organization_id=default_org.id,
            scope_type="building",
            scope_id=bld.id,
            source_type="camera_ocr",
            file_sha256="a" * 64,
            status="pending_review",
        )
    )

    admin_actor = ActorContext(
        user_uuid=admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="building_admin"
    )
    vm_admin = expenses_presenter.present(admin_actor, building_uuid=bld.public_uuid, year=2026, month=3)
    assert vm_admin.can_write is True
    assert vm_admin.can_write_building is True
    assert vm_admin.pending_ocr_jobs_count == 1
    assert vm_admin.future_count == 1
    assert vm_admin.unpaid_provider_count == 1
    assert vm_admin.common_charge_total == Decimal("160.00")
    assert len(vm_admin.items) == 2
    assert len(vm_admin.allocation_profiles) == 1

    # Unit owner sees common charges (read-only) + ONLY A1 specific_bill (writable)
    owner_actor = ActorContext(
        user_uuid=owner1.public_uuid, organization_uuid=default_org.public_uuid, active_role="unit_owner"
    )
    vm_owner = expenses_presenter.present(owner_actor, building_uuid=bld.public_uuid, year=2026, month=3)
    titles = {it.title for it in vm_owner.items}
    assert titles == {"DEI Common", "Elevator Maintenance", "A1 Plumbing"}
    assert "A2 Plumbing (Secret)" not in titles
    by_title = {it.title: it for it in vm_owner.items}
    assert by_title["DEI Common"].can_write is False
    assert by_title["A1 Plumbing"].can_write is True

    # Accountant is strictly read-only
    acc_actor = ActorContext(
        user_uuid=accountant.public_uuid, organization_uuid=default_org.public_uuid, active_role="accountant"
    )
    vm_acc = expenses_presenter.present(acc_actor, building_uuid=bld.public_uuid, year=2026, month=3)
    assert vm_acc.can_write is False
    assert all(not it.can_write for it in vm_acc.items)

    # Tenant & cross-org denied (Zero Enumeration)
    ten_actor = ActorContext(
        user_uuid=tenant.public_uuid, organization_uuid=default_org.public_uuid, active_role="tenant"
    )
    with pytest.raises(SiloAccessDeniedError):
        expenses_presenter.present(ten_actor, building_uuid=bld.public_uuid, year=2026, month=3)

    other_actor = ActorContext(
        user_uuid=admin.public_uuid, organization_uuid=second_org.public_uuid, active_role="building_admin"
    )
    with pytest.raises(SiloAccessDeniedError):
        expenses_presenter.present(other_actor, building_uuid=bld.public_uuid, year=2026, month=3)


def test_common_charges_presenter_live_issued_adjustment_preview_and_read_only(
    db_session: Session, default_org
) -> None:
    (
        iam_repo,
        building_repo,
        ledger_repo,
        _,
        _,
        charges_presenter,
        charges_service,
    ) = _setup_repos(db_session)
    assert default_org.id is not None

    bld, a1, a2, prof, lease_a1, admin, owner1, accountant, tenant = _seed_building(
        iam_repo, building_repo, org_id=default_org.id
    )
    assert bld.id and a1.id and a2.id and prof.id and lease_a1.id

    # Create heating (100.00) + reserve_fund (40.00, owner) in 2026-03
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            title="Heating Oil",
            category="heating_oil",
            payer_responsibility="tenant",
            include_in_monthly_sheet=True,
            track_settlement=False,
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 2),
            amount_original=Decimal("100.00"),
            amount_base=Decimal("100.00"),
        )
    )
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            title="Reserve Fund",
            category="reserve_fund",
            payer_responsibility="owner",
            include_in_monthly_sheet=True,
            track_settlement=False,
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 2),
            amount_original=Decimal("40.00"),
            amount_base=Decimal("40.00"),
        )
    )

    admin_actor = ActorContext(
        user_uuid=admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="building_admin"
    )
    # 1. Live preview before persisting
    preview_vm = charges_presenter.present(admin_actor, building_uuid=bld.public_uuid, year=2026, month=3)
    assert preview_vm.is_persisted is False
    assert preview_vm.statement_status == "preview"
    assert preview_vm.can_write is True
    assert preview_vm.total_amount == Decimal("140.00")
    assert preview_vm.utilities_table_pdf_url == f"/api/v2/buildings/{bld.public_uuid}/pdf/utilities-table?year=2026&month=3"
    rows_by_name = {r.apartment_name: r for r in preview_vm.apartments}
    assert rows_by_name["A1"].occupancy_code == "Α"
    assert rows_by_name["A1"].notice_pdf_url == f"/api/v2/leases/{lease_a1.public_uuid}/pdf/notice?year=2026&month=3"
    assert rows_by_name["A2"].occupancy_code == "Κ"
    assert rows_by_name["A2"].is_closed_owner_30pct is True
    assert rows_by_name["A1"].reserve_fund_charge == Decimal("20.00")

    # 2. Calculate & issue statement, then add a late bill -> adjustment_preview appears!
    calc_view = charges_service.calculate_statement(admin_actor, building_uuid=bld.public_uuid, year=2026, month=3)
    charges_service.issue_statement(admin_actor, statement_uuid=calc_view.statement.public_uuid)

    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            title="Late Water Bill",
            category="water",
            payer_responsibility="tenant",
            include_in_monthly_sheet=True,
            track_settlement=False,
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 25),
            amount_original=Decimal("50.00"),
            amount_base=Decimal("50.00"),
        )
    )
    issued_vm = charges_presenter.present(admin_actor, building_uuid=bld.public_uuid, year=2026, month=3)
    assert issued_vm.is_persisted is True
    assert issued_vm.statement_status == "issued"
    assert issued_vm.has_adjustment_deltas is True
    assert all(p.transfer_kind == "debit_expense" and p.delta > Decimal("0.00") for p in issued_vm.adjustment_preview)

    # 3. Unit owner sees ONLY their own apartment and is strictly Read-Only
    owner_actor = ActorContext(
        user_uuid=owner1.public_uuid, organization_uuid=default_org.public_uuid, active_role="unit_owner"
    )
    owner_vm = charges_presenter.present(owner_actor, building_uuid=bld.public_uuid, year=2026, month=3)
    assert owner_vm.can_write is False
    assert [r.apartment_name for r in owner_vm.apartments] == ["A1"]
    assert all(a.apartment_name == "A1" for a in owner_vm.assessments)

    # 4. Accountant is strictly Read-Only; Tenant is denied
    acc_actor = ActorContext(
        user_uuid=accountant.public_uuid, organization_uuid=default_org.public_uuid, active_role="accountant"
    )
    acc_vm = charges_presenter.present(acc_actor, building_uuid=bld.public_uuid, year=2026, month=3)
    assert acc_vm.can_write is False

    ten_actor = ActorContext(
        user_uuid=tenant.public_uuid, organization_uuid=default_org.public_uuid, active_role="tenant"
    )
    with pytest.raises(SiloAccessDeniedError):
        charges_presenter.present(ten_actor, building_uuid=bld.public_uuid, year=2026, month=3)
