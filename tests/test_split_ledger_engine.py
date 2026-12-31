"""Unit tests for app.engines.split_ledger_engine (pure stateless split-ledger engine)."""

from __future__ import annotations

import ast
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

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
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines import (
    EngineValidationError,
    build_expense_allocations,
    build_monthly_actual_statement,
    build_period_assessments,
    build_specific_bill_liabilities,
    calculate_period_balance,
    convert_currency_to_base,
    reconcile_assessments,
    reconcile_expense_allocations,
    resolve_payment_credit,
    resolve_rent_installment_label,
    settle_specific_bill,
    split_owner_liability,
    split_tenant_liability,
)

ENGINE_FILES = (
    Path(__file__).resolve().parents[1] / "app" / "engines" / "split_ledger_engine.py",
    Path(__file__).resolve().parents[1] / "app" / "engines" / "_split_ledger_payers.py",
)


def _building() -> BuildingRecord:
    return BuildingRecord(
        id=1,
        organization_id=10,
        name="Ευδόξου 26",
        base_currency="EUR",
        billing_model="monthly_actual",
    )


def _apartments() -> list[ApartmentRecord]:
    return [
        ApartmentRecord(
            id=101,
            organization_id=10,
            building_id=1,
            name="1ος εξωτερικό",
        ),
        ApartmentRecord(
            id=102,
            organization_id=10,
            building_id=1,
            name="2ος εξωτερικό",
        ),
    ]


class TestOwnerLiabilitySplitting:
    def test_mixed_full_ownership_usufruct_and_bare_ownership(self) -> None:
        """50% full_ownership + 50% usufruct + 50% bare_ownership -> bare excluded, 50/50 split."""
        owners = [
            UnitOwnerRecord(
                id=1,
                organization_id=10,
                apartment_id=102,
                owner_name="Αντώνης (Πλήρης)",
                ownership_share_pct=Decimal("50.0000"),
                ownership_type="full_ownership",
                valid_from=date(2020, 1, 1),
            ),
            UnitOwnerRecord(
                id=2,
                organization_id=10,
                apartment_id=102,
                owner_name="Μαρία (Επικαρπία)",
                ownership_share_pct=Decimal("50.0000"),
                ownership_type="usufruct",
                valid_from=date(2020, 1, 1),
            ),
            UnitOwnerRecord(
                id=3,
                organization_id=10,
                apartment_id=102,
                owner_name="Νίκος (Ψιλή Κυριότητα)",
                ownership_share_pct=Decimal("50.0000"),
                ownership_type="bare_ownership",
                valid_from=date(2020, 1, 1),
            ),
        ]

        shares = split_owner_liability(
            Decimal("100.01"),
            owners,
            apartment_id=102,
            on_date=date(2026, 3, 1),
            base_due_date=date(2026, 3, 15),
        )

        assert len(shares) == 2
        assert [s.unit_owner_id for s in shares] == [1, 2]
        assert [s.ownership_type for s in shares] == ["full_ownership", "usufruct"]
        assert shares[0].amount_due == Decimal("50.01")
        assert shares[1].amount_due == Decimal("50.00")
        assert sum((s.amount_due for s in shares), Decimal("0.00")) == Decimal("100.01")
        assert all(s.due_date == date(2026, 3, 15) for s in shares)

    def test_full_usufruct_excludes_bare_owner(self) -> None:
        """100% usufruct + 100% bare_ownership -> 100% goes to usufructuary."""
        owners = [
            UnitOwnerRecord(
                id=10,
                organization_id=10,
                apartment_id=102,
                owner_name="Ελένη (Επικαρπία 100%)",
                ownership_share_pct=Decimal("100.0000"),
                ownership_type="usufruct",
            ),
            UnitOwnerRecord(
                id=11,
                organization_id=10,
                apartment_id=102,
                owner_name="Κώστας (Ψιλή 100%)",
                ownership_share_pct=Decimal("100.0000"),
                ownership_type="bare_ownership",
            ),
        ]

        shares = split_owner_liability(Decimal("85.50"), owners, 102, date(2026, 3, 1))
        assert len(shares) == 1
        assert shares[0].unit_owner_id == 10
        assert shares[0].amount_due == Decimal("85.50")
        assert shares[0].share_pct == Decimal("100.00")

    def test_temporal_filtering_and_three_way_reconciliation(self) -> None:
        owners = [
            UnitOwnerRecord(
                id=1,
                organization_id=10,
                apartment_id=102,
                owner_name="Παλαιός Ιδιοκτήτης",
                ownership_share_pct=Decimal("100.0000"),
                ownership_type="full_ownership",
                valid_from=date(2015, 1, 1),
                valid_to=date(2025, 12, 31),
            ),
            UnitOwnerRecord(
                id=2,
                organization_id=10,
                apartment_id=102,
                owner_name="Συνιδιοκτήτης Α",
                ownership_share_pct=Decimal("33.3333"),
                ownership_type="full_ownership",
                valid_from=date(2026, 1, 1),
            ),
            UnitOwnerRecord(
                id=3,
                organization_id=10,
                apartment_id=102,
                owner_name="Συνιδιοκτήτης Β",
                ownership_share_pct=Decimal("33.3333"),
                ownership_type="full_ownership",
                valid_from=date(2026, 1, 1),
            ),
            UnitOwnerRecord(
                id=4,
                organization_id=10,
                apartment_id=102,
                owner_name="Συνιδιοκτήτης Γ",
                ownership_share_pct=Decimal("33.3333"),
                ownership_type="usufruct",
                valid_from=date(2026, 1, 1),
            ),
        ]

        shares = split_owner_liability(Decimal("100.00"), owners, 102, date(2026, 3, 1))
        assert [s.unit_owner_id for s in shares] == [2, 3, 4]
        assert [s.amount_due for s in shares] == [
            Decimal("33.34"),
            Decimal("33.33"),
            Decimal("33.33"),
        ]

    def test_raises_when_only_bare_ownership_exists(self) -> None:
        owners = [
            UnitOwnerRecord(
                id=3,
                organization_id=10,
                apartment_id=102,
                owner_name="Μόνο Ψιλή",
                ownership_share_pct=Decimal("100.0000"),
                ownership_type="bare_ownership",
            )
        ]
        with pytest.raises(EngineValidationError, match="No active operational owner"):
            split_owner_liability(Decimal("50.00"), owners, 102, date(2026, 3, 1))


