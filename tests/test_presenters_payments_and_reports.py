"""Unit, 3-Silo security, and AST purity tests for PaymentsPresenter & ReportsPresenter."""

from __future__ import annotations

import ast
from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.iam import IamAuditLogRecord, IamUserRecord, IamUserRoleRecord
from app.domain.ledger import (
    ActualPayerRef,
    AdvanceCommitmentRecord,
    AdvanceRequestRecord,
    CommonChargeAssessmentRecord,
    CreditEntryRecord,
    CreditSourceRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    FinancialRelationshipKey,
    InterSiloSettlementRecord,
    PaymentAllocationRecord,
    PaymentRecord,
    ReceivableTargetRef,
    ReversalEntryRecord,
)
from app.domain.rent import RentChargeBeneficiaryRecord, RentChargePayerRecord, RentChargeRecord, RentSettlementRecord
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
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.repositories.iam_repo import SQLAlchemyIAMRepository
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository

MAX_LINES = 500

def _setup(db_session: Session):
    iam_repo = SQLAlchemyIAMRepository(db_session)
    building_repo = SQLAlchemyBuildingRepository(db_session)
    ledger_repo = SQLAlchemyLedgerRepository(db_session)
    finance_repo = SQLAlchemyFinanceRepository(db_session)
    policy_engine = SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo)
    payments_presenter = PaymentsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        finance_repo=finance_repo,
        policy_engine=policy_engine,
    )
    reports_presenter = ReportsPresenter(
        iam_repo=iam_repo,
        building_repo=building_repo,
        ledger_repo=ledger_repo,
        rent_repo=SQLAlchemyRentRepository(db_session),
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

    # Bills: 2 issued common-charge bills (Jan via profile, Feb direct) + 1 issued private ownership bill on A1 (Jan 2026)
    prof_common = building_repo.create_allocation_profile(
        AllocationProfileRecord(
            organization_id=org_id,
            building_id=bld.id,
            name="Common Charges",
            allocation_method="per_mill",
            default_collection_mode="common_charges",
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=a1.id, share_value=Decimal("500.0000")),
                AllocationProfileShareRecord(apartment_id=a2.id, share_value=Decimal("500.0000")),
            ),
        )
    )
    assert prof_common.id is not None

    bill_jan_elec = ledger_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id,
            building_id=bld.id,
            allocation_profile_id=prof_common.id,
            title="DEI Common Jan",
            category="legacy_ignored_category",
            billing_year=2026,
            billing_month=1,
            bill_date=date(2026, 1, 10),
            amount_base=Decimal("200.00"),
            collection_mode="common_charges",
            status="issued",
            silo="building",
            origin_type="manual",
            issued_at=datetime(2026, 1, 10, 10, 0, tzinfo=timezone.utc),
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
            collection_mode="common_charges",
            status="issued",
            silo="building",
            origin_type="manual",
            issued_at=datetime(2026, 2, 10, 10, 0, tzinfo=timezone.utc),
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
            collection_mode="standalone",
            status="issued",
            silo="ownership",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=owner1.id,
            issued_at=datetime(2026, 1, 15, 10, 0, tzinfo=timezone.utc),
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
            payment_domain="rent",
            verification_status="verified",
            reference_code="REF-RENT-A1",
        )
    )
    assert pmt_rent_a1.id is not None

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
            payment_domain="private_bill",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=owner1.id,
            verification_status="pending_review",
        )
    )
    assert pmt_spec_a1.id is not None
    ledger_repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=org_id,
            payment_id=pmt_spec_a1.id,
            payment_domain="private_bill",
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
    assert by_uuid[data["pmt_cc_a1"].public_uuid].payment_domain == "common_charges"
    assert by_uuid[data["pmt_cc_a1"].public_uuid].receipt_pdf_url == f"/api/v2/payments/{data['pmt_cc_a1'].public_uuid}/pdf/receipt"
    assert by_uuid[data["pmt_cc_a1"].public_uuid].can_verify is False
    assert by_uuid[data["pmt_cc_a2_pending"].public_uuid].can_verify is True
    assert by_uuid[data["pmt_cc_a2_pending"].public_uuid].is_pending is True
    assert by_uuid[data["pmt_cc_a2_pending"].public_uuid].receipt_pdf_url is None
    assert by_uuid[data["pmt_cc_a2_pending"].public_uuid].capabilities.can_verify is True
    assert by_uuid[data["pmt_cc_a1"].public_uuid].allocations[0].billing_year == 2026
    assert by_uuid[data["pmt_cc_a1"].public_uuid].allocations[0].billing_month == 1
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


