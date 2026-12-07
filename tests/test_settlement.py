"""Στοχευμένα unit & integration tests για τη Μηχανή Εκκαθάρισης Πληρωμών (Βήμα 4)."""

from datetime import date
from decimal import Decimal

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.calculator import (
    calculate_monthly_utilities,
    get_lease_final_balance,
    get_tenant_ledger_summary,
    get_unsettled_expenses,
    lock_payment_allocations,
    recalculate_apartment_allocations,
    unlock_payment_allocations,
)
from app.database import Base
from app.models.models import (
    AllocationProfile,
    AllocationProfileApartment,
    Apartment,
    Building,
    Lease,
    PaymentBillAllocation,
    SharedSupply,
    SharedSupplyBill,
    SharedSupplyBillAllocation,
    TenantPayment,
)


@pytest.fixture()
def db_session(tmp_path):
    db_path = tmp_path / "test_settlement.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _seed_basic_building(db):
    bld = Building(name="Ευδόξου 26", city="Αθήνα", includes_utilities=True)
    db.add(bld)
    db.flush()

    apt1 = Apartment(
        building_id=bld.id,
        name="1ος",
        owner_name="Ιδιοκτήτης",
        general_shares=Decimal("50.00"),
        heating_shares=Decimal("50.00"),
        sort_order=1,
    )
    apt2 = Apartment(
        building_id=bld.id,
        name="2ος",
        owner_name="Ιδιοκτήτης",
        general_shares=Decimal("50.00"),
        heating_shares=Decimal("50.00"),
        sort_order=2,
    )
    db.add_all([apt1, apt2])
    db.flush()

    prof = AllocationProfile(
        building_id=bld.id,
        name="Ισόποσα 50/50",
        allocation_mode="fixed_pct",
        closed_owner_pct=Decimal("30.00"),
    )
    db.add(prof)
    db.flush()
    db.add_all([
        AllocationProfileApartment(profile_id=prof.id, apartment_id=apt1.id, share_value=Decimal("50.0000")),
        AllocationProfileApartment(profile_id=prof.id, apartment_id=apt2.id, share_value=Decimal("50.0000")),
    ])

    sup_clean = SharedSupply(
        building_id=bld.id,
        allocation_profile_id=prof.id,
        name="Καθαριότητα",
        allocation_mode="fixed_pct",
        include_in_monthly_sheet=True,
        is_oil=False,
    )
    sup_oil = SharedSupply(
        building_id=bld.id,
        allocation_profile_id=prof.id,
        name="Πετρέλαιο",
        allocation_mode="fixed_pct",
        include_in_monthly_sheet=False,
        is_oil=True,
    )
    db.add_all([sup_clean, sup_oil])
    db.flush()

    lease1 = Lease(
        apartment_id=apt1.id,
        tenant_name="Ένοικος 1ου",
        start_date=date(2026, 1, 1),
        end_date=None,
        monthly_rent=Decimal("400.00"),
    )
    lease2 = Lease(
        apartment_id=apt2.id,
        tenant_name="Ένοικος 2ου",
        start_date=date(2026, 1, 1),
        end_date=None,
        monthly_rent=Decimal("450.00"),
    )
    db.add_all([lease1, lease2])
    db.flush()

    return bld, apt1, apt2, prof, sup_clean, sup_oil, lease1, lease2


