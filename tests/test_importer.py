from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import database as db_module
from app import main as main_mod
from app.importer import import_file
from app.main import app
from app.models.models import (
    AllocationProfile,
    AllocationProfileApartment,
    Apartment,
    Building,
    Lease,
    MaintenanceTask,
    MeterType,
    OilPayment,
    OilPurchase,
    OilTankBalance,
    PaymentBillAllocation,
    Receipt,
    RecurringExpenseRule,
    RecurringExpenseWindow,
    RecurringOccurrenceLog,
    SharedSupply,
    SharedSupplyApartment,
    SharedSupplyBill,
    SharedSupplyBillAllocation,
    SharedSupplyReading,
    TenantPayment,
    UtilitySupplyType,
)


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch):
    db_path = tmp_path / "importer_test.db"
    test_engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    TestSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    monkeypatch.setattr(main_mod, "init_db", lambda: None)
    monkeypatch.setattr(main_mod, "seed_db", lambda: None)
    monkeypatch.setattr(db_module, "DATABASE_PATH", db_path)
    monkeypatch.setattr(db_module, "engine", test_engine)
    monkeypatch.setattr(db_module, "SessionLocal", TestSessionLocal)
    db_module.init_database()
    with TestSessionLocal() as db:
        b = Building(name="Ευδόξου 26", city="Αθήνα", includes_utilities=True, initial_reserve_fund=Decimal("425.50"))
        db.add(b)
        db.flush()
        a1 = Apartment(building_id=b.id, name="Α1", sort_order=1, owner_name="Ιδιοκτήτης 1", general_shares=Decimal("60"), heating_shares=Decimal("55"))
        a2 = Apartment(building_id=b.id, name="Α2", sort_order=2, owner_name="Ιδιοκτήτης 2", general_shares=Decimal("40"), heating_shares=Decimal("45"))
        db.add_all([a1, a2])
        db.flush()
        prof = AllocationProfile(building_id=b.id, name="Γενικά 30/70", allocation_mode="closed_30_70", closed_owner_pct=Decimal("30.00"))
        db.add(prof)
        db.flush()
        db.add(AllocationProfileApartment(profile_id=prof.id, apartment_id=a1.id, share_value=Decimal("60"), sort_order=1))
        db.add(AllocationProfileApartment(profile_id=prof.id, apartment_id=a2.id, share_value=Decimal("40"), sort_order=2))
        db.add(
            SharedSupply(
                building_id=b.id,
                allocation_profile_id=prof.id,
                name="Πετρέλαιο",
                allocation_mode="closed_30_70",
                include_in_monthly_sheet=True,
                is_oil=True,
                is_active=True,
                sort_order=1,
            )
        )
        db.commit()

    def override_get_db():
        db = TestSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[db_module.get_db] = override_get_db
    with TestClient(app) as tc:
        yield tc
    app.dependency_overrides.clear()
    test_engine.dispose()


