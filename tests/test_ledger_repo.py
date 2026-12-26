from __future__ import annotations

import inspect
from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import IamOrganization
from app.domain.building import (
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import (
    ActualPayerRef,
    CommonChargeAssessmentRecord,
    CommonChargeStatementRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
    ProviderPaymentRecord,
)
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.interfaces import LedgerRepositoryPort
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository


def _seed_building_context(db_session: Session, *, org_id: int) -> dict[str, int]:
    b_repo = SQLAlchemyBuildingRepository(db_session)
    building = b_repo.create_building(
        BuildingRecord(name="Ευδόξου 26", organization_id=org_id, base_currency="EUR")
    )
    assert building.id is not None

    apt1 = b_repo.create_apartment(
        ApartmentRecord(building_id=building.id, organization_id=org_id, name="Α1")
    )
    apt2 = b_repo.create_apartment(
        ApartmentRecord(building_id=building.id, organization_id=org_id, name="Β1")
    )
    assert apt1.id is not None and apt2.id is not None

    owner1 = b_repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt2.id,
            organization_id=org_id,
            owner_name="Παπαδόπουλος Νίκος",
            ownership_share_pct=Decimal("60.0000"),
        )
    )
    owner2 = b_repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt2.id,
            organization_id=org_id,
            owner_name="Παπαδοπούλου Μαρία",
            ownership_share_pct=Decimal("40.0000"),
        )
    )
    assert owner1.id is not None and owner2.id is not None

    lease = b_repo.create_lease(
        LeaseRecord(
            apartment_id=apt1.id,
            organization_id=org_id,
            tenant_name="Γεωργίου Κώστας",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("500.0000"),
        )
    )
    assert lease.id is not None

    payer1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=lease.id,
            organization_id=org_id,
            payer_name="Γεωργίου Κώστας",
            payer_role="tenant",
            split_type="percentage",
            split_value=Decimal("60.0000"),
        )
    )
    payer2 = b_repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=lease.id,
            organization_id=org_id,
            payer_name="Ελένη Σ.",
            payer_role="co_tenant",
            split_type="percentage",
            split_value=Decimal("40.0000"),
        )
    )
    assert payer1.id is not None and payer2.id is not None

    return {
        "building_id": building.id,
        "apt1_id": apt1.id,
        "apt2_id": apt2.id,
        "owner1_id": owner1.id,
        "owner2_id": owner2.id,
        "lease_id": lease.id,
        "payer1_id": payer1.id,
        "payer2_id": payer2.id,
    }


def test_ledger_repository_conforms_to_port(db_session: Session) -> None:
    repo = SQLAlchemyLedgerRepository(db_session)
    assert isinstance(repo, LedgerRepositoryPort)


def test_ledger_repository_method_signatures_match_port() -> None:
    protocol_methods = {
        name
        for name, value in LedgerRepositoryPort.__dict__.items()
        if not name.startswith("_") and callable(value)
    }
    for method_name in sorted(protocol_methods):
        port_sig = inspect.signature(getattr(LedgerRepositoryPort, method_name))
        impl_sig = inspect.signature(getattr(SQLAlchemyLedgerRepository, method_name))
        assert list(impl_sig.parameters.keys()) == list(port_sig.parameters.keys()), method_name
        for param_name, port_param in port_sig.parameters.items():
            impl_param = impl_sig.parameters[param_name]
            assert impl_param.kind == port_param.kind, f"{method_name}.{param_name}"
            assert impl_param.default == port_param.default, f"{method_name}.{param_name}"


