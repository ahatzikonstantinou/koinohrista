"""Unit, 3-Silo security, and §9 projection tests for ExpensesPresenter & CommonChargesPresenter."""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session

from app.domain.building import (
    ApartmentOccupancyPeriodRecord,
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    MeterReadingSnapshotRecord,
    OilTankBalanceRecord,
    OilTankSettlementRecord,
    SubmeterParticipantRecord,
    SubmeterRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamUserRecord, IamUserRoleRecord
from app.domain.ingestion import BillIngestionJobRecord
from app.domain.ledger import (
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    ProviderPaymentRecord,
)
from app.iam.interfaces import ActorContext, SiloAccessDeniedError
from app.iam.policy_engine import SiloPolicyEngine
from app.presenters.common_charges_presenter import CommonChargesPresenter
from app.presenters.expenses_presenter import ExpensesPresenter
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ingestion_repo import SQLAlchemyIngestionRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.services.common_charges_service import CommonChargesService

_ISSUED_AT = datetime(2026, 3, 5, 10, 0, tzinfo=timezone.utc)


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
        ApartmentRecord(organization_id=org_id, building_id=bld.id, name="A1", floor="1")
    )
    a2 = building_repo.create_apartment(
        ApartmentRecord(organization_id=org_id, building_id=bld.id, name="A2", floor="2")
    )
    assert a1.id is not None and a2.id is not None

    profile = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="General 50/50",
            allocation_method="per_mill",
            default_collection_mode="common_charges",
            is_default=True,
        )
    )
    assert profile.id is not None
    building_repo.replace_allocation_profile_shares(
        profile.id,
        [
            AllocationProfileShareRecord(
                profile_id=profile.id, apartment_id=a1.id, share_value=Decimal("500.0000")
            ),
            AllocationProfileShareRecord(
                profile_id=profile.id, apartment_id=a2.id, share_value=Decimal("500.0000")
            ),
        ],
        organization_id=org_id,
    )

    admin = iam_repo.create_user(IamUserRecord(email="badmin@example.com"))
    owner1 = iam_repo.create_user(IamUserRecord(email="owner1@example.com"))
    accountant = iam_repo.create_user(IamUserRecord(email="acc@example.com"))
    tenant = iam_repo.create_user(IamUserRecord(email="ten@example.com"))
    assert admin.id and owner1.id and accountant.id and tenant.id

    uo1 = building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=a1.id,
            owner_name="Owner One",
            user_id=owner1.id,
            ownership_share_pct=Decimal("100.00"),
        )
    )
    uo2 = building_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=org_id,
            apartment_id=a2.id,
            owner_name="Owner Two",
            ownership_share_pct=Decimal("100.00"),
        )
    )
    building_repo.create_occupancy_period(ApartmentOccupancyPeriodRecord(
        organization_id=org_id, building_id=a1.building_id, apartment_id=a1.id,
        valid_from=date(2026, 1, 1), occupant_display_name="Tenant One",
    ))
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
    assert uo1.id and uo2.id and lease_a1.id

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
    return bld, a1, a2, profile, lease_a1, uo1, uo2, admin, owner1, accountant, tenant