class TestTenantLiabilitySplitting:
    def test_co_tenants_percentage_and_grace_days(self) -> None:
        lease = LeaseRecord(
            id=50,
            organization_id=10,
            apartment_id=101,
            tenant_name="Γιώργος & Άννα",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("600.00"),
        )
        payers = [
            LeasePayerRecord(
                id=501,
                organization_id=10,
                lease_id=50,
                payer_name="Γιώργος",
                payer_role="primary_tenant",
                charge_category="all",
                split_type="percentage",
                split_value=Decimal("60.0000"),
                grace_days=0,
            ),
            LeasePayerRecord(
                id=502,
                organization_id=10,
                lease_id=50,
                payer_name="Άννα",
                payer_role="co_tenant",
                charge_category="utilities",
                split_type="percentage",
                split_value=Decimal("40.0000"),
                grace_days=5,
            ),
        ]

        shares = split_tenant_liability(
            Decimal("100.00"),
            lease,
            payers,
            charge_category="common_charges",
            base_due_date=date(2026, 3, 10),
        )
        assert len(shares) == 2
        assert shares[0].lease_payer_id == 501
        assert shares[0].amount_due == Decimal("60.00")
        assert shares[0].due_date == date(2026, 3, 10)
        assert shares[1].lease_payer_id == 502
        assert shares[1].amount_due == Decimal("40.00")
        assert shares[1].due_date == date(2026, 3, 15)

    def test_fixed_third_party_subsidy_plus_percentage_tenant(self) -> None:
        lease = LeaseRecord(
            id=51,
            organization_id=10,
            apartment_id=101,
            tenant_name="Ενοικιαστής",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("500.00"),
        )
        payers = [
            LeasePayerRecord(
                id=601,
                organization_id=10,
                lease_id=51,
                payer_name="ΟΠΕΚΑ Επίδομα Στέγασης",
                payer_role="third_party",
                charge_category="rent",
                split_type="fixed_amount",
                split_value=Decimal("150.0000"),
                grace_days=15,
            ),
            LeasePayerRecord(
                id=602,
                organization_id=10,
                lease_id=51,
                payer_name="Ενοικιαστής",
                payer_role="primary_tenant",
                charge_category="all",
                split_type="percentage",
                split_value=Decimal("100.0000"),
                grace_days=0,
            ),
        ]

        rent_shares = split_tenant_liability(
            Decimal("500.00"),
            lease,
            payers,
            charge_category="rent",
            base_due_date=date(2026, 3, 1),
        )
        assert [(s.lease_payer_id, s.amount_due, s.due_date) for s in rent_shares] == [
            (601, Decimal("150.00"), date(2026, 3, 16)),
            (602, Decimal("350.00"), date(2026, 3, 1)),
        ]

        # For common_charges, rent-only third-party payer is excluded
        cc_shares = split_tenant_liability(
            Decimal("80.00"), lease, payers, charge_category="common_charges"
        )
        assert [(s.lease_payer_id, s.amount_due) for s in cc_shares] == [
            (602, Decimal("80.00")),
        ]

    def test_fallback_to_lease_when_no_lease_payers(self) -> None:
        lease = LeaseRecord(
            id=52,
            organization_id=10,
            apartment_id=101,
            tenant_name="Μοναδικός Ένοικος",
            start_date=date(2025, 1, 1),
        )
        shares = split_tenant_liability(Decimal("42.50"), lease, [])
        assert len(shares) == 1
        assert shares[0].lease_id == 52
        assert shares[0].lease_payer_id is None
        assert shares[0].amount_due == Decimal("42.50")


class TestConsolidatedPeriodAssessmentsAndReconciliation:
    def test_consolidates_multiple_bills_into_one_assessment_per_apartment_and_responsibility(self) -> None:
        """Multiple monthly bills -> 1 tenant assessment per apartment (no roommate split per §10.2) + co-owner split."""
        building = _building()
        apartments = _apartments()
        profile = AllocationProfileRecord(
            organization_id=10,
            building_id=1,
            name="general",
            code="general",
            allocation_method="per_mill",
            is_default=True,
            shares=(
                AllocationProfileShareRecord(apartment_id=101, share_value=Decimal("500.0000")),
                AllocationProfileShareRecord(apartment_id=102, share_value=Decimal("500.0000")),
            ),
        )
        # Apt 101 is OPEN (occupied), Apt 102 is CLOSED (vacant) -> 30% owner charge, 70% shifted to 101.
        # No LeaseRecord or LeasePayerRecord required in BUILDING_SILO!
        occupancy_periods = [
            ApartmentOccupancyPeriodRecord(
                id=1,
                organization_id=10,
                building_id=1,
                apartment_id=101,
                status="occupied",
                valid_from=date(2025, 1, 1),
                occupant_display_name="Κοσσίδας & Σόνια",
            ),
            ApartmentOccupancyPeriodRecord(
                id=2,
                organization_id=10,
                building_id=1,
                apartment_id=102,
                status="vacant",
                valid_from=date(2025, 1, 1),
            ),
        ]
        bills = [
            ExpenseBillRecord(
                id=1,
                organization_id=10,
                building_id=1,
                title="ΔΕΗ Κοινοχρήστων",
                billing_year=2026,
                billing_month=3,
                amount_base=Decimal("60.00"),
                category="general",
                include_in_monthly_sheet=True,
                track_settlement=False,
            ),
            ExpenseBillRecord(
                id=2,
                organization_id=10,
                building_id=1,
                title="Καθαριότητα",
                billing_year=2026,
                billing_month=3,
                amount_base=Decimal("40.00"),
                category="general",
                include_in_monthly_sheet=True,
                track_settlement=False,
            ),
        ]

        stmt_res = build_monthly_actual_statement(
            building,
            apartments,
            occupancy_periods,
            bills,
            2026,
            3,
            due_date=date(2026, 3, 20),
            profiles=[profile],
        )

        # Total = 100.00 -> Apt 102 closed (50% * 30% = 15.00 owner), Apt 101 open (85.00 tenant)
        owners_102 = [
            UnitOwnerRecord(
                id=21,
                organization_id=10,
                apartment_id=102,
                owner_name="Ιδιοκτήτης Πλήρης",
                ownership_share_pct=Decimal("50"),
                ownership_type="full_ownership",
            ),
            UnitOwnerRecord(
                id=22,
                organization_id=10,
                apartment_id=102,
                owner_name="Επικαρπωτής",
                ownership_share_pct=Decimal("50"),
                ownership_type="usufruct",
            ),
            UnitOwnerRecord(
                id=23,
                organization_id=10,
                apartment_id=102,
                owner_name="Ψιλός Κύριος",
                ownership_share_pct=Decimal("50"),
                ownership_type="bare_ownership",
            ),
        ]

        res = build_period_assessments(
            stmt_res,
            owners_102,
            statement_id=99,
        )

        assert res.statement_id == 99
        assert res.total_amount_due == Decimal("100.00")
        assert res.total_tenant_due == Decimal("85.00")
        assert res.total_owner_due == Decimal("15.00")
        # Exactly 3 consolidated assessments: 1 apartment-level tenant assessment + 2 operational co-owners (bare excluded)
        assert len(res.assessments) == 3
        tenant_as = [a for a in res.assessments if a.payer_responsibility == "tenant"]
        owner_as = [a for a in res.assessments if a.payer_responsibility == "owner"]
        assert len(tenant_as) == 1
        assert tenant_as[0].apartment_id == 101
        assert tenant_as[0].lease_id is None
        assert tenant_as[0].lease_payer_id is None
        assert tenant_as[0].unit_owner_id is None
        assert tenant_as[0].amount_due == Decimal("85.00")
        assert tenant_as[0].due_date == date(2026, 3, 20)
        assert [(a.unit_owner_id, a.amount_due) for a in owner_as] == [
            (21, Decimal("7.50")),
            (22, Decimal("7.50")),
        ]
        assert all(a.unit_owner_id != 23 for a in owner_as)
        tenant_breakdown = [c for c in res.cost_breakdown_lines if c.payer_responsibility == "tenant"]
        assert len(tenant_breakdown) == 2
        assert all(c.lease_id is None and c.lease_payer_id is None for c in tenant_breakdown)

        kwd_statement = replace(
            stmt_res,
            statement=replace(stmt_res.statement, currency="KWD"),
            apartment_statements=(
                replace(stmt_res.by_apartment()[101], total_tenant_charge=Decimal("85.001")),
                replace(stmt_res.by_apartment()[102], total_owner_charge=Decimal("15.001")),
            ),
        )
        kwd = build_period_assessments(kwd_statement, owners_102, statement_id=99)
        assert kwd.total_amount_due == Decimal("100.002")
        assert [assessment.amount_due for assessment in kwd.assessments] == [
            Decimal("85.001"), Decimal("7.501"), Decimal("7.500"),
        ]
        assert all(assessment.amount_paid.same_quantum(Decimal("0.000")) for assessment in kwd.assessments)

    def test_reconcile_assessments_enforces_verification_guard(self) -> None:
        a1 = CommonChargeAssessmentRecord(
            id=1,
            organization_id=10,
            statement_id=99,
            apartment_id=101,
            lease_id=1,
            lease_payer_id=11,
            payer_responsibility="tenant",
            amount_due=Decimal("50.00"),
        )
        a2 = CommonChargeAssessmentRecord(
            id=2,
            organization_id=10,
            statement_id=99,
            apartment_id=102,
            unit_owner_id=21,
            payer_responsibility="owner",
            amount_due=Decimal("20.00"),
        )
        payments = [
            PaymentRecord(
                id=100,
                organization_id=10,
                building_id=1,
                apartment_id=101,
                payment_date=date(2026, 3, 12),
                amount_base=Decimal("50.00"),
                verification_status="verified",
            ),
            PaymentRecord(
                id=101,
                organization_id=10,
                building_id=1,
                apartment_id=102,
                payment_date=date(2026, 3, 13),
                amount_base=Decimal("20.00"),
                verification_status="pending_review",
            ),
            PaymentRecord(
                id=102,
                organization_id=10,
                building_id=1,
                apartment_id=102,
                payment_date=date(2026, 3, 14),
                amount_base=Decimal("20.00"),
                verification_status="rejected",
            ),
        ]
        allocations = [
            PaymentAllocationRecord(
                id=1,
                organization_id=10,
                payment_id=100,
                target_type="common_charge_assessment",
                common_charge_assessment_id=1,
                allocated_amount=Decimal("50.00"),
            ),
            PaymentAllocationRecord(
                id=2,
                organization_id=10,
                payment_id=101,
                target_type="common_charge_assessment",
                common_charge_assessment_id=2,
                allocated_amount=Decimal("20.00"),
            ),
            PaymentAllocationRecord(
                id=3,
                organization_id=10,
                payment_id=102,
                target_type="common_charge_assessment",
                common_charge_assessment_id=2,
                allocated_amount=Decimal("20.00"),
            ),
        ]

        rec = reconcile_assessments([a1, a2], payments, allocations)
        assert rec.statement_status == "partially_paid"
        assert rec.lines[0].assessment.status == "paid"
        assert rec.lines[0].balance_due == Decimal("0.00")
        # Pending review & rejected MUST NOT reduce a2's balance
        assert rec.lines[1].assessment.status == "unpaid"
        assert rec.lines[1].verified_paid == Decimal("0.00")
        assert rec.lines[1].pending_review_amount == Decimal("20.00")
        assert rec.lines[1].balance_due == Decimal("20.00")
        assert rec.total_verified_paid == Decimal("50.00")
        assert rec.total_pending_review == Decimal("20.00")
        assert rec.total_balance_due == Decimal("20.00")