def _add_bill(
    db,
    building_id,
    year,
    month,
    amount,
    apt_amounts: dict[int, Decimal],
    *,
    shared_supply_id=None,
    description="Δαπάνη",
    include_in_monthly_sheet=True,
    track_settlement=False,
    allocation_target="profile",
    owner_apartment_id=None,
):
    bill = SharedSupplyBill(
        building_id=building_id,
        shared_supply_id=shared_supply_id,
        allocation_target=allocation_target,
        owner_apartment_id=owner_apartment_id,
        include_in_monthly_sheet=include_in_monthly_sheet,
        track_settlement=track_settlement,
        bill_type="Τακτικός",
        bill_date=date(year, month, 10),
        billing_year=year,
        billing_month=month,
        description=description,
        amount=Decimal(str(amount)),
    )
    db.add(bill)
    db.flush()
    for aid, amt in apt_amounts.items():
        is_owner_only = allocation_target == "owner_only"
        db.add(
            SharedSupplyBillAllocation(
                bill_id=bill.id,
                apartment_id=aid,
                tenant_or_owner_name="Ένοικος",
                percentage=Decimal("50.0000"),
                amount=Decimal("0.00") if is_owner_only else Decimal(str(amt)),
                owner_amount=Decimal(str(amt)) if is_owner_only else Decimal("0.00"),
            )
        )
    db.flush()
    return bill


def test_fifo_chronological_and_carryover_debit_credit(db_session):
    bld, apt1, apt2, _, sup_clean, _, _, _ = _seed_basic_building(db_session)

    b_jan = _add_bill(
        db_session, bld.id, 2026, 1, "100.00",
        {apt1.id: Decimal("50.00"), apt2.id: Decimal("50.00")},
        shared_supply_id=sup_clean.id, description="Καθαριότητα Ιαν",
    )
    b_feb = _add_bill(
        db_session, bld.id, 2026, 2, "100.00",
        {apt1.id: Decimal("50.00"), apt2.id: Decimal("50.00")},
        shared_supply_id=sup_clean.id, description="Καθαριότητα Φεβ",
    )

    # Ιανουάριος: πληρώνει μόνο 30€ (υπόλοιπο +20€)
    p_jan = TenantPayment(
        apartment_id=apt1.id, billing_year=2026, billing_month=1,
        utilities_payment_date=date(2026, 1, 15), utilities_amount_paid=Decimal("30.00"),
    )
    # Φεβρουάριος: πληρώνει 90€ -> 20€ κλείνουν Ιαν (FIFO), 50€ κλείνουν Φεβ, μένει πιστωτικό -20€
    p_feb = TenantPayment(
        apartment_id=apt1.id, billing_year=2026, billing_month=2,
        utilities_payment_date=date(2026, 2, 15), utilities_amount_paid=Decimal("90.00"),
    )
    db_session.add_all([p_jan, p_feb])
    db_session.flush()

    allocs = recalculate_apartment_allocations(db_session, apt1.id)
    by_pair = {(a.tenant_payment_id, a.bill_id, a.allocation_type): a.amount for a in allocs}

    assert by_pair[(p_jan.id, b_jan.id, "fifo")] == Decimal("30.00")
    assert by_pair[(p_feb.id, b_jan.id, "fifo")] == Decimal("20.00")
    assert by_pair[(p_feb.id, b_feb.id, "fifo")] == Decimal("50.00")

    # Έλεγχος ledger carryover ανά μήνα
    jan_ledger = get_tenant_ledger_summary(db_session, apt1.id, 2026, 1)
    assert jan_ledger["previous_balance"] == Decimal("0.00")
    assert jan_ledger["monthly_charge"] == Decimal("50.00")
    assert jan_ledger["paid_amount"] == Decimal("30.00")
    assert jan_ledger["next_month_balance"] == Decimal("20.00")

    feb_ledger = get_tenant_ledger_summary(db_session, apt1.id, 2026, 2)
    assert feb_ledger["previous_balance"] == Decimal("20.00")
    assert feb_ledger["monthly_charge"] == Decimal("50.00")
    assert feb_ledger["paid_amount"] == Decimal("90.00")
    assert feb_ledger["next_month_balance"] == Decimal("-20.00")

    mar_ledger = get_tenant_ledger_summary(db_session, apt1.id, 2026, 3)
    assert mar_ledger["previous_balance"] == Decimal("-20.00")


