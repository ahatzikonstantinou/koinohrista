from __future__ import annotations

import inspect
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
    AdvanceCommitmentRecord,
    AdvanceRequestRecord,
    AdvanceSettlementRecord,
    CommonChargeAssessmentRecord,
    CreditEntryRecord,
    CreditSourceRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    FinancialRelationshipKey,
    InterSiloSettlementRecord,
    PaymentAllocationRecord,
    PaymentRecord,
    ProviderPaymentRecord,
    ReceivableTargetRef,
    ReversalEntryRecord,
)
from app.domain.rent import RentChargeBeneficiaryRecord, RentChargePayerRecord, RentChargeRecord
from app.repositories.building_repo import SQLAlchemyBuildingRepository
from app.repositories.finance_repo import SQLAlchemyFinanceRepository
from app.repositories.interfaces import FinanceLedgerRepositoryPort
from app.repositories.ledger_repo import SQLAlchemyLedgerRepository
from app.repositories.rent_repo import SQLAlchemyRentRepository


def _seed_context(db_session: Session, *, org_id: int, currency: str = "EUR") -> dict[str, object]:
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)
    r_repo = SQLAlchemyRentRepository(db_session)

    building = b_repo.create_building(
        BuildingRecord(name="Ευδόξου 26", organization_id=org_id, base_currency=currency)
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
            apartment_id=apt1.id,
            organization_id=org_id,
            owner_name="Ιδιοκτήτης Α",
            ownership_share_pct=Decimal("100.0000"),
        )
    )
    owner2 = b_repo.create_unit_owner(
        UnitOwnerRecord(
            apartment_id=apt2.id,
            organization_id=org_id,
            owner_name="Ιδιοκτήτης Β",
            ownership_share_pct=Decimal("100.0000"),
        )
    )
    assert owner1.id is not None and owner2.id is not None

    lease1 = b_repo.create_lease(
        LeaseRecord(
            apartment_id=apt1.id,
            organization_id=org_id,
            tenant_name="Μισθωτής 1",
            start_date=date(2026, 1, 1),
            monthly_rent=Decimal("500.0000"),
            currency=currency,
        )
    )
    assert lease1.id is not None
    payer1 = b_repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=lease1.id,
            organization_id=org_id,
            payer_name="Μισθωτής 1",
            payer_role="tenant",
            split_type="percentage",
            split_value=Decimal("60.0000"),
        )
    )
    payer2 = b_repo.create_lease_payer(
        LeasePayerRecord(
            lease_id=lease1.id,
            organization_id=org_id,
            payer_name="Συγκάτοικος 2",
            payer_role="co_tenant",
            split_type="percentage",
            split_value=Decimal("40.0000"),
        )
    )
    assert payer1.id is not None and payer2.id is not None

    stmt = l_repo.get_or_create_statement(
        building.id, 2026, 3, organization_id=org_id, currency=currency
    )
    assert stmt.id is not None
    assessment1 = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id,
            statement_id=stmt.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=payer1.id,
            payer_responsibility="tenant",
            currency=currency,
            amount_due=Decimal("80.0000"),
        )
    )
    assessment2 = l_repo.create_assessment(
        CommonChargeAssessmentRecord(
            organization_id=org_id,
            statement_id=stmt.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=payer2.id,
            payer_responsibility="tenant",
            currency=currency,
            amount_due=Decimal("40.0000"),
        )
    )
    bill_building = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=org_id,
            building_id=building.id,
            title="Φυσικό αέριο",
            billing_year=2026,
            billing_month=3,
            currency_original=currency,
            amount_original=Decimal("100.0000"),
            base_currency=currency,
            amount_base=Decimal("100.0000"),
            collection_mode="standalone",
            status="issued",
            silo="building",
            beneficiary_type="building",
        )
    )
    assert bill_building.id is not None
    alloc1 = l_repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=org_id,
            expense_bill_id=bill_building.id,
            building_id=building.id,
            apartment_id=apt1.id,
            lease_id=lease1.id,
            lease_payer_id=payer1.id,
            payer_responsibility="tenant",
            payer_name="Μισθωτής 1",
            currency=currency,
            amount_due=Decimal("60.0000"),
            collection_mode="standalone",
            beneficiary_type="building",
        )
    )
    rent_charge = r_repo.create_rent_charge(
        RentChargeRecord(
            organization_id=org_id,
            lease_id=lease1.id,
            period_start=date(2026, 3, 1),
            period_end=date(2026, 4, 1),
            contractual_amount=Decimal("500.0000"),
            amount_due=Decimal("500.0000"),
            currency=currency,
        )
    )
    assert rent_charge.id is not None
    r_repo.create_charge_beneficiary(
        RentChargeBeneficiaryRecord(
            organization_id=org_id,
            rent_charge_id=rent_charge.id,
            beneficiary_id=owner1.id,
            ownership_right="full_ownership",
            share_percentage=Decimal("100.0000"),
            amount_expected=Decimal("500.0000"),
        )
    )
    rcp1 = r_repo.create_charge_payer(
        RentChargePayerRecord(
            organization_id=org_id,
            rent_charge_id=rent_charge.id,
            payer_id=payer1.id,
            amount_responsible=Decimal("300.0000"),
        )
    )

    rel_t1_bldg = FinancialRelationshipKey(
        organization_id=org_id,
        building_id=building.id,
        apartment_id=apt1.id,
        payer_responsibility="tenant",
        payer_role="primary_tenant",
        silo="building",
        beneficiary_type="building",
        beneficiary_id=building.id,
        currency=currency,
        lease_id=lease1.id,
        lease_payer_id=payer1.id,
    )
    rel_t2_bldg = FinancialRelationshipKey(
        organization_id=org_id,
        building_id=building.id,
        apartment_id=apt1.id,
        payer_responsibility="tenant",
        payer_role="co_tenant",
        silo="building",
        beneficiary_type="building",
        beneficiary_id=building.id,
        currency=currency,
        lease_id=lease1.id,
        lease_payer_id=payer2.id,
    )
    rel_t1_own = FinancialRelationshipKey(
        organization_id=org_id,
        building_id=building.id,
        apartment_id=apt1.id,
        payer_responsibility="tenant",
        payer_role="primary_tenant",
        silo="ownership",
        beneficiary_type="unit_owner",
        beneficiary_id=owner1.id,
        currency=currency,
        lease_id=lease1.id,
        lease_payer_id=payer1.id,
    )
    rel_o1_bldg = FinancialRelationshipKey(
        organization_id=org_id,
        building_id=building.id,
        apartment_id=apt1.id,
        payer_responsibility="owner",
        payer_role="owner",
        silo="building",
        beneficiary_type="building",
        beneficiary_id=building.id,
        currency=currency,
        unit_owner_id=owner1.id,
    )

    return {
        "building": building,
        "apt1": apt1,
        "apt2": apt2,
        "owner1": owner1,
        "owner2": owner2,
        "lease1": lease1,
        "payer1": payer1,
        "payer2": payer2,
        "assessment1": assessment1,
        "assessment2": assessment2,
        "bill_building": bill_building,
        "alloc1": alloc1,
        "rent_charge": rent_charge,
        "rcp1": rcp1,
        "rel_t1_bldg": rel_t1_bldg,
        "rel_t2_bldg": rel_t2_bldg,
        "rel_t1_own": rel_t1_own,
        "rel_o1_bldg": rel_o1_bldg,
    }