def test_payments_history_resolves_unlinked_common_charge_payer_in_billed_month(db_session: Session, default_org):
    iam_repo, building_repo, ledger_repo, presenter, _ = _setup(db_session)
    finance_repo = SQLAlchemyFinanceRepository(db_session)
    org_id = default_org.id
    data = _seed_scenario(iam_repo, building_repo, ledger_repo, org_id=org_id, org_uuid=default_org.public_uuid)
    apt = data["a1"]
    building = data["building"]
    former_lease = building_repo.list_leases_for_apartment(apt.id, organization_id=org_id)[0]
    building_repo.update_lease(
        replace(former_lease, end_date=date(2026, 1, 31), is_active=False), organization_id=org_id,
    )
    building_repo.create_lease(
        LeaseRecord(organization_id=org_id, apartment_id=apt.id, tenant_name="New Tenant", start_date=date(2026, 2, 1)),
    )
    payment_uuid = str(uuid4())
    payment = ledger_repo.create_payment(PaymentRecord(
        organization_id=org_id,
        building_id=building.id,
        apartment_id=apt.id,
        public_uuid=payment_uuid,
        payer_type="tenant",
        payment_date=date(2026, 2, 10),
        payment_method="bank_transfer",
        amount_base=Decimal("10.00"),
        reference_code=f"CC-202601-{payment_uuid}",
    ))
    statement = ledger_repo.get_or_create_statement(building.id, 2026, 3, organization_id=org_id)
    assessment = ledger_repo.create_assessment(CommonChargeAssessmentRecord(
        organization_id=org_id, statement_id=statement.id, apartment_id=apt.id,
        payer_responsibility="tenant", amount_due=Decimal("9.00"),
    ))
    ledger_repo.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id,
        payment_id=payment.id,
        target_type="common_charge_assessment",
        common_charge_assessment_id=assessment.id,
        billing_year=2026,
        billing_month=3,
        allocated_amount=Decimal("10.00"),
    ))

    history = presenter.present(
        data["admin"], building_uuid=building.public_uuid, year=2026, month=2,
        as_of=datetime(2026, 2, 15, tzinfo=timezone.utc),
    )
    item = next(item for item in history.items if item.public_uuid == payment.public_uuid)
    assert item.payer_name == "Tenant One"
    assert item.lease_uuid is None
    assert item.lease_payer_uuid is None

    relationship = FinancialRelationshipKey(
        organization_id=org_id, building_id=building.id, apartment_id=apt.id,
        payer_responsibility="tenant", payer_role="tenant", silo="building",
        beneficiary_type="building", beneficiary_id=building.id,
    )
    installment_uuid = str(uuid4())
    installment = ledger_repo.create_payment(PaymentRecord(
        organization_id=org_id, building_id=building.id, apartment_id=apt.id,
        public_uuid=installment_uuid, payment_date=date(2026, 2, 12), amount_base=Decimal("4.00"),
        reference_code=f"CC-202601-{installment_uuid}",
    ))
    ledger_repo.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id, payment_id=installment.id, allocated_amount=Decimal("4.00"),
        common_charge_assessment_id=assessment.id, billing_year=2026, billing_month=3,
    ))
    reissue = finance_repo.create_credit_source(CreditSourceRecord(
        organization_id=org_id, relationship=relationship, source_type="overpayment",
        original_amount=Decimal("5.00"), effective_date=date(2026, 2, 20),
        idempotency_key=f"reissue_overpayment:{statement.public_uuid}:v2:{assessment.public_uuid}",
    ))
    other_payment = ledger_repo.create_payment(PaymentRecord(
        organization_id=org_id, building_id=building.id, apartment_id=apt.id,
        payment_date=date(2026, 2, 15), amount_base=Decimal("6.00"),
        actual_payer=ActualPayerRef(display_name="Family Member", party_kind="third_party"),
    ))
    linked_credit = finance_repo.create_credit_source(CreditSourceRecord(
        organization_id=org_id, relationship=relationship, source_type="overpayment",
        original_amount=Decimal("3.00"), effective_date=other_payment.payment_date,
        payment_id=other_payment.id,
    ))

    def credit_rows():
        view = presenter.present(data["admin"], building_uuid=building.public_uuid, year=2026, month=4)
        assert not {payment.public_uuid, other_payment.public_uuid} & {item.public_uuid for item in view.items}
        return {source.public_uuid: source for summary in view.credit_summaries for source in summary.sources}

    sources = credit_rows()
    assert sources[reissue.public_uuid].payment_payer_name == "Tenant One"
    assert sources[linked_credit.public_uuid].payment_payer_name == "Family Member"
    for source in sources.values():
        assert source.payer_name == ""
        assert source.lease_uuid is None
        assert source.lease_payer_uuid is None

    ledger_repo.create_payment_allocation(PaymentAllocationRecord(
        organization_id=org_id, payment_id=other_payment.id, allocated_amount=Decimal("3.00"),
        common_charge_assessment_id=assessment.id, billing_year=2026, billing_month=3,
    ))
    assert credit_rows()[reissue.public_uuid].payment_payer_name is None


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
    assert vm_jan.total_payments_collected == Decimal("0.00")
    assert vm_jan.cash_receipts == ()
    assert vm_jan.total_outstanding_balance == Decimal("100.00")
    assert vm_jan.collection_rate_percent == Decimal("50.00")
    assert vm_jan.export_xlsx_url == f"/api/v2/export/xlsx?building_uuid={data['building'].public_uuid}&year=2026&month=1"
    assert [(c.category, c.group_type, c.total_amount, c.share_percent) for c in vm_jan.expenses_by_category] == [
        ("Common Charges", "profile", Decimal("200.00"), Decimal("100.00"))
    ]
    assert vm_jan.expenses_by_profile == vm_jan.expenses_by_category
    assert [t.currency for t in vm_jan.totals_by_currency] == ["EUR"]
    assert vm_jan.totals_by_currency[0].total_expenses == Decimal("200.00")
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
    cash, = vm_year.cash_receipts
    assert (cash.month, cash.collected) == (2, Decimal("100.00"))
    assert [(c.category, c.group_type) for c in vm_year.expenses_by_category] == [
        ("Common Charges", "profile"),
        ("direct", "direct"),
    ]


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
    # January includes the rent receipt. Common charges were received in February.
    assert vm_owner.total_payments_collected == Decimal("600.00")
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