def test_pin_priority_over_fifo(db_session):
    bld, apt1, _, _, sup_clean, sup_oil, _, _ = _seed_basic_building(db_session)

    b_old = _add_bill(
        db_session, bld.id, 2026, 1, "100.00",
        {apt1.id: Decimal("50.00")},
        shared_supply_id=sup_clean.id, description="Καθαριότητα Ιαν",
    )
    b_oil = _add_bill(
        db_session, bld.id, 2026, 2, "400.00",
        {apt1.id: Decimal("200.00")},
        shared_supply_id=sup_oil.id, description="Αγορά Πετρελαίου",
        include_in_monthly_sheet=False, track_settlement=True,
    )

    # Πληρωμή 120€ με Pin 100€ στο Πετρέλαιο -> τα υπόλοιπα 20€ πάνε FIFO στην παλαιότερη δαπάνη (Ιαν)
    pay = TenantPayment(
        apartment_id=apt1.id, billing_year=2026, billing_month=2,
        utilities_payment_date=date(2026, 2, 20), utilities_amount_paid=Decimal("120.00"),
    )
    db_session.add(pay)
    db_session.flush()
    db_session.add(
        PaymentBillAllocation(
            tenant_payment_id=pay.id,
            bill_id=b_oil.id,
            amount=Decimal("100.00"),
            allocation_type="pin",
            is_locked=False,
        )
    )
    db_session.flush()

    allocs = recalculate_apartment_allocations(db_session, apt1.id)
    by_key = {(a.bill_id, a.allocation_type): a.amount for a in allocs}

    assert by_key[(b_oil.id, "pin")] == Decimal("100.00")
    assert by_key[(b_old.id, "fifo")] == Decimal("20.00")
    assert len(allocs) == 2


def test_reserved_advance_absorption_and_isolation(db_session):
    bld, apt1, _, _, sup_clean, sup_oil, _, _ = _seed_basic_building(db_session)

    # Υπάρχει δαπάνη καθαριότητας Ιανουαρίου 50€
    b_clean = _add_bill(
        db_session, bld.id, 2026, 1, "100.00",
        {apt1.id: Decimal("50.00")},
        shared_supply_id=sup_clean.id, description="Καθαριότητα Ιαν",
    )

    # Ένοικος δίνει 150€ Δεσμευμένη Προκαταβολή για Πετρέλαιο (reserved_supply_id=sup_oil.id)
    p_adv = TenantPayment(
        apartment_id=apt1.id, billing_year=2026, billing_month=1,
        utilities_payment_date=date(2026, 1, 12), utilities_amount_paid=Decimal("150.00"),
        reserved_supply_id=sup_oil.id,
    )
    db_session.add(p_adv)
    db_session.flush()

    allocs_before = recalculate_apartment_allocations(db_session, apt1.id)
    # Η δεσμευμένη προκαταβολή πετρελαίου ΔΕΝ πρέπει να απορροφηθεί από την Καθαριότητα!
    assert allocs_before == []

    ledger_jan = get_tenant_ledger_summary(db_session, apt1.id, 2026, 1)
    assert ledger_jan["paid_amount"] == Decimal("0.00")
    assert ledger_jan["next_month_balance"] == Decimal("50.00")
    assert ledger_jan["special_tracking"]["advances"] == Decimal("150.00")
    assert len(ledger_jan["special_tracking"]["advance_items"]) == 1
    assert ledger_jan["special_tracking"]["advance_items"][0]["available"] == Decimal("150.00")

    # Φεβρουάριος: Έρχεται αγορά Πετρελαίου (μερίδιο 1ου = 120€, track_settlement=True)
    b_oil = _add_bill(
        db_session, bld.id, 2026, 2, "240.00",
        {apt1.id: Decimal("120.00")},
        shared_supply_id=sup_oil.id, description="Πετρέλαιο Φεβ",
        include_in_monthly_sheet=False, track_settlement=True,
    )
    allocs_after = recalculate_apartment_allocations(db_session, apt1.id)
    assert len(allocs_after) == 1
    assert allocs_after[0].bill_id == b_oil.id
    assert allocs_after[0].allocation_type == "advance"
    assert allocs_after[0].amount == Decimal("120.00")

    # Υπόλοιπο διαθέσιμης προκαταβολής: 150 - 120 = 30€
    ledger_feb = get_tenant_ledger_summary(db_session, apt1.id, 2026, 2)
    assert ledger_feb["special_tracking"]["charged"] == Decimal("120.00")
    assert ledger_feb["special_tracking"]["collected"] == Decimal("120.00")
    assert ledger_feb["special_tracking"]["balance"] == Decimal("0.00")
    assert ledger_feb["special_tracking"]["advances"] == Decimal("30.00")
    assert b_clean.id not in {a.bill_id for a in allocs_after}