def test_unified_export_import_round_trip(isolated_env, tmp_path: Path):
    client = isolated_env
    """Εξαγωγή 14 φύλλων (/api/export/excel) -> Επανεισαγωγή (import_file) = 100% round-trip."""
    with db_module.SessionLocal() as db:
        b = db.query(Building).filter_by(name="Ευδόξου 26").first()
        assert b is not None
        apts = db.query(Apartment).filter_by(building_id=b.id).order_by(Apartment.sort_order).all()
        assert len(apts) >= 2
        apt1, apt2 = apts[0], apts[1]

        # Lease with deposits, opening_balance & oil_refund
        db.add(
            Lease(
                apartment_id=apt1.id,
                tenant_name="Μαρία Παπαδοπούλου",
                salutation_gender="Κυρία",
                start_date=date(2026, 1, 1),
                monthly_rent=Decimal("600.00"),
                opening_balance=Decimal("25.00"),
                deposit_amount=Decimal("1200.00"),
                deposit_deducted_amount=Decimal("100.00"),
                deposit_deduction_notes="Βάψιμο",
                deposit_returned_amount=Decimal("1100.00"),
                deposit_status="settled",
                oil_refund_amount=Decimal("45.50"),
                oil_refund_date=date(2026, 4, 1),
                notes="Δοκιμαστικό μισθωτήριο",
            )
        )

        # Custom closed_owner_pct profile for round-trip verification
        custom_prof = db.query(AllocationProfile).filter_by(building_id=b.id).first()
        assert custom_prof is not None
        custom_prof.closed_owner_pct = Decimal("25.00")

        # Meter-based SharedSupply + Bill + Reading + Allocation snapshot
        hour_meter = db.query(MeterType).filter_by(uses_readings=True).first()
        assert hour_meter
        gas_sup = SharedSupply(
            building_id=b.id,
            supply_type_id=None,
            meter_type_id=hour_meter.id,
            name="Φ.Α. Δοκιμή",
            allocation_mode="meter_readings",
            include_in_monthly_sheet=False,
            is_oil=False,
            is_active=True,
        )
        db.add(gas_sup)
        db.flush()
        db.add(SharedSupplyApartment(shared_supply_id=gas_sup.id, apartment_id=apt1.id, fixed_percentage=Decimal("50"), sort_order=1))
        db.add(SharedSupplyApartment(shared_supply_id=gas_sup.id, apartment_id=apt2.id, fixed_percentage=Decimal("50"), sort_order=2))

        # RecurringExpenseRule + Window
        rec_rule = RecurringExpenseRule(
            building_id=b.id,
            shared_supply_id=gas_sup.id,
            title="Έλεγχος Καυστήρα",
            schedule_type="windowed",
            estimated_amount=Decimal("120.00"),
            allocation_target="profile",
            allocation_profile_id=custom_prof.id,
            track_settlement=True,
            is_active=True,
            notes="Ετήσιος",
        )
        db.add(rec_rule)
        db.flush()
        rec_win = RecurringExpenseWindow(
            rule_id=rec_rule.id,
            label="Φθινόπωρο",
            start_month=10,
            end_month=11,
            estimated_amount=Decimal("120.00"),
            is_prepaid_or_free=False,
            sort_order=1,
        )
        db.add(rec_win)
        db.flush()

        gas_bill = SharedSupplyBill(
            building_id=b.id,
            shared_supply_id=gas_sup.id,
            allocation_target="profile",
            include_in_monthly_sheet=False,
            track_settlement=True,
            recurring_rule_id=rec_rule.id,
            bill_type="Έναντι",
            bill_date=date(2026, 3, 10),
            billing_year=2026,
            billing_month=3,
            description="ΦΑ Μαρτίου",
            amount=Decimal("120.00"),
        )
        db.add(gas_bill)
        db.flush()
        db.add(SharedSupplyReading(bill_id=gas_bill.id, apartment_id=apt1.id, meter_reading=Decimal("100.50")))
        db.add(SharedSupplyReading(bill_id=gas_bill.id, apartment_id=apt2.id, meter_reading=Decimal("200.25")))
        db.add(
            SharedSupplyBillAllocation(
                bill_id=gas_bill.id,
                apartment_id=apt1.id,
                tenant_or_owner_name="Μαρία Παπαδοπούλου",
                percentage=Decimal("40.0000"),
                amount=Decimal("48.00"),
                owner_amount=Decimal("0.00"),
            )
        )

        # Standalone apartments & owner_only bills (shared_supply_id=None)
        apt_bill = SharedSupplyBill(
            building_id=b.id,
            shared_supply_id=None,
            allocation_target="apartments",
            apartment_split_mode="equal",
            include_in_monthly_sheet=True,
            track_settlement=True,
            bill_type="Έκτακτη",
            bill_date=date(2026, 3, 12),
            billing_year=2026,
            billing_month=3,
            description="Επισκευή Κουδουνιού",
            amount=Decimal("60.00"),
        )
        db.add(apt_bill)
        db.flush()
        db.add(
            SharedSupplyBillAllocation(
                bill_id=apt_bill.id,
                apartment_id=apt1.id,
                tenant_or_owner_name="Μαρία Παπαδοπούλου",
                percentage=Decimal("50.0000"),
                amount=Decimal("30.00"),
                owner_amount=Decimal("0.00"),
            )
        )

        owner_bill = SharedSupplyBill(
            building_id=b.id,
            shared_supply_id=None,
            allocation_target="owner_only",
            owner_apartment_id=apt2.id,
            include_in_monthly_sheet=False,
            track_settlement=False,
            bill_type="Ιδιοκτήτη",
            bill_date=date(2026, 3, 14),
            billing_year=2026,
            billing_month=3,
            description="Αλλαγή Μπόιλερ",
            amount=Decimal("220.00"),
        )
        db.add(owner_bill)
        db.flush()

        # RecurringOccurrenceLog + MaintenanceTask
        db.add(
            RecurringOccurrenceLog(
                rule_id=rec_rule.id,
                window_id=rec_win.id,
                occurrence_year=2026,
                occurrence_month=3,
                status="completed",
                linked_bill_id=gas_bill.id,
                action_date=date(2026, 3, 10),
                notes="Ολοκληρώθηκε",
            )
        )
        db.add(
            MaintenanceTask(
                building_id=b.id,
                apartment_id=apt2.id,
                title="Επισκευή στέγης",
                description="Έλεγχος υγρομόνωσης",
                priority="high",
                status="completed",
                due_date=date(2026, 3, 20),
                estimated_cost=Decimal("220.00"),
                linked_bill_id=owner_bill.id,
                completed_at=datetime(2026, 3, 14, 12, 30, 0),
            )
        )

        # Oil bill + OilPayment + OilTankBalance
        oil_sup = db.query(SharedSupply).filter_by(building_id=b.id, is_oil=True).first()
        assert oil_sup is not None
        oil_bill = SharedSupplyBill(
            building_id=b.id,
            shared_supply_id=oil_sup.id,
            allocation_target="profile",
            allocation_profile_id=oil_sup.allocation_profile_id,
            include_in_monthly_sheet=True,
            track_settlement=True,
            bill_type="Πετρελαίου",
            bill_date=date(2026, 2, 15),
            billing_year=2026,
            billing_month=2,
            description="Αγορά Πετρελαίου",
            amount=Decimal("500.00"),
            liters=Decimal("400.00"),
            level_before_cm=Decimal("10.00"),
            level_after_cm=Decimal("50.00"),
            price_per_liter=Decimal("1.2500"),
        )
        db.add(oil_bill)
        oil_p = OilPurchase(
            building_id=b.id,
            purchase_date=date(2026, 2, 15),
            liters=Decimal("400.00"),
            level_before_cm=Decimal("10.00"),
            level_after_cm=Decimal("50.00"),
            price_per_liter=Decimal("1.2500"),
            total_cost=Decimal("500.00"),
        )
        db.add(oil_p)
        db.flush()
        db.add(
            OilPayment(
                apartment_id=apt1.id,
                oil_purchase_id=oil_p.id,
                payment_type="Πληρωμή",
                payment_date=date(2026, 2, 20),
                amount=Decimal("100.00"),
                payer_name="Μαρία Παπαδοπούλου",
            )
        )
        db.add(
            OilTankBalance(
                oil_purchase_id=oil_p.id,
                measurement_date=date(2026, 3, 1),
                remaining_cm=Decimal("20.00"),
                remaining_liters=Decimal("150.00"),
                remaining_value=Decimal("187.50"),
                apartment_id=apt1.id,
                tenant_name="Μαρία Παπαδοπούλου",
                percentage=Decimal("25.0000"),
                charge_amount=Decimal("46.88"),
            )
        )

        # TenantPayment (with reserved_supply_id & settlement_source) + PaymentBillAllocation + Receipt
        tp = TenantPayment(
            apartment_id=apt1.id,
            billing_year=2026,
            billing_month=3,
            rent_payment_date=date(2026, 3, 5),
            rent_amount_paid=Decimal("600.00"),
            utilities_payment_date=date(2026, 3, 15),
            utilities_amount_paid=Decimal("78.00"),
            reserved_supply_id=oil_sup.id,
            settlement_source="payment",
            receipt_printed=True,
            source="manual",
        )
        db.add(tp)
        db.flush()
        db.add(
            PaymentBillAllocation(
                tenant_payment_id=tp.id,
                bill_id=gas_bill.id,
                amount=Decimal("48.00"),
                allocation_type="pin",
                is_locked=True,
                notes="Κλειδωμένο pin",
            )
        )
        db.add(
            PaymentBillAllocation(
                tenant_payment_id=tp.id,
                bill_id=apt_bill.id,
                amount=Decimal("30.00"),
                allocation_type="fifo",
                is_locked=False,
            )
        )
        db.add(
            Receipt(
                apartment_id=apt1.id,
                tenant_payment_id=tp.id,
                billing_year=2026,
                billing_month=3,
                tenant_name="Μαρία Παπαδοπούλου",
                issue_date=date(2026, 3, 5),
                carryover_balance=Decimal("0.00"),
            )
        )
        db.commit()

        orig_counts = {
            "buildings": db.query(Building).count(),
            "apartments": db.query(Apartment).count(),
            "leases": db.query(Lease).count(),
            "profiles": db.query(AllocationProfile).count(),
            "supplies": db.query(SharedSupply).count(),
            "bills": db.query(SharedSupplyBill).count(),
            "allocs": db.query(SharedSupplyBillAllocation).count(),
            "readings": db.query(SharedSupplyReading).count(),
            "oil_payments": db.query(OilPayment).count(),
            "tank_balances": db.query(OilTankBalance).count(),
            "tenant_payments": db.query(TenantPayment).count(),
            "pba": db.query(PaymentBillAllocation).count(),
            "receipts": db.query(Receipt).count(),
            "rules": db.query(RecurringExpenseRule).count(),
            "windows": db.query(RecurringExpenseWindow).count(),
            "occ_logs": db.query(RecurringOccurrenceLog).count(),
            "tasks": db.query(MaintenanceTask).count(),
        }

    # Export to xlsx
    resp = client.get("/api/export/excel")
    assert resp.status_code == 200
    xlsx_path = tmp_path / "roundtrip.xlsx"
    xlsx_path.write_bytes(resp.content)

    # Dry-run first
    dry_counts = import_file(xlsx_path, dry_run=True)
    assert dry_counts["shared_supply_bills"] == orig_counts["bills"]
    assert dry_counts["allocation_profiles"] == orig_counts["profiles"]
    assert dry_counts["payment_bill_allocations"] == orig_counts["pba"]
    assert dry_counts["recurring_expense_rules"] == orig_counts["rules"]
    assert dry_counts["maintenance_tasks"] == orig_counts["tasks"]

    # Real import
    counts = import_file(xlsx_path, dry_run=False)
    assert counts["buildings"] == orig_counts["buildings"]
    assert counts["apartments"] == orig_counts["apartments"]
    assert counts["leases"] == orig_counts["leases"]
    assert counts["allocation_profiles"] == orig_counts["profiles"]
    assert counts["shared_supplies"] == orig_counts["supplies"]
    assert counts["shared_supply_bills"] == orig_counts["bills"]
    assert counts["shared_supply_bill_allocations"] == orig_counts["allocs"]
    assert counts["shared_supply_readings"] == orig_counts["readings"]
    assert counts["oil_payments"] == orig_counts["oil_payments"]
    assert counts["oil_tank_balances"] == orig_counts["tank_balances"]
    assert counts["tenant_payments"] == orig_counts["tenant_payments"]
    assert counts["payment_bill_allocations"] == orig_counts["pba"]
    assert counts["receipts"] == orig_counts["receipts"]
    assert counts["recurring_expense_rules"] == orig_counts["rules"]
    assert counts["recurring_expense_windows"] == orig_counts["windows"]
    assert counts["recurring_occurrence_logs"] == orig_counts["occ_logs"]
    assert counts["maintenance_tasks"] == orig_counts["tasks"]

    with db_module.SessionLocal() as db:
        b = db.query(Building).filter_by(name="Ευδόξου 26").first()
        assert b is not None and b.initial_reserve_fund == Decimal("425.50")

        lease = db.query(Lease).filter_by(tenant_name="Μαρία Παπαδοπούλου").first()
        assert lease is not None
        assert lease.opening_balance == Decimal("25.00")
        assert lease.deposit_amount == Decimal("1200.00")
        assert lease.deposit_deducted_amount == Decimal("100.00")
        assert lease.deposit_deduction_notes == "Βάψιμο"
        assert lease.deposit_returned_amount == Decimal("1100.00")
        assert lease.deposit_status == "settled"
        assert lease.oil_refund_amount == Decimal("45.50")
        assert lease.oil_refund_date == date(2026, 4, 1)

        assert db.query(SharedSupplyBill).count() == orig_counts["bills"]
        owner_b = db.query(SharedSupplyBill).filter_by(description="Αλλαγή Μπόιλερ").first()
        assert owner_b is not None
        assert owner_b.allocation_target == "owner_only"
        assert owner_b.shared_supply_id is None
        assert owner_b.owner_apartment_id is not None

        apt_b = db.query(SharedSupplyBill).filter_by(description="Επισκευή Κουδουνιού").first()
        assert apt_b is not None
        assert apt_b.allocation_target == "apartments"
        assert apt_b.apartment_split_mode == "equal"
        assert apt_b.track_settlement is True

        gas_b = db.query(SharedSupplyBill).filter_by(description="ΦΑ Μαρτίου").first()
        assert gas_b is not None and gas_b.recurring_rule_id is not None

        tp_db = db.query(TenantPayment).first()
        assert tp_db is not None
        assert tp_db.reserved_supply_id is not None
        assert tp_db.settlement_source == "payment"

        pbas = db.query(PaymentBillAllocation).all()
        assert len(pbas) == 2
        assert any(p.allocation_type == "pin" and p.is_locked is True and p.amount == Decimal("48.00") for p in pbas)
        assert any(p.allocation_type == "fifo" and p.is_locked is False and p.amount == Decimal("30.00") for p in pbas)

        log = db.query(RecurringOccurrenceLog).first()
        assert log is not None and log.status == "completed" and log.linked_bill_id == gas_b.id

        task = db.query(MaintenanceTask).first()
        assert task is not None and task.title == "Επισκευή στέγης" and task.linked_bill_id == owner_b.id
        assert task.completed_at == datetime(2026, 3, 14, 12, 30, 0)

        # Verify closed_owner_pct survived round-trip
        profs = db.query(AllocationProfile).all()
        assert any(p.closed_owner_pct == Decimal("25.00") for p in profs)
        # Verify no dummy meter was created and non-meter supplies have meter_type_id=None
        assert db.query(MeterType).filter(MeterType.uses_readings == False).count() == 0  # noqa: E712
        non_meter_sups = db.query(SharedSupply).filter(SharedSupply.allocation_mode != "meter_readings").all()
        assert len(non_meter_sups) >= 1
        assert all(s.meter_type_id is None for s in non_meter_sups)