def test_reports_separate_rent_cycles_from_cash_by_payment_date(db_session: Session, default_org):
    iam, buildings, ledger, _, reports = _setup(db_session)
    org_id = default_org.id
    data = _seed_scenario(iam, buildings, ledger, org_id=org_id, org_uuid=default_org.public_uuid)
    rent = SQLAlchemyRentRepository(db_session)
    lease_id = data["pmt_rent_a1"].lease_id
    payer_id = data["pmt_rent_a1"].lease_payer_id
    owner, = buildings.list_unit_owners_for_apartment(data["a1"].id, organization_id=org_id)

    october = rent.create_rent_charge(RentChargeRecord(
        org_id, lease_id, date(2026, 10, 15), date(2026, 11, 15),
        Decimal("100.543"), Decimal("100.543"), currency="KWD",
    ))
    share = rent.create_charge_payer(RentChargePayerRecord(org_id, october.id, payer_id, october.amount_due))
    right = rent.create_charge_beneficiary(RentChargeBeneficiaryRecord(
        org_id, october.id, owner.id, october.amount_due, "full_ownership",
    ))
    november = rent.create_rent_charge(RentChargeRecord(
        org_id, lease_id, date(2026, 11, 15), date(2026, 12, 15), Decimal("600"), Decimal("600"),
    ))
    historical_share = rent.create_charge_payer(
        RentChargePayerRecord(org_id, november.id, payer_id, november.amount_due)
    )
    now = datetime(2026, 12, 20, tzinfo=timezone.utc)
    rent.create_settlement(RentSettlementRecord(
        org_id, historical_share.id, Decimal("600"), "historical", "historical coverage", now,
    ))
    rent.create_settlement(RentSettlementRecord(
        org_id, share.id, Decimal("-0.001"), "correction", "rent correction", now,
    ))

    for status in ("verified", "pending_review", "rejected"):
        payment = ledger.create_payment(PaymentRecord(
            org_id, data["building"].id, data["a1"].id, date(2026, 12, 5), Decimal("42.125"),
            payment_domain="rent", lease_id=lease_id, lease_payer_id=payer_id,
            currency_original="KWD", amount_original=Decimal("42.125"), base_currency="KWD",
            verification_status=status,
        ))
        allocation = ledger.create_payment_allocation(PaymentAllocationRecord(
            org_id, payment.id, Decimal("40.123"), target_type="rent", payment_domain="rent",
            lease_payer_id=payer_id, rent_charge_payer_id=share.id, billing_year=2026, billing_month=10,
        ))
        if status == "verified":
            iam.append_audit_log(IamAuditLogRecord(
                org_id, "payment.created", "payment", entity_uuid=payment.public_uuid,
                new_value_json={"payment_snapshot": {"verification_status": status, "allocations": [{
                    "public_uuid": allocation.public_uuid, "target_uuid": october.public_uuid,
                    "beneficiary_amounts": {right.public_uuid: "40.123"},
                }]}},
            ))

    def report(month=None, *, actor=data["owner1"], apartment_uuid=None):
        return reports.present(
            actor, building_uuid=data["building"].public_uuid, year=2026,
            scope="year" if month is None else "period", month=month, as_of=now, apartment_uuid=apartment_uuid,
        )

    october_report = report(10)
    assert october_report.cash_receipts == october_report.beneficiary_receipts == ()
    cycle, = october_report.rent_cycles
    assert (cycle.month, cycle.currency, cycle.assessed, cycle.payments_applied, cycle.correction, cycle.outstanding) == (
        10, "KWD", Decimal("100.543"), Decimal("40.123"), Decimal("-0.001"), Decimal("60.421"),
    )

    november_report = report(11)
    settled, = november_report.rent_cycles
    assert (settled.historical, settled.outstanding) == (Decimal("600"), Decimal("0"))
    assert november_report.cash_receipts == ()

    december = report(12, apartment_uuid=data["a1"].public_uuid)
    assert december.rent_cycles == ()
    cash, = december.cash_receipts
    assert (cash.month, cash.currency, cash.domain, cash.collected, cash.unallocated_credit) == (
        12, "KWD", "rent", Decimal("42.125"), Decimal("2.002"),
    )
    receipt, = december.beneficiary_receipts
    assert (receipt.beneficiary_uuid, receipt.beneficiary_name, receipt.collected) == (
        owner.public_uuid, owner.owner_name, Decimal("40.123"),
    )
    assert december.total_payments_collected == Decimal("0")
    annual = report()
    assert annual.rent_cycles == (cycle, settled)
    assert [row for row in annual.cash_receipts if row.currency == "KWD"] == [cash]
    assert annual.beneficiary_receipts == (receipt,)

    building_only = report(actor=data["admin"])
    assert not building_only.can_view_rent
    assert building_only.rent_cycles == building_only.beneficiary_receipts == ()
    assert all(row.domain == "common_charges" for row in building_only.cash_receipts)


def test_payments_presenter_filters_before_totals_and_multicurrency(db_session: Session, default_org):
    iam_repo, building_repo, ledger_repo, payments_presenter, _ = _setup(db_session)
    org_id = default_org.id
    data = _seed_scenario(iam_repo, building_repo, ledger_repo, org_id=org_id, org_uuid=default_org.public_uuid)
    now = datetime(2026, 1, 25, 12, 0, tzinfo=timezone.utc)
    # Add a KWD payment on A2 (must NOT mix into EUR total_verified_amount)
    ledger_repo.create_payment(PaymentRecord(
        organization_id=org_id, building_id=data["building"].id, apartment_id=data["a2"].id,
        payer_type="tenant", payment_date=date(2026, 1, 22), payment_method="bank_transfer",
        currency_original="KWD", amount_original=Decimal("12.345"), base_currency="KWD",
        amount_base=Decimal("12.345"), payment_domain="common_charges", verification_status="verified",
    ))
    vm_all = payments_presenter.present(
        data["admin"], building_uuid=data["building"].public_uuid, year=2026, month=1, as_of=now,
    )
    assert vm_all.total_verified_amount == Decimal("100.00")
    assert vm_all.total_pending_amount == Decimal("60.00")
    cur_map = {t.currency: t for t in vm_all.totals_by_currency}
    assert set(cur_map) == {"EUR", "KWD"}
    assert (cur_map["KWD"].verified_amount, cur_map["KWD"].pending_amount) == (Decimal("12.345"), Decimal("0.000"))

    # Filter to A1 -> A2 pending payment AND KWD payment excluded BEFORE totals and counts
    vm_a1 = payments_presenter.present(
        data["admin"], building_uuid=data["building"].public_uuid, year=2026, month=1,
        apartment_uuid=data["a1"].public_uuid, as_of=now,
    )
    assert vm_a1.total_verified_amount == Decimal("100.00")
    assert vm_a1.total_pending_amount == Decimal("0.00")
    assert vm_a1.pending_review_count == 0
    assert [t.currency for t in vm_a1.totals_by_currency] == ["EUR"]

    # Filter by payment_domain & invalid value
    vm_rent = payments_presenter.present(
        data["owner1"], building_uuid=data["building"].public_uuid, year=2026, month=1,
        payment_domain="rent", as_of=now,
    )
    assert [i.public_uuid for i in vm_rent.items] == [data["pmt_rent_a1"].public_uuid]
    assert vm_rent.total_verified_amount == Decimal("600.00")
    assert vm_rent.pending_review_count == 0
    with pytest.raises(EngineValidationError):
        payments_presenter.present(
            data["admin"], building_uuid=data["building"].public_uuid, year=2026, month=1,
            payment_domain="crypto", as_of=now,
        )
    # Zero Enumeration for foreign payer UUIDs
    other_lease = building_repo.list_leases_for_apartment(data["a2"].id, organization_id=org_id)[0]
    p2 = building_repo.create_lease_payer(LeasePayerRecord(
        organization_id=org_id, lease_id=other_lease.id, payer_name="Secret Payer A2",
        payer_role="primary_tenant", split_value=Decimal("100.0000"),
    ))
    with pytest.raises(SiloAccessDeniedError):
        payments_presenter.present(
            data["owner1"], building_uuid=data["building"].public_uuid, year=2026, month=1,
            lease_payer_uuid=p2.public_uuid, as_of=now,
        )