class TestSpecificBillSettlement:
    def test_owner_only_specific_bill_without_lease_preserves_provider_metadata(self) -> None:
        bill = ExpenseBillRecord(
            id=77,
            organization_id=10,
            building_id=1,
            apartment_id=102,
            title="Επισκευή Μπόιλερ",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("200.00"),
            payer_responsibility="owner",
            include_in_monthly_sheet=False,
            track_settlement=True,
            bill_date=date(2026, 3, 5),
            due_date=date(2026, 3, 25),
            provider_paid_date=date(2026, 3, 6),
            receipt_document_path="uploads/receipts/boiler_77.pdf",
        )
        owners = [
            UnitOwnerRecord(
                id=31,
                organization_id=10,
                apartment_id=102,
                owner_name="Πλήρης 50%",
                ownership_share_pct=Decimal("50"),
                ownership_type="full_ownership",
            ),
            UnitOwnerRecord(
                id=32,
                organization_id=10,
                apartment_id=102,
                owner_name="Επικαρπωτής 50%",
                ownership_share_pct=Decimal("50"),
                ownership_type="usufruct",
            ),
            UnitOwnerRecord(
                id=33,
                organization_id=10,
                apartment_id=102,
                owner_name="Ψιλός 50%",
                ownership_share_pct=Decimal("50"),
                ownership_type="bare_ownership",
            ),
        ]
        payments = [
            PaymentRecord(
                id=201,
                organization_id=10,
                building_id=1,
                apartment_id=102,
                unit_owner_id=31,
                payer_type="owner",
                payment_date=date(2026, 3, 10),
                amount_base=Decimal("100.00"),
                verification_status="verified",
            ),
            PaymentRecord(
                id=202,
                organization_id=10,
                building_id=1,
                apartment_id=102,
                unit_owner_id=32,
                payer_type="owner",
                payment_date=date(2026, 3, 11),
                amount_base=Decimal("100.00"),
                verification_status="pending_review",
            ),
        ]
        allocations = [
            PaymentAllocationRecord(
                id=10,
                organization_id=10,
                payment_id=201,
                target_type="specific_bill",
                expense_bill_id=77,
                unit_owner_id=31,
                allocated_amount=Decimal("100.00"),
            ),
            PaymentAllocationRecord(
                id=11,
                organization_id=10,
                payment_id=202,
                target_type="specific_bill",
                expense_bill_id=77,
                unit_owner_id=32,
                allocated_amount=Decimal("100.00"),
            ),
        ]

        res = settle_specific_bill(
            bill,
            unit_owners=owners,
            lease=None,
            payments=payments,
            allocations=allocations,
        )

        assert res.is_provider_paid is True
        assert res.provider_paid_date == date(2026, 3, 6)
        assert res.receipt_document_path == "uploads/receipts/boiler_77.pdf"
        assert len(res.payer_settlements) == 2
        assert res.payer_settlements[0].share.unit_owner_id == 31
        assert res.payer_settlements[0].status == "paid"
        assert res.payer_settlements[1].share.unit_owner_id == 32
        assert res.payer_settlements[1].status == "unpaid"
        assert res.payer_settlements[1].pending_review_amount == Decimal("100.00")
        assert res.status == "partially_paid"
        assert res.total_verified_paid == Decimal("100.00")
        assert res.total_balance_due == Decimal("100.00")

    def test_rejects_monthly_sheet_bill(self) -> None:
        monthly_bill = ExpenseBillRecord(
            id=88,
            organization_id=10,
            building_id=1,
            apartment_id=101,
            title="ΔΕΗ",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("50.00"),
            include_in_monthly_sheet=True,
            track_settlement=False,
        )
        with pytest.raises(EngineValidationError, match="not a tracked specific_bill"):
            build_specific_bill_liabilities(monthly_bill)

    def test_build_and_reconcile_persisted_expense_allocations_for_oil_roommates(self) -> None:
        lease = LeaseRecord(
            id=50,
            organization_id=10,
            apartment_id=101,
            tenant_name="Γιώργος & Άννα",
            start_date=date(2025, 1, 1),
        )
        payers = [
            LeasePayerRecord(
                id=501,
                organization_id=10,
                lease_id=50,
                payer_name="Γιώργος",
                charge_category="all",
                split_type="percentage",
                split_value=Decimal("60"),
            ),
            LeasePayerRecord(
                id=502,
                organization_id=10,
                lease_id=50,
                payer_name="Άννα",
                charge_category="oil",
                split_type="percentage",
                split_value=Decimal("40"),
                grace_days=5,
            ),
            LeasePayerRecord(
                id=503,
                organization_id=10,
                lease_id=50,
                payer_name="ΟΠΕΚΑ",
                charge_category="rent",
                split_type="fixed_amount",
                split_value=Decimal("100"),
            ),
        ]
        bill = ExpenseBillRecord(
            id=90,
            organization_id=10,
            building_id=1,
            apartment_id=101,
            lease_id=50,
            title="Αγορά Πετρελαίου Ιαν 2026",
            billing_year=2026,
            billing_month=1,
            amount_base=Decimal("200.00"),
            payer_responsibility="tenant",
            include_in_monthly_sheet=False,
            track_settlement=True,
            origin_type="oil_purchase",
            entry_direction="charge",
            due_date=date(2026, 1, 25),
        )

        # build_expense_allocations auto-resolves charge_category='oil' (includes 501+502, excludes rent-only 503)
        built = build_expense_allocations(bill, lease=lease, lease_payers=payers)
        assert len(built) == 2
        assert [(ea.lease_payer_id, ea.amount_due, ea.due_date) for ea in built] == [
            (501, Decimal("120.00"), date(2026, 1, 25)),
            (502, Decimal("80.00"), date(2026, 1, 30)),
        ]

        # Simulate persisted IDs and payments targeting specific expense_allocation_id
        persisted = (replace(built[0], id=701), replace(built[1], id=702))
        payments = [
            PaymentRecord(
                id=301,
                organization_id=10,
                building_id=1,
                apartment_id=101,
                lease_id=50,
                lease_payer_id=501,
                payment_date=date(2026, 1, 20),
                amount_base=Decimal("120.00"),
                verification_status="verified",
            ),
            PaymentRecord(
                id=302,
                organization_id=10,
                building_id=1,
                apartment_id=101,
                lease_id=50,
                lease_payer_id=502,
                payment_date=date(2026, 1, 22),
                amount_base=Decimal("80.00"),
                verification_status="pending_review",
            ),
        ]
        pay_allocs = [
            PaymentAllocationRecord(
                id=1,
                organization_id=10,
                payment_id=301,
                target_type="specific_bill",
                expense_bill_id=90,
                expense_allocation_id=701,
                lease_payer_id=501,
                allocated_amount=Decimal("120.00"),
            ),
            PaymentAllocationRecord(
                id=2,
                organization_id=10,
                payment_id=302,
                target_type="specific_bill",
                expense_bill_id=90,
                expense_allocation_id=702,
                lease_payer_id=502,
                allocated_amount=Decimal("80.00"),
            ),
        ]

        # Reconcile directly from stored expense_allocations without needing current lease_payers
        rec = reconcile_expense_allocations(bill, persisted, payments, pay_allocs)
        assert rec.entry_direction == "charge"
        assert rec.signed_total_amount_base == Decimal("200.00")
        assert rec.signed_balance_due == Decimal("80.00")
        assert rec.status == "partially_paid"
        assert rec.payer_settlements[0].expense_allocation_id == 701
        assert rec.payer_settlements[0].status == "paid"
        assert rec.payer_settlements[0].expense_allocation is not None
        assert rec.payer_settlements[0].expense_allocation.status == "paid"
        assert rec.payer_settlements[0].expense_allocation.amount_paid == Decimal("120.00")
        # Pending payment on 702 must NOT reduce balance
        assert rec.payer_settlements[1].expense_allocation_id == 702
        assert rec.payer_settlements[1].status == "unpaid"
        assert rec.payer_settlements[1].pending_review_amount == Decimal("80.00")
        assert rec.payer_settlements[1].signed_balance_due == Decimal("80.00")

    def test_refund_direction_specific_bill_and_lease_isolation_guard(self) -> None:
        refund_bill = ExpenseBillRecord(
            id=95,
            organization_id=10,
            building_id=1,
            apartment_id=101,
            lease_id=50,
            title="Επιστροφή Πετρελαίου Move-Out",
            billing_year=2026,
            billing_month=3,
            amount_base=Decimal("140.00"),
            payer_responsibility="tenant",
            include_in_monthly_sheet=False,
            track_settlement=True,
            origin_type="oil_move_out",
            entry_direction="refund",
        )
        ea_unsettled = ExpenseAllocationRecord(
            id=801,
            organization_id=10,
            expense_bill_id=95,
            apartment_id=101,
            lease_id=50,
            lease_payer_id=501,
            payer_responsibility="tenant",
            payer_name="Γιώργος",
            share_pct=Decimal("100.0000"),
            currency="EUR",
            amount_due=Decimal("140.00"),
            amount_paid=Decimal("0.00"),
            status="unpaid",
        )

        # Unsettled refund has negative signed balance (owed to tenant, not by tenant)
        unsettled = settle_specific_bill(refund_bill, expense_allocations=[ea_unsettled])
        assert unsettled.entry_direction == "refund"
        assert unsettled.signed_total_amount_base == Decimal("-140.00")
        assert unsettled.total_balance_due == Decimal("140.00")
        assert unsettled.signed_balance_due == Decimal("-140.00")
        assert unsettled.payer_settlements[0].signed_balance_due == Decimal("-140.00")

        # Refund settled via reserve fund disbursement (no PaymentAllocation rows) honors stored amount_paid
        ea_settled = replace(ea_unsettled, amount_paid=Decimal("140.00"), status="paid")
        settled = settle_specific_bill(refund_bill, expense_allocations=[ea_settled])
        assert settled.status == "paid"
        assert settled.total_verified_paid == Decimal("140.00")
        assert settled.signed_balance_due == Decimal("0.00")

        # Wrong lease_id on allocation or bill is rejected
        wrong_lease_ea = replace(ea_unsettled, lease_id=999)
        with pytest.raises(EngineValidationError, match="belongs to lease 999"):
            reconcile_expense_allocations(refund_bill, [wrong_lease_ea])

        with pytest.raises(ValueError, match="unsupported entry_direction"):
            replace(refund_bill, entry_direction="unknown")