def test_expenses_presenter_silo_scoping_provider_payables_and_filters(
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

    bld, a1, a2, prof, _, uo1, uo2, admin, owner1, accountant, tenant = _seed_building(
        iam_repo, building_repo, org_id=default_org.id
    )
    assert bld.id and a1.id and a2.id and prof.id and uo1.id and uo2.id

    # Issued common_charges bill with partial provider payment (70 paid, 30 payable)
    dei = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            allocation_profile_id=prof.id,
            title="DEI Common",
            payer_responsibility="tenant",
            collection_mode="common_charges",
            status="issued",
            issued_at=_ISSUED_AT,
            silo="building",
            beneficiary_type="building",
            provider_name="DEI",
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 5),
            amount_original=Decimal("100.00"),
            amount_base=Decimal("100.00"),
        )
    )
    assert dei.id is not None
    ledger_repo.record_provider_payment(
        ProviderPaymentRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            expense_bill_id=dei.id,
            amount=Decimal("70.00"),
            currency="EUR",
            payment_date=date(2026, 3, 10),
            payment_method="bank_transfer",
            funding_source="building_bank",
        )
    )

    # Draft future common_charges bill (unpaid provider)
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            title="Elevator Maintenance",
            payer_responsibility="tenant",
            collection_mode="common_charges",
            status="draft",
            silo="building",
            beneficiary_type="building",
            billing_year=2026,
            billing_month=3,
            bill_date=None,
            reminder_start_date=date(2026, 3, 1),
            amount_original=Decimal("60.00"),
            amount_base=Decimal("60.00"),
        )
    )

    # Ownership-silo standalone bills for A1 and A2
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=a1.id,
            title="A1 Plumbing",
            payer_responsibility="owner",
            collection_mode="standalone",
            status="issued",
            issued_at=_ISSUED_AT,
            silo="ownership",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=uo1.id,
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
            payer_responsibility="owner",
            collection_mode="standalone",
            status="issued",
            issued_at=_ISSUED_AT,
            silo="ownership",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=uo2.id,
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
    assert vm_admin.draft_count == 1
    assert vm_admin.issued_count == 1
    assert vm_admin.unpaid_provider_count == 2
    assert vm_admin.common_charges_total == Decimal("160.00")
    assert vm_admin.standalone_total == Decimal("0.00")
    assert vm_admin.total_provider_paid == Decimal("70.00")
    assert vm_admin.total_provider_balance_due == Decimal("90.00")
    assert len(vm_admin.items) == 2
    assert len(vm_admin.allocation_profiles) == 1
    assert vm_admin.allocation_profiles[0].default_collection_mode == "common_charges"

    admin_by_title = {it.title: it for it in vm_admin.items}
    dei_vm = admin_by_title["DEI Common"]
    assert dei_vm.collection_mode == "common_charges"
    assert dei_vm.status == "issued"
    assert dei_vm.allocation_method == "per_mill"
    assert dei_vm.provider_name == "DEI"
    assert dei_vm.provider_paid_amount == Decimal("70.00")
    assert dei_vm.provider_balance_due == Decimal("30.00")
    assert dei_vm.provider_payment_status == "partially_paid"
    assert dei_vm.provider_payments_count == 1
    assert not hasattr(dei_vm, "category")
    assert not hasattr(dei_vm, "include_in_monthly_sheet")
    assert not hasattr(dei_vm, "track_settlement")

    # Unit owner sees common charges (read-only) + ONLY A1 ownership standalone bill (writable)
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
    assert by_title["A1 Plumbing"].silo == "ownership"
    assert by_title["A1 Plumbing"].beneficiary_type == "unit_owner"

    # Collection mode filter
    vm_standalone = expenses_presenter.present(
        owner_actor, building_uuid=bld.public_uuid, year=2026, month=3, collection_mode="standalone"
    )
    assert [it.title for it in vm_standalone.items] == ["A1 Plumbing"]

    # Status filter
    vm_draft = expenses_presenter.present(
        admin_actor, building_uuid=bld.public_uuid, year=2026, month=3, status="draft"
    )
    assert [it.title for it in vm_draft.items] == ["Elevator Maintenance"]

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

    bld, a1, a2, prof, lease_a1, _, _, admin, owner1, accountant, tenant = _seed_building(
        iam_repo, building_repo, org_id=default_org.id
    )
    assert bld.id and a1.id and a2.id and prof.id and lease_a1.id

    # Issued common_charges bills: general (100.00) + reserve_fund origin (40.00, owner)
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            allocation_profile_id=prof.id,
            title="Common Electricity",
            payer_responsibility="tenant",
            collection_mode="common_charges",
            status="issued",
            issued_at=_ISSUED_AT,
            silo="building",
            beneficiary_type="building",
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
            allocation_profile_id=prof.id,
            title="Reserve Fund",
            payer_responsibility="owner",
            collection_mode="common_charges",
            status="issued",
            issued_at=_ISSUED_AT,
            silo="building",
            beneficiary_type="building",
            origin_type="reserve_fund",
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 2),
            amount_original=Decimal("40.00"),
            amount_base=Decimal("40.00"),
        )
    )
    # Draft common_charges bill MUST be excluded
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            title="Draft Water",
            payer_responsibility="tenant",
            collection_mode="common_charges",
            status="draft",
            silo="building",
            beneficiary_type="building",
            billing_year=2026,
            billing_month=3,
            amount_original=Decimal("99.00"),
            amount_base=Decimal("99.00"),
        )
    )
    # Standalone issued bill MUST be excluded from monthly sheet
    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=a1.id,
            title="Standalone Gas",
            payer_responsibility="tenant",
            collection_mode="standalone",
            status="issued",
            issued_at=_ISSUED_AT,
            silo="building",
            beneficiary_type="building",
            billing_year=2026,
            billing_month=3,
            amount_original=Decimal("120.00"),
            amount_base=Decimal("120.00"),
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
    assert len(preview_vm.bill_lines) == 2
    assert all(ln.collection_mode == "common_charges" for ln in preview_vm.bill_lines)
    assert all(ln.allocation_profile_uuid == prof.public_uuid for ln in preview_vm.bill_lines)
    assert not any(hasattr(ln, "category") for ln in preview_vm.bill_lines)
    assert preview_vm.utilities_table_pdf_url == f"/api/v2/buildings/{bld.public_uuid}/pdf/utilities-table?year=2026&month=3"
    rows_by_name = {r.apartment_name: r for r in preview_vm.apartments}
    assert rows_by_name["A1"].occupancy_code == "Α"
    assert rows_by_name["A1"].notice_pdf_url is None
    assert rows_by_name["A1"].lease_uuid is None
    assert rows_by_name["A2"].occupancy_code == "Κ"
    assert rows_by_name["A2"].is_closed_owner_30pct is True
    assert rows_by_name["A1"].reserve_fund_charge == Decimal("20.00")

    # 2. Calculate & issue statement, then add a late issued correction bill -> adjustment_preview appears!
    calc_view = charges_service.calculate_statement(admin_actor, building_uuid=bld.public_uuid, year=2026, month=3)
    charges_service.issue_statement(admin_actor, statement_uuid=calc_view.statement.public_uuid)

    ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            allocation_profile_id=prof.id,
            title="Late Water Bill",
            payer_responsibility="tenant",
            collection_mode="common_charges",
            status="issued",
            issued_at=_ISSUED_AT,
            silo="building",
            beneficiary_type="building",
            origin_type="correction",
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
    assert any(ln.is_adjustment_debit and ln.origin_type == "correction" for ln in issued_vm.bill_lines)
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