def test_payments_presenter_credits_per_beneficiary_restricted_and_zero_net_with_open_debt(db_session: Session, default_org):
    iam_repo, building_repo, ledger_repo, payments_presenter, _ = _setup(db_session)
    finance_repo = SQLAlchemyFinanceRepository(db_session)
    org_id = default_org.id
    data = _seed_scenario(iam_repo, building_repo, ledger_repo, org_id=org_id, org_uuid=default_org.public_uuid)
    now = datetime(2026, 2, 10, 12, 0, tzinfo=timezone.utc)
    bld, a1 = data["building"], data["a1"]
    lease1_id, payer1_id = data["pmt_rent_a1"].lease_id, data["pmt_rent_a1"].lease_payer_id
    owner1 = building_repo.list_unit_owners_for_apartment(a1.id, organization_id=org_id)[0]
    roommate = building_repo.create_lease_payer(LeasePayerRecord(
        organization_id=org_id, lease_id=lease1_id, payer_name="Roommate Two",
        payer_role="co_tenant", split_value=Decimal("50.0000"),
    ))
    rel_bld_p1 = FinancialRelationshipKey(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id,
        payer_responsibility="tenant", payer_role="primary_tenant", silo="building",
        beneficiary_type="building", beneficiary_id=bld.id, currency="EUR",
        lease_id=lease1_id, lease_payer_id=payer1_id,
    )
    rel_own_p1 = FinancialRelationshipKey(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id,
        payer_responsibility="tenant", payer_role="primary_tenant", silo="ownership",
        beneficiary_type="unit_owner", beneficiary_id=owner1.id, currency="EUR",
        lease_id=lease1_id, lease_payer_id=payer1_id,
    )
    # 50 EUR building credit -> 32 EUR applied -> 18 EUR free available (payer1 already has 50 EUR open Feb assessment!)
    src_bld = finance_repo.create_credit_source(CreditSourceRecord(
        organization_id=org_id, relationship=rel_bld_p1, source_type="overpayment",
        original_amount=Decimal("50.00"), effective_date=date(2026, 2, 1), currency="EUR",
    ))
    stmt_feb = [s for s in ledger_repo.list_statements_for_building(bld.id, organization_id=org_id) if s.month == 2][0]
    ledger_repo.update_statement_status(stmt_feb.public_uuid, "issued", organization_id=org_id)
    assess_feb_a1 = [a for a in ledger_repo.list_assessments_for_statement(stmt_feb.id, organization_id=org_id) if a.apartment_id == a1.id][0]
    finance_repo.create_credit_entry(CreditEntryRecord(
        organization_id=org_id, credit_source_id=src_bld.id, entry_type="application",
        amount=Decimal("32.00"), effective_date=date(2026, 2, 2), currency="EUR",
        target=ReceivableTargetRef(
            target_type="common_charge_assessment", target_id=assess_feb_a1.id,
            target_uuid=assess_feb_a1.public_uuid, currency="EUR", relationship=rel_bld_p1,
        ),
    ))
    # Restricted credit (10 EUR) -> MUST stay out of free_credit_available & net_position
    finance_repo.create_credit_source(CreditSourceRecord(
        organization_id=org_id, relationship=rel_bld_p1, source_type="opening_balance",
        original_amount=Decimal("10.00"), effective_date=date(2026, 2, 1), currency="EUR",
        is_restricted=True, notes="RESTRICTED_NOTE",
    ))
    # Credit linked to payment that is no longer verified -> MUST NOT appear at all
    unverified_pmt = ledger_repo.create_payment(PaymentRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id, lease_id=lease1_id,
        lease_payer_id=payer1_id, payer_type="tenant", payment_date=date(2026, 2, 3),
        payment_method="bank_transfer", amount_base=Decimal("99.00"), verification_status="verified",
    ))
    finance_repo.create_credit_source(CreditSourceRecord(
        organization_id=org_id, relationship=rel_bld_p1, source_type="overpayment",
        original_amount=Decimal("99.00"), effective_date=date(2026, 2, 3), currency="EUR",
        payment_id=unverified_pmt.id, notes="UNVERIFIED_CREDIT_SECRET",
    ))
    ledger_repo.update_payment_verification(unverified_pmt.public_uuid, "pending_review", organization_id=org_id)
    # Ownership credit (20 EUR, beneficiary=owner1) -> hidden from building_admin, separate bucket for owner1!
    finance_repo.create_credit_source(CreditSourceRecord(
        organization_id=org_id, relationship=rel_own_p1, source_type="third_party_expense",
        original_amount=Decimal("20.00"), effective_date=date(2026, 2, 4), currency="EUR",
        notes="OWNER_ONLY_CREDIT_SECRET",
    ))
    # Zero-net case for roommate: 30 EUR open assessment + 30 EUR free credit -> net=0, has_open_receivables=True
    ledger_repo.create_assessment(CommonChargeAssessmentRecord(
        organization_id=org_id, statement_id=stmt_feb.id, apartment_id=a1.id,
        lease_id=lease1_id, lease_payer_id=roommate.id, payer_responsibility="tenant",
        amount_due=Decimal("30.00"), amount_paid=Decimal("0.00"), status="unpaid",
    ))
    rel_bld_rm = FinancialRelationshipKey(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id,
        payer_responsibility="tenant", payer_role="co_tenant", silo="building",
        beneficiary_type="building", beneficiary_id=bld.id, currency="EUR",
        lease_id=lease1_id, lease_payer_id=roommate.id,
    )
    finance_repo.create_credit_source(CreditSourceRecord(
        organization_id=org_id, relationship=rel_bld_rm, source_type="prepayment",
        original_amount=Decimal("30.00"), effective_date=date(2026, 2, 5), currency="EUR",
    ))

    vm_admin = payments_presenter.present(
        data["admin"], building_uuid=bld.public_uuid, year=2026, month=2, as_of=now,
    )
    admin_json = vm_admin.model_dump_json()
    assert "OWNER_ONLY_CREDIT_SECRET" not in admin_json
    assert "UNVERIFIED_CREDIT_SECRET" not in admin_json

    p1_bld = next(s for s in vm_admin.credit_summaries if s.lease_payer_uuid == data["pmt_rent_a1"].public_uuid or (s.payer_name == "Tenant One Payer" and s.beneficiary_type == "building"))
    assert p1_bld.free_credit_available == Decimal("18.00")
    assert p1_bld.restricted_credit_amount == Decimal("10.00")
    assert p1_bld.open_receivables == Decimal("50.00")
    assert p1_bld.net_position == Decimal("32.00")  # 50 - 18 (NOT 50 - 28!)
    assert p1_bld.has_open_receivables is True

    rm_bld = next(s for s in vm_admin.credit_summaries if s.payer_name == "Roommate Two")
    assert (rm_bld.open_receivables, rm_bld.free_credit_available, rm_bld.net_position, rm_bld.has_open_receivables) == (
        Decimal("30.00"), Decimal("30.00"), Decimal("0.00"), True,
    )

    vm_owner = payments_presenter.present(
        data["owner1"], building_uuid=bld.public_uuid, year=2026, month=2, as_of=now,
    )
    owner_buckets = {(s.silo, s.beneficiary_type): s for s in vm_owner.credit_summaries if s.payer_name == "Tenant One Payer"}
    assert set(owner_buckets) == {("building", "building"), ("ownership", "unit_owner")}
    assert owner_buckets[("ownership", "unit_owner")].free_credit_available == Decimal("20.00")
    assert owner_buckets[("building", "building")].free_credit_available == Decimal("18.00")