def test_receipt_lock_unlock_and_edit_delete_recalculation(db_session):
    bld, apt1, _, _, sup_clean, _, _, _ = _seed_basic_building(db_session)

    b_feb = _add_bill(
        db_session, bld.id, 2026, 2, "100.00",
        {apt1.id: Decimal("50.00")},
        shared_supply_id=sup_clean.id, description="Καθαριότητα Φεβ",
    )
    pay = TenantPayment(
        apartment_id=apt1.id, billing_year=2026, billing_month=2,
        utilities_payment_date=date(2026, 2, 15), utilities_amount_paid=Decimal("50.00"),
    )
    db_session.add(pay)
    db_session.flush()

    # Κλείδωμα κατά την έκδοση απόδειξης
    locked_cnt = lock_payment_allocations(db_session, pay.id)
    assert locked_cnt == 1

    # Προστίθεται εκ των υστέρων παλαιότερη δαπάνη (Ιανουαρίου)
    b_jan = _add_bill(
        db_session, bld.id, 2026, 1, "100.00",
        {apt1.id: Decimal("50.00")},
        shared_supply_id=sup_clean.id, description="Καθαριότητα Ιαν",
    )
    allocs_locked = recalculate_apartment_allocations(db_session, apt1.id)
    # Επειδή η αντιστοίχιση είναι κλειδωμένη, παραμένει στον Φεβρουάριο!
    assert len(allocs_locked) == 1
    assert allocs_locked[0].bill_id == b_feb.id
    assert allocs_locked[0].is_locked is True

    # Ακύρωση απόδειξης (unlock) -> επανυπολογίζει και πάει FIFO στον παλαιότερο Ιανουάριο!
    unlocked_cnt = unlock_payment_allocations(db_session, pay.id, recalculate=True)
    assert unlocked_cnt == 1
    allocs_unlocked = list(
        db_session.scalars(
            select(PaymentBillAllocation).where(PaymentBillAllocation.tenant_payment_id == pay.id)
        )
    )
    assert len(allocs_unlocked) == 1
    assert allocs_unlocked[0].bill_id == b_jan.id
    assert allocs_unlocked[0].is_locked is False

    # Edit payment amount (50 -> 80) -> 50 Ιαν + 30 Φεβ
    pay.utilities_amount_paid = Decimal("80.00")
    db_session.flush()
    allocs_edited = recalculate_apartment_allocations(db_session, apt1.id)
    by_bill = {a.bill_id: a.amount for a in allocs_edited}
    assert by_bill == {b_jan.id: Decimal("50.00"), b_feb.id: Decimal("30.00")}

    # Delete payment -> μηδενισμός αντιστοιχίσεων
    db_session.delete(pay)
    db_session.flush()
    assert recalculate_apartment_allocations(db_session, apt1.id) == []