def test_legacy_excel_import_maps_to_profiles_and_supplies(isolated_env, tmp_path: Path):
    """Παλιό Excel -> Προφίλ 30/70 από Sheet1, στάνταρ παροχές, Πετρέλαιο & Φ.Α. με Ωρομετρητή."""
    wb = Workbook()

    # Ενοικιαστές (κτήρια, διαμερίσματα & ΙΣΤΟΡΙΚΟ μισθωτηρίων)
    ws_ten = wb.active
    ws_ten.title = "Ενοικιαστές"
    ws_ten.cell(2, 2, "Ευδόξου 26")
    ws_ten.cell(2, 3, "Ναι")
    # Apartments at rows 8..9 (0-based 7..8): C=3 Building, D=4 Apt, I=9 Owner
    ws_ten.cell(8, 3, "Ευδόξου 26")
    ws_ten.cell(8, 4, "Α1")
    ws_ten.cell(8, 9, "Ιδιοκτήτης 1")
    ws_ten.cell(9, 3, "Ευδόξου 26")
    ws_ten.cell(9, 4, "Α2")
    ws_ten.cell(9, 9, "Ιδιοκτήτης 2")
    # ΙΣΤΟΡΙΚΟ μισθωτηρίων
    ws_ten.cell(22, 1, "ΙΣΤΟΡΙΚΟ")
    ws_ten.cell(23, 1, "Γένος")
    ws_ten.cell(24, 1, "Κύριος")
    ws_ten.cell(24, 2, "Γιώργος Ενοικιαστής")
    ws_ten.cell(24, 3, "Ευδόξου 26")
    ws_ten.cell(24, 4, "Α1")
    ws_ten.cell(24, 5, date(2026, 1, 1))
    ws_ten.cell(24, 7, 500)

    # Sheet1: rows 5..6 (0-based 4..5), B=2 Apt, M=13 General, T=20 Heating
    ws_s1 = wb.create_sheet("Sheet1")
    ws_s1.cell(5, 2, "Α1")
    ws_s1.cell(5, 13, 60)
    ws_s1.cell(5, 20, 55)
    ws_s1.cell(6, 2, "Α2")
    ws_s1.cell(6, 13, 40)
    ws_s1.cell(6, 20, 45)

    # Λογαριασμοί κοινοχρήστων
    ws_bills = wb.create_sheet("Λογαριασμοί κοινοχρήστων")
    ws_bills.append(["Έτος", "Μήνας", "Κτήριο", "Περιγραφή", "Τύπος", "Ημερομηνία", "Ποσό"])
    ws_bills.append([2026, 3, "Ευδόξου 26", "Λογαριασμός ΔΕΗ", "Γενικό", date(2026, 3, 10), 100.0])

    # Αγορές πετρελαίου
    ws_oil = wb.create_sheet("Αγορές πετρελαίου")
    ws_oil.append(["Αγορές"])
    ws_oil.append(["Ημ/νία", "Λίτρα", "Πριν", "Μετά", "Τιμή", "Σύνολο"])
    ws_oil.cell(3, 1, date(2026, 2, 10))
    ws_oil.cell(3, 2, 500)
    ws_oil.cell(3, 3, 10)
    ws_oil.cell(3, 4, 60)
    ws_oil.cell(3, 5, 1.2)
    ws_oil.cell(3, 6, 600)
    # Allocation columns M..S (13..19)
    ws_oil.cell(3, 13, date(2026, 2, 10))
    ws_oil.cell(3, 14, "Ευδόξου 26")
    ws_oil.cell(3, 15, "Α1")
    ws_oil.cell(3, 16, "Ιδιοκτήτης 1")
    ws_oil.cell(3, 17, 0.55)
    ws_oil.cell(3, 18, 330)

    # Πληρωμές πετρελαίου (1 Προκαταβολή + 1 Πληρωμή σε συγκεκριμένη αγορά)
    ws_oil_pay = wb.create_sheet("Πληρωμές πετρελαίου")
    ws_oil_pay.append(["Πληρωμές"])
    ws_oil_pay.append(["Τύπος", "Κτήριο", "Διαμέρισμα", "Πληρωτής", "Ημ/νία", "Ποσό", "Αγορά"])
    ws_oil_pay.append(["Προκαταβολή", "Ευδόξου 26", "Α1", "Γιώργος Ενοικιαστής", date(2026, 2, 1), 100.0, None])
    ws_oil_pay.append(["Πληρωμή", "Ευδόξου 26", "Α1", "Γιώργος Ενοικιαστής", date(2026, 2, 15), 230.0, date(2026, 2, 10)])

    # Υπόλοιπο πετρελαίου (συμμετοχή δεξαμενής με paid_date)
    ws_tank = wb.create_sheet("Υπόλοιπο πετρελαίου")
    ws_tank.append(["#", "Ημ/νία", "cm", "Λίτρα", "Αξία", "", "", "", "Κτήριο", "Διαμ.", "Ενοικ.", "%", "Ποσό", "Εξόφληση"])
    ws_tank.append([1, date(2026, 3, 1), 20, 150, 180, "", "", "", "Ευδόξου 26", "Α1", "Γιώργος Ενοικιαστής", 0.55, 99.0, date(2026, 3, 2)])

    # Πληρωμές Ενοικιαστών (ελεύθερη πληρωμή κοινοχρήστων -> FIFO)
    ws_tp = wb.create_sheet("Πληρωμές Ενοικιαστών")
    ws_tp.append(["Πληρωμές"])
    ws_tp.append(["Έτος", "Μήνας", "", "Κτήριο", "Διαμ.", "Ημ.Ενοικ", "Ενοίκιο", "Αρχ.Κοιν", "Ημ.Κοιν", "Κοιν.", "Εκτ."])
    ws_tp.append([2026, 3, "", "Ευδόξου 26", "Α1", date(2026, 3, 5), 500.0, 60.0, date(2026, 3, 12), 60.0, "Ναι"])

    # Φυσικό αέριο
    ws_gas = wb.create_sheet("Φυσικό αέριο")
    ws_gas.cell(1, 5, "Α1")
    ws_gas.cell(1, 6, "Α2")
    ws_gas.cell(2, 1, "Έναντι")
    ws_gas.cell(2, 2, date(2026, 3, 15))
    ws_gas.cell(2, 5, 10)
    ws_gas.cell(2, 6, 20)
    ws_gas.cell(2, 11, 90)

    legacy_path = tmp_path / "legacy.xlsx"
    wb.save(legacy_path)

    counts = import_file(legacy_path, dry_run=False)
    # 2 profiles from Sheet1 (30/70) + 1 auto-profile for Φ.Α. μετρητή
    assert counts["allocation_profiles"] == 3
    assert "utility_bills" not in counts
    assert counts["oil_purchases"] == 1
    assert counts["oil_payments"] == 2
    assert counts["oil_tank_balances"] == 1
    assert counts["natural_gas_bills"] == 1
    # 1 from ΔΕΗ + 1 from Oil + 1 from Tank participation + 1 from Gas = 4 SharedSupplyBills
    assert counts["shared_supply_bills"] == 4
    # 2 oil payments + 1 tank payment + 1 regular tenant payment = 4 TenantPayments
    assert counts["tenant_payments"] == 4
    assert counts["payment_bill_allocations"] >= 3

    with db_module.SessionLocal() as db:
        profs = db.query(AllocationProfile).all()
        prof_names = {p.name for p in profs}
        assert "Γενικά Κοινόχρηστα 30/70" in prof_names
        assert "Θέρμανση / Πετρέλαιο 30/70" in prof_names
        assert all(p.closed_owner_pct == Decimal("30.00") for p in profs)

        # No dummy meter type created
        assert db.query(MeterType).filter(MeterType.uses_readings == False).count() == 0  # noqa: E712

        # Non-meter supplies have nullable supply_type_id & meter_type_id and linked AllocationProfile
        non_meter_sups = db.query(SharedSupply).filter(SharedSupply.allocation_mode != "meter_readings").all()
        assert len(non_meter_sups) >= 1
        assert all(s.supply_type_id is None and s.meter_type_id is None for s in non_meter_sups)
        assert all(s.allocation_profile_id is not None for s in non_meter_sups)

        # Oil purchase bill has track_settlement=True
        oil_sb = db.query(SharedSupplyBill).filter(SharedSupplyBill.liters == Decimal("500.00")).first()
        assert oil_sb is not None and oil_sb.track_settlement is True

        # Tank participation bill has allocation_target="apartments" & track_settlement=True
        tank_sb = db.query(SharedSupplyBill).filter(SharedSupplyBill.allocation_target == "apartments").first()
        assert tank_sb is not None and tank_sb.track_settlement is True and tank_sb.amount == Decimal("99.00")

        # Oil advance mapped to TenantPayment with reserved_supply_id
        oil_sup = db.query(SharedSupply).filter_by(is_oil=True).first()
        assert oil_sup is not None
        adv_tp = db.query(TenantPayment).filter(TenantPayment.reserved_supply_id == oil_sup.id).first()
        assert adv_tp is not None and adv_tp.utilities_amount_paid == Decimal("100.00")

        # Pins & Advances/FIFO allocations created by recalculate_apartment_allocations
        pbas = db.query(PaymentBillAllocation).all()
        assert any(p.allocation_type == "pin" and p.bill_id == oil_sb.id and p.amount == Decimal("230.00") for p in pbas)
        assert any(p.allocation_type == "advance" and p.bill_id == oil_sb.id and p.amount == Decimal("100.00") for p in pbas)
        assert any(p.allocation_type == "pin" and p.bill_id == tank_sb.id and p.amount == Decimal("99.00") for p in pbas)

        gas_sup = db.query(SharedSupply).filter(SharedSupply.allocation_mode == "meter_readings").first()
        assert gas_sup is not None
        assert "Φυσικό Αέριο" in gas_sup.name
        assert gas_sup.supply_type_id is None
        assert gas_sup.meter_type_id is not None
        assert gas_sup.allocation_profile_id is not None
        gas_prof = db.get(AllocationProfile, gas_sup.allocation_profile_id)
        assert gas_prof is not None
        assert gas_prof.allocation_mode == "meter_readings"
        assert len(gas_prof.members) == 2
        assert db.query(SharedSupplyReading).count() == 2

        oil_allocs = db.query(SharedSupplyBillAllocation).filter_by(bill_id=oil_sb.id).all()
        assert len(oil_allocs) == 1
        assert oil_allocs[0].amount == Decimal("330.00")