def test_payments_presenter_earmarked_advances_separate_and_history_capabilities(db_session: Session, default_org):
    iam_repo, building_repo, ledger_repo, payments_presenter, _ = _setup(db_session)
    finance_repo = SQLAlchemyFinanceRepository(db_session)
    org_id = default_org.id
    data = _seed_scenario(iam_repo, building_repo, ledger_repo, org_id=org_id, org_uuid=default_org.public_uuid)
    now = datetime(2026, 2, 10, 12, 0, tzinfo=timezone.utc)
    bld, a1, a2 = data["building"], data["a1"], data["a2"]
    lease1_id, payer1_id = data["pmt_rent_a1"].lease_id, data["pmt_rent_a1"].lease_payer_id
    owner2 = building_repo.list_unit_owners_for_apartment(a2.id, organization_id=org_id)[0]
    rel_a1 = FinancialRelationshipKey(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id,
        payer_responsibility="tenant", payer_role="primary_tenant", silo="building",
        beneficiary_type="building", beneficiary_id=bld.id, currency="EUR",
        lease_id=lease1_id, lease_payer_id=payer1_id,
    )
    rel_a2 = FinancialRelationshipKey(
        organization_id=org_id, building_id=bld.id, apartment_id=a2.id,
        payer_responsibility="owner", payer_role="owner", silo="building",
        beneficiary_type="building", beneficiary_id=bld.id, currency="EUR", unit_owner_id=owner2.id,
    )
    adv_issued = finance_repo.create_advance_request(AdvanceRequestRecord(
        organization_id=org_id, building_id=bld.id, title="Oil Advance Winter",
        purpose_type="oil_purchase", total_requested=Decimal("700.00"), status="issued",
        issued_at=datetime(2026, 2, 1, 9, 0, tzinfo=timezone.utc),
    ))
    finance_repo.upsert_advance_commitment(AdvanceCommitmentRecord(
        organization_id=org_id, advance_request_id=adv_issued.id, relationship=rel_a1,
        requested_amount=Decimal("300.00"), collected_amount=Decimal("200.00"),
    ))
    finance_repo.upsert_advance_commitment(AdvanceCommitmentRecord(
        organization_id=org_id, advance_request_id=adv_issued.id, relationship=rel_a2,
        requested_amount=Decimal("400.00"), collected_amount=Decimal("400.00"),
    ))
    adv_draft = finance_repo.create_advance_request(AdvanceRequestRecord(
        organization_id=org_id, building_id=bld.id, title="SECRET_DRAFT_ADVANCE",
        purpose_type="repair", total_requested=Decimal("500.00"), status="draft",
    ))
    finance_repo.upsert_advance_commitment(AdvanceCommitmentRecord(
        organization_id=org_id, advance_request_id=adv_draft.id, relationship=rel_a1,
        requested_amount=Decimal("500.00"), collected_amount=Decimal("0.00"),
    ))
    settled_bill = ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, title="Settled Oil Bill",
        billing_year=2026, billing_month=1, bill_date=date(2026, 1, 19),
        amount_base=Decimal("100.00"), collection_mode="standalone", status="issued",
        silo="building", issued_at=datetime(2026, 1, 19, 9, 0, tzinfo=timezone.utc),
    ))
    adv_settled = finance_repo.create_advance_request(AdvanceRequestRecord(
        organization_id=org_id, building_id=bld.id, title="Old Settled Advance",
        purpose_type="oil_purchase", total_requested=Decimal("100.00"), status="settled",
        expense_bill_id=settled_bill.id,
        issued_at=datetime(2026, 1, 1, 9, 0, tzinfo=timezone.utc),
        settled_at=datetime(2026, 1, 20, 9, 0, tzinfo=timezone.utc),
    ))
    finance_repo.upsert_advance_commitment(AdvanceCommitmentRecord(
        organization_id=org_id, advance_request_id=adv_settled.id, relationship=rel_a1,
        requested_amount=Decimal("100.00"), collected_amount=Decimal("100.00"), actual_share_amount=Decimal("95.00"),
    ))
    # Actual payer distinction + reversed payment capabilities
    pmt_third = ledger_repo.create_payment(PaymentRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id, lease_id=lease1_id,
        lease_payer_id=payer1_id, payer_type="tenant", payment_date=date(2026, 2, 6),
        payment_method="bank_transfer", amount_base=Decimal("25.00"), verification_status="verified",
        actual_payer=ActualPayerRef(party_kind="third_party", display_name="Uncle George"),
    ))
    finance_repo.create_reversal_entry(ReversalEntryRecord(
        organization_id=org_id, original_entity_type="payment",
        original_entity_id=pmt_third.id, original_entity_uuid=pmt_third.public_uuid,
        amount=Decimal("25.00"), reason="Duplicate entry", effective_at=now, currency="EUR",
    ))

    vm_admin = payments_presenter.present(
        data["admin"], building_uuid=bld.public_uuid, year=2026, month=2, as_of=now,
    )
    assert len(vm_admin.earmarked_totals_by_currency) == 1
    ear_eur = vm_admin.earmarked_totals_by_currency[0]
    # Only issued advance counted (NOT draft 500, NOT settled 100!)
    assert (ear_eur.requested_amount, ear_eur.collected_amount, ear_eur.remaining_requested) == (
        Decimal("700.00"), Decimal("600.00"), Decimal("100.00"),
    )
    # Earmarked NEVER leaks into free_credit_available!
    assert all(s.free_credit_available == Decimal("0.00") for s in vm_admin.credit_summaries)
    adv_by_apt = {a.apartment_uuid: a for a in vm_admin.earmarked_advances if a.advance_request_uuid == adv_issued.public_uuid}
    assert adv_by_apt[a1.public_uuid].can_collect is True
    assert adv_by_apt[a2.public_uuid].can_collect is False

    by_uuid = {i.public_uuid: i for i in vm_admin.items}
    assert by_uuid[data["pmt_cc_a1"].public_uuid].capabilities.can_reverse is True
    assert by_uuid[data["pmt_cc_a1"].public_uuid].capabilities.can_print_receipt is True
    assert by_uuid[pmt_third.public_uuid].is_reversed is True
    assert by_uuid[pmt_third.public_uuid].capabilities.can_reverse is False
    assert (by_uuid[pmt_third.public_uuid].actual_payer_kind, by_uuid[pmt_third.public_uuid].actual_payer_name) == (
        "third_party", "Uncle George",
    )

    vm_owner = payments_presenter.present(
        data["owner1"], building_uuid=bld.public_uuid, year=2026, month=2, as_of=now,
    )
    owner_adv_json = vm_owner.model_dump_json()
    assert "SECRET_DRAFT_ADVANCE" not in owner_adv_json
    assert "400.00" not in owner_adv_json
    assert vm_owner.earmarked_totals_by_currency[0].collected_amount == Decimal("200.00")

    vm_acc = payments_presenter.present(
        data["accountant"], building_uuid=bld.public_uuid, year=2026, month=2, as_of=now,
    )
    assert all(not a.can_collect for a in vm_acc.earmarked_advances)
    assert all(not i.capabilities.can_reverse for i in vm_acc.items)


