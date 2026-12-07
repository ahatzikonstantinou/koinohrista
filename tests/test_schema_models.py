"""Targeted schema and ORM model tests for Step 1 (Unified Redesign)."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database import Base, configure_sqlite
from app.models import (
    AllocationProfile,
    Apartment,
    Building,
    Lease,
    MaintenanceTask,
    PaymentBillAllocation,
    RecurringExpenseRule,
    RecurringExpenseWindow,
    RecurringOccurrenceLog,
    SharedSupply,
    SharedSupplyBill,
    TenantPayment,
)


@pytest.fixture()
def db_session(tmp_path):
    db_path = tmp_path / "schema_test.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    event.listen(engine, "connect", configure_sqlite)
    Base.metadata.create_all(bind=engine)
    Session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = Session()
    try:
        yield session, engine
    finally:
        session.close()
        engine.dispose()


def test_clean_schema_tables_and_retired_utility_bills(db_session):
    _, engine = db_session
    table_names = set(inspect(engine).get_table_names())

    assert "utility_bills" not in table_names
    expected_new_tables = {
        "payment_bill_allocations",
        "recurring_expense_rules",
        "recurring_expense_windows",
        "recurring_occurrence_logs",
        "maintenance_tasks",
    }
    assert expected_new_tables.issubset(table_names)
    assert len(table_names) == 29


def test_extended_models_and_new_tables_crud(db_session):
    session, _ = db_session

    building = Building(
        name="Κτήριο Δοκιμής",
        city="Αθήνα",
        includes_utilities=True,
        initial_reserve_fund=Decimal("500.00"),
    )
    session.add(building)
    session.flush()

    apt = Apartment(
        building_id=building.id,
        name="Α1",
        owner_name="Ιδιοκτήτης",
        general_shares=Decimal("500.0000"),
        heating_shares=Decimal("500.0000"),
    )
    session.add(apt)
    session.flush()

    lease = Lease(
        apartment_id=apt.id,
        tenant_name="Δοκιμαστικός Ένοικος",
        start_date=date(2026, 1, 1),
        monthly_rent=Decimal("600.00"),
        opening_balance=Decimal("45.50"),
        deposit_amount=Decimal("1200.00"),
        deposit_deducted_amount=Decimal("100.00"),
        deposit_deduction_notes="Βάψιμο",
        deposit_returned_amount=Decimal("1100.00"),
        deposit_status="settled",
        oil_refund_amount=Decimal("32.40"),
        oil_refund_date=date(2026, 12, 1),
    )
    session.add(lease)

    profile = AllocationProfile(building_id=building.id, name="Γενικά")
    session.add(profile)
    session.flush()

    supply = SharedSupply(
        building_id=building.id,
        allocation_profile_id=profile.id,
        name="Πετρέλαιο",
        allocation_mode="fixed_pct",
        is_oil=True,
    )
    session.add(supply)
    session.flush()

    rule = RecurringExpenseRule(
        building_id=building.id,
        shared_supply_id=supply.id,
        title="Συντήρηση Καυστήρα",
        schedule_type="windowed",
        estimated_amount=Decimal("80.00"),
        allocation_target="profile",
        allocation_profile_id=profile.id,
        track_settlement=False,
    )
    session.add(rule)
    session.flush()

    window = RecurringExpenseWindow(
        rule_id=rule.id,
        label="Φθινοπωρινή Επίσκεψη",
        start_month=9,
        end_month=11,
        estimated_amount=Decimal("80.00"),
        is_prepaid_or_free=False,
        sort_order=1,
    )
    session.add(window)
    session.flush()

    # Standalone bill (shared_supply_id=None, owner_only)
    owner_bill = SharedSupplyBill(
        building_id=building.id,
        shared_supply_id=None,
        allocation_target="owner_only",
        owner_apartment_id=apt.id,
        include_in_monthly_sheet=False,
        track_settlement=False,
        recurring_rule_id=rule.id,
        bill_type="Έκτακτη",
        bill_date=date(2026, 10, 15),
        billing_year=2026,
        billing_month=10,
        description="Επισκευή βρύσης",
        amount=Decimal("60.00"),
    )
    # Supply-linked bill with track_settlement=True
    oil_bill = SharedSupplyBill(
        building_id=building.id,
        shared_supply_id=supply.id,
        allocation_target="apartments",
        apartment_split_mode="heating_shares",
        include_in_monthly_sheet=True,
        track_settlement=True,
        bill_type="Πετρέλαιο",
        bill_date=date(2026, 11, 1),
        billing_year=2026,
        billing_month=11,
        amount=Decimal("1000.00"),
        liters=Decimal("800.00"),
    )
    session.add_all([owner_bill, oil_bill])
    session.flush()

    occ_log = RecurringOccurrenceLog(
        rule_id=rule.id,
        window_id=window.id,
        occurrence_year=2026,
        occurrence_month=10,
        status="completed",
        linked_bill_id=owner_bill.id,
        action_date=date(2026, 10, 15),
    )
    task = MaintenanceTask(
        building_id=building.id,
        apartment_id=apt.id,
        title="Έλεγχος αντλίας",
        priority="high",
        status="pending",
        estimated_cost=Decimal("120.00"),
        linked_bill_id=owner_bill.id,
    )
    payment = TenantPayment(
        apartment_id=apt.id,
        billing_year=2026,
        billing_month=11,
        utilities_amount_paid=Decimal("250.00"),
        reserved_supply_id=supply.id,
        settlement_source="payment",
    )
    session.add_all([occ_log, task, payment])
    session.flush()

    pba = PaymentBillAllocation(
        tenant_payment_id=payment.id,
        bill_id=oil_bill.id,
        amount=Decimal("250.00"),
        allocation_type="pin",
        is_locked=True,
        notes="Κλείδωμα πετρελαίου",
    )
    session.add(pba)
    session.commit()

    # Verify ON DELETE SET NULL on SharedSupply -> SharedSupplyBill & TenantPayment
    session.delete(supply)
    session.commit()
    session.refresh(oil_bill)
    session.refresh(payment)
    assert oil_bill.shared_supply_id is None
    assert payment.reserved_supply_id is None


def test_check_constraints_reject_invalid_values(db_session):
    session, _ = db_session
    building = Building(name="Κτήριο Constraints")
    session.add(building)
    session.flush()

    bad_bill = SharedSupplyBill(
        building_id=building.id,
        allocation_target="invalid_target",
        bill_type="Γενικό",
        bill_date=date(2026, 1, 1),
        amount=Decimal("10.00"),
    )
    session.add(bad_bill)
    with pytest.raises(IntegrityError):
        session.flush()
    session.rollback()


def test_pydantic_schemas_validation():
    from pydantic import ValidationError
    from app.schemas import (
        BuildingCreate,
        BuildingUpdate,
        DepartedDebtSettlementRequest,
        LeaseCreate,
        LeaseRenewRequest,
        MaintenanceTaskConvertToExpenseRequest,
        MaintenanceTaskCreate,
        OilDepartureRefundRequest,
        PaymentPinInput,
        RecurringExpenseRuleCreate,
        RecurringExpenseWindowIn,
        RecurringOccurrenceAction,
        SharedSupplyBillCreate,
        TenantPaymentCreate,
    )

    b = BuildingCreate(name="Νέο Κτήριο", initial_reserve_fund=Decimal("350.50"))
    assert b.initial_reserve_fund == Decimal("350.50")
    assert BuildingUpdate(initial_reserve_fund=Decimal("400.00")).initial_reserve_fund == Decimal("400.00")

    lease = LeaseCreate(
        apartment_id=1,
        tenant_name="Ένοικος",
        start_date=date(2026, 1, 1),
        opening_balance=Decimal("25.00"),
        deposit_amount=Decimal("1000.00"),
        deposit_status="held",
        oil_refund_amount=Decimal("50.00"),
        oil_refund_date=date(2026, 6, 1),
    )
    assert lease.deposit_status == "held"

    renew = LeaseRenewRequest(
        new_start_date=date(2027, 1, 1),
        monthly_rent=Decimal("650.00"),
        additional_deposit=Decimal("100.00"),
        carry_balance=True,
    )
    assert renew.carry_balance is True

    bill = SharedSupplyBillCreate(
        building_id=1,
        shared_supply_id=None,
        allocation_target="apartments",
        apartment_split_mode="equal",
        target_apartment_ids=[1, 2],
        include_in_monthly_sheet=True,
        track_settlement=True,
        bill_date=date(2026, 5, 1),
        amount=Decimal("200.00"),
    )
    assert bill.target_apartment_ids == [1, 2]

    payment = TenantPaymentCreate(
        apartment_id=1,
        billing_year=2026,
        billing_month=5,
        utilities_amount_paid=Decimal("120.00"),
        reserved_supply_id=3,
        settlement_source="payment",
        pins=[PaymentPinInput(bill_id=10, amount=Decimal("50.00"))],
    )
    assert len(payment.pins) == 1

    rule = RecurringExpenseRuleCreate(
        building_id=1,
        title="Απολύμανση",
        schedule_type="windowed",
        windows=[
            RecurringExpenseWindowIn(
                label="Άνοιξη",
                start_month=4,
                end_month=6,
                estimated_amount=Decimal("60.00"),
                is_prepaid_or_free=False,
            )
        ],
    )
    assert len(rule.windows) == 1

    action = RecurringOccurrenceAction(action="complete", occurrence_year=2026, occurrence_month=5)
    assert action.action == "complete"

    task = MaintenanceTaskCreate(building_id=1, title="Αλλαγή λάμπας", priority="high")
    assert task.status == "pending"

    conv = MaintenanceTaskConvertToExpenseRequest(
        bill_date=date(2026, 5, 10),
        amount=Decimal("45.00"),
        allocation_target="owner_only",
        owner_apartment_id=2,
    )
    assert conv.allocation_target == "owner_only"

    dep = DepartedDebtSettlementRequest(
        lease_id=1,
        amount=Decimal("80.00"),
        settlement_source="deposit_offset",
    )
    assert dep.settlement_source == "deposit_offset"

    refund = OilDepartureRefundRequest(
        lease_id=1,
        refund_amount=Decimal("42.50"),
        refund_date=date(2026, 5, 31),
    )
    assert refund.refund_amount == Decimal("42.50")

    # Invalid values must fail validation
    with pytest.raises(ValidationError):
        SharedSupplyBillCreate(building_id=1, bill_date=date(2026, 5, 1), allocation_target="invalid")
    with pytest.raises(ValidationError):
        PaymentPinInput(bill_id=1, amount=Decimal("0.00"))
    with pytest.raises(ValidationError):
        RecurringExpenseWindowIn(start_month=13, end_month=5)


def test_buildings_router_initial_reserve_fund(db_session):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from app.database import get_db
    from app.routers.buildings_apartments import router as ba_router

    session, _ = db_session
    app = FastAPI()
    app.include_router(ba_router)
    app.dependency_overrides[get_db] = lambda: session
    client = TestClient(app)

    res = client.post(
        "/api/buildings",
        json={
            "name": "Κτήριο Αποθεματικού",
            "city": "Αθήνα",
            "includes_utilities": True,
            "initial_reserve_fund": "750.25",
        },
    )
    assert res.status_code == 201
    data = res.json()
    assert Decimal(str(data["initial_reserve_fund"])) == Decimal("750.25")
    b_id = data["id"]

    res_upd = client.put(f"/api/buildings/{b_id}", json={"initial_reserve_fund": "900.00"})
    assert res_upd.status_code == 200
    assert Decimal(str(res_upd.json()["initial_reserve_fund"])) == Decimal("900.00")

    res_list = client.get("/api/buildings")
    assert res_list.status_code == 200
    assert any(
        b["id"] == b_id and Decimal(str(b["initial_reserve_fund"])) == Decimal("900.00")
        for b in res_list.json()
    )