def test_unified_import_old_7_col_profiles_defaults_closed_pct(isolated_env, tmp_path: Path):
    """Παλιό unified export χωρίς στήλη closed_owner_pct -> default 30.00%."""
    wb = Workbook()
    ws_props = wb.active
    ws_props.title = "Κτήρια & Διαμερίσματα"
    ws_props.append(["Κτήριο", "Κοινόχρηστα Κτηρίου", "Διαμέρισμα", "Ιδιοκτήτης", "Επιπλέον Κουδούνι", "Συμμετοχή Κοινοχρήστων", "Χιλιοστά Γενικά", "Χιλιοστά Θέρμανσης", "Σειρά"])
    ws_props.append(["Ευδόξου 26", "Ναι", "Α1", "Ιδιοκτήτης 1", "", "Ναι", 100, 100, 1])

    ws_prof = wb.create_sheet("Προφίλ Κατανομής")
    ws_prof.append(["Κτήριο", "Προφίλ", "Τρόπος Κατανομής", "Σημειώσεις Προφίλ", "Διαμέρισμα", "Ποσοστό", "Σειρά"])
    ws_prof.append(["Ευδόξου 26", "Παλιό Προφίλ", "closed_30_70", "Σημείωση", "Α1", 100, 1])

    ws_sup = wb.create_sheet("Παροχές")
    ws_sup.append(["Κτήριο", "Παροχή", "Τύπος Παροχής", "Τύπος Μετρητή", "Μονάδα Μετρητή", "Χρήση Ενδείξεων", "Τρόπος Κατανομής", "Προφίλ Κατανομής", "Στον Μηνιαίο Πίνακα", "Είναι Πετρέλαιο", "Ενεργή", "Σειρά", "Σημειώσεις", "Διαμερίσματα (Όνομα:Ποσοστό)"])
    ws_sup.append(["Ευδόξου 26", "ΔΕΗ", "", "Χωρίς Μετρητή (Ποσοστό)", "", "Όχι", "closed_30_70", "Παλιό Προφίλ", "Ναι", "Όχι", "Ναι", 1, "", ""])

    old_path = tmp_path / "old_unified.xlsx"
    wb.save(old_path)

    counts = import_file(old_path, dry_run=False)
    assert counts["allocation_profiles"] == 1
    assert counts["shared_supplies"] == 1

    with db_module.SessionLocal() as db:
        prof = db.query(AllocationProfile).filter_by(name="Παλιό Προφίλ").first()
        assert prof is not None
        assert prof.closed_owner_pct == Decimal("30.00")
        assert prof.notes == "Σημείωση"
        assert len(prof.members) == 1
        sup = db.query(SharedSupply).filter_by(name="ΔΕΗ").first()
        assert sup is not None
        assert sup.supply_type_id is None
        assert sup.meter_type_id is None
        assert sup.allocation_profile_id == prof.id
        assert db.query(MeterType).filter(MeterType.uses_readings == False).count() == 0  # noqa: E712