def test_payments_presenter_blocks_foreign_debt_detection_via_amount_or_description(db_session: Session, default_org):
    iam_repo, building_repo, ledger_repo, payments_presenter, _ = _setup(db_session)
    finance_repo = SQLAlchemyFinanceRepository(db_session)
    org_id = default_org.id
    data = _seed_scenario(iam_repo, building_repo, ledger_repo, org_id=org_id, org_uuid=default_org.public_uuid)
    now = datetime(2026, 1, 25, 12, 0, tzinfo=timezone.utc)
    bld, a1, a2 = data["building"], data["a1"], data["a2"]
    owner1 = building_repo.list_unit_owners_for_apartment(a1.id, organization_id=org_id)[0]
    owner2 = building_repo.list_unit_owners_for_apartment(a2.id, organization_id=org_id)[0]
    lease1_id, payer1_id = data["pmt_rent_a1"].lease_id, data["pmt_rent_a1"].lease_payer_id

    # Secret ownership bill on A2
    secret_bill = ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=a2.id,
        title="SECRET_PLUMBING_XYZ", billing_year=2026, billing_month=1,
        bill_date=date(2026, 1, 12), amount_base=Decimal("777.77"),
        collection_mode="standalone", status="issued", silo="ownership",
        beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner2.id,
        issued_at=now, notes="SECRET_NOTE_999",
    ))
    ledger_repo.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, expense_bill_id=secret_bill.id, building_id=bld.id,
        apartment_id=a2.id, unit_owner_id=owner2.id, payer_responsibility="owner",
        payer_name="Owner Two", amount_due=Decimal("777.77"), collection_mode="standalone",
        beneficiary_type="unit_owner", beneficiary_unit_owner_id=owner2.id,
    ))
    # Draft bill -> MUST NOT appear in open_receivables for anyone
    draft_bill = ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id,
        title="DRAFT_SECRET_BILL", billing_year=2026, billing_month=1,
        bill_date=date(2026, 1, 12), amount_base=Decimal("999.99"),
        collection_mode="standalone", status="draft", silo="building",
    ))
    ledger_repo.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, expense_bill_id=draft_bill.id, building_id=bld.id,
        apartment_id=a1.id, unit_owner_id=owner1.id, payer_responsibility="owner",
        payer_name="Owner One", amount_due=Decimal("999.99"), collection_mode="standalone",
    ))
    # Building-silo standalone gas bill on A1 (VISIBLE to building_admin AND owner1!)
    gas_bill = ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id,
        title="Gas Submeter A1", billing_year=2026, billing_month=1,
        bill_date=date(2026, 1, 18), amount_base=Decimal("138.54"),
        collection_mode="standalone", status="issued", silo="building", issued_at=now,
    ))
    ledger_repo.create_expense_allocation(ExpenseAllocationRecord(
        organization_id=org_id, expense_bill_id=gas_bill.id, building_id=bld.id,
        apartment_id=a1.id, lease_id=lease1_id, lease_payer_id=payer1_id,
        payer_responsibility="tenant", payer_name="Tenant One Payer",
        amount_due=Decimal("138.54"), collection_mode="standalone",
    ))
    # Combined dual-silo payment on A1 (451.04)
    ledger_repo.create_payment(PaymentRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id, lease_id=lease1_id,
        lease_payer_id=payer1_id, payer_type="tenant", payment_date=date(2026, 1, 20),
        payment_method="bank_transfer", amount_base=Decimal("451.04"),
        payment_domain="combined", verification_status="verified",
        reference_code="SECRET_COMBO", notes="SECRET_COMBO_NOTE",
    ))
    # Inter-silo settlement on A1 (333.33)
    rel_own = FinancialRelationshipKey(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id,
        payer_responsibility="tenant", payer_role="primary_tenant", silo="ownership",
        beneficiary_type="unit_owner", beneficiary_id=owner1.id, currency="EUR",
        lease_id=lease1_id, lease_payer_id=payer1_id,
    )
    src = finance_repo.create_credit_source(CreditSourceRecord(
        organization_id=org_id, relationship=rel_own, source_type="third_party_expense",
        original_amount=Decimal("400.00"), effective_date=date(2026, 1, 1), currency="EUR",
    ))
    stmt_jan = [s for s in ledger_repo.list_statements_for_building(bld.id, organization_id=org_id) if s.month == 1][0]
    assess_a1 = [a for a in ledger_repo.list_assessments_for_statement(stmt_jan.id, organization_id=org_id) if a.apartment_id == a1.id][0]
    rel_bld = FinancialRelationshipKey(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id,
        payer_responsibility="tenant", payer_role="primary_tenant", silo="building",
        beneficiary_type="building", beneficiary_id=bld.id, currency="EUR",
        lease_id=lease1_id, lease_payer_id=payer1_id,
    )
    ce = finance_repo.create_credit_entry(CreditEntryRecord(
        organization_id=org_id, credit_source_id=src.id, entry_type="application",
        amount=Decimal("333.33"), effective_date=date(2026, 1, 21), currency="EUR",
        target=ReceivableTargetRef(
            target_type="common_charge_assessment", target_id=assess_a1.id,
            target_uuid=assess_a1.public_uuid, currency="EUR", relationship=rel_bld,
        ),
    ), allow_inter_silo=True)
    finance_repo.create_inter_silo_settlement(InterSiloSettlementRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=a1.id,
        payer_responsibility="tenant", from_silo="ownership", to_silo="building",
        from_beneficiary_type="unit_owner", to_beneficiary_type="building",
        from_beneficiary_unit_owner_id=owner1.id, credit_entry_id=ce.id,
        lease_id=lease1_id, lease_payer_id=payer1_id, amount=Decimal("333.33"),
        effective_date=date(2026, 1, 21), currency="EUR", notes="SECRET_INTER_SILO",
    ))

    # 1) building_admin alone: sees Gas Submeter A1, NEVER sees A2 secret, A1 plumbing, combined, or inter-silo
    admin_json = payments_presenter.present(
        data["admin"], building_uuid=bld.public_uuid, year=2026, month=1, as_of=now,
    ).model_dump_json()
    assert "Gas Submeter A1" in admin_json and "138.54" in admin_json
    for forbidden in ("SECRET_PLUMBING_XYZ", "777.77", "SECRET_NOTE_999", "DRAFT_SECRET_BILL", "999.99",
                      "A1 Plumbing Repair", "80.00", "SECRET_COMBO", "451.04", "SECRET_COMBO_NOTE",
                      "SECRET_INTER_SILO", "333.33"):
        assert forbidden not in admin_json, f"Leaked {forbidden!r} to building_admin!"

    # 2) owner1 alone: NEVER sees A2 secret, draft, combined, or inter-silo counterpart
    owner_vm = payments_presenter.present(
        data["owner1"], building_uuid=bld.public_uuid, year=2026, month=1, as_of=now,
    )
    owner_json = owner_vm.model_dump_json()
    assert owner_vm.inter_silo_settlements == ()
    for forbidden in ("SECRET_PLUMBING_XYZ", "777.77", "SECRET_NOTE_999", "DRAFT_SECRET_BILL", "999.99",
                      "SECRET_COMBO", "451.04", "SECRET_COMBO_NOTE", "SECRET_INTER_SILO"):
        assert forbidden not in owner_json, f"Leaked {forbidden!r} to owner1!"

    # 3) dual-silo actor (building_admin + owner of A1): sees combined & inter-silo on A1, STILL NOT A2 secret!
    dual_user = iam_repo.get_user_by_uuid(data["owner1"].user_uuid)
    from app.domain.iam import IamUserRoleRecord
    iam_repo.grant_user_role(IamUserRoleRecord(
        organization_id=org_id, user_id=dual_user.id, role="building_admin",
        scope_type="building", scope_id=bld.id,
    ))
    dual_actor = ActorContext(
        organization_uuid=default_org.public_uuid, user_uuid=dual_user.public_uuid, active_role="building_admin",
    )
    dual_vm = payments_presenter.present(dual_actor, building_uuid=bld.public_uuid, year=2026, month=1, as_of=now)
    dual_json = dual_vm.model_dump_json()
    assert "SECRET_COMBO" in dual_json and "451.04" in dual_json
    assert "SECRET_INTER_SILO" in dual_json and "333.33" in dual_json
    for forbidden in ("SECRET_PLUMBING_XYZ", "777.77", "SECRET_NOTE_999", "DRAFT_SECRET_BILL", "999.99"):
        assert forbidden not in dual_json, f"Leaked {forbidden!r} to dual_actor!"
    dual_owner_actor = ActorContext(
        organization_uuid=default_org.public_uuid, user_uuid=dual_user.public_uuid, active_role="unit_owner",
    )
    dual_owner_vm = payments_presenter.present(dual_owner_actor, building_uuid=bld.public_uuid, year=2026, month=1, as_of=now)
    assert any(s.can_inter_silo_settle for cs in dual_owner_vm.credit_summaries for s in cs.sources)
    assert dual_owner_vm.inter_silo_settlements != ()
    for forbidden in ("SECRET_PLUMBING_XYZ", "777.77", "SECRET_NOTE_999", "DRAFT_SECRET_BILL", "999.99"):
        assert forbidden not in dual_owner_vm.model_dump_json(), f"Leaked {forbidden!r} to dual_owner_actor!"