class TestFXWithholdingCarryoverAndRentLabels:
    def test_fx_and_withholding_tax_verification_guard(self) -> None:
        assert convert_currency_to_base(Decimal("100.00"), Decimal("0.925000")) == Decimal("92.50")

        verified_fx = PaymentRecord(
            id=1,
            organization_id=10,
            building_id=1,
            apartment_id=101,
            payment_date=date(2026, 3, 5),
            currency_original="USD",
            amount_original=Decimal("100.00"),
            exchange_rate_to_base=Decimal("0.920000"),
            base_currency="EUR",
            amount_base=Decimal("0.00"),
            withholding_tax_amount=Decimal("8.00"),
            verification_status="verified",
        )
        credit = resolve_payment_credit(verified_fx)
        assert credit.is_verified is True
        assert credit.cash_base == Decimal("92.00")
        assert credit.withholding_tax_base == Decimal("8.00")
        assert credit.total_credit_base == Decimal("100.00")

        pending_fx = PaymentRecord(
            id=2,
            organization_id=10,
            building_id=1,
            apartment_id=101,
            payment_date=date(2026, 3, 6),
            amount_base=Decimal("92.00"),
            withholding_tax_amount=Decimal("8.00"),
            verification_status="pending_review",
        )
        pending_credit = resolve_payment_credit(pending_fx)
        assert pending_credit.is_verified is False
        assert pending_credit.total_credit_base == Decimal("0.00")
        assert pending_credit.pending_review_base == Decimal("100.00")

    def test_period_balance_dust_zeroing_and_verification_guard(self) -> None:
        # |B_next| <= 0.01 -> 0.00
        res_dust = calculate_period_balance(
            previous_carryover=Decimal("10.00"),
            current_period_charges=Decimal("40.01"),
            verified_payments=Decimal("50.00"),
        )
        assert res_dust.raw_next_balance == Decimal("0.01")
        assert res_dust.next_carryover == Decimal("0.00")
        assert res_dust.counts_in_unpaid_kpi is False

        # Pending review payment does not reduce carryover
        p_verified = PaymentRecord(
            id=1,
            organization_id=10,
            building_id=1,
            apartment_id=101,
            payment_date=date(2026, 3, 10),
            amount_base=Decimal("30.00"),
            verification_status="verified",
        )
        p_pending = PaymentRecord(
            id=2,
            organization_id=10,
            building_id=1,
            apartment_id=101,
            payment_date=date(2026, 3, 11),
            amount_base=Decimal("20.00"),
            verification_status="pending_review",
        )
        res_guard = calculate_period_balance(
            previous_carryover=Decimal("0.00"),
            current_period_charges=Decimal("50.00"),
            payments=[p_verified, p_pending],
            occupancy_status="Α",
            is_owner_occupied=False,
        )
        assert res_guard.verified_paid == Decimal("30.00")
        assert res_guard.pending_review_amount == Decimal("20.00")
        assert res_guard.next_carryover == Decimal("20.00")
        assert res_guard.counts_in_unpaid_kpi is True

        # Owner-occupied apartments do not count in unpaid tenant KPI (§2.5.2.5)
        res_owner_occ = calculate_period_balance(
            previous_carryover=Decimal("0.00"),
            current_period_charges=Decimal("50.00"),
            verified_payments=Decimal("0.00"),
            occupancy_status="Α",
            is_owner_occupied=True,
        )
        assert res_owner_occ.counts_in_unpaid_kpi is False

    def test_rent_installment_labels_section_2_2_3(self) -> None:
        r_full = resolve_rent_installment_label(Decimal("500"), Decimal("0"), Decimal("500"))
        assert r_full.code == "full_settlement"
        assert r_full.label == "για εξόφληση ενοικίου"
        assert r_full.is_fully_settled is True

        r_first = resolve_rent_installment_label(Decimal("500"), Decimal("0"), Decimal("200"))
        assert r_first.code == "first_installment"
        assert r_first.label == "ως 1η δόση έναντι ενοικίου"
        assert r_first.remaining_balance == Decimal("300.00")

        r_add = resolve_rent_installment_label(Decimal("500"), Decimal("200"), Decimal("100"))
        assert r_add.code == "additional_installment"
        assert r_add.label == "ως επιπλέον δόση έναντι ενοικίου"
        assert r_add.remaining_balance == Decimal("200.00")

        r_final = resolve_rent_installment_label(Decimal("500"), Decimal("300"), Decimal("200"))
        assert r_final.code == "final_settlement"
        assert r_final.label == "για τελική εξόφληση υπόλοιπου ενοικίου"
        assert r_final.is_fully_settled is True

        r_en = resolve_rent_installment_label(
            Decimal("500"), Decimal("0"), Decimal("500"), lang="en-US"
        )
        assert r_en.label == "for full rent settlement"


