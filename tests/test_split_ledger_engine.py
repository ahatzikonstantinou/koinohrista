"""Unit tests for app.engines.split_ledger_engine (pure stateless split-ledger engine)."""

from __future__ import annotations

import ast
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from app.domain.building import (
    AllocationProfileRecord,
    AllocationProfileShareRecord,
    ApartmentRecord,
    BuildingRecord,
    LeasePayerRecord,
    LeaseRecord,
    UnitOwnerRecord,
)
from app.domain.ledger import (
    CommonChargeAssessmentRecord,
    ExpenseBillRecord,
    PaymentAllocationRecord,
    PaymentRecord,
)
from app.engines import (
    EngineValidationError,
    build_monthly_actual_statement,
    build_period_assessments,
    build_specific_bill_liabilities,
    calculate_period_balance,
    convert_currency_to_base,
    reconcile_assessments,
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
    def test_consolidates_multiple_bills_into_one_assessment_per_payer(self) -> None:
        """Multiple monthly bills -> 1 consolidated assessment per payer (no per-bill FIFO)."""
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
        lease_101 = LeaseRecord(
            id=1,
            organization_id=10,
            apartment_id=101,
            tenant_name="Κοσσίδας & Σόνια",
            start_date=date(2025, 1, 1),
            monthly_rent=Decimal("450.00"),
        )
        # Apartment 102 is CLOSED (no active lease) -> 30% owner charge, 70% shifted to 101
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
            [lease_101],
            bills,
            2026,
            3,
            due_date=date(2026, 3, 20),
            profiles=[profile],
        )

        # Total = 100.00 -> Apt 102 closed (50% * 30% = 15.00 owner), Apt 101 open (85.00 tenant)
        lease_payers = [
            LeasePayerRecord(
                id=11,
                organization_id=10,
                lease_id=1,
                payer_name="Κοσσίδας",
                split_type="percentage",
                split_value=Decimal("50"),
            ),
            LeasePayerRecord(
                id=12,
                organization_id=10,
                lease_id=1,
                payer_name="Σόνια",
                split_type="percentage",
                split_value=Decimal("50"),
            ),
        ]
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
            lease_payers,
            statement_id=99,
        )

        assert res.statement_id == 99
        assert res.total_amount_due == Decimal("100.00")
        assert res.total_tenant_due == Decimal("85.00")
        assert res.total_owner_due == Decimal("15.00")
        # Exactly 4 consolidated assessments (2 co-tenants + 2 operational owners; bare excluded)
        assert len(res.assessments) == 4
        tenant_as = [a for a in res.assessments if a.payer_responsibility == "tenant"]
        owner_as = [a for a in res.assessments if a.payer_responsibility == "owner"]
        assert [(a.lease_payer_id, a.amount_due) for a in tenant_as] == [
            (11, Decimal("42.50")),
            (12, Decimal("42.50")),
        ]
        assert [(a.unit_owner_id, a.amount_due) for a in owner_as] == [
            (21, Decimal("7.50")),
            (22, Decimal("7.50")),
        ]
        assert all(a.unit_owner_id != 23 for a in owner_as)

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