def test_reports_profile_origin_grouping_currency_isolation_and_leases_oil_origin(
    db_session: Session, default_org
):
    from app.presenters import LeasesPresenter

    iam_repo, building_repo, ledger_repo, _, reports_presenter = _setup(db_session)
    org_id = default_org.id
    data = _seed_scenario(iam_repo, building_repo, ledger_repo, org_id=org_id, org_uuid=default_org.public_uuid)
    bld = data["building"]
    now = datetime(2026, 2, 15, 12, 0, tzinfo=timezone.utc)

    # Direct oil bill (EUR), misleading-category KWD bill, and void bill (excluded)
    ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, title="Direct Oil", category="general",
        billing_year=2026, billing_month=1, amount_base=Decimal("50.00"), base_currency="EUR",
        collection_mode="standalone", status="issued", silo="building", origin_type="oil_purchase",
        issued_at=now,
    ))
    ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, title="KWD Manual Bill", category="oil",
        billing_year=2026, billing_month=1, amount_base=Decimal("10.500"), base_currency="KWD",
        currency_original="KWD", amount_original=Decimal("10.500"),
        collection_mode="standalone", status="issued", silo="building", origin_type="manual",
        issued_at=now,
    ))
    ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, title="Void Bill", category="electricity",
        billing_year=2026, billing_month=1, amount_base=Decimal("999.00"),
        collection_mode="common_charges", status="void", silo="building",
    ))

    vm = reports_presenter.present(
        data["admin"], building_uuid=bld.public_uuid, year=2026, month=1, scope="period", as_of=now,
    )
    assert vm.total_expenses == Decimal("250.00")  # EUR only (200 + 50); excludes KWD & void
    by_key = {(g.currency, g.category): g for g in vm.expenses_by_profile}
    assert by_key[("EUR", "Common Charges")].share_percent == Decimal("80.00")
    assert by_key[("EUR", "direct:oil_purchase")].share_percent == Decimal("20.00")
    assert by_key[("KWD", "direct")].total_amount == Decimal("10.500")
    assert by_key[("KWD", "direct")].share_percent == Decimal("100.00")
    cur_totals = {t.currency: t for t in vm.totals_by_currency}
    assert set(cur_totals) == {"EUR", "KWD"}
    assert cur_totals["EUR"].total_expenses == Decimal("250.00")
    assert cur_totals["KWD"].total_expenses == Decimal("10.500")

    # LeasesPresenter must ignore legacy category="oil" when origin_type is manual, and exclude draft oil bills
    lease1 = building_repo.list_leases_for_apartment(data["a1"].id, organization_id=org_id)[0]
    ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=data["a1"].id, lease_id=lease1.id,
        title="Fake Oil Category", category="oil", origin_type="manual",
        billing_year=2026, billing_month=1, amount_base=Decimal("77.00"),
        collection_mode="standalone", status="issued", silo="building", issued_at=now,
    ))
    ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=data["a1"].id, lease_id=lease1.id,
        title="Draft Oil", origin_type="oil_purchase",
        billing_year=2026, billing_month=1, amount_base=Decimal("66.00"),
        collection_mode="standalone", status="draft", silo="building",
    ))
    ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=data["a1"].id, lease_id=lease1.id,
        title="Issued Oil EUR", origin_type="oil_purchase",
        billing_year=2026, billing_month=1, amount_base=Decimal("40.00"), base_currency="EUR",
        collection_mode="standalone", status="issued", silo="building", issued_at=now,
    ))
    ledger_repo.create_expense_bill(ExpenseBillRecord(
        organization_id=org_id, building_id=bld.id, apartment_id=data["a1"].id, lease_id=lease1.id,
        title="Issued Oil KWD", origin_type="oil_purchase",
        billing_year=2026, billing_month=1, amount_base=Decimal("5.250"), base_currency="KWD",
        currency_original="KWD", amount_original=Decimal("5.250"),
        collection_mode="standalone", status="issued", silo="building", issued_at=now,
    ))
    leases_presenter = LeasesPresenter(
        iam_repo=iam_repo, building_repo=building_repo,
        policy_engine=SiloPolicyEngine(iam_repo=iam_repo, building_repo=building_repo),
        rent_repo=SQLAlchemyRentRepository(db_session), ledger_repo=ledger_repo,
    )
    lvm = leases_presenter.present(data["owner1"], building_uuid=bld.public_uuid, as_of=now)
    a1_lease = lvm.active_leases[0]
    assert {e.title for e in a1_lease.open_oil_expenses} == {"Issued Oil EUR", "Issued Oil KWD"}
    assert a1_lease.open_oil_totals_by_currency == {"EUR": Decimal("40.00"), "KWD": Decimal("5.250")}


def test_presenters_reexports_and_ast_purity():
    assert PaymentsPresenter is not None
    assert ReportsPresenter is not None
    assert ExpensesPresenter is not None
    assert CommonChargesPresenter is not None

    forbidden = {"sqlalchemy", "fastapi", "starlette"}
    root = Path(__file__).resolve().parents[1] / "app" / "presenters"
    for filename in ("payments_presenter.py", "_payment_parties.py", "reports_presenter.py", "_report_ledger.py"):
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