def test_lease_change_isolation_and_departed_debts(db_session):
    bld, apt1, _, _, sup_clean, sup_oil, lease1, _ = _seed_basic_building(db_session)

    # Το 1ο μισθωτήριο λήγει 31/03/2026 και νέο μισθωτήριο ξεκινά 01/05/2026
    lease1.end_date = date(2026, 3, 31)
    lease_new = Lease(
        apartment_id=apt1.id,
        tenant_name="Νέος Ένοικος 1ου",
        start_date=date(2026, 5, 1),
        end_date=None,
        monthly_rent=Decimal("420.00"),
        deposit_amount=Decimal("400.00"),
    )
    lease1.deposit_amount = Decimal("400.00")
    db_session.add(lease_new)
    db_session.flush()

    # Δαπάνη Φεβρουαρίου (ανήκει στον αποχωρήσαντα lease1): 200€
    b_old_oil = _add_bill(
        db_session, bld.id, 2026, 2, "400.00",
        {apt1.id: Decimal("200.00")},
        shared_supply_id=sup_oil.id, description="Πετρέλαιο Παλιού Ενοίκου",
        include_in_monthly_sheet=False, track_settlement=True,
    )
    # Ο παλιός ένοικος πλήρωσε μόνο 50€ (μένουν 150€ οφειλή)
    p_old = TenantPayment(
        apartment_id=apt1.id, billing_year=2026, billing_month=2,
        utilities_payment_date=date(2026, 2, 20), utilities_amount_paid=Decimal("50.00"),
    )
    # Δαπάνη Μαΐου (ανήκει στον νέο lease_new): 100€
    b_new_oil = _add_bill(
        db_session, bld.id, 2026, 5, "200.00",
        {apt1.id: Decimal("100.00")},
        shared_supply_id=sup_oil.id, description="Πετρέλαιο Νέου Ενοίκου",
        include_in_monthly_sheet=False, track_settlement=True,
    )
    # Ο νέος ένοικος πληρώνει 100€ τον Μάιο -> ΔΕΝ πρέπει να εξοφλήσει τη δαπάνη του παλιού!
    p_new = TenantPayment(
        apartment_id=apt1.id, billing_year=2026, billing_month=5,
        utilities_payment_date=date(2026, 5, 15), utilities_amount_paid=Decimal("100.00"),
    )
    db_session.add_all([p_old, p_new])
    db_session.flush()

    allocs = recalculate_apartment_allocations(db_session, apt1.id)
    by_pair = {(a.tenant_payment_id, a.bill_id): a.amount for a in allocs}

    assert by_pair[(p_old.id, b_old_oil.id)] == Decimal("50.00")
    assert by_pair[(p_new.id, b_new_oil.id)] == Decimal("100.00")
    assert (p_new.id, b_old_oil.id) not in by_pair

    # Έλεγχος τελικού υπολοίπου λήξης για lease1
    assert get_lease_final_balance(db_session, lease1.id) == Decimal("150.00")
    assert get_lease_final_balance(db_session, lease_new.id) == Decimal("0.00")

    # Έλεγχος get_unsettled_expenses με reference_date=2026-06-01
    unsettled = get_unsettled_expenses(db_session, building_id=bld.id, include_settled=False, reference_date=date(2026, 6, 1))
    assert unsettled["unsettled_count"] == 0  # Ο νέος ένοικος έχει εξοφλήσει
    assert unsettled["departed_debts_count"] == 1
    dep = unsettled["departed_debts"][0]
    assert dep["lease_id"] == lease1.id
    assert dep["remaining_debt"] == Decimal("150.00")
    assert dep["items"][0]["bill_id"] == b_old_oil.id

    # Με include_settled=True εμφανίζεται και η εξοφλημένη δαπάνη του ενεργού ενοίκου
    all_unsettled = get_unsettled_expenses(db_session, building_id=bld.id, include_settled=True, reference_date=date(2026, 6, 1))
    assert len(all_unsettled["expenses"]) == 1
    assert all_unsettled["expenses"][0]["bill_id"] == b_new_oil.id
    assert all_unsettled["expenses"][0]["is_settled"] is True