def test_finance_repository_conforms_to_port(db_session: Session) -> None:
    repo = SQLAlchemyFinanceRepository(db_session)
    assert isinstance(repo, FinanceLedgerRepositoryPort)


def test_finance_repository_method_signatures_match_port() -> None:
    protocol_methods = {
        name: inspect.signature(member)
        for name, member in inspect.getmembers(FinanceLedgerRepositoryPort, predicate=callable)
        if not name.startswith("_")
    }
    for name, expected_sig in protocol_methods.items():
        actual = getattr(SQLAlchemyFinanceRepository, name)
        assert inspect.signature(actual) == expected_sig, f"Signature mismatch for {name}"


def test_credit_balance_filters_before_aggregation_and_excludes_restricted_and_pending(
    db_session: Session,
    default_org: IamOrganization,
    second_org: IamOrganization,
) -> None:
    ctx = _seed_context(db_session, org_id=default_org.id)
    ctx_other = _seed_context(db_session, org_id=second_org.id)
    repo = SQLAlchemyFinanceRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)

    rel_t1: FinancialRelationshipKey = ctx["rel_t1_bldg"]  # type: ignore[assignment]
    rel_t2: FinancialRelationshipKey = ctx["rel_t2_bldg"]  # type: ignore[assignment]
    rel_t1_usd = FinancialRelationshipKey(
        organization_id=default_org.id,
        building_id=rel_t1.building_id,
        apartment_id=rel_t1.apartment_id,
        payer_responsibility="tenant",
        payer_role="primary_tenant",
        silo="building",
        beneficiary_type="building",
        beneficiary_id=rel_t1.building_id,
        currency="USD",
        lease_id=rel_t1.lease_id,
        lease_payer_id=rel_t1.lease_payer_id,
    )

    # Free credit for payer 1 (EUR): 50.0000
    s1 = repo.create_credit_source(
        CreditSourceRecord(
            organization_id=default_org.id,
            relationship=rel_t1,
            source_type="prepayment",
            original_amount=Decimal("50.0000"),
            effective_date=date(2026, 3, 1),
        )
    )
    # Restricted credit for payer 1 (EUR): 200.0000 (excluded by default)
    repo.create_credit_source(
        CreditSourceRecord(
            organization_id=default_org.id,
            relationship=rel_t1,
            source_type="correction",
            original_amount=Decimal("200.0000"),
            effective_date=date(2026, 3, 1),
            is_restricted=True,
        )
    )
    # Co-tenant credit (EUR): 75.0000
    repo.create_credit_source(
        CreditSourceRecord(
            organization_id=default_org.id,
            relationship=rel_t2,
            source_type="prepayment",
            original_amount=Decimal("75.0000"),
            effective_date=date(2026, 3, 1),
        )
    )
    # Same payer, different currency (USD): 99.0000
    repo.create_credit_source(
        CreditSourceRecord(
            organization_id=default_org.id,
            relationship=rel_t1_usd,
            source_type="prepayment",
            original_amount=Decimal("99.0000"),
            currency="USD",
            effective_date=date(2026, 3, 1),
        )
    )
    # Other org credit: 500.0000
    repo.create_credit_source(
        CreditSourceRecord(
            organization_id=second_org.id,
            relationship=ctx_other["rel_t1_bldg"],  # type: ignore[arg-type]
            source_type="prepayment",
            original_amount=Decimal("500.0000"),
            effective_date=date(2026, 3, 1),
        )
    )

    # Pending payment cannot create a credit source.
    pending_pmt = l_repo.create_payment(
        PaymentRecord(
            organization_id=default_org.id,
            building_id=rel_t1.building_id,
            apartment_id=rel_t1.apartment_id,
            lease_id=rel_t1.lease_id,
            lease_payer_id=rel_t1.lease_payer_id,
            payment_date=date(2026, 3, 2),
            amount_base=Decimal("40.0000"),
            amount_original=Decimal("40.0000"),
            currency_original="EUR",
            verification_status="pending_review",
        )
    )
    with pytest.raises(ValueError, match="verified"):
        repo.create_credit_source(
            CreditSourceRecord(
                organization_id=default_org.id,
                relationship=rel_t1,
                source_type="overpayment",
                original_amount=Decimal("40.0000"),
                effective_date=date(2026, 3, 2),
                payment_id=pending_pmt.id,
            )
        )

    assert repo.get_available_credit_balance(
        organization_id=default_org.id, relationship=rel_t1
    ) == Decimal("50.0000")
    assert repo.get_available_credit_balance(
        organization_id=default_org.id, relationship=rel_t1, include_restricted=True
    ) == Decimal("250.0000")
    assert repo.get_available_credit_balance(
        organization_id=default_org.id, relationship=rel_t2
    ) == Decimal("75.0000")
    assert repo.get_available_credit_balance(
        organization_id=default_org.id, relationship=rel_t1_usd
    ) == Decimal("99.0000")

    # Apply 32.0000 from s1 to payer 1's assessment -> 18.0000 left; then reverse 10.0000 -> 28.0000 left.
    assessment1 = ctx["assessment1"]
    app_entry = repo.create_credit_entry(
        CreditEntryRecord(
            organization_id=default_org.id,
            credit_source_id=s1.id,  # type: ignore[arg-type]
            entry_type="application",
            amount=Decimal("32.0000"),
            currency="EUR",
            effective_date=date(2026, 3, 3),
            target=ReceivableTargetRef(
                target_type="common_charge_assessment",
                target_id=assessment1.id,  # type: ignore[attr-defined]
                target_uuid=assessment1.public_uuid,  # type: ignore[attr-defined]
                currency="EUR",
            ),
        )
    )
    assert app_entry.target is not None
    assert app_entry.target.target_uuid == assessment1.public_uuid  # type: ignore[attr-defined]
    assert repo.get_available_credit_balance(
        organization_id=default_org.id, relationship=rel_t1
    ) == Decimal("18.0000")

    # Insufficient balance check
    with pytest.raises(ValueError, match="Insufficient"):
        repo.create_credit_entry(
            CreditEntryRecord(
                organization_id=default_org.id,
                credit_source_id=s1.id,  # type: ignore[arg-type]
                entry_type="refund",
                amount=Decimal("20.0000"),
                currency="EUR",
                effective_date=date(2026, 3, 4),
            )
        )

    # Reverse 10.0000 restores available balance to 28.0000
    repo.create_credit_entry(
        CreditEntryRecord(
            organization_id=default_org.id,
            credit_source_id=s1.id,  # type: ignore[arg-type]
            entry_type="reversal",
            amount=Decimal("10.0000"),
            currency="EUR",
            effective_date=date(2026, 3, 4),
            reverses_entry_id=app_entry.id,
        )
    )
    assert repo.get_available_credit_balance(
        organization_id=default_org.id, relationship=rel_t1
    ) == Decimal("28.0000")

    # Cross-org lookup returns None / empty and rejects mismatched org in relationship
    assert repo.get_credit_source_by_uuid(s1.public_uuid, organization_id=second_org.id) is None
    assert repo.lock_credit_source(s1.id, organization_id=second_org.id) is None  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="organization"):
        repo.get_available_credit_balance(organization_id=second_org.id, relationship=rel_t1)