def test_common_charge_statement_single_instance_and_isolation(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    ctx = _seed_building_context(db_session, org_id=default_org.id)
    repo = SQLAlchemyLedgerRepository(db_session)

    stmt1 = repo.get_or_create_statement(
        ctx["building_id"],
        2026,
        3,
        organization_id=default_org.id,
        currency="EUR",
        due_date=date(2026, 3, 31),
    )
    db_session.commit()
    assert stmt1.id is not None
    assert stmt1.status == "draft"
    assert stmt1.total_amount == Decimal("0.0000")

    with pytest.raises(FrozenInstanceError):
        stmt1.status = "issued"  # type: ignore[misc]

    # Idempotent get_or_create returns the exact same period instance
    stmt1_again = repo.get_or_create_statement(
        ctx["building_id"],
        2026,
        3,
        organization_id=default_org.id,
        currency="USD",
        due_date=date(2026, 4, 15),
    )
    assert stmt1_again.id == stmt1.id
    assert stmt1_again.public_uuid == stmt1.public_uuid
    assert stmt1_again.currency == "EUR"

    # Cross-tenant access blocked (zero enumeration) & cannot hijack same building period
    assert (
        repo.get_statement_by_period(ctx["building_id"], 2026, 3, organization_id=second_org.id)
        is None
    )
    assert repo.get_statement_by_uuid(stmt1.public_uuid, organization_id=second_org.id) is None
    assert (
        repo.list_statements_for_building(ctx["building_id"], organization_id=second_org.id) == []
    )
    assert (
        repo.update_statement_status(stmt1.public_uuid, "issued", organization_id=second_org.id)
        is None
    )
    with pytest.raises(IntegrityError):
        repo.get_or_create_statement(ctx["building_id"], 2026, 3, organization_id=second_org.id)
    db_session.rollback()

    stmt2 = repo.get_or_create_statement(ctx["building_id"], 2026, 4, organization_id=default_org.id)
    stmt_prev_year = repo.get_or_create_statement(
        ctx["building_id"], 2025, 12, organization_id=default_org.id
    )
    db_session.commit()

    all_stmts = repo.list_statements_for_building(ctx["building_id"], organization_id=default_org.id)
    assert [(s.year, s.month) for s in all_stmts] == [(2025, 12), (2026, 3), (2026, 4)]
    assert [
        (s.year, s.month)
        for s in repo.list_statements_for_building(
            ctx["building_id"], year=2026, organization_id=default_org.id
        )
    ] == [(2026, 3), (2026, 4)]
    assert stmt2.id != stmt1.id and stmt_prev_year.id is not None

    issued_at = datetime(2026, 3, 5, 10, 30, tzinfo=timezone.utc)
    updated = repo.update_statement_status(
        stmt1.public_uuid,
        "issued",
        total_amount=Decimal("245.5000"),
        issued_at=issued_at,
        organization_id=default_org.id,
    )
    db_session.commit()
    assert updated is not None
    assert updated.status == "issued"
    assert updated.total_amount == Decimal("245.5000")
    assert updated.issued_at == issued_at
    assert (
        repo.get_statement_by_period(ctx["building_id"], 2026, 3, organization_id=default_org.id)
        == updated
    )


def test_assessments_co_tenants_and_co_owners_without_lease_and_aggregates(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    ctx = _seed_building_context(db_session, org_id=default_org.id)
    repo = SQLAlchemyLedgerRepository(db_session)

    stmt_feb = repo.get_or_create_statement(
        ctx["building_id"], 2026, 2, organization_id=default_org.id
    )
    stmt_mar = repo.get_or_create_statement(
        ctx["building_id"], 2026, 3, organization_id=default_org.id
    )
    stmt_void = repo.get_or_create_statement(
        ctx["building_id"], 2026, 4, organization_id=default_org.id
    )
    assert stmt_feb.id is not None and stmt_mar.id is not None and stmt_void.id is not None
    repo.update_statement_status(stmt_void.public_uuid, "void", organization_id=default_org.id)

    # Co-tenant assessments on apt1 (with lease_id + lease_payer_id)
    a_p1_feb = repo.create_assessment(
        CommonChargeAssessmentRecord(
            statement_id=stmt_feb.id,
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            organization_id=default_org.id,
            payer_responsibility="tenant",
            amount_due=Decimal("60.0000"),
        )
    )
    a_p1_mar = repo.create_assessment(
        CommonChargeAssessmentRecord(
            statement_id=stmt_mar.id,
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            organization_id=default_org.id,
            payer_responsibility="tenant",
            amount_due=Decimal("75.2500"),
            amount_paid=Decimal("25.1000"),
            status="partially_paid",
        )
    )
    a_p2_mar = repo.create_assessment(
        CommonChargeAssessmentRecord(
            statement_id=stmt_mar.id,
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer2_id"],
            organization_id=default_org.id,
            payer_responsibility="tenant",
            amount_due=Decimal("50.0000"),
        )
    )

    # Co-owner assessments on vacant apt2 (NO lease_id, unit_owner_id splits)
    a_o1_mar = repo.create_assessment(
        CommonChargeAssessmentRecord(
            statement_id=stmt_mar.id,
            apartment_id=ctx["apt2_id"],
            lease_id=None,
            unit_owner_id=ctx["owner1_id"],
            organization_id=default_org.id,
            payer_responsibility="owner",
            amount_due=Decimal("48.0000"),
        )
    )
    a_o2_mar = repo.create_assessment(
        CommonChargeAssessmentRecord(
            statement_id=stmt_mar.id,
            apartment_id=ctx["apt2_id"],
            lease_id=None,
            unit_owner_id=ctx["owner2_id"],
            organization_id=default_org.id,
            payer_responsibility="owner",
            amount_due=Decimal("32.0000"),
        )
    )
    # Assessment on void statement must be excluded from unpaid balances / unpaid_only queries
    repo.create_assessment(
        CommonChargeAssessmentRecord(
            statement_id=stmt_void.id,
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            organization_id=default_org.id,
            payer_responsibility="tenant",
            amount_due=Decimal("999.0000"),
        )
    )
    db_session.commit()

    assert repo.get_assessment_by_uuid(a_p1_mar.public_uuid, organization_id=second_org.id) is None
    assert (
        repo.get_assessment_by_uuid(a_p1_mar.public_uuid, organization_id=default_org.id)
        == a_p1_mar
    )
    assert len(repo.list_assessments_for_statement(stmt_mar.id, organization_id=default_org.id)) == 4
    assert repo.list_assessments_for_payer(organization_id=default_org.id) == []

    # Chronological ordering for payer1
    assert [
        a.public_uuid
        for a in repo.list_assessments_for_payer(
            lease_payer_id=ctx["payer1_id"], unpaid_only=True, organization_id=default_org.id
        )
    ] == [a_p1_feb.public_uuid, a_p1_mar.public_uuid]
    assert [
        a.public_uuid
        for a in repo.list_assessments_for_payer(
            unit_owner_id=ctx["owner1_id"], unpaid_only=True, organization_id=default_org.id
        )
    ] == [a_o1_mar.public_uuid]
    assert a_o2_mar.balance_due == Decimal("32.0000")

    # Settle Feb assessment completely
    settled = repo.update_assessment_settlement(
        a_p1_feb.public_uuid,
        amount_paid=Decimal("60.0000"),
        status="paid",
        organization_id=default_org.id,
    )
    db_session.commit()
    assert settled is not None
    assert settled.status == "paid"
    assert settled.balance_due == Decimal("0.0000")
    assert [
        a.public_uuid
        for a in repo.list_assessments_for_payer(
            lease_payer_id=ctx["payer1_id"], unpaid_only=True, organization_id=default_org.id
        )
    ] == [a_p1_mar.public_uuid]
    assert [
        a.public_uuid
        for a in repo.list_assessments_for_payer(
            lease_payer_id=ctx["payer1_id"], unpaid_only=False, organization_id=default_org.id
        )
    ][:2] == [a_p1_feb.public_uuid, a_p1_mar.public_uuid]
    assert (
        repo.update_assessment_settlement(
            a_p1_feb.public_uuid,
            amount_paid=Decimal("0.0000"),
            status="unpaid",
            organization_id=second_org.id,
        )
        is None
    )

    # Unpaid balance aggregates:
    # payer1: (75.25 - 25.10) = 50.15; payer2: 50.00; owner1: 48.00; owner2: 32.00; total: 180.15
    assert repo.get_unpaid_assessment_balance(
        building_id=ctx["building_id"],
        lease_payer_id=ctx["payer1_id"],
        organization_id=default_org.id,
    ) == Decimal("50.1500")
    assert repo.get_unpaid_assessment_balance(
        building_id=ctx["building_id"],
        lease_payer_id=ctx["payer2_id"],
        organization_id=default_org.id,
    ) == Decimal("50.0000")
    assert repo.get_unpaid_assessment_balance(
        building_id=ctx["building_id"],
        unit_owner_id=ctx["owner1_id"],
        organization_id=default_org.id,
    ) == Decimal("48.0000")
    assert repo.get_unpaid_assessment_balance(
        building_id=ctx["building_id"],
        apartment_id=ctx["apt2_id"],
        organization_id=default_org.id,
    ) == Decimal("80.0000")
    assert repo.get_unpaid_assessment_balance(
        building_id=ctx["building_id"], organization_id=default_org.id
    ) == Decimal("180.1500")
    assert repo.get_unpaid_assessment_balance(
        building_id=ctx["building_id"], organization_id=second_org.id
    ) == Decimal("0.0000")


def test_expense_bills_specific_bill_vs_monthly_and_future_bills(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    ctx = _seed_building_context(db_session, org_id=default_org.id)
    repo = SQLAlchemyLedgerRepository(db_session)

    stmt = repo.get_or_create_statement(
        ctx["building_id"], 2026, 3, organization_id=default_org.id
    )
    assert stmt.id is not None

    past_bill = repo.create_expense_bill(
        ExpenseBillRecord(
            building_id=ctx["building_id"],
            organization_id=default_org.id,
            title="ΔΕΗ Δεκεμβρίου",
            billing_year=2025,
            billing_month=12,
            bill_date=None,
            amount_base=Decimal("90.0000"),
        )
    )
    monthly_bill = repo.create_expense_bill(
        ExpenseBillRecord(
            building_id=ctx["building_id"],
            organization_id=default_org.id,
            common_charge_statement_id=stmt.id,
            title="Καθαριότητα Μαρτίου",
            collection_mode="common_charges",
            status="issued",
            silo="building",
            beneficiary_type="building",
            billing_year=2026,
            billing_month=3,
            bill_date=None,
            provider_name="CleanCo",
            provider_paid_date=date(2026, 3, 12),
            receipt_document_path="uploads/clean_2026_03.pdf",
            amount_base=Decimal("120.0000"),
        )
    )
    specific_bill = repo.create_expense_bill(
        ExpenseBillRecord(
            building_id=ctx["building_id"],
            apartment_id=ctx["apt2_id"],
            organization_id=default_org.id,
            title="Επισκευή Υδραυλικών Β1",
            payer_responsibility="owner",
            collection_mode="standalone",
            status="issued",
            silo="ownership",
            beneficiary_type="unit_owner",
            beneficiary_unit_owner_id=ctx["owner1_id"],
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 10),
            amount_base=Decimal("200.0000"),
            contract_number="123456789012",
            payment_reference_code="RF18539007547034",
            ingestion_source="camera_ocr",
            verification_status="pending_review",
        )
    )
    current_future_dated = repo.create_expense_bill(
        ExpenseBillRecord(
            building_id=ctx["building_id"],
            organization_id=default_org.id,
            title="Συντήρηση Καυστήρα",
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 28),
            amount_base=Decimal("150.0000"),
        )
    )
    future_null_bill_date = repo.create_expense_bill(
        ExpenseBillRecord(
            building_id=ctx["building_id"],
            organization_id=default_org.id,
            title="Ετήσια Ασφάλεια Κτηρίου",
            billing_year=2026,
            billing_month=6,
            bill_date=None,
            reminder_start_date=date(2026, 5, 15),
            amount_base=Decimal("420.0000"),
        )
    )
    next_year_future = repo.create_expense_bill(
        ExpenseBillRecord(
            building_id=ctx["building_id"],
            organization_id=default_org.id,
            title="Προϋπολογισμός Επόμενου Έτους",
            billing_year=date.today().year + 1,
            billing_month=1,
            bill_date=None,
            amount_base=Decimal("300.0000"),
        )
    )
    db_session.commit()
    assert past_bill.id is not None and monthly_bill.id is not None and specific_bill.id is not None

    assert repo.get_expense_bill_by_id(monthly_bill.id, organization_id=second_org.id) is None
    assert (
        repo.get_expense_bill_by_uuid(monthly_bill.public_uuid, organization_id=default_org.id)
        == monthly_bill
    )
    assert monthly_bill.provider_paid_date == date(2026, 3, 12)
    assert monthly_bill.receipt_document_path == "uploads/clean_2026_03.pdf"

    # Filtering by collection_mode, status, silo, apartment & batch IDs
    assert [
        b.public_uuid
        for b in repo.list_expense_bills(
            ctx["building_id"],
            billing_year=2026,
            billing_month=3,
            collection_mode="common_charges",
            organization_id=default_org.id,
        )
    ] == [monthly_bill.public_uuid, current_future_dated.public_uuid]

    assert [
        b.public_uuid
        for b in repo.list_expense_bills(
            ctx["building_id"],
            collection_mode="standalone",
            status="issued",
            silo="ownership",
            apartment_id=ctx["apt2_id"],
            organization_id=default_org.id,
        )
    ] == [specific_bill.public_uuid]

    assert repo.list_expense_bills_by_ids([], organization_id=default_org.id) == []
    assert [
        b.public_uuid
        for b in repo.list_expense_bills_by_ids(
            [specific_bill.id, monthly_bill.id, monthly_bill.id],
            organization_id=default_org.id,
        )
    ] == [monthly_bill.public_uuid, specific_bill.public_uuid]
    assert (
        repo.list_expense_bills_by_ids(
            [specific_bill.id, monthly_bill.id],
            organization_id=second_org.id,
        )
        == []
    )

    # Future bills as of 2026-03-15: excludes past (2025-12) and current period with bill_date=None
    future_as_of = repo.list_future_expense_bills(
        ctx["building_id"], as_of_date=date(2026, 3, 15), organization_id=default_org.id
    )
    assert [b.public_uuid for b in future_as_of] == [
        current_future_dated.public_uuid,
        future_null_bill_date.public_uuid,
        next_year_future.public_uuid,
    ]
    assert future_as_of[1].bill_date is None
    assert future_as_of[1].reminder_start_date == date(2026, 5, 15)

    # Default as_of_date=None uses date.today()
    default_future = repo.list_future_expense_bills(
        ctx["building_id"], organization_id=default_org.id
    )
    assert next_year_future.public_uuid in [b.public_uuid for b in default_future]

    updated_bill = repo.update_expense_bill(
        replace(
            future_null_bill_date,
            bill_date=date(2026, 6, 2),
            provider_paid_date=date(2026, 6, 5),
            receipt_document_path="uploads/insurance_2026.pdf",
        ),
        organization_id=default_org.id,
    )
    assert updated_bill is not None
    assert updated_bill.provider_paid_date == date(2026, 6, 5)
    assert updated_bill.receipt_document_path == "uploads/insurance_2026.pdf"

    fetched_specific = repo.get_expense_bill_by_uuid(
        specific_bill.public_uuid, organization_id=default_org.id
    )
    assert fetched_specific is not None
    assert fetched_specific.contract_number == "123456789012"
    assert fetched_specific.payment_reference_code == "RF18539007547034"
    assert fetched_specific.ingestion_source == "camera_ocr"
    assert fetched_specific.verification_status == "pending_review"
    verified_specific = repo.update_expense_bill(
        replace(
            fetched_specific,
            verification_status="verified",
            ingestion_source="provider_api",
        ),
        organization_id=default_org.id,
    )
    assert verified_specific is not None
    assert verified_specific.verification_status == "verified"
    assert verified_specific.ingestion_source == "provider_api"

    assert repo.delete_expense_bill(past_bill.public_uuid, organization_id=second_org.id) is False
    assert repo.delete_expense_bill(past_bill.public_uuid, organization_id=default_org.id) is True
    db_session.commit()
    assert repo.get_expense_bill_by_uuid(past_bill.public_uuid) is None


def test_payments_allocations_multicurrency_and_specific_bill_outstanding(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    ctx = _seed_building_context(db_session, org_id=default_org.id)
    repo = SQLAlchemyLedgerRepository(db_session)

    stmt = repo.get_or_create_statement(
        ctx["building_id"], 2026, 3, organization_id=default_org.id
    )
    assert stmt.id is not None

    monthly_bill = repo.create_expense_bill(
        ExpenseBillRecord(
            building_id=ctx["building_id"],
            organization_id=default_org.id,
            common_charge_statement_id=stmt.id,
            title="ΔΕΗ Κοινοχρήστων",
            collection_mode="common_charges",
            status="issued",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("100.0000"),
        )
    )
    specific_bill = repo.create_expense_bill(
        ExpenseBillRecord(
            building_id=ctx["building_id"],
            apartment_id=ctx["apt2_id"],
            organization_id=default_org.id,
            title="Αλλαγή Θυροτηλεφώνου Β1",
            payer_responsibility="owner",
            collection_mode="standalone",
            status="issued",
            billing_year=2026,
            billing_month=3,
            bill_date=date(2026, 3, 5),
            amount_base=Decimal("200.0000"),
        )
    )
    assessment = repo.create_assessment(
        CommonChargeAssessmentRecord(
            statement_id=stmt.id,
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            organization_id=default_org.id,
            amount_due=Decimal("80.0000"),
        )
    )
    db_session.flush()
    assert monthly_bill.id is not None and specific_bill.id is not None and assessment.id is not None

    # Monthly-sheet bill has no per-bill outstanding tracking; missing/cross-tenant returns 0
    assert (
        repo.get_specific_bill_outstanding(monthly_bill.id, organization_id=default_org.id)
        == Decimal("0.0000")
    )
    assert (
        repo.get_specific_bill_outstanding(specific_bill.id, organization_id=second_org.id)
        == Decimal("0.0000")
    )
    assert (
        repo.get_specific_bill_outstanding(specific_bill.id, organization_id=default_org.id)
        == Decimal("200.0000")
    )

    # Verified multi-currency co-owner payment (no lease_id) with 6-decimal FX & withholding tax
    owner1_payment = repo.create_payment(
        PaymentRecord(
            building_id=ctx["building_id"],
            apartment_id=ctx["apt2_id"],
            lease_id=None,
            unit_owner_id=ctx["owner1_id"],
            organization_id=default_org.id,
            payer_type="owner",
            payment_domain="private_bill",
            idempotency_operation="create",
            idempotency_key="owner1-payment-2026-03",
            payment_date=date(2026, 3, 12),
            currency_original="GBP",
            amount_original=Decimal("100.0000"),
            exchange_rate_to_base=Decimal("1.175325"),
            base_currency="EUR",
            amount_base=Decimal("117.5325"),
            withholding_tax_amount=Decimal("4.2312"),
            verification_status="verified",
            reference_code="SEPA-OWN1-001",
        )
    )
    # Pending-review payment from second co-owner (must NOT settle bill until verified)
    owner2_payment = repo.create_payment(
        PaymentRecord(
            building_id=ctx["building_id"],
            apartment_id=ctx["apt2_id"],
            lease_id=None,
            unit_owner_id=ctx["owner2_id"],
            organization_id=default_org.id,
            payer_type="owner",
            payment_domain="private_bill",
            idempotency_operation="create",
            idempotency_key="owner2-payment-2026-03",
            payment_date=date(2026, 3, 14),
            amount_base=Decimal("82.4675"),
            verification_status="pending_review",
            receipt_file_metadata_flag="missing_exif",
        )
    )
    # Co-tenant verified payment for period assessment
    tenant_payment = repo.create_payment(
        PaymentRecord(
            building_id=ctx["building_id"],
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            organization_id=default_org.id,
            payer_type="tenant",
            payment_domain="common_charges",
            idempotency_operation="create",
            idempotency_key="tenant-payment-2026-03",
            payment_date=date(2026, 3, 15),
            amount_base=Decimal("80.0000"),
            verification_status="verified",
        )
    )
    db_session.flush()
    assert (
        owner1_payment.id is not None
        and owner2_payment.id is not None
        and tenant_payment.id is not None
    )

    # Check multi-currency precision preservation
    fetched_fx = repo.get_payment_by_id(owner1_payment.id, organization_id=default_org.id)
    assert fetched_fx is not None
    assert fetched_fx.exchange_rate_to_base == Decimal("1.175325")
    assert fetched_fx.amount_base == Decimal("117.5325")
    assert fetched_fx.withholding_tax_amount == Decimal("4.2312")
    assert fetched_fx.payment_domain == "private_bill"
    assert fetched_fx.idempotency_operation == "create"
    assert fetched_fx.idempotency_key == "owner1-payment-2026-03"
    assert repo.get_payment_by_uuid(owner1_payment.public_uuid, organization_id=second_org.id) is None

    # Allocations
    alloc_o1 = repo.create_payment_allocation(
        PaymentAllocationRecord(
            payment_id=owner1_payment.id,
            organization_id=default_org.id,
            payment_domain="private_bill",
            target_type="specific_bill",
            expense_bill_id=specific_bill.id,
            unit_owner_id=ctx["owner1_id"],
            allocated_amount=Decimal("117.5325"),
        )
    )
    alloc_o2 = repo.create_payment_allocation(
        PaymentAllocationRecord(
            payment_id=owner2_payment.id,
            organization_id=default_org.id,
            payment_domain="private_bill",
            target_type="specific_bill",
            expense_bill_id=specific_bill.id,
            unit_owner_id=ctx["owner2_id"],
            allocated_amount=Decimal("82.4675"),
        )
    )
    alloc_tenant = repo.create_payment_allocation(
        PaymentAllocationRecord(
            payment_id=tenant_payment.id,
            organization_id=default_org.id,
            target_type="common_charge_assessment",
            common_charge_assessment_id=assessment.id,
            lease_payer_id=ctx["payer1_id"],
            billing_year=2026,
            billing_month=3,
            allocated_amount=Decimal("80.0000"),
        )
    )
    db_session.commit()

    # Pending review allocation must NOT reduce outstanding balance yet
    assert (
        repo.get_specific_bill_outstanding(specific_bill.id, organization_id=default_org.id)
        == Decimal("82.4675")
    )

    # Rejecting keeps it excluded; verifying settles the remaining balance to 0.0000
    rejected = repo.update_payment_verification(
        owner2_payment.public_uuid, "rejected", organization_id=default_org.id
    )
    assert rejected is not None and rejected.verification_status == "rejected"
    assert (
        repo.get_specific_bill_outstanding(specific_bill.id, organization_id=default_org.id)
        == Decimal("82.4675")
    )
    assert (
        repo.update_payment_verification(
            owner2_payment.public_uuid, "verified", organization_id=second_org.id
        )
        is None
    )

    verified = repo.update_payment_verification(
        owner2_payment.public_uuid, "verified", organization_id=default_org.id
    )
    db_session.commit()
    assert verified is not None and verified.verification_status == "verified"
    assert (
        repo.get_specific_bill_outstanding(specific_bill.id, organization_id=default_org.id)
        == Decimal("0.0000")
    )

    # Payment & allocation list queries
    assert len(repo.list_payments(ctx["building_id"], organization_id=default_org.id)) == 3
    assert (
        len(
            repo.list_payments(
                ctx["building_id"],
                apartment_id=ctx["apt2_id"],
                verification_status="verified",
                organization_id=default_org.id,
            )
        )
        == 2
    )
    assert [
        p.public_uuid
        for p in repo.list_payments(
            ctx["building_id"], unit_owner_id=ctx["owner1_id"], organization_id=default_org.id
        )
    ] == [owner1_payment.public_uuid]
    assert [
        p.public_uuid
        for p in repo.list_payments(
            ctx["building_id"], lease_payer_id=ctx["payer1_id"], organization_id=default_org.id
        )
    ] == [tenant_payment.public_uuid]
    assert [
        a.public_uuid
        for a in repo.list_allocations_for_target(
            expense_bill_id=specific_bill.id, organization_id=default_org.id
        )
    ] == [alloc_o1.public_uuid, alloc_o2.public_uuid]
    assert [
        a.public_uuid
        for a in repo.list_allocations_for_target(
            common_charge_assessment_id=assessment.id, organization_id=default_org.id
        )
    ] == [alloc_tenant.public_uuid]
    assert repo.list_allocations_for_target(organization_id=default_org.id) == []

    payment_allocs = repo.list_allocations_for_payment(
        owner1_payment.id, organization_id=default_org.id
    )
    db_session.close()

    # Closed-session access & immutability on returned allocation records
    assert len(payment_allocs) == 1
    assert payment_allocs[0].allocated_amount == Decimal("117.5325")
    assert payment_allocs[0].payment_domain == "private_bill"
    with pytest.raises(FrozenInstanceError):
        payment_allocs[0].allocated_amount = Decimal("0.0000")  # type: ignore[misc]


def test_delete_assessments_for_statement_and_ledger_schemas(
    db_session: Session,
    default_org: IamOrganization,
) -> None:
    from pydantic import ValidationError

    from app.schemas import ExpenseBillCreate, PaymentCreate

    ctx = _seed_building_context(db_session, org_id=default_org.id)
    repo = SQLAlchemyLedgerRepository(db_session)

    stmt = repo.get_or_create_statement(
        ctx["building_id"], 2026, 5, organization_id=default_org.id
    )
    assert stmt.id is not None

    repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id,
            statement_id=stmt.id,
            apartment_id=ctx["apt1_id"],
            lease_payer_id=ctx["payer1_id"],
            amount_due=Decimal("50.0000"),
        )
    )
    repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id,
            statement_id=stmt.id,
            apartment_id=ctx["apt2_id"],
            unit_owner_id=ctx["owner1_id"],
            payer_responsibility="owner",
            amount_due=Decimal("30.0000"),
        )
    )

    assert len(repo.list_assessments_for_statement(stmt.id, organization_id=default_org.id)) == 2
    deleted = repo.delete_assessments_for_statement(stmt.id, organization_id=default_org.id)
    assert deleted == 2
    assert repo.list_assessments_for_statement(stmt.id, organization_id=default_org.id) == []
    # Idempotent when already empty
    assert repo.delete_assessments_for_statement(stmt.id, organization_id=default_org.id) == 0

    # Verify UUID-only Pydantic v2 schemas reject extra fields & non-positive amounts
    with pytest.raises(ValidationError):
        ExpenseBillCreate(
            building_uuid="b-1",
            title="ΔΕΗ",
            billing_year=2026,
            billing_month=5,
            amount_base=Decimal("0"),
        )
    with pytest.raises(ValidationError):
        PaymentCreate(
            building_uuid="b-1",
            amount_base=Decimal("10.00"),
            payment_date=date(2026, 5, 1),
            unknown_field="x",  # type: ignore[call-arg]
        )