def test_expenses_presenter_exposes_only_editable_linked_oil_settlement(db_session: Session, default_org) -> None:
    iam, buildings, ledger, _, presenter, _, _ = _setup_repos(db_session)
    bld, apt, _, _, lease, _, _, admin, owner, _, _ = _seed_building(iam, buildings, org_id=default_org.id)
    actor = ActorContext(user_uuid=admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="building_admin")
    owner_actor = ActorContext(user_uuid=owner.public_uuid, organization_uuid=default_org.public_uuid, active_role="unit_owner")
    bill = ledger.create_expense_bill(ExpenseBillRecord(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id, lease_id=lease.id,
        title="Oil", collection_mode="standalone", status="issued", issued_at=_ISSUED_AT,
        origin_type="oil_move_in", billing_year=2026, billing_month=3, bill_date=_ISSUED_AT.date(),
        amount_base=Decimal("70.00"),
    ))

    def item(context):
        return presenter.present(context, building_uuid=bld.public_uuid, year=2026, month=3).items[0]

    assert item(actor).oil_settlement_uuid is None
    tank = buildings.record_oil_tank_balance(OilTankBalanceRecord(
        organization_id=default_org.id, building_id=bld.id, measured_at=_ISSUED_AT, liters=Decimal("100"),
    ))
    settlement = buildings.create_oil_tank_settlement(OilTankSettlementRecord(
        organization_id=default_org.id, building_id=bld.id, apartment_id=apt.id, lease_id=lease.id,
        oil_tank_balance_id=tank.id, expense_bill_id=bill.id, settlement_type="move_in",
        settlement_date=_ISSUED_AT.date(), remaining_liters=Decimal("100"), share_pct=Decimal("50"),
    ))
    assert item(actor).oil_settlement_uuid == settlement.public_uuid
    assert item(owner_actor).oil_settlement_uuid is None