def test_credit_entry_blocks_foreign_relationship_currency_and_unapproved_inter_silo(
    db_session: Session,
    default_org: IamOrganization,
) -> None:
    ctx = _seed_context(db_session, org_id=default_org.id)
    repo = SQLAlchemyFinanceRepository(db_session)
    rel_t1: FinancialRelationshipKey = ctx["rel_t1_bldg"]  # type: ignore[assignment]
    rel_t1_own: FinancialRelationshipKey = ctx["rel_t1_own"]  # type: ignore[assignment]
    assessment2 = ctx["assessment2"]
    rcp1 = ctx["rcp1"]

    s_bldg = repo.create_credit_source(
        CreditSourceRecord(
            organization_id=default_org.id,
            relationship=rel_t1,
            source_type="prepayment",
            original_amount=Decimal("60.0000"),
            effective_date=date(2026, 3, 1),
        )
    )

    # Co-tenant target rejected
    with pytest.raises(ValueError, match="different tenant"):
        repo.create_credit_entry(
            CreditEntryRecord(
                organization_id=default_org.id,
                credit_source_id=s_bldg.id,  # type: ignore[arg-type]
                entry_type="application",
                amount=Decimal("10.0000"),
                currency="EUR",
                effective_date=date(2026, 3, 2),
                target=ReceivableTargetRef(
                    target_type="common_charge_assessment",
                    target_id=assessment2.id,  # type: ignore[attr-defined]
                    target_uuid=assessment2.public_uuid,  # type: ignore[attr-defined]
                    currency="EUR",
                ),
            )
        )

    # Currency mismatch rejected
    with pytest.raises(ValueError, match="currency"):
        repo.create_credit_entry(
            CreditEntryRecord(
                organization_id=default_org.id,
                credit_source_id=s_bldg.id,  # type: ignore[arg-type]
                entry_type="refund",
                amount=Decimal("10.0000"),
                currency="USD",
                effective_date=date(2026, 3, 2),
            )
        )

    # Cross-silo blocked without explicit inter-silo opt-in
    with pytest.raises(ValueError, match="inter-silo"):
        repo.create_credit_entry(
            CreditEntryRecord(
                organization_id=default_org.id,
                credit_source_id=s_bldg.id,  # type: ignore[arg-type]
                entry_type="application",
                amount=Decimal("20.0000"),
                currency="EUR",
                effective_date=date(2026, 3, 2),
                target=ReceivableTargetRef(
                    target_type="rent_charge_payer",
                    target_id=rcp1.id,  # type: ignore[attr-defined]
                    target_uuid=rcp1.public_uuid,  # type: ignore[attr-defined]
                    currency="EUR",
                ),
            )
        )

    # Explicit inter-silo entry + paired settlement succeeds
    entry = repo.create_credit_entry(
        CreditEntryRecord(
            organization_id=default_org.id,
            credit_source_id=s_bldg.id,  # type: ignore[arg-type]
            entry_type="application",
            amount=Decimal("20.0000"),
            currency="EUR",
            effective_date=date(2026, 3, 2),
            target=ReceivableTargetRef(
                target_type="rent_charge_payer",
                target_id=rcp1.id,  # type: ignore[attr-defined]
                target_uuid=rcp1.public_uuid,  # type: ignore[attr-defined]
                currency="EUR",
            ),
        ),
        allow_inter_silo=True,
    )
    settlement = repo.create_inter_silo_settlement(
        InterSiloSettlementRecord(
            organization_id=default_org.id,
            building_id=rel_t1.building_id,
            apartment_id=rel_t1.apartment_id,
            payer_responsibility="tenant",
            lease_id=rel_t1.lease_id,
            lease_payer_id=rel_t1.lease_payer_id,
            from_silo="building",
            to_silo="ownership",
            from_beneficiary_type="building",
            to_beneficiary_type="unit_owner",
            to_beneficiary_unit_owner_id=rel_t1_own.beneficiary_id,
            credit_entry_id=entry.id,  # type: ignore[arg-type]
            amount=Decimal("20.0000"),
            currency="EUR",
            effective_date=date(2026, 3, 2),
        )
    )
    assert settlement.cash_status == "pending"
    settled = repo.update_inter_silo_cash_status(
        settlement.public_uuid,
        organization_id=default_org.id,
        cash_status="settled",
        cash_settled_at=datetime(2026, 3, 5, 10, 0, tzinfo=timezone.utc),
        cash_settlement_reference="TRF-001",
    )
    assert settled is not None and settled.cash_status == "settled"
    assert len(repo.list_inter_silo_settlements(organization_id=default_org.id, relationship=rel_t1)) == 1