@pytest.mark.parametrize(
    ("currency", "unit"),
    [("JPY", Decimal("1")), ("EUR", Decimal("0.01")), ("KWD", Decimal("0.001"))],
)
class TestCurrencyPrecision:
    def test_owner_tie_reconciles_in_input_order(self, currency: str, unit: Decimal) -> None:
        owners = [
            UnitOwnerRecord(
                id=owner_id, organization_id=10, apartment_id=101,
                owner_name=f"Owner {owner_id}", preferred_currency="USD",
            )
            for owner_id in (2, 1, 3)
        ]
        total = 5 * unit
        shares = split_owner_liability(total, owners, 101, date(2026, 3, 1), currency=currency)

        assert [(share.unit_owner_id, share.amount_due) for share in shares] == [
            (2, 2 * unit), (1, 2 * unit), (3, unit),
        ]
        assert sum(share.amount_due for share in shares) == total
        assert all(share.currency == currency and share.amount_due.same_quantum(unit) for share in shares)

    def test_fixed_tenant_amounts_precede_percentage_splits(self, currency: str, unit: Decimal) -> None:
        due_date = date(2026, 3, 1)
        lease = LeaseRecord(
            id=1, organization_id=10, apartment_id=101, tenant_name="Tenant",
            start_date=due_date, currency=currency,
        )
        percentage = LeasePayerRecord(
            id=1, organization_id=10, lease_id=1, payer_name="First tenant", split_value=Decimal(50),
        )
        fixed = replace(
            percentage, id=2, payer_name="Subsidy", split_type="fixed_amount",
            split_value=Decimal("1.5") * unit, grace_days=5,
        )
        other = replace(percentage, id=3, payer_name="Second tenant")
        total = 7 * unit
        shares = split_tenant_liability(total, lease, [percentage, fixed, other], base_due_date=due_date)

        assert sum(share.amount_due for share in shares) == total
        assert [share.amount_due for share in shares] == [3 * unit, 2 * unit, 2 * unit]
        assert shares[1].due_date == date(2026, 3, 6)
        assert all(share.currency == currency and share.amount_due.same_quantum(unit) for share in shares)

        second_fixed = replace(fixed, id=4, payer_name="Second subsidy")
        capped = split_tenant_liability(3 * unit, lease, [fixed, percentage, second_fixed])
        assert [share.amount_due for share in capped] == [2 * unit, 0 * unit, unit]
        assert sum(share.amount_due for share in capped) == 3 * unit
        assert capped[1].amount_due.same_quantum(unit)

    def test_fx_credit_and_common_charge_carryover_use_base_currency(self, currency: str, unit: Decimal) -> None:
        verified = PaymentRecord(
            id=1, organization_id=10, building_id=1, apartment_id=101,
            payment_date=date(2026, 3, 1), amount_base=Decimal(0), currency_original="USD",
            amount_original=Decimal(10), exchange_rate_to_base=Decimal("0.25") * unit,
            base_currency=currency, withholding_tax_amount=Decimal("1.5") * unit,
        )
        credit = resolve_payment_credit(verified)
        assert credit.cash_base == 3 * unit
        assert credit.withholding_tax_base == 2 * unit
        assert credit.total_credit_base == 5 * unit
        assert credit.pending_review_base.same_quantum(unit)

        pending = replace(verified, id=2, amount_base=6 * unit, verification_status="pending_review")
        balance = calculate_period_balance(
            previous_carryover=unit, current_period_charges=6 * unit, payments=[verified, pending],
        )
        assert balance.verified_paid == 5 * unit
        assert balance.pending_review_amount == 8 * unit
        assert balance.next_carryover == 2 * unit
        assert balance.next_carryover.same_quantum(unit)

        dust = calculate_period_balance(
            previous_carryover=0, current_period_charges=5 * unit,
            verified_payments=6 * unit, currency=currency,
        )
        assert dust.raw_next_balance == -unit
        assert dust.next_carryover == 0 and dust.next_carryover.same_quantum(unit)

    def test_last_rent_installment_closes_the_exact_remaining_unit(self, currency: str, unit: Decimal) -> None:
        additional = resolve_rent_installment_label(7 * unit, 3 * unit, 3 * unit, currency=currency)
        assert additional.code == "additional_installment"
        assert additional.remaining_balance == unit
        assert additional.is_fully_settled is False

        final = resolve_rent_installment_label(7 * unit, 6 * unit, unit, currency=currency, lang="en")
        assert final.code == "final_settlement"
        assert final.label == "for final settlement of remaining rent"
        assert final.remaining_balance == 0 and final.remaining_balance.same_quantum(unit)
        assert final.is_fully_settled is True