def test_monthly_utilities_includes_standalone_and_excludes_owner_only(db_session):
    bld, apt1, apt2, _, sup_clean, _, _, _ = _seed_basic_building(db_session)

    # 1. Δαπάνη παροχής (include_in_monthly_sheet=True)
    _add_bill(
        db_session, bld.id, 2026, 3, "80.00",
        {apt1.id: Decimal("40.00"), apt2.id: Decimal("40.00")},
        shared_supply_id=sup_clean.id, description="Καθαριότητα Μαρ",
        include_in_monthly_sheet=True,
    )
    # 2. Αυτόνομη (έκτακτη) δαπάνη χωρίς παροχή (include_in_monthly_sheet=True)
    _add_bill(
        db_session, bld.id, 2026, 3, "60.00",
        {apt1.id: Decimal("30.00"), apt2.id: Decimal("30.00")},
        shared_supply_id=None, description="Επισκευή Κλειδαριάς Εισόδου",
        include_in_monthly_sheet=True, allocation_target="apartments",
    )
    # 3. Δαπάνη owner_only -> ΔΕΝ πρέπει να μπει στον μηνιαίο πίνακα
    _add_bill(
        db_session, bld.id, 2026, 3, "500.00",
        {apt1.id: Decimal("500.00")},
        shared_supply_id=None, description="Αλλαγή Μπόιλερ Ιδιοκτήτη",
        include_in_monthly_sheet=True, allocation_target="owner_only", owner_apartment_id=apt1.id,
    )

    sheet = calculate_monthly_utilities(db_session, bld.id, 2026, 3)
    assert sheet["general_total"] == Decimal("140.00")
    assert len(sheet["supply_breakdown"]) == 2

    row1 = next(r for r in sheet["apartments"] if r["apartment_id"] == apt1.id)
    assert row1["general_tenant_charge"] == Decimal("70.00")
    assert row1["monthly_charge"] == Decimal("70.00")
    assert row1["previous_balance"] == Decimal("0.00")
    assert row1["next_month_balance"] == Decimal("70.00")


# ---------------------------------------------------------------------------
# Βήμα 2 (perf): eager loading, in-memory lease resolution & preloaded ledger
# ---------------------------------------------------------------------------