def test_combined_receipt_provider_payment_advances_and_reversals(
    db_session: Session,
    default_org: IamOrganization,
) -> None:
    ctx = _seed_context(db_session, org_id=default_org.id)
    repo = SQLAlchemyFinanceRepository(db_session)
    rel_t1: FinancialRelationshipKey = ctx["rel_t1_bldg"]  # type: ignore[assignment]
    assessment1 = ctx["assessment1"]
    bill = ctx["bill_building"]
    alloc1 = ctx["alloc1"]
    rcp1 = ctx["rcp1"]

    with repo.finance_transaction(default_org.id):
        # Record a combined receipt covering common charges, standalone gas, and rent
        pmt, allocs = repo.record_payment(
            PaymentRecord(
                organization_id=default_org.id,
                building_id=rel_t1.building_id,
                apartment_id=rel_t1.apartment_id,
                lease_id=rel_t1.lease_id,
                lease_payer_id=rel_t1.lease_payer_id,
                payment_domain="combined",
                payment_date=date(2026, 3, 5),
                amount_base=Decimal("440.0000"),
                amount_original=Decimal("440.0000"),
                currency_original="EUR",
                actual_payer=ActualPayerRef(display_name="Τρίτος Καταβάλλων", party_kind="third_party"),
            ),
            allocations=[
                PaymentAllocationRecord(
                    organization_id=default_org.id,
                    payment_id=0,
                    payment_domain="common_charges",
                    target_type="common_charge_assessment",
                    common_charge_assessment_id=assessment1.id,  # type: ignore[attr-defined]
                    lease_payer_id=rel_t1.lease_payer_id,
                    allocated_amount=Decimal("80.0000"),
                ),
                PaymentAllocationRecord(
                    organization_id=default_org.id,
                    payment_id=0,
                    payment_domain="private_bill",
                    target_type="specific_bill",
                    expense_bill_id=bill.id,  # type: ignore[attr-defined]
                    expense_allocation_id=alloc1.id,  # type: ignore[attr-defined]
                    lease_payer_id=rel_t1.lease_payer_id,
                    allocated_amount=Decimal("60.0000"),
                ),
                PaymentAllocationRecord(
                    organization_id=default_org.id,
                    payment_id=0,
                    payment_domain="rent",
                    target_type="rent",
                    rent_charge_payer_id=rcp1.id,  # type: ignore[attr-defined]
                    lease_payer_id=rel_t1.lease_payer_id,
                    allocated_amount=Decimal("300.0000"),
                ),
            ],
        )
        assert len(allocs) == 3
        assert pmt.actual_payer is not None and pmt.actual_payer.party_kind == "third_party"
        assert len(repo.list_payments_for_relationship(organization_id=default_org.id, relationship=rel_t1)) == 1

        # Provider payment + reversal check
        pp = repo.record_provider_payment(
            ProviderPaymentRecord(
                organization_id=default_org.id,
                building_id=rel_t1.building_id,
                expense_bill_id=bill.id,  # type: ignore[attr-defined]
                payment_date=date(2026, 3, 6),
                amount=Decimal("70.0000"),
                currency="EUR",
                funding_source="building_bank",
            )
        )
        assert len(repo.list_provider_payments(organization_id=default_org.id, expense_bill_ids=[bill.id])) == 1  # type: ignore[list-item]
        with pytest.raises(ValueError, match="exceed"):
            repo.record_provider_payment(
                ProviderPaymentRecord(
                    organization_id=default_org.id,
                    building_id=rel_t1.building_id,
                    expense_bill_id=bill.id,  # type: ignore[attr-defined]
                    payment_date=date(2026, 3, 7),
                    amount=Decimal("80.0000"),
                    currency="EUR",
                    reverses_id=pp.id,
                )
            )

        # Advance request + commitment + settlement
        adv_req = repo.create_advance_request(
            AdvanceRequestRecord(
                organization_id=default_org.id,
                building_id=rel_t1.building_id,
                title="Προκαταβολή Πετρελαίου",
                total_requested=Decimal("1000.0000"),
                status="issued",
                issued_at=datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc),
            )
        )
        comm = repo.upsert_advance_commitment(
            AdvanceCommitmentRecord(
                organization_id=default_org.id,
                advance_request_id=adv_req.id,  # type: ignore[arg-type]
                relationship=rel_t1,
                requested_amount=Decimal("200.0000"),
                collected_amount=Decimal("160.0000"),
            )
        )
        assert comm.id is not None
        updated_comm = repo.upsert_advance_commitment(
            AdvanceCommitmentRecord(
                organization_id=default_org.id,
                advance_request_id=adv_req.id,  # type: ignore[arg-type]
                relationship=rel_t1,
                requested_amount=Decimal("200.0000"),
                collected_amount=Decimal("190.0000"),
            )
        )
        assert updated_comm.id == comm.id and updated_comm.collected_amount == Decimal("190.0000")
        assert len(
            repo.list_advance_commitments(
                organization_id=default_org.id,
                advance_request_id=adv_req.id,  # type: ignore[arg-type]
                relationship=rel_t1,
            )
        ) == 1

        adv_settlement = repo.create_advance_settlement(
            AdvanceSettlementRecord(
                organization_id=default_org.id,
                building_id=rel_t1.building_id,
                advance_request_id=adv_req.id,  # type: ignore[arg-type]
                expense_bill_id=bill.id,  # type: ignore[attr-defined]
                actual_total_amount=Decimal("100.0000"),
                collected_total_amount=Decimal("190.0000"),
                currency="EUR",
                settled_at=datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc),
            )
        )
        assert repo.get_advance_settlement_by_uuid(adv_settlement.public_uuid, organization_id=default_org.id) is not None

        # Append-only reversal entry (unique per original entity)
        rev = repo.create_reversal_entry(
            ReversalEntryRecord(
                organization_id=default_org.id,
                original_entity_type="provider_payment",
                original_entity_id=pp.id,  # type: ignore[arg-type]
                original_entity_uuid=pp.public_uuid,
                amount=Decimal("70.0000"),
                currency="EUR",
                reason="Διόρθωση καταβολής",
                effective_at=datetime(2026, 3, 7, 9, 0, tzinfo=timezone.utc),
                relationship=rel_t1,
            )
        )
        assert repo.get_reversal_by_uuid(rev.public_uuid, organization_id=default_org.id) is not None
        assert len(
            repo.list_reversal_entries(
                organization_id=default_org.id,
                relationship=rel_t1,
                original_entity_type="provider_payment",
            )
        ) == 1

    # Duplicate reversal rejected by unique constraint
    with pytest.raises(IntegrityError):
        repo.create_reversal_entry(
            ReversalEntryRecord(
                organization_id=default_org.id,
                original_entity_type="provider_payment",
                original_entity_id=pp.id,  # type: ignore[arg-type]
                original_entity_uuid=pp.public_uuid,
                amount=Decimal("70.0000"),
                currency="EUR",
                reason="Δεύτερος αντιλογισμός",
                effective_at=datetime(2026, 3, 8, 9, 0, tzinfo=timezone.utc),
            )
        )
    db_session.rollback()