def test_assessment_reconciliation_preserves_a_single_fils_and_requires_matching_currency() -> None:
    assessment = CommonChargeAssessmentRecord(
        id=1, organization_id=10, statement_id=99, apartment_id=101,
        amount_due=Decimal("1.001"), currency="KWD",
    )
    verified = PaymentRecord(
        id=1, organization_id=10, building_id=1, apartment_id=101,
        payment_date=date(2026, 3, 1), amount_base=Decimal("1.000"), base_currency="KWD",
    )
    pending = replace(verified, id=2, amount_base=Decimal("0.001"), verification_status="pending_review")
    allocation = PaymentAllocationRecord(
        organization_id=10, payment_id=1, common_charge_assessment_id=1, allocated_amount=Decimal("1.000"),
    )
    pending_allocation = replace(allocation, payment_id=2, allocated_amount=Decimal("0.001"))
    result = reconcile_assessments([assessment], [verified, pending], [allocation, pending_allocation])
    assert result.statement_status == "partially_paid"
    assert result.total_due == Decimal("1.001")
    assert result.total_verified_paid == Decimal("1.000")
    assert result.total_balance_due == result.total_pending_review == Decimal("0.001")

    with pytest.raises(EngineValidationError, match="Payment base currency must match assessment currency"):
        reconcile_assessments([assessment], [replace(verified, base_currency="EUR")], [allocation])


def test_shared_specific_bill_fx_and_payer_settlement_reconcile_in_fils() -> None:
    on_date = date(2026, 3, 1)
    bill = ExpenseBillRecord(
        id=1, organization_id=10, building_id=1, apartment_id=101, title="Shared bill",
        billing_year=2026, billing_month=3, payer_responsibility="shared",
        include_in_monthly_sheet=False, track_settlement=True, amount_base=Decimal(0),
        currency_original="USD", amount_original=Decimal(10), exchange_rate_to_base=Decimal("0.00025"),
        base_currency="KWD",
    )
    owner = UnitOwnerRecord(id=1, organization_id=10, apartment_id=101, owner_name="Owner")
    lease = LeaseRecord(id=1, organization_id=10, apartment_id=101, tenant_name="Tenant", start_date=on_date)
    verified = PaymentRecord(
        id=1, organization_id=10, building_id=1, apartment_id=101, payment_date=on_date,
        amount_base=Decimal("0.003"), base_currency="KWD",
    )
    allocation = PaymentAllocationRecord(
        organization_id=10, payment_id=1, target_type="specific_bill", expense_bill_id=1,
        unit_owner_id=1, allocated_amount=Decimal("0.003"),
    )
    handover = date(2026, 3, 5)
    previous_payer = LeasePayerRecord(
        id=11, organization_id=10, lease_id=1, payer_name="Previous payer",
        valid_from=on_date, valid_to=handover, is_active=False,
    )
    next_payer = LeasePayerRecord(
        id=12, organization_id=10, lease_id=1, payer_name="Next payer", valid_from=handover,
    )
    payers = [previous_payer, next_payer]
    result = settle_specific_bill(
        bill, unit_owners=[owner], lease=lease, lease_payers=payers, payments=[verified], allocations=[allocation],
    )
    assert result.total_amount_base == Decimal("0.003")
    assert [line.share.amount_due for line in result.payer_settlements] == [Decimal("0.002"), Decimal("0.001")]
    assert result.status == "partially_paid"
    assert result.payer_settlements[0].balance_due == Decimal("-0.001")
    assert result.total_verified_paid == Decimal("0.003")
    assert result.total_balance_due == Decimal("0.001")
    assert result.payer_settlements[1].share.lease_payer_id == previous_payer.id
    new_bill = replace(bill, bill_date=handover)
    new_shares = build_specific_bill_liabilities(new_bill, unit_owners=[owner], lease=lease, lease_payers=payers)
    assert new_shares[1].lease_payer_id == next_payer.id