def test_expenses_presenter_allocations_meter_bases_direction_and_manual_override(
    db_session: Session, default_org
) -> None:
    (
        iam_repo,
        building_repo,
        ledger_repo,
        _,
        expenses_presenter,
        _,
        _,
    ) = _setup_repos(db_session)
    assert default_org.id is not None

    bld, a1, _, _, lease_a1, uo1, _, admin, owner1, _, _ = _seed_building(
        iam_repo, building_repo, org_id=default_org.id
    )
    assert bld.id and a1.id and lease_a1.id and uo1.id

    lp1 = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease_a1.id,
            payer_name="Roommate A",
            payer_role="primary_tenant",
            charge_category="oil",
            split_type="percentage",
            split_value=Decimal("60.00"),
        )
    )
    lp2 = building_repo.create_lease_payer(
        LeasePayerRecord(
            organization_id=default_org.id,
            lease_id=lease_a1.id,
            payer_name="Roommate B",
            payer_role="co_tenant",
            charge_category="oil",
            split_type="percentage",
            split_value=Decimal("40.00"),
        )
    )
    assert lp1.id and lp2.id

    # Submeter profile + initial baseline + reading snapshot for a metered bill
    sub_prof = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            name="Natural Gas",
            allocation_method="submeter",
            default_collection_mode="standalone",
        )
    )
    assert sub_prof.id is not None
    building_repo.replace_submeter_participants(
        sub_prof.id,
        [
            SubmeterParticipantRecord(
                profile_id=sub_prof.id,
                apartment_id=a1.id,
            )
        ],
        organization_id=default_org.id,
    )
    meter = building_repo.create_submeter(
        SubmeterRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=a1.id,
            profile_id=sub_prof.id,
            meter_code="GAS-A1",
            unit="m3",
            initial_reading=Decimal("100.000"),
            initial_reading_date=date(2026, 3, 1),
        )
    )
    assert meter.id is not None
    base_snap = building_repo.create_meter_reading_snapshot(
        MeterReadingSnapshotRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=a1.id,
            meter_id=meter.id,
            expense_bill_id=None,
            base_reading_id=None,
            reading_date=date(2026, 3, 1),
            current_reading=Decimal("100.000"),
            reading_type="initial",
            unit="m3",
            is_frozen=True,
        )
    )
    assert base_snap.id is not None

    bill = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=a1.id,
            lease_id=lease_a1.id,
            title="Oil Move-Out Refund",
            payer_responsibility="tenant",
            collection_mode="standalone",
            status="issued",
            issued_at=datetime(2026, 4, 10, 9, 0, tzinfo=timezone.utc),
            silo="ownership",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=uo1.id,
            entry_direction="refund",
            origin_type="oil_move_out",
            manual_override=True,
            billing_year=2026,
            billing_month=4,
            bill_date=date(2026, 4, 10),
            amount_original=Decimal("100.00"),
            amount_base=Decimal("100.00"),
        )
    )
    assert bill.id is not None

    gas_bill = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            allocation_profile_id=sub_prof.id,
            title="Natural Gas Standalone",
            payer_responsibility="tenant",
            collection_mode="standalone",
            status="issued",
            issued_at=datetime(2026, 4, 10, 9, 0, tzinfo=timezone.utc),
            silo="building",
            beneficiary_type="building",
            billing_year=2026,
            billing_month=4,
            bill_date=date(2026, 4, 10),
            amount_original=Decimal("75.00"),
            amount_base=Decimal("75.00"),
        )
    )
    assert gas_bill.id is not None

    read_snap = building_repo.create_meter_reading_snapshot(
        MeterReadingSnapshotRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            apartment_id=a1.id,
            meter_id=meter.id,
            expense_bill_id=gas_bill.id,
            base_reading_id=base_snap.id,
            reading_date=date(2026, 4, 10),
            current_reading=Decimal("125.000"),
            reading_type="settlement",
            unit="m3",
            is_frozen=True,
        )
    )
    assert read_snap.id is not None

    ledger_repo.replace_expense_allocations_for_bill(
        gas_bill.id,
        [
            ExpenseAllocationRecord(
                organization_id=default_org.id,
                building_id=bld.id,
                expense_bill_id=gas_bill.id,
                apartment_id=a1.id,
                lease_id=lease_a1.id,
                lease_payer_id=lp1.id,
                payer_responsibility="tenant",
                payer_name="Roommate A",
                share_pct=Decimal("100.00"),
                currency="EUR",
                collection_mode="standalone",
                beneficiary_type="building",
                meter_reading_snapshot_id=read_snap.id,
                amount_due=Decimal("75.00"),
                amount_paid=Decimal("0.00"),
                status="unpaid",
            )
        ],
        organization_id=default_org.id,
    )

    ledger_repo.replace_expense_allocations_for_bill(
        bill.id,
        [
            ExpenseAllocationRecord(
                organization_id=default_org.id,
                building_id=bld.id,
                expense_bill_id=bill.id,
                apartment_id=a1.id,
                lease_id=lease_a1.id,
                lease_payer_id=lp1.id,
                payer_responsibility="tenant",
                payer_name="Roommate A",
                share_pct=Decimal("60.00"),
                currency="EUR",
                collection_mode="standalone",
                beneficiary_type="unit_owner",
                beneficiary_unit_owner_id=uo1.id,
                amount_due=Decimal("60.00"),
                amount_paid=Decimal("20.00"),
                status="partially_paid",
            ),
            ExpenseAllocationRecord(
                organization_id=default_org.id,
                building_id=bld.id,
                expense_bill_id=bill.id,
                apartment_id=a1.id,
                lease_id=lease_a1.id,
                lease_payer_id=lp2.id,
                payer_responsibility="tenant",
                payer_name="Roommate B",
                share_pct=Decimal("40.00"),
                currency="EUR",
                collection_mode="standalone",
                beneficiary_type="unit_owner",
                beneficiary_unit_owner_id=uo1.id,
                amount_due=Decimal("40.00"),
                amount_paid=Decimal("0.00"),
                status="unpaid",
            ),
        ],
        organization_id=default_org.id,
    )

    owner_actor = ActorContext(
        user_uuid=owner1.public_uuid, organization_uuid=default_org.public_uuid, active_role="unit_owner"
    )
    vm = expenses_presenter.present(owner_actor, building_uuid=bld.public_uuid, year=2026, month=4)
    owner_by_title = {it.title: it for it in vm.items}
    assert set(owner_by_title.keys()) == {"Oil Move-Out Refund", "Natural Gas Standalone"}
    assert owner_by_title["Natural Gas Standalone"].can_write is False
    item = owner_by_title["Oil Move-Out Refund"]
    assert item.can_write is True
    assert item.lease_uuid == lease_a1.public_uuid
    assert item.entry_direction == "refund"
    assert item.origin_type == "oil_move_out"
    assert item.manual_override is True
    assert item.desync_warning == "manual_override_desynced"
    assert len(item.allocations) == 2
    by_payer = {a.lease_payer_uuid: a for a in item.allocations}
    assert by_payer[lp1.public_uuid].amount_due == Decimal("60.00")
    assert by_payer[lp1.public_uuid].paid_amount == Decimal("20.00")
    assert by_payer[lp1.public_uuid].balance_due == Decimal("40.00")
    assert by_payer[lp2.public_uuid].amount_due == Decimal("40.00")
    assert by_payer[lp2.public_uuid].balance_due == Decimal("40.00")

    # Building common_charges cost-breakdown lines omit direct receipt fields
    cc_bill = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=bld.id,
            title="Common Cleaning",
            payer_responsibility="tenant",
            collection_mode="common_charges",
            status="issued",
            issued_at=datetime(2026, 4, 1, 9, 0, tzinfo=timezone.utc),
            silo="building",
            beneficiary_type="building",
            billing_year=2026,
            billing_month=4,
            bill_date=date(2026, 4, 1),
            amount_original=Decimal("50.00"),
            amount_base=Decimal("50.00"),
        )
    )
    assert cc_bill.id is not None
    ledger_repo.replace_expense_allocations_for_bill(
        cc_bill.id,
        [
            ExpenseAllocationRecord(
                organization_id=default_org.id,
                building_id=bld.id,
                expense_bill_id=cc_bill.id,
                apartment_id=a1.id,
                lease_id=lease_a1.id,
                lease_payer_id=lp1.id,
                payer_responsibility="tenant",
                payer_name="Roommate A",
                share_pct=Decimal("100.00"),
                currency="EUR",
                collection_mode="common_charges",
                beneficiary_type="building",
                amount_due=Decimal("50.00"),
                amount_paid=Decimal("0.00"),
                status="unpaid",
            )
        ],
        organization_id=default_org.id,
    )
    admin_actor = ActorContext(
        user_uuid=admin.public_uuid, organization_uuid=default_org.public_uuid, active_role="building_admin"
    )
    vm_admin = expenses_presenter.present(admin_actor, building_uuid=bld.public_uuid, year=2026, month=4)
    admin_by_title = {it.title: it for it in vm_admin.items}
    assert set(admin_by_title.keys()) == {"Common Cleaning", "Natural Gas Standalone"}
    cost_line = admin_by_title["Common Cleaning"].allocations[0]
    assert cost_line.collection_mode == "common_charges"
    assert cost_line.paid_amount is None
    assert cost_line.balance_due is None
    assert cost_line.status is None
    gas_vm = admin_by_title["Natural Gas Standalone"]
    assert gas_vm.allocation_method == "submeter"
    assert len(gas_vm.meter_bases) == 1
    basis = gas_vm.meter_bases[0]
    assert basis.meter_code == "GAS-A1"
    assert basis.current_reading == Decimal("125.000")
    assert basis.base_reading_value == Decimal("100.000")
    assert basis.base_reading_date == date(2026, 3, 1)
    assert gas_vm.allocations[0].meter_reading_snapshot_uuid == read_snap.public_uuid