def test_expense_bill_new_fields_and_expense_allocations_crud_and_batch(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    ctx = _seed_building_context(db_session, org_id=default_org.id)
    repo = SQLAlchemyLedgerRepository(db_session)

    oil_bill = repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            title="Πετρέλαιο Move-In Α1",
            payer_responsibility="tenant",
            collection_mode="standalone",
            status="issued",
            billing_year=2026,
            billing_month=1,
            bill_date=date(2026, 1, 10),
            amount_base=Decimal("100.0000"),
            entry_direction="charge",
            origin_type="oil_move_in",
            manual_override=False,
        )
    )
    refund_bill = repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            title="Επιστροφή Πετρελαίου Move-Out Α1",
            payer_responsibility="tenant",
            collection_mode="standalone",
            status="issued",
            billing_year=2026,
            billing_month=6,
            bill_date=date(2026, 6, 30),
            amount_base=Decimal("50.0000"),
            entry_direction="refund",
            origin_type="oil_move_out",
            manual_override=True,
        )
    )
    owner_bill = repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            apartment_id=ctx["apt2_id"],
            title="Επισκευή Ιδιοκτητών Β1",
            payer_responsibility="owner",
            collection_mode="standalone",
            status="issued",
            billing_year=2026,
            billing_month=2,
            amount_base=Decimal("200.0000"),
        )
    )
    db_session.commit()
    assert oil_bill.id is not None and refund_bill.id is not None and owner_bill.id is not None

    # Verify new ExpenseBill fields round-trip & update
    assert oil_bill.lease_id == ctx["lease_id"]
    assert oil_bill.entry_direction == "charge"
    assert oil_bill.origin_type == "oil_move_in"
    assert oil_bill.manual_override is False
    assert refund_bill.entry_direction == "refund"
    assert refund_bill.origin_type == "oil_move_out"
    assert refund_bill.manual_override is True

    updated_oil = repo.update_expense_bill(
        replace(oil_bill, manual_override=True, origin_type="oil_purchase"),
        organization_id=default_org.id,
    )
    assert updated_oil is not None
    assert updated_oil.manual_override is True
    assert updated_oil.origin_type == "oil_purchase"

    # Cross-tenant create rejected
    with pytest.raises(ValueError, match="outside the organization scope"):
        repo.create_expense_allocation(
            ExpenseAllocationRecord(
                organization_id=second_org.id,
                building_id=ctx["building_id"],
                expense_bill_id=oil_bill.id,
                apartment_id=ctx["apt1_id"],
                lease_id=ctx["lease_id"],
                lease_payer_id=ctx["payer1_id"],
                collection_mode="standalone",
                amount_due=Decimal("100.0000"),
            )
        )

    # Create roommate allocations + owner allocation
    ea_p1 = repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            expense_bill_id=oil_bill.id,
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            payer_responsibility="tenant",
            payer_name="Γεωργίου Κώστας",
            share_pct=Decimal("60.0000"),
            currency="EUR",
            amount_due=Decimal("60.0000"),
            due_date=date(2026, 1, 31),
            collection_mode="standalone",
        )
    )
    ea_p2 = repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            expense_bill_id=oil_bill.id,
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer2_id"],
            payer_responsibility="tenant",
            payer_name="Ελένη Σ.",
            share_pct=Decimal("40.0000"),
            currency="EUR",
            amount_due=Decimal("40.0000"),
            due_date=date(2026, 1, 31),
            collection_mode="standalone",
        )
    )
    ea_o1 = repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            expense_bill_id=owner_bill.id,
            apartment_id=ctx["apt2_id"],
            unit_owner_id=ctx["owner1_id"],
            payer_responsibility="owner",
            payer_name="Παπαδόπουλος Νίκος",
            share_pct=Decimal("60.0000"),
            currency="EUR",
            amount_due=Decimal("120.0000"),
            collection_mode="standalone",
        )
    )
    db_session.commit()
    assert ea_p1.id is not None and ea_p2.id is not None and ea_o1.id is not None
    assert ea_p1.balance_due == Decimal("60.0000")

    with pytest.raises(FrozenInstanceError):
        ea_p1.amount_due = Decimal("1.0000")  # type: ignore[misc]

    # Tenant-isolated reads
    assert repo.get_expense_allocation_by_id(ea_p1.id, organization_id=second_org.id) is None
    assert (
        repo.get_expense_allocation_by_uuid(ea_p1.public_uuid, organization_id=second_org.id)
        is None
    )
    assert repo.get_expense_allocation_by_id(ea_p1.id, organization_id=default_org.id) == ea_p1
    assert (
        repo.get_expense_allocation_by_uuid(ea_p1.public_uuid, organization_id=default_org.id)
        == ea_p1
    )

    # Batch filters
    assert (
        repo.list_expense_allocations(organization_id=default_org.id, expense_bill_ids=[]) == []
    )
    assert repo.list_expense_allocations(organization_id=default_org.id, lease_ids=[]) == []
    assert repo.list_expense_allocations(organization_id=default_org.id, lease_payer_ids=[]) == []
    assert repo.list_expense_allocations(organization_id=second_org.id) == []
    assert [
        a.public_uuid
        for a in repo.list_expense_allocations(
            organization_id=default_org.id,
            expense_bill_ids=[oil_bill.id, owner_bill.id],
        )
    ] == [ea_p1.public_uuid, ea_p2.public_uuid, ea_o1.public_uuid]
    assert [
        a.public_uuid
        for a in repo.list_expense_allocations(
            organization_id=default_org.id,
            lease_ids=[ctx["lease_id"]],
            lease_payer_ids=[ctx["payer2_id"]],
        )
    ] == [ea_p2.public_uuid]
    assert [
        a.public_uuid
        for a in repo.list_expense_allocations(
            organization_id=default_org.id,
            apartment_id=ctx["apt2_id"],
            unit_owner_id=ctx["owner1_id"],
        )
    ] == [ea_o1.public_uuid]

    # Update & bill-reassignment guard
    updated_p2 = repo.update_expense_allocation(
        replace(ea_p2, notes="Σημείωση συγκατοίκου"),
        organization_id=default_org.id,
    )
    assert updated_p2 is not None and updated_p2.notes == "Σημείωση συγκατοίκου"
    assert (
        repo.update_expense_allocation(
            replace(ea_p2, notes="hack"),
            organization_id=second_org.id,
        )
        is None
    )
    with pytest.raises(ValueError, match="different expense bill"):
        repo.update_expense_allocation(
            replace(ea_p2, expense_bill_id=owner_bill.id),
            organization_id=default_org.id,
        )

    # Link a verified partial payment and a pending payment to ea_p1
    pay_verified = repo.create_payment(
        PaymentRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            payment_domain="private_bill",
            idempotency_operation="create",
            idempotency_key="oil-ea-p1-verified",
            payment_date=date(2026, 1, 15),
            amount_base=Decimal("25.0000"),
            verification_status="verified",
        )
    )
    pay_pending = repo.create_payment(
        PaymentRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            payment_domain="private_bill",
            idempotency_operation="create",
            idempotency_key="oil-ea-p1-pending",
            payment_date=date(2026, 1, 16),
            amount_base=Decimal("10.0000"),
            verification_status="pending_review",
        )
    )
    db_session.flush()
    assert pay_verified.id is not None and pay_pending.id is not None

    pa_verified = repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=default_org.id,
            payment_id=pay_verified.id,
            payment_domain="private_bill",
            target_type="specific_bill",
            expense_bill_id=oil_bill.id,
            expense_allocation_id=ea_p1.id,
            lease_payer_id=ctx["payer1_id"],
            allocated_amount=Decimal("25.0000"),
        )
    )
    pa_pending = repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=default_org.id,
            payment_id=pay_pending.id,
            payment_domain="private_bill",
            target_type="specific_bill",
            expense_bill_id=oil_bill.id,
            expense_allocation_id=ea_p1.id,
            lease_payer_id=ctx["payer1_id"],
            allocated_amount=Decimal("10.0000"),
        )
    )
    db_session.commit()

    # Payment allocation round-trip & list_allocations_for_target by expense_allocation_id
    assert pa_verified.expense_allocation_id == ea_p1.id
    assert [
        pa.public_uuid
        for pa in repo.list_allocations_for_target(
            expense_allocation_id=ea_p1.id,
            organization_id=default_org.id,
        )
    ] == [pa_verified.public_uuid, pa_pending.public_uuid]
    assert (
        repo.list_allocations_for_target(
            expense_allocation_id=ea_p1.id,
            organization_id=second_org.id,
        )
        == []
    )

    # Outstanding counts only verified payments
    assert repo.get_expense_allocation_outstanding(
        ea_p1.id, organization_id=default_org.id
    ) == Decimal("35.0000")
    assert repo.get_expense_allocation_outstanding(
        ea_p1.id, organization_id=second_org.id
    ) == Decimal("0.0000")

    # Update settlement & filter unpaid_only / status
    settled_p1 = repo.update_expense_allocation_settlement(
        ea_p1.public_uuid,
        amount_paid=Decimal("25.0000"),
        status="partially_paid",
        organization_id=default_org.id,
    )
    assert settled_p1 is not None and settled_p1.balance_due == Decimal("35.0000")
    assert (
        repo.update_expense_allocation_settlement(
            ea_p1.public_uuid,
            amount_paid=Decimal("0.0000"),
            status="unpaid",
            organization_id=second_org.id,
        )
        is None
    )
    assert [
        a.public_uuid
        for a in repo.list_expense_allocations(
            organization_id=default_org.id,
            expense_bill_id=oil_bill.id,
            status="partially_paid",
        )
    ] == [ea_p1.public_uuid]
    assert [
        a.public_uuid
        for a in repo.list_expense_allocations(
            organization_id=default_org.id,
            expense_bill_id=oil_bill.id,
            unpaid_only=True,
        )
    ] == [ea_p1.public_uuid, ea_p2.public_uuid]

    # replace_expense_allocations_for_bill guards
    assert (
        repo.replace_expense_allocations_for_bill(
            oil_bill.id, [], organization_id=second_org.id
        )
        is None
    )
    with pytest.raises(ValueError, match="organization does not match"):
        repo.replace_expense_allocations_for_bill(
            oil_bill.id,
            [replace(ea_p1, organization_id=second_org.id)],
            organization_id=default_org.id,
        )
    with pytest.raises(ValueError, match="bill does not match"):
        repo.replace_expense_allocations_for_bill(
            oil_bill.id,
            [replace(ea_o1, expense_bill_id=owner_bill.id)],
            organization_id=default_org.id,
        )
    # Cannot drop ea_p1 because payment allocations reference it
    with pytest.raises(ValueError, match="referenced by payment allocations"):
        repo.replace_expense_allocations_for_bill(
            oil_bill.id,
            [ea_p2],
            organization_id=default_org.id,
        )

    # Replacing updates ea_p1 in place (preserving amount_paid & recomputing status) and drops ea_p2
    replaced = repo.replace_expense_allocations_for_bill(
        oil_bill.id,
        [
            ExpenseAllocationRecord(
                organization_id=default_org.id,
                building_id=ctx["building_id"],
                expense_bill_id=oil_bill.id,
                apartment_id=ctx["apt1_id"],
                lease_id=ctx["lease_id"],
                lease_payer_id=ctx["payer1_id"],
                payer_responsibility="tenant",
                payer_name="Γεωργίου Κώστας",
                share_pct=Decimal("100.0000"),
                currency="EUR",
                amount_due=Decimal("25.0000"),
                amount_paid=Decimal("0.0000"),
                status="unpaid",
                collection_mode="standalone",
            )
        ],
        organization_id=default_org.id,
    )
    db_session.commit()
    assert replaced is not None
    assert len(replaced) == 1
    assert replaced[0].id == ea_p1.id
    assert replaced[0].amount_due == Decimal("25.0000")
    assert replaced[0].amount_paid == Decimal("25.0000")
    assert replaced[0].status == "paid"
    assert (
        repo.list_expense_allocations(
            organization_id=default_org.id,
            expense_bill_id=oil_bill.id,
            unpaid_only=True,
        )
        == []
    )
    assert repo.get_expense_allocation_outstanding(
        ea_p1.id, organization_id=default_org.id
    ) == Decimal("0.0000")

    # delete_expense_allocation: cross-tenant False, linked raises IntegrityError, unlinked True
    assert (
        repo.delete_expense_allocation(ea_o1.public_uuid, organization_id=second_org.id) is False
    )
    with pytest.raises(IntegrityError):
        repo.delete_expense_allocation(ea_p1.public_uuid, organization_id=default_org.id)
    db_session.rollback()
    assert (
        repo.delete_expense_allocation(ea_o1.public_uuid, organization_id=default_org.id) is True
    )
    db_session.commit()
    assert (
        repo.get_expense_allocation_by_uuid(ea_o1.public_uuid, organization_id=default_org.id)
        is None
    )