def test_record_payment_rejects_currency_and_domain_mismatches(
    db_session: Session,
    default_org: IamOrganization,
) -> None:
    ctx = _seed_context(db_session, org_id=default_org.id)
    repo = SQLAlchemyFinanceRepository(db_session)
    rel_t1: FinancialRelationshipKey = ctx["rel_t1_bldg"]  # type: ignore[assignment]
    assessment1 = ctx["assessment1"]
    rcp1 = ctx["rcp1"]

    with pytest.raises(ValueError, match="currency"):
        repo.record_payment(
            PaymentRecord(
                organization_id=default_org.id,
                building_id=rel_t1.building_id,
                apartment_id=rel_t1.apartment_id,
                lease_id=rel_t1.lease_id,
                lease_payer_id=rel_t1.lease_payer_id,
                payment_domain="common_charges",
                payment_date=date(2026, 3, 5),
                amount_base=Decimal("80.0000"),
                amount_original=Decimal("80.0000"),
                currency_original="USD",
            ),
            allocations=[
                PaymentAllocationRecord(
                    organization_id=default_org.id,
                    payment_id=0,
                    payment_domain="common_charges",
                    target_type="common_charge_assessment",
                    common_charge_assessment_id=assessment1.id,  # type: ignore[attr-defined]
                    allocated_amount=Decimal("80.0000"),
                )
            ],
        )

    with pytest.raises(ValueError, match="combined"):
        repo.record_payment(
            PaymentRecord(
                organization_id=default_org.id,
                building_id=rel_t1.building_id,
                apartment_id=rel_t1.apartment_id,
                lease_id=rel_t1.lease_id,
                lease_payer_id=rel_t1.lease_payer_id,
                payment_domain="common_charges",
                payment_date=date(2026, 3, 5),
                amount_base=Decimal("380.0000"),
                amount_original=Decimal("380.0000"),
                currency_original="EUR",
            ),
            allocations=[
                PaymentAllocationRecord(
                    organization_id=default_org.id,
                    payment_id=0,
                    payment_domain="common_charges",
                    target_type="common_charge_assessment",
                    common_charge_assessment_id=assessment1.id,  # type: ignore[attr-defined]
                    allocated_amount=Decimal("80.0000"),
                ),
                PaymentAllocationRecord(
                    organization_id=default_org.id,
                    payment_id=0,
                    payment_domain="rent",
                    target_type="rent",
                    rent_charge_payer_id=rcp1.id,  # type: ignore[attr-defined]
                    allocated_amount=Decimal("300.0000"),
                ),
            ],
        )
