"""Unit & integration tests for ``app.engines.receipt_engine`` and ``app.services._payment_allocations``."""

from __future__ import annotations

import ast
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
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
    CommonChargeAssessmentRecord,
    ExpenseAllocationRecord,
    ExpenseBillRecord,
    FinancialRelationshipKey,
)
from app.domain.rent import (
    RentChargeBeneficiaryRecord,
    RentChargePayerRecord,
    RentChargeRecord,
)
from app.engines._common import EngineValidationError
from app.engines.receipt_engine import ReceiptTarget, plan_receipt_allocations
from app.repositories import (
    SQLAlchemyBuildingRepository,
    SQLAlchemyLedgerRepository,
    SQLAlchemyRentRepository,
)
from app.services._payment_allocations import (
    plan_combined_allocations,
    plan_payment_allocations,
    plan_rent_target,
)
from app.services._payment_auth import PaymentActorScope, PaymentValidationError

PROJECT_ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_IMPORTS = ("sqlalchemy", "fastapi", "starlette", "pydantic")
FIXED_NOW = datetime(2026, 7, 6, 10, 0, 0, tzinfo=timezone.utc)


def _rel(
    *,
    org_id: int = 1,
    building_id: int = 10,
    apartment_id: int = 100,
    payer_responsibility: str = "tenant",
    silo: str = "building",
    beneficiary_type: str = "building",
    beneficiary_id: int = 10,
    currency: str = "EUR",
    lease_id: int | None = 500,
    lease_payer_id: int | None = 5001,
    unit_owner_id: int | None = None,
) -> FinancialRelationshipKey:
    return FinancialRelationshipKey(
        organization_id=org_id,
        building_id=building_id,
        apartment_id=apartment_id,
        payer_responsibility=payer_responsibility,
        payer_role="unit_owner" if payer_responsibility == "owner" else "tenant",
        silo=silo,
        beneficiary_type=beneficiary_type,
        beneficiary_id=beneficiary_id,
        currency=currency,
        lease_id=lease_id if payer_responsibility == "tenant" else None,
        lease_payer_id=lease_payer_id if payer_responsibility == "tenant" else None,
        unit_owner_id=unit_owner_id if payer_responsibility == "owner" else None,
    )


def _target(
    uid: str,
    period_start: date,
    balance: str,
    *,
    domain: str = "common_charges",
    currency: str = "EUR",
    rel: FinancialRelationshipKey | None = None,
    collector_key: str = "",
    target_type: str = "common_charge_assessment",
    due_date: date | None = None,
) -> ReceiptTarget:
    r = rel or _rel(currency=currency)
    return ReceiptTarget(
        target_uuid=uid,
        period_start=period_start,
        open_balance=Decimal(balance),
        currency=currency,
        payment_domain=domain,
        relationship=r,
        collector_key=collector_key,
        target_type=target_type,
        due_date=due_date,
    )