def test_provider_payments_cost_breakdown_actual_payer_and_batch_reload(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    ctx = _seed_building_context(db_session, org_id=default_org.id)
    repo = SQLAlchemyLedgerRepository(db_session)

    stmt = repo.get_or_create_statement(
        ctx["building_id"], 2026, 4, organization_id=default_org.id
    )
    assert stmt.id is not None

    monthly_bill = repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            common_charge_statement_id=stmt.id,
            title="ΔΕΗ Απριλίου",
            collection_mode="common_charges",
            status="issued",
            silo="building",
            beneficiary_type="building",
            billing_year=2026,
            billing_month=4,
            amount_base=Decimal("100.0000"),
            provider_name="ΔΕΗ",
        )
    )
    standalone_bill = repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            apartment_id=ctx["apt1_id"],
            title="Φυσικό Αέριο Α1",
            collection_mode="standalone",
            status="issued",
            silo="building",
            beneficiary_type="building",
            billing_year=2026,
            billing_month=4,
            amount_base=Decimal("184.1400"),
        )
    )
    assessment = repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=default_org.id,
            statement_id=stmt.id,
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            payer_responsibility="tenant",
            amount_due=Decimal("60.0000"),
        )
    )
    assert monthly_bill.id is not None and standalone_bill.id is not None and assessment.id is not None

    # Monthly cost-breakdown allocation linked to CommonChargeAssessment
    cc_alloc = repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            expense_bill_id=monthly_bill.id,
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            payer_responsibility="tenant",
            share_pct=Decimal("60.0000"),
            currency="EUR",
            amount_due=Decimal("60.0000"),
            collection_mode="common_charges",
            common_charge_assessment_id=assessment.id,
        )
    )
    standalone_alloc = repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            expense_bill_id=standalone_bill.id,
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            payer_responsibility="tenant",
            share_pct=Decimal("100.0000"),
            currency="EUR",
            amount_due=Decimal("184.1400"),
            collection_mode="standalone",
        )
    )
    db_session.commit()

    # DB enforces matching collection_mode between ExpenseBill and ExpenseAllocation
    with pytest.raises(IntegrityError):
        repo.create_expense_allocation(
            ExpenseAllocationRecord(
                organization_id=default_org.id,
                building_id=ctx["building_id"],
                expense_bill_id=monthly_bill.id,
                apartment_id=ctx["apt2_id"],
                unit_owner_id=ctx["owner1_id"],
                payer_responsibility="owner",
                share_pct=Decimal("40.0000"),
                currency="EUR",
                amount_due=Decimal("40.0000"),
                collection_mode="standalone",
            )
        )
    db_session.rollback()

    # Provider payments (partial 70 + 30) and cross-org guard
    with pytest.raises(ValueError, match="outside the organization scope"):
        repo.record_provider_payment(
            ProviderPaymentRecord(
                organization_id=second_org.id,
                building_id=ctx["building_id"],
                expense_bill_id=monthly_bill.id,
                payment_date=date(2026, 4, 10),
                amount=Decimal("70.0000"),
                currency="EUR",
                funding_source="building_bank",
                payment_method="bank_transfer",
            )
        )

    pp1 = repo.record_provider_payment(
        ProviderPaymentRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            expense_bill_id=monthly_bill.id,
            payment_date=date(2026, 4, 10),
            amount=Decimal("70.0000"),
            currency="EUR",
            funding_source="building_bank",
            payment_method="bank_transfer",
            idempotency_key="pp-dei-2026-04-a",
            reference_code="RF-DEI-1",
        )
    )
    pp2 = repo.record_provider_payment(
        ProviderPaymentRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            expense_bill_id=monthly_bill.id,
            payment_date=date(2026, 4, 15),
            amount=Decimal("30.0000"),
            currency="EUR",
            funding_source="manager_personal",
            payment_method="cash",
            payer_name="Διαχειριστής",
            idempotency_key="pp-dei-2026-04-b",
        )
    )

    # Payment with distinct ActualPayerRef (third_party) + batch allocation lookup
    pay1 = repo.create_payment(
        PaymentRecord(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            apartment_id=ctx["apt1_id"],
            lease_id=ctx["lease_id"],
            lease_payer_id=ctx["payer1_id"],
            payer_type="tenant",
            payment_domain="combined",
            idempotency_operation="create",
            idempotency_key="combined-2026-04-reload",
            payment_date=date(2026, 4, 18),
            amount_base=Decimal("244.1400"),
            verification_status="verified",
            reference_code="TX-451",
            actual_payer=ActualPayerRef(
                display_name="Σύζυγος Ενοίκου",
                party_kind="third_party",
                reference="TX-451",
            ),
        )
    )
    assert pay1.id is not None and standalone_alloc.id is not None
    pa_cc = repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=default_org.id,
            payment_id=pay1.id,
            payment_domain="common_charges",
            target_type="common_charge_assessment",
            common_charge_assessment_id=assessment.id,
            lease_payer_id=ctx["payer1_id"],
            billing_year=2026,
            billing_month=4,
            allocated_amount=Decimal("60.0000"),
        )
    )
    pa_sa = repo.create_payment_allocation(
        PaymentAllocationRecord(
            organization_id=default_org.id,
            payment_id=pay1.id,
            payment_domain="private_bill",
            target_type="specific_bill",
            expense_bill_id=standalone_bill.id,
            expense_allocation_id=standalone_alloc.id,
            lease_payer_id=ctx["payer1_id"],
            billing_year=2026,
            billing_month=4,
            allocated_amount=Decimal("184.1400"),
        )
    )
    db_session.commit()

    # Full reload from database (clear identity map)
    db_session.expire_all()

    assert repo.get_provider_payment_by_uuid(pp1.public_uuid, organization_id=second_org.id) is None
    reloaded_pp1 = repo.get_provider_payment_by_uuid(pp1.public_uuid, organization_id=default_org.id)
    assert reloaded_pp1 is not None and reloaded_pp1.amount == Decimal("70.0000")
    assert repo.list_provider_payments(
        organization_id=default_org.id,
        expense_bill_ids=[],
    ) == []
    assert [
        p.public_uuid
        for p in repo.list_provider_payments(
            organization_id=default_org.id,
            building_id=ctx["building_id"],
            expense_bill_ids=[monthly_bill.id, standalone_bill.id],
        )
    ] == [pp1.public_uuid, pp2.public_uuid]
    assert repo.list_provider_payments(
        organization_id=second_org.id,
        expense_bill_ids=[monthly_bill.id],
    ) == []

    # Cost-breakdown vs standalone batch filtering
    assert [
        a.public_uuid
        for a in repo.list_expense_allocations(
            organization_id=default_org.id,
            collection_mode="common_charges",
            common_charge_assessment_ids=[assessment.id],
        )
    ] == [cc_alloc.public_uuid]
    assert [
        a.public_uuid
        for a in repo.list_expense_allocations(
            organization_id=default_org.id,
            common_charge_assessment_id=assessment.id,
        )
    ] == [cc_alloc.public_uuid]
    assert (
        repo.list_expense_allocations(
            organization_id=default_org.id,
            common_charge_assessment_ids=[],
        )
        == []
    )
    assert [
        a.public_uuid
        for a in repo.list_expense_allocations(
            organization_id=default_org.id,
            collection_mode="standalone",
            expense_bill_ids=[monthly_bill.id, standalone_bill.id],
        )
    ] == [standalone_alloc.public_uuid]

    # Actual payer survived commit + full reload
    reloaded_pay = repo.get_payment_by_uuid(pay1.public_uuid, organization_id=default_org.id)
    assert reloaded_pay is not None
    assert reloaded_pay.payment_domain == "combined"
    assert reloaded_pay.actual_payer is not None
    assert reloaded_pay.actual_payer.display_name == "Σύζυγος Ενοίκου"
    assert reloaded_pay.actual_payer.party_kind == "third_party"

    # Batch payment allocation reload
    assert repo.list_allocations_for_payments([], organization_id=default_org.id) == []
    assert repo.list_allocations_for_payments([pay1.id], organization_id=second_org.id) == []
    assert [
        a.public_uuid
        for a in repo.list_allocations_for_payments(
            [pay1.id, pay1.id],
            organization_id=default_org.id,
        )
    ] == [pa_cc.public_uuid, pa_sa.public_uuid]
    assert repo.get_expense_allocation_outstanding(
        standalone_alloc.id, organization_id=default_org.id
    ) == Decimal("0.0000")