def _count_selects(db, fn):
    from sqlalchemy import event

    engine = db.get_bind()
    counter = {"n": 0}

    def _before(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith("SELECT"):
            counter["n"] += 1

    event.listen(engine, "before_cursor_execute", _before)
    try:
        fn()
    finally:
        event.remove(engine, "before_cursor_execute", _before)
    return counter["n"]


def test_resolve_payment_lease_id_in_memory_matches_db(db_session):
    from app.calculator.common import build_leases_by_apartment
    from app.calculator.settlement import _resolve_payment_lease_id

    bld, apt1, _, _, _, _, lease1, _ = _seed_basic_building(db_session)
    lease1.end_date = date(2026, 3, 31)
    lease_new = Lease(
        apartment_id=apt1.id,
        tenant_name="Νέος",
        start_date=date(2026, 5, 1),
        end_date=None,
        monthly_rent=Decimal("420.00"),
    )
    db_session.add(lease_new)
    db_session.flush()

    leases_by_apt = build_leases_by_apartment(db_session, [apt1.id])
    # Ιαν (lease1), Απρ (κενό -> πιο πρόσφατο προηγούμενο = lease1), Ιούν (lease_new)
    expected = {1: lease1.id, 4: lease1.id, 6: lease_new.id}
    for month, lease_id in expected.items():
        pay = TenantPayment(
            apartment_id=apt1.id, billing_year=2026, billing_month=month,
            utilities_payment_date=date(2026, month, 15), utilities_amount_paid=Decimal("10.00"),
        )
        assert _resolve_payment_lease_id(db_session, pay, {}, []) == lease_id
        assert _resolve_payment_lease_id(db_session, pay, {}, [], leases_by_apt=leases_by_apt) == lease_id

    # Πληρωμή πριν από οποιοδήποτε μισθωτήριο -> None και στους δύο τρόπους
    early = TenantPayment(
        apartment_id=apt1.id, billing_year=2025, billing_month=6,
        utilities_payment_date=date(2025, 6, 15), utilities_amount_paid=Decimal("10.00"),
    )
    assert _resolve_payment_lease_id(db_session, early, {}, []) is None
    assert _resolve_payment_lease_id(db_session, early, {}, [], leases_by_apt=leases_by_apt) is None


def test_ledger_preloaded_equals_standalone(db_session):
    from app.calculator.common import build_leases_by_apartment
    from app.calculator.settlement import (
        _compute_building_bill_charges,
        preload_oil_maps,
    )
    from app.models.models import MonthlySetting
    from sqlalchemy.orm import selectinload

    bld, apt1, apt2, _, sup_clean, sup_oil, _, _ = _seed_basic_building(db_session)
    _add_bill(
        db_session, bld.id, 2026, 1, "100.00",
        {apt1.id: Decimal("50.00"), apt2.id: Decimal("50.00")},
        shared_supply_id=sup_clean.id, description="Καθαριότητα Ιαν",
    )
    b_oil = _add_bill(
        db_session, bld.id, 2026, 2, "200.00",
        {apt1.id: Decimal("100.00"), apt2.id: Decimal("100.00")},
        shared_supply_id=sup_oil.id, description="Πετρέλαιο Φεβ",
        include_in_monthly_sheet=False, track_settlement=True,
    )
    db_session.add_all([
        TenantPayment(
            apartment_id=apt1.id, billing_year=2026, billing_month=2,
            utilities_payment_date=date(2026, 2, 15), utilities_amount_paid=Decimal("80.00"),
        ),
        TenantPayment(
            apartment_id=apt1.id, billing_year=2026, billing_month=2,
            utilities_payment_date=date(2026, 2, 16), utilities_amount_paid=Decimal("40.00"),
            reserved_supply_id=sup_oil.id,
        ),
    ])
    db_session.flush()
    recalculate_apartment_allocations(db_session, apt1.id)

    standalone = get_tenant_ledger_summary(db_session, apt1.id, 2026, 2)

    leases_by_apt = build_leases_by_apartment(db_session, [apt1.id, apt2.id])
    bills = list(
        db_session.scalars(
            select(SharedSupplyBill)
            .where(SharedSupplyBill.building_id == bld.id)
            .options(selectinload(SharedSupplyBill.shared_supply))
        )
    )
    oil_settings = list(
        db_session.scalars(
            select(MonthlySetting).where(
                MonthlySetting.building_id == bld.id,
                MonthlySetting.included_oil_purchase_id.is_not(None),
            )
        )
    )
    oil_allocs, oil_payments = preload_oil_maps(db_session, oil_settings, [apt1.id])
    payments = list(
        db_session.scalars(
            select(TenantPayment)
            .where(TenantPayment.apartment_id == apt1.id)
            .options(
                selectinload(TenantPayment.bill_allocations),
                selectinload(TenantPayment.reserved_supply),
            )
        )
    )
    preloaded = {
        "apartment": apt1,
        "leases_by_apt": leases_by_apt,
        "charges_map": _compute_building_bill_charges(db_session, bld.id, leases_by_apt=leases_by_apt),
        "building_bills": bills,
        "apt_payments": payments,
        "oil_settings": oil_settings,
        "oil_allocs": oil_allocs,
        "oil_payments": oil_payments,
        "supply_names": {sup_oil.id: sup_oil.name, sup_clean.id: sup_clean.name},
    }
    via_preloaded = get_tenant_ledger_summary(db_session, apt1.id, 2026, 2, preloaded=preloaded)

    assert via_preloaded == standalone
    assert standalone["special_tracking"]["items"][0]["bill_id"] == b_oil.id


def test_ledger_preloaded_oil_setting_balance_matches(db_session):
    """Legacy MonthlySetting.included_oil_purchase_id: preloaded oil maps = αυτόνομο αποτέλεσμα."""
    from app.calculator.settlement import preload_oil_maps
    from app.models.models import MonthlySetting, OilPayment, OilPurchase, OilPurchaseAllocation

    bld, apt1, apt2, _, _, _, _, _ = _seed_basic_building(db_session)
    purchase = OilPurchase(
        building_id=bld.id, purchase_date=date(2026, 1, 20), liters=Decimal("100.00"),
        price_per_liter=Decimal("2.0000"), total_cost=Decimal("200.00"),
    )
    db_session.add(purchase)
    db_session.flush()
    db_session.add_all([
        OilPurchaseAllocation(
            oil_purchase_id=purchase.id, apartment_id=apt1.id, tenant_or_owner_name="Ένοικος 1",
            percentage=Decimal("50.0000"), amount=Decimal("100.00"),
        ),
        OilPurchaseAllocation(
            oil_purchase_id=purchase.id, apartment_id=apt2.id, tenant_or_owner_name="Ένοικος 2",
            percentage=Decimal("50.0000"), amount=Decimal("100.00"),
        ),
        OilPayment(
            apartment_id=apt1.id, oil_purchase_id=purchase.id, payment_type="Πληρωμή",
            payment_date=date(2026, 1, 25), amount=Decimal("30.00"),
        ),
        MonthlySetting(
            building_id=bld.id, billing_year=2026, billing_month=1, included_oil_purchase_id=purchase.id,
        ),
    ])
    db_session.flush()

    standalone = get_tenant_ledger_summary(db_session, apt1.id, 2026, 1)
    assert standalone["monthly_charge"] == Decimal("70.00")

    settings = list(db_session.scalars(select(MonthlySetting)))
    allocs, pays = preload_oil_maps(db_session, settings, [apt1.id])
    assert allocs[(purchase.id, apt1.id)] == Decimal("100.00")
    assert pays[(purchase.id, apt1.id)] == Decimal("30.00")
    assert (purchase.id, apt2.id) not in allocs


def test_unsettled_preloaded_equals_default_and_query_count_is_flat(db_session):
    from app.calculator.common import build_leases_by_apartment

    bld, apt1, apt2, _, _, sup_oil, lease1, _ = _seed_basic_building(db_session)
    lease1.end_date = date(2026, 3, 31)
    lease_new = Lease(
        apartment_id=apt1.id, tenant_name="Νέος", start_date=date(2026, 5, 1),
        end_date=None, monthly_rent=Decimal("420.00"),
    )
    db_session.add(lease_new)
    db_session.flush()

    def add_oil(month):
        return _add_bill(
            db_session, bld.id, 2026, month, "400.00",
            {apt1.id: Decimal("200.00"), apt2.id: Decimal("200.00")},
            shared_supply_id=sup_oil.id, description=f"Πετρέλαιο {month}",
            include_in_monthly_sheet=False, track_settlement=True,
        )

    add_oil(2)
    add_oil(5)
    db_session.add(
        TenantPayment(
            apartment_id=apt1.id, billing_year=2026, billing_month=2,
            utilities_payment_date=date(2026, 2, 20), utilities_amount_paid=Decimal("50.00"),
        )
    )
    db_session.flush()

    ref = date(2026, 6, 1)
    default = get_unsettled_expenses(db_session, include_settled=True, reference_date=ref)
    leases_by_apt = build_leases_by_apartment(db_session, [apt1.id, apt2.id])
    via_pre = get_unsettled_expenses(
        db_session, include_settled=True, reference_date=ref, preloaded={"leases_by_apt": leases_by_apt}
    )
    assert via_pre == default
    assert default["departed_debts_count"] == 1

    few = _count_selects(
        db_session, lambda: get_unsettled_expenses(db_session, include_settled=True, reference_date=ref)
    )
    for m in (6, 7, 8, 9, 10, 11):
        add_oil(m)
    db_session.expire_all()
    many = _count_selects(
        db_session, lambda: get_unsettled_expenses(db_session, include_settled=True, reference_date=ref)
    )
    # Ο αριθμός SELECT δεν πρέπει να αυξάνεται με τον αριθμό των δαπανών (όχι N+1)
    assert many == few