def test_receipt_engine_and_allocations_ast_purity() -> None:
    """Engine and allocation planner must have zero framework or DB imports."""
    for rel_path in ("app/engines/receipt_engine.py", "app/services/_payment_allocations.py"):
        tree = ast.parse((PROJECT_ROOT / rel_path).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(FORBIDDEN_IMPORTS), f"{rel_path}: {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(FORBIDDEN_IMPORTS), f"{rel_path}: {node.module}"


def test_fifo_30_40_50_with_100_gives_30_40_30_and_20_remaining() -> None:
    """Manual §4: Jan 30 + Feb 40 + Mar 50 paid with 100 -> 30 + 40 + 30 (Mar 20 left, 0 surplus)."""
    t_mar = _target("mar", date(2026, 3, 1), "50.00")
    t_jan = _target("jan", date(2026, 1, 1), "30.00")
    t_feb = _target("feb", date(2026, 2, 1), "40.00")

    res = plan_receipt_allocations(Decimal("100.00"), [t_mar, t_jan, t_feb], currency="EUR")

    assert res.allocation_mode == "fifo"
    assert res.payment_domain == "common_charges"
    assert [line.target.target_uuid for line in res.lines] == ["jan", "feb", "mar"]
    assert res.amounts_by_uuid == {
        "jan": Decimal("30.00"),
        "feb": Decimal("40.00"),
        "mar": Decimal("30.00"),
    }
    assert [line.remaining_balance for line in res.lines] == [
        Decimal("0.00"),
        Decimal("0.00"),
        Decimal("20.00"),
    ]
    assert [line.is_fully_settled for line in res.lines] == [True, True, False]
    assert [line.is_installment for line in res.lines] == [False, False, True]
    assert res.total_allocated == Decimal("100.00")
    assert res.surplus_credit == Decimal("0.00")
    assert res.surplus_relationship is None


def test_fifo_3_times_500_with_1500_and_installments_100_plus_200() -> None:
    """Manual §4: 1500 covers 3x500 rents; 100 + 200 installments settle 300 August rent."""
    rent_rel = _rel(silo="ownership", beneficiary_type="unit_owner", beneficiary_id=77)
    rents = [
        _target("jul", date(2026, 7, 1), "500.00", domain="rent", rel=rent_rel, target_type="rent"),
        _target("aug", date(2026, 8, 1), "500.00", domain="rent", rel=rent_rel, target_type="rent"),
        _target("sep", date(2026, 9, 1), "500.00", domain="rent", rel=rent_rel, target_type="rent"),
    ]
    bulk = plan_receipt_allocations(Decimal("1500.00"), rents, currency="EUR")
    assert bulk.payment_domain == "rent"
    assert bulk.amounts_by_uuid == {
        "jul": Decimal("500.00"),
        "aug": Decimal("500.00"),
        "sep": Decimal("500.00"),
    }
    assert bulk.total_allocated == Decimal("1500.00")
    assert bulk.surplus_credit == Decimal("0.00")
    assert all(line.is_fully_settled and not line.is_installment for line in bulk.lines)

    # Sequential installments on 300 EUR August rent: 100 then 200.
    aug_open = _target("aug-300", date(2026, 8, 1), "300.00", domain="rent", rel=rent_rel, target_type="rent")
    first = plan_receipt_allocations(Decimal("100.00"), [aug_open], currency="EUR")
    assert first.lines[0].allocated_amount == Decimal("100.00")
    assert first.lines[0].remaining_balance == Decimal("200.00")
    assert first.lines[0].is_installment is True
    assert first.lines[0].is_fully_settled is False

    aug_rem = _target("aug-300", date(2026, 8, 1), "200.00", domain="rent", rel=rent_rel, target_type="rent")
    second = plan_receipt_allocations(Decimal("200.00"), [aug_rem], currency="EUR")
    assert second.lines[0].allocated_amount == Decimal("200.00")
    assert second.lines[0].remaining_balance == Decimal("0.00")
    assert second.lines[0].is_installment is False
    assert second.lines[0].is_fully_settled is True


def test_overpayment_surplus_created_exactly_once_and_never_double_counted() -> None:
    """Manual §6: 50 on 32 leaves 18 surplus once; 100 on 30+40 leaves 30 once; explicit credit never doubles."""
    rel = _rel()
    t32 = _target("cc-32", date(2026, 1, 1), "32.00", rel=rel)

    # 1. Automatic overpayment (50 -> 32 allocated + 18 surplus once)
    res_auto = plan_receipt_allocations(Decimal("50.00"), [t32], currency="EUR", allow_overpayment=True)
    assert res_auto.total_allocated == Decimal("32.00")
    assert res_auto.surplus_credit == Decimal("18.00")
    assert res_auto.total_allocated + res_auto.surplus_credit == Decimal("50.00")
    assert res_auto.lines[0].remaining_balance == Decimal("0.00")
    assert res_auto.surplus_relationship == rel

    # 2. Multi-target overpayment (100 on 30 + 40 -> 70 allocated + 30 surplus once)
    t30 = _target("cc-30", date(2026, 1, 1), "30.00", rel=rel)
    t40 = _target("cc-40", date(2026, 2, 1), "40.00", rel=rel)
    res_multi = plan_receipt_allocations(Decimal("100.00"), [t30, t40], currency="EUR", allow_overpayment=True)
    assert res_multi.amounts_by_uuid == {"cc-30": Decimal("30.00"), "cc-40": Decimal("40.00")}
    assert res_multi.total_allocated == Decimal("70.00")
    assert res_multi.surplus_credit == Decimal("30.00")
    assert all(line.remaining_balance == Decimal("0.00") for line in res_multi.lines)

    # 3. Explicit credit_amount=18 on 50 for 32 -> 32 + 18 = 50 (never double-counted!)
    res_explicit = plan_receipt_allocations(
        Decimal("50.00"), [t32], currency="EUR", credit_amount=Decimal("18.00"), allow_overpayment=True
    )
    assert res_explicit.total_allocated == Decimal("32.00")
    assert res_explicit.surplus_credit == Decimal("18.00")

    # 4. Reject ambiguous double surplus (explicit credit_amount > 0 AND extra unallocated leftover)
    with pytest.raises(EngineValidationError, match="must equal the payment"):
        plan_receipt_allocations(
            Decimal("100.00"), [t30, t40], currency="EUR", credit_amount=Decimal("10.00"), allow_overpayment=True
        )

    # 5. Reject overpayment when allow_overpayment=False and credit_amount=0
    with pytest.raises(EngineValidationError, match="must equal the payment"):
        plan_receipt_allocations(Decimal("50.00"), [t32], currency="EUR", allow_overpayment=False)

    # 6. Pure prepayment with zero open targets
    prepay = plan_receipt_allocations(
        Decimal("100.00"), [], currency="EUR", allow_overpayment=True, surplus_relationship=rel
    )
    assert prepay.allocation_mode == "prepayment"
    assert prepay.lines == ()
    assert prepay.total_allocated == Decimal("0.00")
    assert prepay.surplus_credit == Decimal("100.00")
    assert prepay.surplus_relationship == rel


def test_manual_selection_and_combined_receipt_451_04_with_common_collector() -> None:
    """Manual §4: explicit period choice & combined 300 rent + 12.50 cc + 138.54 gas = 451.04."""
    collector = "dual_collector:owner_77_building_10"
    b_rel = _rel(silo="building", beneficiary_type="building", beneficiary_id=10)
    o_rel = _rel(silo="ownership", beneficiary_type="unit_owner", beneficiary_id=77)

    # Out-of-order manual selection on common charges (pay March instead of January)
    jan = _target("jan", date(2026, 1, 1), "30.00", rel=b_rel)
    mar = _target("mar", date(2026, 3, 1), "50.00", rel=b_rel)
    manual = plan_receipt_allocations(
        Decimal("50.00"), [jan, mar], currency="EUR", selected_amounts={"mar": Decimal("50.00")}
    )
    assert manual.allocation_mode == "manual"
    assert manual.amounts_by_uuid == {"mar": Decimal("50.00")}

    # Combined multi-domain receipt: 300 + 12.50 + 138.54 = 451.04
    t_rent = _target("rent-aug", date(2026, 8, 1), "300.00", domain="rent", rel=o_rel, collector_key=collector, target_type="rent")
    t_cc = _target("cc-aug", date(2026, 8, 1), "12.50", domain="common_charges", rel=b_rel, collector_key=collector)
    t_gas = _target(
        "gas-mar", date(2026, 3, 18), "138.54", domain="private_bill", rel=b_rel,
        collector_key=collector, target_type="expense_allocation",
    )
    combined = plan_receipt_allocations(
        Decimal("451.04"),
        [t_rent, t_cc, t_gas],
        currency="EUR",
        selected_amounts={
            "rent-aug": Decimal("300.00"),
            "cc-aug": Decimal("12.50"),
            "gas-mar": Decimal("138.54"),
        },
    )
    assert combined.allocation_mode == "manual"
    assert combined.payment_domain == "combined"
    assert combined.collector_key == collector
    assert combined.total_allocated == Decimal("451.04")
    assert combined.surplus_credit == Decimal("0.00")
    assert combined.amounts_by_uuid == {
        "gas-mar": Decimal("138.54"),
        "cc-aug": Decimal("12.50"),
        "rent-aug": Decimal("300.00"),
    }

    # Combined receipt with surplus requires explicit surplus_relationship
    with pytest.raises(EngineValidationError, match="explicit surplus_relationship"):
        plan_receipt_allocations(
            Decimal("460.00"),
            [t_rent, t_cc, t_gas],
            currency="EUR",
            selected_amounts={
                "rent-aug": Decimal("300.00"),
                "cc-aug": Decimal("12.50"),
                "gas-mar": Decimal("138.54"),
            },
            allow_overpayment=True,
        )

    combined_surplus = plan_receipt_allocations(
        Decimal("460.00"),
        [t_rent, t_cc, t_gas],
        currency="EUR",
        selected_amounts={
            "rent-aug": Decimal("300.00"),
            "cc-aug": Decimal("12.50"),
            "gas-mar": Decimal("138.54"),
        },
        allow_overpayment=True,
        surplus_relationship=b_rel,
    )
    assert combined_surplus.surplus_credit == Decimal("8.96")
    assert combined_surplus.surplus_relationship == b_rel


def test_isolation_collector_currency_precision_and_obligor_guards() -> None:
    """Enforce collector match, currency/minor-unit precision, obligor isolation, and FIFO single-domain."""
    rel_a = _rel(lease_payer_id=5001)
    rel_b = _rel(lease_payer_id=5002)

    # Different collectors rejected
    t1 = _target("a", date(2026, 1, 1), "20.00", rel=rel_a, collector_key="building:10")
    t2 = _target("b", date(2026, 2, 1), "20.00", rel=rel_a, collector_key="unit_owner:77")
    with pytest.raises(EngineValidationError, match="one eligible collector"):
        plan_receipt_allocations(
            Decimal("40.00"), [t1, t2], currency="EUR",
            selected_amounts={"a": Decimal("20.00"), "b": Decimal("20.00")},
        )

    # Different roommates (obligors) rejected
    t_maria = _target("maria", date(2026, 1, 1), "30.00", rel=rel_a)
    t_nikos = _target("nikos", date(2026, 1, 1), "30.00", rel=rel_b)
    with pytest.raises(EngineValidationError, match="one obligor and apartment"):
        plan_receipt_allocations(
            Decimal("60.00"), [t_maria, t_nikos], currency="EUR",
            selected_amounts={"maria": Decimal("30.00"), "nikos": Decimal("30.00")},
        )

    # Automatic FIFO across two domains rejected
    t_cc = _target("cc", date(2026, 1, 1), "20.00", domain="common_charges", rel=rel_a)
    t_gas = _target("gas", date(2026, 2, 1), "30.00", domain="private_bill", rel=rel_a, target_type="expense_allocation")
    with pytest.raises(EngineValidationError, match="one financial relationship and payment domain"):
        plan_receipt_allocations(Decimal("50.00"), [t_cc, t_gas], currency="EUR")

    # Mismatched currency rejected
    rel_usd = _rel(currency="USD")
    t_usd = _target("usd", date(2026, 1, 1), "20.00", currency="USD", rel=rel_usd)
    with pytest.raises(EngineValidationError, match="currencies must match"):
        plan_receipt_allocations(Decimal("20.00"), [t_usd], currency="EUR")

    # Currency precision (EUR 2 decimals, JPY 0 decimals, KWD 3 decimals)
    with pytest.raises(EngineValidationError, match="precision"):
        plan_receipt_allocations(Decimal("10.005"), [t_cc], currency="EUR")

    rel_jpy = _rel(currency="JPY")
    t_jpy = _target("jpy", date(2026, 1, 1), "1000", currency="JPY", rel=rel_jpy)
    res_jpy = plan_receipt_allocations(Decimal("1000"), [t_jpy], currency="JPY")
    assert res_jpy.total_allocated == Decimal("1000")

    rel_kwd = _rel(currency="KWD")
    t_kwd = _target("kwd", date(2026, 1, 1), "10.125", currency="KWD", rel=rel_kwd)
    res_kwd = plan_receipt_allocations(Decimal("10.125"), [t_kwd], currency="KWD")
    assert res_kwd.total_allocated == Decimal("10.125")


def test_service_payment_allocations_fifo_standalone_rent_and_combined(
    db_session: Session, default_org: IamOrganization
) -> None:
    """Service-layer _payment_allocations integration: FIFO 30+40+30, 3x500 rent, gas standalone, combined 451.04."""
    b_repo = SQLAlchemyBuildingRepository(db_session)
    l_repo = SQLAlchemyLedgerRepository(db_session)
    r_repo = SQLAlchemyRentRepository(db_session)

    bld = b_repo.create_building(BuildingRecord(organization_id=default_org.id, name="Ευδόξου 12", base_currency="EUR"))
    assert bld.id is not None
    apt_4 = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="4ος"))
    apt_g = b_repo.create_apartment(ApartmentRecord(organization_id=default_org.id, building_id=bld.id, name="Γκαρσονιέρα"))
    assert apt_4.id is not None and apt_g.id is not None

    owner = b_repo.create_unit_owner(
        UnitOwnerRecord(
            organization_id=default_org.id, apartment_id=apt_g.id, owner_name="Ιδιοκτήτης",
            ownership_share_pct=Decimal("100.00"), ownership_type="full_ownership",
        )
    )
    assert owner.id is not None

    lease_4 = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt_4.id, tenant_name="Ένοικος 4ου",
            start_date=date(2025, 1, 1), monthly_rent=Decimal("400.00"),
        )
    )
    lease_g = b_repo.create_lease(
        LeaseRecord(
            organization_id=default_org.id, apartment_id=apt_g.id, tenant_name="Ένοικος Γκαρσονιέρας",
            start_date=date(2025, 1, 1), monthly_rent=Decimal("300.00"),
        )
    )
    assert lease_4.id is not None and lease_g.id is not None
    payer_4 = b_repo.create_lease_payer(
        LeasePayerRecord(organization_id=default_org.id, lease_id=lease_4.id, payer_name="Ένοικος 4ου")
    )
    payer_g = b_repo.create_lease_payer(
        LeasePayerRecord(organization_id=default_org.id, lease_id=lease_g.id, payer_name="Ένοικος Γκαρσονιέρας")
    )
    assert payer_4.id is not None and payer_g.id is not None

    # 1. Common charges Jan 30 + Feb 40 + Mar 50 -> FIFO 100 => 30 + 40 + 30
    cc_uuids: list[str] = []
    for month, due in ((1, "30.00"), (2, "40.00"), (3, "50.00")):
        stmt = l_repo.get_or_create_statement(bld.id, 2026, month, organization_id=default_org.id)
        assert stmt.id is not None
        l_repo.update_statement_status(stmt.public_uuid, "issued", total_amount=Decimal(due), issued_at=FIXED_NOW, organization_id=default_org.id)
        assess = l_repo.create_assessment(
            CommonChargeAssessmentRecord(
                organization_id=default_org.id, statement_id=stmt.id, apartment_id=apt_g.id,
                lease_id=lease_g.id, lease_payer_id=payer_g.id, payer_responsibility="tenant",
                amount_due=Decimal(due), status="unpaid",
            )
        )
        cc_uuids.append(assess.public_uuid)

    org_scope = PaymentActorScope(True, True, False, (lease_g,), frozenset({lease_g.id}), is_org_admin=True)
    fifo_plan = plan_payment_allocations(
        target_type="common_charge_assessment", target_uuid=None, req_year=2026, req_month=3,
        amount=Decimal("100.00"), apt=apt_g, building=bld, org_id=default_org.id, scope=org_scope,
        ledger_repo=l_repo, apt_leases=(lease_g,), building_repo=b_repo,
        lease_id_filter=lease_g.id, payer_id=payer_g.id, owner_id=None, payer_type="tenant",
    )
    assert [line.record.allocated_amount for line in fifo_plan.lines] == [Decimal("30.00"), Decimal("40.00"), Decimal("30.00")]
    assert fifo_plan.credit_amount == Decimal("0.00")

    # 2. Multi-apartment standalone gas bill (70.86 for 4th, 138.54 for studio)
    gas_bill = l_repo.create_expense_bill(
        ExpenseBillRecord(
            organization_id=default_org.id, building_id=bld.id, title="Φυσικό Αέριο 18/03",
            billing_year=2026, billing_month=3, amount_base=Decimal("209.40"),
            bill_date=date(2026, 3, 18), collection_mode="standalone", status="issued",
            issued_at=FIXED_NOW, silo="building", beneficiary_type="building",
            payer_responsibility="tenant",
        )
    )
    assert gas_bill.id is not None
    ea_4 = l_repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id, building_id=bld.id, expense_bill_id=gas_bill.id,
            apartment_id=apt_4.id, lease_id=lease_4.id, lease_payer_id=payer_4.id,
            payer_responsibility="tenant", amount_due=Decimal("70.86"),
            collection_mode="standalone", beneficiary_type="building",
        )
    )
    ea_g = l_repo.create_expense_allocation(
        ExpenseAllocationRecord(
            organization_id=default_org.id, building_id=bld.id, expense_bill_id=gas_bill.id,
            apartment_id=apt_g.id, lease_id=lease_g.id, lease_payer_id=payer_g.id,
            payer_responsibility="tenant", amount_due=Decimal("138.54"),
            collection_mode="standalone", beneficiary_type="building",
        )
    )
    gas_plan = plan_payment_allocations(
        target_type="specific_bill", target_uuid=ea_4.public_uuid, req_year=2026, req_month=3,
        amount=Decimal("70.86"), apt=apt_4, building=bld, org_id=default_org.id, scope=org_scope,
        ledger_repo=l_repo, apt_leases=(lease_4,), building_repo=b_repo,
        lease_id_filter=lease_4.id, payer_id=payer_4.id, owner_id=None, payer_type="tenant",
    )
    assert len(gas_plan.lines) == 1
    assert gas_plan.lines[0].expense_allocation_uuid == ea_4.public_uuid
    assert gas_plan.lines[0].record.allocated_amount == Decimal("70.86")

    # 3. Rent 3 x 500 = 1500
    rent_uuids: list[str] = []
    for month in (7, 8, 9):
        ch = r_repo.create_rent_charge(
            RentChargeRecord(
                organization_id=default_org.id, lease_id=lease_g.id,
                period_start=date(2026, month, 1), period_end=date(2026, month + 1, 1),
                contractual_amount=Decimal("500.00"), amount_due=Decimal("500.00"),
                currency="EUR", issued_at=FIXED_NOW,
            )
        )
        assert ch.id is not None
        r_repo.create_charge_payer(
            RentChargePayerRecord(
                organization_id=default_org.id, rent_charge_id=ch.id, payer_id=payer_g.id,
                amount_responsible=Decimal("500.00"),
            )
        )
        r_repo.create_charge_beneficiary(
            RentChargeBeneficiaryRecord(
                organization_id=default_org.id, rent_charge_id=ch.id, beneficiary_id=owner.id,
                amount_expected=Decimal("500.00"), ownership_right="full_ownership",
                share_percentage=Decimal("100.00"),
            )
        )
        rent_uuids.append(ch.public_uuid)

    rent_plan = plan_rent_target(
        rent_repo=r_repo, org_id=default_org.id, scope=org_scope, leases=(lease_g,),
        target_uuid=None, lease_payer_id=payer_g.id, period_start=date(2026, 9, 1), period_end=date(2026, 9, 30),
        amount=Decimal("1500.00"), currency="EUR", ledger_repo=l_repo, building_id=bld.id,
    )
    assert [line.record.allocated_amount for line in rent_plan.lines] == [
        Decimal("500.00"), Decimal("500.00"), Decimal("500.00"),
    ]

    # 4. Combined receipt: 300 (installment on July rent) + 12.50 (installment on Jan CC) + 138.54 (studio gas) = 451.04
    combined_plan = plan_combined_allocations(
        selected_amounts={
            rent_uuids[0]: Decimal("300.00"),
            cc_uuids[0]: Decimal("12.50"),
            ea_g.public_uuid: Decimal("138.54"),
        },
        amount=Decimal("451.04"), apt=apt_g, building=bld, org_id=default_org.id, scope=org_scope,
        ledger_repo=l_repo, building_repo=b_repo, rent_repo=r_repo, apt_leases=(lease_g,),
        collector_key=f"dual:{bld.id}:{owner.id}", lease_id_filter=lease_g.id, payer_id=payer_g.id,
        payer_type="tenant",
    )
    assert combined_plan.payment_domain == "combined"
    assert combined_plan.credit_amount == Decimal("0.00")
    assert {line.target_uuid: line.record.allocated_amount for line in combined_plan.lines} == {
        rent_uuids[0]: Decimal("300.00"),
        cc_uuids[0]: Decimal("12.50"),
        ea_g.public_uuid: Decimal("138.54"),
    }

    # Invalid combined receipt with empty selection rejected
    with pytest.raises(PaymentValidationError, match="selected_amounts"):
        plan_combined_allocations(
            selected_amounts={}, amount=Decimal("10.00"), apt=apt_g, building=bld,
            org_id=default_org.id, scope=org_scope, ledger_repo=l_repo, building_repo=b_repo,
            rent_repo=r_repo, apt_leases=(lease_g,), collector_key=f"dual:{bld.id}:{owner.id}",
        )