class TestMultiUnitStandaloneAllocations:
    def test_select_period_lease_bounds_and_ambiguity(self) -> None:
        from app.engines._split_ledger_payers import select_period_lease

        active_hist = LeaseRecord(
            id=1,
            organization_id=10,
            apartment_id=101,
            tenant_name="Παλαιός",
            start_date=date(2025, 1, 1),
            end_date=date(2026, 2, 28),
            is_active=False,
        )
        cancelled = LeaseRecord(
            id=2,
            organization_id=10,
            apartment_id=101,
            tenant_name="Ακυρωμένη",
            start_date=date(2025, 6, 1),
            end_date=None,
            is_active=False,
        )
        current = LeaseRecord(
            id=3,
            organization_id=10,
            apartment_id=101,
            tenant_name="Νέος",
            start_date=date(2026, 3, 1),
            end_date=None,
            is_active=True,
        )
        owner_occ = LeaseRecord(
            id=4,
            organization_id=10,
            apartment_id=102,
            tenant_name="Ιδιοκατοίκηση",
            start_date=date(2025, 1, 1),
            is_owner_occupied=True,
            is_active=True,
        )
        leases = [active_hist, cancelled, current, owner_occ]

        assert select_period_lease(leases, 101, date(2025, 12, 31)) == active_hist
        assert select_period_lease(leases, 101, date(2026, 2, 28)) == active_hist
        assert select_period_lease(leases, 101, date(2026, 3, 1)) == current
        assert select_period_lease(leases, 101, date(2024, 12, 31)) is None
        assert select_period_lease(leases, 102, date(2026, 3, 1)) is None
        assert select_period_lease(leases, 102, date(2026, 3, 1), exclude_owner_occupied=False) == owner_occ

        overlapping = [
            current,
            replace(current, id=5, tenant_name="Διπλή"),
        ]
        with pytest.raises(EngineValidationError, match="Multiple leases cover apartment 101"):
            select_period_lease(overlapping, 101, date(2026, 3, 10))

    @pytest.mark.parametrize(
        ("currency", "unit", "apt_amount", "expected_owner", "expected_tenant"),
        [
            ("EUR", Decimal("0.01"), Decimal("10.01"), Decimal("5.01"), Decimal("5.00")),
            ("KWD", Decimal("0.001"), Decimal("1.003"), Decimal("0.502"), Decimal("0.501")),
            ("JPY", Decimal("1"), Decimal("5"), Decimal("3"), Decimal("2")),
        ],
    )
    def test_resolve_multi_unit_shared_50_50_and_rounding(
        self,
        currency: str,
        unit: Decimal,
        apt_amount: Decimal,
        expected_owner: Decimal,
        expected_tenant: Decimal,
    ) -> None:
        from app.engines._split_ledger_payers import resolve_multi_unit_payer_shares

        on_date = date(2026, 3, 18)
        owners = [
            UnitOwnerRecord(
                id=11, organization_id=10, apartment_id=101, owner_name="Ιδιοκτήτης 101",
                ownership_share_pct=Decimal("100"), ownership_type="full_ownership",
            ),
            UnitOwnerRecord(
                id=12, organization_id=10, apartment_id=102, owner_name="Ιδιοκτήτης 102",
                ownership_share_pct=Decimal("50"), ownership_type="full_ownership",
            ),
            UnitOwnerRecord(
                id=13, organization_id=10, apartment_id=102, owner_name="Επικαρπωτής 102",
                ownership_share_pct=Decimal("50"), ownership_type="usufruct",
            ),
            UnitOwnerRecord(
                id=14, organization_id=10, apartment_id=102, owner_name="Ψιλός 102",
                ownership_share_pct=Decimal("50"), ownership_type="bare_ownership",
            ),
        ]
        lease_101 = LeaseRecord(
            id=1, organization_id=10, apartment_id=101, tenant_name="Μισθωτής 101",
            start_date=date(2025, 1, 1), currency=currency,
        )
        # Apt 102 is vacant -> 100% falls back to operational owners (bare excluded)
        shares = resolve_multi_unit_payer_shares(
            {101: apt_amount, 102: apt_amount, 103: Decimal("0")},
            payer_responsibility="shared",
            on_date=on_date,
            currency=currency,
            unit_owners=owners,
            leases_by_apartment={101: lease_101},
            base_due_date=date(2026, 3, 25),
        )
        s_101 = [s for s in shares if s.apartment_id == 101]
        s_102 = [s for s in shares if s.apartment_id == 102]
        assert not [s for s in shares if s.apartment_id == 103]
        assert [(s.payer_responsibility, s.amount_due, s.due_date) for s in s_101] == [
            ("owner", expected_owner, date(2026, 3, 25)),
            ("tenant", expected_tenant, date(2026, 3, 25)),
        ]
        assert sum((s.amount_due for s in s_101), Decimal("0")) == apt_amount
        assert [s.unit_owner_id for s in s_102] == [12, 13]
        assert sum((s.amount_due for s in s_102), Decimal("0")) == apt_amount
        assert all(s.amount_due.same_quantum(unit) and s.currency == currency for s in shares)

    def test_resolve_multi_unit_tenant_temporal_handover_and_fallback(self) -> None:
        from app.engines._split_ledger_payers import resolve_multi_unit_payer_shares

        handover = date(2026, 3, 15)
        lease_101 = LeaseRecord(
            id=10, organization_id=10, apartment_id=101, tenant_name="Lease 101",
            start_date=date(2025, 1, 1),
        )
        payers = [
            LeasePayerRecord(
                id=1001, organization_id=10, lease_id=10, payer_name="Παλαιός",
                charge_category="all", split_type="percentage", split_value=Decimal("100"),
                valid_from=date(2025, 1, 1), valid_to=handover, is_active=False,
            ),
            LeasePayerRecord(
                id=1002, organization_id=10, lease_id=10, payer_name="Συγκάτοικος Α",
                charge_category="oil", split_type="percentage", split_value=Decimal("50"),
                valid_from=handover, grace_days=3,
            ),
            LeasePayerRecord(
                id=1003, organization_id=10, lease_id=10, payer_name="Συγκάτοικος Β",
                charge_category="all", split_type="percentage", split_value=Decimal("50"),
                valid_from=handover, grace_days=0,
            ),
            LeasePayerRecord(
                id=1004, organization_id=10, lease_id=10, payer_name="ΟΠΕΚΑ Ενοίκιο",
                charge_category="rent", split_type="fixed_amount", split_value=Decimal("20"),
                valid_from=handover,
            ),
        ]
        owner_102 = UnitOwnerRecord(
            id=22, organization_id=10, apartment_id=102, owner_name="Κενό Ιδιοκτήτης",
        )

        # Before handover -> old payer
        before = resolve_multi_unit_payer_shares(
            {101: Decimal("70.86")},
            payer_responsibility="tenant",
            on_date=date(2026, 3, 14),
            leases_by_apartment={101: lease_101},
            lease_payers_by_lease={10: payers},
            charge_category="oil",
        )
        assert [(s.lease_payer_id, s.amount_due) for s in before] == [(1001, Decimal("70.86"))]

        # On handover -> new oil roommates split 50/50 (rent-only excluded), vacant 102 falls back when allowed
        after = resolve_multi_unit_payer_shares(
            {101: Decimal("100.01"), 102: Decimal("40.00")},
            payer_responsibility="tenant",
            on_date=handover,
            unit_owners=[owner_102],
            leases_by_apartment={101: lease_101},
            lease_payers_by_lease={10: payers},
            base_due_date=date(2026, 3, 20),
            fallback_closed_to_owner=True,
            charge_category="oil",
        )
        assert [(s.apartment_id, s.lease_payer_id, s.unit_owner_id, s.amount_due, s.due_date) for s in after] == [
            (101, 1002, None, Decimal("50.01"), date(2026, 3, 23)),
            (101, 1003, None, Decimal("50.00"), date(2026, 3, 20)),
            (102, None, 22, Decimal("40.00"), date(2026, 3, 20)),
        ]

        # Without fallback, vacant apartment raises
        with pytest.raises(EngineValidationError, match="requires an active lease"):
            resolve_multi_unit_payer_shares(
                {102: Decimal("40.00")},
                payer_responsibility="tenant",
                on_date=handover,
                unit_owners=[owner_102],
            )

        # Validation guards
        with pytest.raises(EngineValidationError, match="must not be negative"):
            resolve_multi_unit_payer_shares({101: Decimal("-1.00")}, payer_responsibility="owner", on_date=handover)
        with pytest.raises(EngineValidationError, match="owner_share_pct must be between 0 and 100"):
            resolve_multi_unit_payer_shares(
                {101: Decimal("10.00")}, payer_responsibility="shared", on_date=handover, owner_share_pct=Decimal("101")
            )
        with pytest.raises(EngineValidationError, match="belongs to apartment 101"):
            resolve_multi_unit_payer_shares(
                {102: Decimal("10.00")},
                payer_responsibility="tenant",
                on_date=handover,
                leases_by_apartment={102: lease_101},
            )

    def test_sync_bill_expense_allocations_multi_unit_service(self) -> None:
        from app.domain.building import MeterReadingSnapshotRecord
        from app.services._expense_allocations import sync_bill_expense_allocations
        from app.services._expense_files import ExpenseConflictError, ExpenseValidationError

        apts = _apartments()
        profile = AllocationProfileRecord(
            id=5,
            organization_id=10,
            building_id=1,
            name="Γενικά",
            code="general",
            allocation_method="per_mill",
            default_collection_mode="standalone",
            shares=(
                AllocationProfileShareRecord(apartment_id=101, share_value=Decimal("500")),
                AllocationProfileShareRecord(apartment_id=102, share_value=Decimal("500")),
            ),
        )
        owners = {
            101: [UnitOwnerRecord(id=1, organization_id=10, apartment_id=101, owner_name="Ο101")],
            102: [UnitOwnerRecord(id=2, organization_id=10, apartment_id=102, owner_name="Ο102")],
        }
        lease_101 = LeaseRecord(
            id=1, organization_id=10, apartment_id=101, tenant_name="Ε101",
            start_date=date(2025, 1, 1),
        )
        payers_101 = [
            LeasePayerRecord(id=11, organization_id=10, lease_id=1, payer_name="Τ1", split_value=Decimal("50")),
            LeasePayerRecord(id=12, organization_id=10, lease_id=1, payer_name="Τ2", split_value=Decimal("50")),
        ]

        class _FakeBuildingRepo:
            def __init__(self, snapshots: list[MeterReadingSnapshotRecord] | None = None) -> None:
                self.snapshots = list(snapshots or [])
                self.lease_queries = 0

            def list_apartments_for_building(self, building_id: int, *, organization_id: int, active_only: bool = False):
                return list(apts)

            def list_meter_readings_for_building(self, building_id: int, *, organization_id: int, expense_bill_id: int | None = None):
                return [s for s in self.snapshots if s.expense_bill_id == expense_bill_id]

            def list_allocation_profiles_for_building(self, building_id: int, *, organization_id: int):
                return [profile]

            def list_occupancy_periods_for_building(self, building_id: int, *, organization_id: int):
                return [
                    ApartmentOccupancyPeriodRecord(
                        id=1, organization_id=organization_id, building_id=building_id,
                        apartment_id=101, status="occupied", valid_from=date(2025, 1, 1),
                    ),
                    ApartmentOccupancyPeriodRecord(
                        id=2, organization_id=organization_id, building_id=building_id,
                        apartment_id=102, status="vacant", valid_from=date(2025, 1, 1),
                    ),
                ]

            def list_leases_for_apartment(self, apartment_id: int, *, organization_id: int):
                self.lease_queries += 1
                return [lease_101] if apartment_id == 101 else []

            def list_unit_owners_for_apartment(self, apartment_id: int, *, organization_id: int, active_only: bool = False, on_date: date | None = None):
                return list(owners.get(apartment_id, []))

            def list_lease_payers(self, lease_id: int, *, organization_id: int, active_only: bool = False):
                return list(payers_101) if lease_id == 1 else []

        class _FakeLedgerRepo:
            def __init__(self) -> None:
                self.rows: dict[int, list[ExpenseAllocationRecord]] = {}
                self._seq = 1

            def list_expense_allocations(self, *, organization_id: int, expense_bill_id: int | None = None, **kwargs):
                return list(self.rows.get(expense_bill_id or 0, []))

            def replace_expense_allocations_for_bill(self, bill_id: int, records, *, organization_id: int):
                stored = []
                for rec in records:
                    stored.append(replace(rec, id=self._seq))
                    self._seq += 1
                self.rows[bill_id] = stored
                return list(stored)

            def update_expense_allocation_settlement(self, public_uuid: str, *, amount_paid: Decimal, status: str, organization_id: int):
                for bill_id, lst in self.rows.items():
                    for idx, rec in enumerate(lst):
                        if rec.public_uuid == public_uuid:
                            updated = replace(rec, amount_paid=amount_paid, status=status)
                            lst[idx] = updated
                            return updated
                return None

        # 1) Multi-unit owner per_mill standalone bill does NOT shift closed unit 102 onto 101, caches lease queries
        b_repo = _FakeBuildingRepo()
        l_repo = _FakeLedgerRepo()
        owner_bill = ExpenseBillRecord(
            id=50, organization_id=10, building_id=1, apartment_id=None, allocation_profile_id=5,
            title="Επισκευή Στέγης", billing_year=2026, billing_month=3,
            amount_base=Decimal("100.01"), payer_responsibility="owner",
            collection_mode="standalone", bill_date=date(2026, 3, 10), due_date=date(2026, 3, 25),
        )
        owner_allocs = sync_bill_expense_allocations(
            ledger_repo=l_repo, building_repo=b_repo, org_id=10, bill=owner_bill
        )
        assert [(a.apartment_id, a.unit_owner_id, a.amount_due, a.due_date) for a in owner_allocs] == [
            (101, 1, Decimal("50.01"), date(2026, 3, 25)),
            (102, 2, Decimal("50.00"), date(2026, 3, 25)),
        ]
        assert sum((a.amount_due for a in owner_allocs), Decimal("0")) == Decimal("100.01")

        # 2) Multi-unit shared 50/50 via amount_by_apartment + FX bill_total conversion + single lease query per apt
        fx_bill = ExpenseBillRecord(
            id=51, organization_id=10, building_id=1, apartment_id=None,
            title="Αυτοτελής FX", billing_year=2026, billing_month=3,
            amount_base=Decimal("0.00"), currency_original="USD", amount_original=Decimal("10.00"),
            exchange_rate_to_base=Decimal("1.001"), base_currency="EUR",
            payer_responsibility="shared", collection_mode="standalone", bill_date=date(2026, 3, 10),
        )
        fx_allocs = sync_bill_expense_allocations(
            ledger_repo=l_repo, building_repo=b_repo, org_id=10, bill=fx_bill,
            amount_by_apartment={101: Decimal("10.01")},
        )
        assert [(a.payer_responsibility, a.lease_payer_id, a.unit_owner_id, a.amount_due) for a in fx_allocs] == [
            ("owner", None, 1, Decimal("5.01")),
            ("tenant", 11, None, Decimal("2.50")),
            ("tenant", 12, None, Decimal("2.50")),
        ]
        assert b_repo.lease_queries == 1  # owner-only profile bill does not query leases; only fx_bill queries apt 101

        # Mismatched amount_by_apartment sum rejected
        with pytest.raises(ExpenseValidationError, match="must equal bill amount"):
            sync_bill_expense_allocations(
                ledger_repo=l_repo, building_repo=b_repo, org_id=10, bill=fx_bill,
                amount_by_apartment={101: Decimal("9.99")},
            )

        # 3) Meter snapshots: two snapshots on same apartment SUM instead of overwriting; ambiguous snapshot_id cleared
        snaps = [
            MeterReadingSnapshotRecord(
                id=901, organization_id=10, building_id=1, apartment_id=101, meter_id=1,
                expense_bill_id=52, reading_date=date(2026, 3, 18), current_reading=Decimal("10"),
                reading_type="settlement", allocated_amount=Decimal("30.00"),
            ),
            MeterReadingSnapshotRecord(
                id=902, organization_id=10, building_id=1, apartment_id=101, meter_id=2,
                expense_bill_id=52, reading_date=date(2026, 3, 18), current_reading=Decimal("20"),
                reading_type="settlement", allocated_amount=Decimal("40.86"),
            ),
            MeterReadingSnapshotRecord(
                id=903, organization_id=10, building_id=1, apartment_id=102, meter_id=3,
                expense_bill_id=52, reading_date=date(2026, 3, 18), current_reading=Decimal("30"),
                reading_type="settlement", allocated_amount=Decimal("138.54"),
            ),
        ]
        snap_repo = _FakeBuildingRepo(snapshots=snaps)
        gas_bill = ExpenseBillRecord(
            id=52, organization_id=10, building_id=1, apartment_id=None,
            title="Φυσικό Αέριο", billing_year=2026, billing_month=3,
            amount_base=Decimal("209.40"), payer_responsibility="tenant",
            collection_mode="standalone", bill_date=date(2026, 3, 18),
        )
        gas_allocs = sync_bill_expense_allocations(
            ledger_repo=l_repo, building_repo=snap_repo, org_id=10, bill=gas_bill,
            fallback_closed_to_owner=True,
        )
        a_101 = [a for a in gas_allocs if a.apartment_id == 101]
        a_102 = [a for a in gas_allocs if a.apartment_id == 102]
        assert sum((a.amount_due for a in a_101), Decimal("0")) == Decimal("70.86")
        assert all(a.meter_reading_snapshot_id is None for a in a_101)
        assert [(a.unit_owner_id, a.amount_due, a.meter_reading_snapshot_id) for a in a_102] == [
            (2, Decimal("138.54"), 903)
        ]

        # 4) Preserves already-paid amount on resync and blocks reducing below paid
        l_repo.rows[50][0] = replace(l_repo.rows[50][0], amount_paid=Decimal("20.00"), status="partially_paid")
        resynced = sync_bill_expense_allocations(
            ledger_repo=l_repo, building_repo=b_repo, org_id=10, bill=owner_bill
        )
        assert resynced[0].amount_paid == Decimal("20.00")
        assert resynced[0].status == "partially_paid"
        with pytest.raises(ExpenseConflictError, match="below already-paid amount"):
            sync_bill_expense_allocations(
                ledger_repo=l_repo, building_repo=b_repo, org_id=10,
                bill=replace(owner_bill, amount_base=Decimal("30.00")),
            )


class TestSplitLedgerPurity:
    def test_zero_framework_or_db_imports(self) -> None:
        forbidden = ("sqlalchemy", "fastapi", "app.repositories", "app.iam", "app.db")
        for path in ENGINE_FILES:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert not alias.name.startswith(forbidden), (
                            f"Forbidden import {alias.name!r} in {path.name}"
                        )
                elif isinstance(node, ast.ImportFrom) and node.module:
                    assert not node.module.startswith(forbidden), (
                        f"Forbidden import {node.module!r} in {path.name}"
                    )
