from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401
from app.database import Base, configure_sqlite, get_db
from app.routers.buildings_apartments import router as buildings_apartments_router
from app.routers.management import router as management_router
from app.routers.oil import router as oil_router
from app.routers.shared_supplies import router as shared_supplies_router
from app.routers.shared_supply_bills import router as shared_supply_bills_router


@pytest.fixture()
def client(tmp_path):
    db_path = tmp_path / "test_unified_supplies.db"
    engine = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    event.listen(engine, "connect", configure_sqlite)
    TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    Base.metadata.create_all(bind=engine)

    test_app = FastAPI()
    test_app.include_router(buildings_apartments_router)
    test_app.include_router(management_router)
    test_app.include_router(shared_supplies_router)
    test_app.include_router(shared_supply_bills_router)
    test_app.include_router(oil_router)

    def override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    test_app.dependency_overrides[get_db] = override_get_db
    with TestClient(test_app) as test_client:
        yield test_client
    test_app.dependency_overrides.clear()
    engine.dispose()


def _setup_building_and_apts(client, includes_utilities=True):
    b_id = client.post(
        "/api/buildings",
        json={"name": "Ευδόξου 26", "city": "Αθήνα", "includes_utilities": includes_utilities},
    ).json()["id"]
    a1 = client.post(
        "/api/apartments",
        json={
            "building_id": b_id,
            "name": "1ος",
            "owner_name": "Ιδιοκτήτης 1",
            "general_shares": "60.00",
            "heating_shares": "60.00",
            "includes_utilities": includes_utilities,
            "sort_order": 1,
        },
    ).json()["id"]
    a2 = client.post(
        "/api/apartments",
        json={
            "building_id": b_id,
            "name": "2ος",
            "owner_name": "Ιδιοκτήτης 2",
            "general_shares": "40.00",
            "heating_shares": "40.00",
            "includes_utilities": includes_utilities,
            "sort_order": 2,
        },
    ).json()["id"]
    return b_id, a1, a2


def _create_types(client, st_name="Ρεύμα Κοινόχρηστο", mt_name="Ποσοστό", uses_readings=False):
    mt_id = client.post(
        "/api/meter-types",
        json={"name": mt_name, "unit_name": "%" if not uses_readings else "kWh", "uses_readings": uses_readings},
    ).json()["id"]
    return None, mt_id


def test_allocation_profile_crud_sync_and_delete_protection(client):
    b_id, a1, a2 = _setup_building_and_apts(client)
    st_id, mt_id = _create_types(client)

    prof = client.post(
        "/api/allocation-profiles",
        json={
            "building_id": b_id,
            "name": "Προφίλ 60/40",
            "allocation_mode": "closed_30_70",
            "members": [
                {"apartment_id": a1, "share_value": "60.0000", "sort_order": 1},
                {"apartment_id": a2, "share_value": "40.0000", "sort_order": 2},
            ],
        },
    )
    assert prof.status_code == 201
    prof_id = prof.json()["id"]

    listed = client.get(f"/api/allocation-profiles?building_id={b_id}").json()
    assert any(p["id"] == prof_id for p in listed)

    sup = client.post(
        "/api/shared-supplies",
        json={
            "building_id": b_id,
            "supply_type_id": st_id,
            "meter_type_id": mt_id,
            "allocation_profile_id": prof_id,
            "name": "ΔΕΗ Κλιμακοστασίου",
            "allocation_mode": "closed_30_70",
            "include_in_monthly_sheet": True,
        },
    )
    assert sup.status_code == 201
    sup_id = sup.json()["id"]
    assert len(sup.json()["members"]) == 2

    # Απαγόρευση διαγραφής προφίλ όσο χρησιμοποιείται από παροχή (409)
    assert client.delete(f"/api/allocation-profiles/{prof_id}").status_code == 409

    # Ενημέρωση ποσοστών προφίλ -> αυτόματος συγχρονισμός στην παροχή
    upd = client.put(
        f"/api/allocation-profiles/{prof_id}",
        json={
            "members": [
                {"apartment_id": a1, "share_value": "70.0000", "sort_order": 1},
                {"apartment_id": a2, "share_value": "30.0000", "sort_order": 2},
            ]
        },
    )
    assert upd.status_code == 200
    supplies = client.get(f"/api/shared-supplies?building_id={b_id}").json()
    target = next(s for s in supplies if s["id"] == sup_id)
    pcts = {m["apartment_id"]: Decimal(str(m["fixed_percentage"])) for m in target["members"]}
    assert pcts[a1] == Decimal("70.0000")
    assert pcts[a2] == Decimal("30.0000")

    # Διαγραφή παροχής -> επιτρέπεται πλέον η διαγραφή του προφίλ
    assert client.delete(f"/api/shared-supplies/{sup_id}").status_code == 204
    assert client.delete(f"/api/allocation-profiles/{prof_id}").status_code == 204


def test_three_allocation_modes_and_immutable_snapshots(client):
    b_id, a1, a2 = _setup_building_and_apts(client)
    # Μόνο το a1 έχει ενεργό μισθωτήριο (Α), το a2 είναι κλειστό (Κ)
    client.post(
        "/api/leases",
        json={
            "apartment_id": a1,
            "tenant_name": "Ένοικος 1ου",
            "salutation_gender": "κύριος",
            "start_date": "2026-01-01",
            "monthly_rent": "400.00",
        },
    )

    st_fixed, mt_fixed = _create_types(client, st_name="Ασανσέρ", mt_name="Ποσοστό Σταθερό", uses_readings=False)
    st_meter, mt_meter = _create_types(client, st_name="Αέριο", mt_name="Ωρομετρητής", uses_readings=True)

    # 1. Mode: fixed_pct (60/40)
    sup_fixed = client.post(
        "/api/shared-supplies",
        json={
            "building_id": b_id,
            "supply_type_id": st_fixed,
            "meter_type_id": mt_fixed,
            "name": "Συντήρηση Ασανσέρ",
            "allocation_mode": "fixed_pct",
            "members": [
                {"apartment_id": a1, "fixed_percentage": "60.0000", "sort_order": 1},
                {"apartment_id": a2, "fixed_percentage": "40.0000", "sort_order": 2},
            ],
        },
    ).json()["id"]

    b_fixed = client.post(
        f"/api/shared-supplies/{sup_fixed}/bills",
        json={"bill_type": "Κοινόχρηστα", "bill_date": "2026-03-10", "billing_year": 2026, "billing_month": 3, "amount": "100.00"},
    )
    assert b_fixed.status_code == 201
    fixed_list = client.get(f"/api/shared-supply-bills?shared_supply_id={sup_fixed}&year=2026&month=3").json()
    alloc_fixed = {a["apartment_id"]: float(a["amount"]) + float(a["owner_amount"]) for a in fixed_list[0]["allocations"]}
    assert alloc_fixed == {a1: 60.0, a2: 40.0}

    # Αλλαγή ποσοστών στην παροχή ΔΕΝ πρέπει να αλλοιώσει το αποθηκευμένο snapshot του παλιού λογαριασμού
    client.put(
        f"/api/shared-supplies/{sup_fixed}",
        json={
            "members": [
                {"apartment_id": a1, "fixed_percentage": "90.0000", "sort_order": 1},
                {"apartment_id": a2, "fixed_percentage": "10.0000", "sort_order": 2},
            ]
        },
    )
    reloaded = client.get(f"/api/shared-supply-bills?shared_supply_id={sup_fixed}&year=2026&month=3").json()
    assert len(reloaded) == 1
    assert {a["apartment_id"]: float(a["amount"]) + float(a["owner_amount"]) for a in reloaded[0]["allocations"]} == {a1: 60.0, a2: 40.0}

    # 2. Mode: closed_30_70 (a1 Ανοιχτό 60%, a2 Κλειστό 40% -> a1=88€, a2=12€)
    sup_3070 = client.post(
        "/api/shared-supplies",
        json={
            "building_id": b_id,
            "supply_type_id": st_fixed,
            "meter_type_id": mt_fixed,
            "name": "Κοινόχρηστο Ρεύμα 30/70",
            "allocation_mode": "closed_30_70",
            "members": [
                {"apartment_id": a1, "fixed_percentage": "60.0000", "sort_order": 1},
                {"apartment_id": a2, "fixed_percentage": "40.0000", "sort_order": 2},
            ],
        },
    ).json()["id"]

    b_3070 = client.post(
        f"/api/shared-supplies/{sup_3070}/bills",
        json={"bill_type": "Κοινόχρηστα", "bill_date": "2026-03-12", "billing_year": 2026, "billing_month": 3, "amount": "100.00"},
    )
    assert b_3070.status_code == 201
    list_3070 = client.get(f"/api/shared-supply-bills?shared_supply_id={sup_3070}&year=2026&month=3").json()
    alloc_3070 = {a["apartment_id"]: float(a["amount"]) + float(a["owner_amount"]) for a in list_3070[0]["allocations"]}
    assert alloc_3070 == {a1: 88.0, a2: 12.0}

    # 3. Mode: meter_readings (75 vs 25 -> 150€ vs 50€)
    sup_meter = client.post(
        "/api/shared-supplies",
        json={
            "building_id": b_id,
            "supply_type_id": st_meter,
            "meter_type_id": mt_meter,
            "name": "Φυσικό Αέριο",
            "allocation_mode": "meter_readings",
            "members": [{"apartment_id": a1}, {"apartment_id": a2}],
        },
    ).json()["id"]

    client.post(
        f"/api/shared-supplies/{sup_meter}/bills",
        json={
            "bill_type": "Εκκαθαριστικός",
            "bill_date": "2026-02-01",
            "amount": "0.00",
            "readings": [{"apartment_id": a1, "meter_reading": "0"}, {"apartment_id": a2, "meter_reading": "0"}],
        },
    )
    b_meter = client.post(
        f"/api/shared-supplies/{sup_meter}/bills",
        json={
            "bill_type": "Εκκαθαριστικός",
            "bill_date": "2026-03-15",
            "billing_year": 2026,
            "billing_month": 3,
            "amount": "200.00",
            "readings": [{"apartment_id": a1, "meter_reading": "75"}, {"apartment_id": a2, "meter_reading": "25"}],
        },
    )
    assert b_meter.status_code == 201
    list_meter = client.get(f"/api/shared-supply-bills?shared_supply_id={sup_meter}&year=2026&month=3").json()
    alloc_meter = {a["apartment_id"]: float(a["amount"]) + float(a["owner_amount"]) for a in list_meter[0]["allocations"]}
    assert alloc_meter == {a1: 150.0, a2: 50.0}


def test_oil_purchase_sync_with_unified_oil_supply(client):
    b_id, a1, a2 = _setup_building_and_apts(client)
    # a1 ανοιχτό (60%), a2 κλειστό (40%) -> 30/70 => 88€ / 12€
    client.post(
        "/api/leases",
        json={
            "apartment_id": a1,
            "tenant_name": "Ένοικος 1ου",
            "salutation_gender": "κύριος",
            "start_date": "2026-01-01",
            "monthly_rent": "400.00",
        },
    )

    # Δημιουργία ενιαίας παροχής Πετρελαίου (is_oil=True) για το κτήριο
    st_oil, mt_oil = _create_types(client, st_name="Πετρέλαιο", mt_name="Χιλιοστά Θέρμανσης", uses_readings=False)
    oil_sup = client.post(
        "/api/shared-supplies",
        json={
            "building_id": b_id,
            "supply_type_id": st_oil,
            "meter_type_id": mt_oil,
            "name": "Πετρέλαιο Θέρμανσης",
            "allocation_mode": "closed_30_70",
            "is_oil": True,
            "include_in_monthly_sheet": True,
            "members": [
                {"apartment_id": a1, "fixed_percentage": "60.0000", "sort_order": 1},
                {"apartment_id": a2, "fixed_percentage": "40.0000", "sort_order": 2},
            ],
        },
    )
    assert oil_sup.status_code == 201

    pur = client.post(
        "/api/oil/purchases",
        json={
            "building_id": b_id,
            "purchase_date": "2026-03-05",
            "liters": 100,
            "total_cost": "100.00",
            "level_before_cm": 10,
            "level_after_cm": 20,
        },
    )
    assert pur.status_code == 201
    pur_id = pur.json()["id"]

    # Επιβεβαίωση ύπαρξης ενιαίας παροχής Πετρελαίου (is_oil=True) & συγχρονισμένου λογαριασμού
    supplies = client.get(f"/api/shared-supplies?building_id={b_id}").json()
    oil_supplies = [s for s in supplies if s["is_oil"]]
    assert len(oil_supplies) == 1

    oil_bills = client.get(f"/api/shared-supply-bills?shared_supply_id={oil_supplies[0]['id']}").json()
    assert len(oil_bills) == 1
    assert float(oil_bills[0]["amount"]) == 100.0
    assert float(oil_bills[0]["liters"]) == 100.0
    assert {a["apartment_id"]: float(a["amount"]) + float(a["owner_amount"]) for a in oil_bills[0]["allocations"]} == {a1: 88.0, a2: 12.0}

    # PUT /api/oil/purchases ενημερώνει το συγχρονισμένο bill
    upd = client.put(f"/api/oil/purchases/{pur_id}", json={"total_cost": "200.00"})
    assert upd.status_code == 200
    oil_bills_upd = client.get(f"/api/shared-supply-bills?shared_supply_id={oil_supplies[0]['id']}").json()
    assert float(oil_bills_upd[0]["amount"]) == 200.0

    # DELETE /api/oil/purchases διαγράφει το συγχρονισμένο bill
    assert client.delete(f"/api/oil/purchases/{pur_id}").status_code == 204
    assert client.get(f"/api/shared-supply-bills?shared_supply_id={oil_supplies[0]['id']}").json() == []


def test_step2_dynamic_closed_owner_pct_and_breakdown_apartment_names(tmp_path):
    """Επαλήθευση Βήματος 2: δυναμικό closed_owner_pct (20%/80%, 0%/100%), προτεραιότητα Προφίλ & apartment_name/status στο breakdown."""
    from datetime import date
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.calculator import calculate_shared_supply_distribution
    from app.database import Base
    from app.models.models import (
        AllocationProfile,
        AllocationProfileApartment,
        Apartment,
        Building,
        Lease,
        MeterType,
        SharedSupply,
        SharedSupplyBill,
        SharedSupplyBillAllocation,
        SharedSupplyReading,
    )

    db_path = tmp_path / "step2_calc.db"
    eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
    Base.metadata.create_all(bind=eng)

    with Session(eng) as s:
        b = Building(name="Ευδόξου 26", city="Αθήνα", includes_utilities=True)
        s.add(b)
        s.flush()
        a1 = Apartment(building_id=b.id, name="1ος", owner_name="Ιδ1", general_shares=Decimal("60"), heating_shares=Decimal("60"), sort_order=1)
        a2 = Apartment(building_id=b.id, name="2ος", owner_name="Ιδ2", general_shares=Decimal("40"), heating_shares=Decimal("40"), sort_order=2)
        s.add_all([a1, a2])
        s.flush()

        # Μόνο το 1ος είναι ανοιχτό (Α), το 2ος είναι κλειστό (Κ)
        s.add(Lease(apartment_id=a1.id, tenant_name="Ένοικος 1ου", salutation_gender="κύριος", start_date=date(2026, 1, 1), monthly_rent=Decimal("400.00")))

        # 1. Προφίλ 20%/80% (closed_owner_pct=20.00): 1ος (60%, Α) -> 60 + 0.80*40 = 92€, 2ος (40%, Κ) -> 0.20*40 = 8€
        prof_20 = AllocationProfile(
            building_id=b.id,
            name="Προφίλ 20/80",
            allocation_mode="closed_30_70",
            closed_owner_pct=Decimal("20.00"),
        )
        s.add(prof_20)
        s.flush()
        s.add_all([
            AllocationProfileApartment(profile_id=prof_20.id, apartment_id=a1.id, share_value=Decimal("60.0000"), sort_order=1),
            AllocationProfileApartment(profile_id=prof_20.id, apartment_id=a2.id, share_value=Decimal("40.0000"), sort_order=2),
        ])

        # Παροχή χωρίς δικά της members και με διαφορετικό raw allocation_mode -> πρέπει να διαβάσει από το Προφίλ
        sup_20 = SharedSupply(
            building_id=b.id,
            allocation_profile_id=prof_20.id,
            name="Κοινόχρηστα 20/80",
            allocation_mode="fixed_pct",
        )
        s.add(sup_20)
        s.flush()
        bill_20 = SharedSupplyBill(
            building_id=b.id,
            shared_supply_id=sup_20.id,
            bill_type="Κοινόχρηστα",
            bill_date=date(2026, 3, 10),
            billing_year=2026,
            billing_month=3,
            amount=Decimal("100.00"),
        )
        s.add(bill_20)
        s.flush()

        res_20 = calculate_shared_supply_distribution(sup_20, [bill_20], db=s)
        bd_20 = {item["apartment_id"]: item for item in res_20[0]["breakdown"]}
        assert bd_20[a1.id]["apartment_name"] == "1ος"
        assert bd_20[a1.id]["status"] == "Α"
        assert bd_20[a1.id]["tenant_charge"] == Decimal("92.00")
        assert bd_20[a1.id]["owner_charge"] == Decimal("0.00")
        assert bd_20[a2.id]["apartment_name"] == "2ος"
        assert bd_20[a2.id]["status"] == "Κ"
        assert bd_20[a2.id]["tenant_charge"] == Decimal("0.00")
        assert bd_20[a2.id]["owner_charge"] == Decimal("8.00")

        # 2. Προφίλ 0%/100% (closed_owner_pct=0.00): 1ος (Α) -> 100€, 2ος (Κ) -> 0€
        prof_0 = AllocationProfile(
            building_id=b.id,
            name="Προφίλ 0/100",
            allocation_mode="closed_30_70",
            closed_owner_pct=Decimal("0.00"),
        )
        s.add(prof_0)
        s.flush()
        s.add_all([
            AllocationProfileApartment(profile_id=prof_0.id, apartment_id=a1.id, share_value=Decimal("60.0000"), sort_order=1),
            AllocationProfileApartment(profile_id=prof_0.id, apartment_id=a2.id, share_value=Decimal("40.0000"), sort_order=2),
        ])
        sup_0 = SharedSupply(
            building_id=b.id,
            allocation_profile_id=prof_0.id,
            name="Κοινόχρηστα 0/100",
            allocation_mode="closed_30_70",
        )
        s.add(sup_0)
        s.flush()
        bill_0 = SharedSupplyBill(
            building_id=b.id,
            shared_supply_id=sup_0.id,
            bill_type="Κοινόχρηστα",
            bill_date=date(2026, 3, 12),
            billing_year=2026,
            billing_month=3,
            amount=Decimal("100.00"),
        )
        s.add(bill_0)
        s.flush()

        res_0 = calculate_shared_supply_distribution(sup_0, [bill_0], db=s)
        bd_0 = {item["apartment_id"]: item for item in res_0[0]["breakdown"]}
        assert bd_0[a1.id]["apartment_name"] == "1ος"
        assert bd_0[a1.id]["tenant_charge"] == Decimal("100.00")
        assert bd_0[a1.id]["owner_charge"] == Decimal("0.00")
        assert bd_0[a2.id]["apartment_name"] == "2ος"
        assert bd_0[a2.id]["tenant_charge"] == Decimal("0.00")
        assert bd_0[a2.id]["owner_charge"] == Decimal("0.00")

        # 3. Έλεγχος apartment_name & status σε snapshot (allocations) και σε meter_readings
        s.add_all([
            SharedSupplyBillAllocation(
                bill_id=bill_20.id, apartment_id=a1.id, tenant_or_owner_name="Ένοικος 1ου",
                percentage=Decimal("92.0000"), amount=Decimal("92.00"), owner_amount=Decimal("0.00"),
            ),
            SharedSupplyBillAllocation(
                bill_id=bill_20.id, apartment_id=a2.id, tenant_or_owner_name="Ιδ2",
                percentage=Decimal("8.0000"), amount=Decimal("0.00"), owner_amount=Decimal("8.00"),
            ),
        ])
        s.flush()
        s.refresh(bill_20)
        res_snap = calculate_shared_supply_distribution(sup_20, [bill_20], db=s)
        bd_snap = {item["apartment_id"]: item for item in res_snap[0]["breakdown"]}
        assert bd_snap[a1.id]["apartment_name"] == "1ος"
        assert bd_snap[a1.id]["status"] == "Α"
        assert bd_snap[a2.id]["apartment_name"] == "2ος"
        assert bd_snap[a2.id]["status"] == "Κ"

        mt = MeterType(name="Ωρομετρητής", unit_name="ώρες", uses_readings=True)
        s.add(mt)
        s.flush()
        prof_m = AllocationProfile(building_id=b.id, name="Μετρητής ΦΑ", allocation_mode="meter_readings")
        s.add(prof_m)
        s.flush()
        s.add_all([
            AllocationProfileApartment(profile_id=prof_m.id, apartment_id=a1.id, share_value=Decimal("0"), sort_order=1),
            AllocationProfileApartment(profile_id=prof_m.id, apartment_id=a2.id, share_value=Decimal("0"), sort_order=2),
        ])
        sup_m = SharedSupply(building_id=b.id, meter_type_id=mt.id, allocation_profile_id=prof_m.id, name="Αέριο", allocation_mode="meter_readings")
        s.add(sup_m)
        s.flush()
        b_m0 = SharedSupplyBill(building_id=b.id, shared_supply_id=sup_m.id, bill_type="Εκκαθαριστικός", bill_date=date(2026, 2, 1), amount=Decimal("0.00"))
        b_m1 = SharedSupplyBill(building_id=b.id, shared_supply_id=sup_m.id, bill_type="Εκκαθαριστικός", bill_date=date(2026, 3, 1), billing_year=2026, billing_month=3, amount=Decimal("100.00"))
        s.add_all([b_m0, b_m1])
        s.flush()
        s.add_all([
            SharedSupplyReading(bill_id=b_m0.id, apartment_id=a1.id, meter_reading=Decimal("0")),
            SharedSupplyReading(bill_id=b_m0.id, apartment_id=a2.id, meter_reading=Decimal("0")),
            SharedSupplyReading(bill_id=b_m1.id, apartment_id=a1.id, meter_reading=Decimal("75")),
            SharedSupplyReading(bill_id=b_m1.id, apartment_id=a2.id, meter_reading=Decimal("25")),
        ])
        s.flush()
        s.refresh(b_m0)
        s.refresh(b_m1)
        res_m = calculate_shared_supply_distribution(sup_m, [b_m0, b_m1], db=s)
        bd_m = {item["apartment_id"]: item for item in res_m[1]["breakdown"]}
        assert bd_m[a1.id]["apartment_name"] == "1ος"
        assert bd_m[a1.id]["status"] == "Α"
        assert bd_m[a1.id]["tenant_charge"] == Decimal("75.00")
        assert bd_m[a2.id]["apartment_name"] == "2ος"
        assert bd_m[a2.id]["status"] == "Κ"
        assert bd_m[a2.id]["owner_charge"] == Decimal("25.00")

    eng.dispose()


def test_step3_closed_owner_pct_nullable_supply_fks_and_bill_filters(client):
    """Επαλήθευση Βήματος 3: closed_owner_pct CRUD/validation, nullable FKs/profile sync, supply_ids & φίλτρο Από–Έως."""
    b_id, a1, a2 = _setup_building_and_apts(client)
    # Μόνο το a1 είναι ανοιχτό (Α), το a2 είναι κλειστό (Κ)
    client.post(
        "/api/leases",
        json={
            "apartment_id": a1,
            "tenant_name": "Ένοικος 1ου",
            "salutation_gender": "κύριος",
            "start_date": "2026-01-01",
            "monthly_rent": "400.00",
        },
    )

    # 1. Validation ορίων closed_owner_pct (0–100)
    bad_low = client.post(
        "/api/allocation-profiles",
        json={"building_id": b_id, "name": "Invalid Low", "allocation_mode": "closed_30_70", "closed_owner_pct": "-5"},
    )
    assert bad_low.status_code == 422
    bad_high = client.post(
        "/api/allocation-profiles",
        json={"building_id": b_id, "name": "Invalid High", "allocation_mode": "closed_30_70", "closed_owner_pct": "105"},
    )
    assert bad_high.status_code == 422

    # 2. Δημιουργία & ενημέρωση προφίλ με closed_owner_pct = 20.00
    prof_res = client.post(
        "/api/allocation-profiles",
        json={
            "building_id": b_id,
            "name": "Κοινόχρηστα 20/80",
            "allocation_mode": "closed_30_70",
            "closed_owner_pct": "20.00",
            "members": [
                {"apartment_id": a1, "share_value": "60.0000", "sort_order": 1},
                {"apartment_id": a2, "share_value": "40.0000", "sort_order": 2},
            ],
        },
    )
    assert prof_res.status_code == 201
    prof_id = prof_res.json()["id"]
    assert Decimal(str(prof_res.json()["closed_owner_pct"])) == Decimal("20.00")

    # Προφίλ μετρητή
    mt_id = client.post(
        "/api/meter-types",
        json={"name": "Ωρομετρητής Τest", "unit_name": "ώρες", "uses_readings": True},
    ).json()["id"]
    prof_meter_id = client.post(
        "/api/allocation-profiles",
        json={
            "building_id": b_id,
            "name": "Μετρητής ΦΑ",
            "allocation_mode": "meter_readings",
            "members": [
                {"apartment_id": a1, "share_value": "0", "sort_order": 1},
                {"apartment_id": a2, "share_value": "0", "sort_order": 2},
            ],
        },
    ).json()["id"]

    # 3. Δημιουργία παροχής χωρίς supply_type_id/meter_type_id/members -> κληρονομεί από προφίλ & μηδενίζει meter_type_id
    sup1_res = client.post(
        "/api/shared-supplies",
        json={
            "building_id": b_id,
            "allocation_profile_id": prof_id,
            "meter_type_id": mt_id,  # πρέπει να μηδενιστεί γιατί το προφίλ δεν είναι meter_readings
            "name": "ΔΕΗ Κλιμακοστασίου",
        },
    )
    assert sup1_res.status_code == 201
    sup1 = sup1_res.json()
    assert sup1["supply_type_id"] is None
    assert sup1["meter_type_id"] is None
    assert sup1["uses_readings"] is False
    assert sup1["allocation_mode"] == "closed_30_70"
    assert Decimal(str(sup1["closed_owner_pct"])) == Decimal("20.00")
    assert len(sup1["members"]) == 2

    # Παροχή 2 (μετρητής -> διατηρεί meter_type_id)
    sup2_res = client.post(
        "/api/shared-supplies",
        json={
            "building_id": b_id,
            "allocation_profile_id": prof_meter_id,
            "meter_type_id": mt_id,
            "name": "Φυσικό Αέριο",
        },
    )
    assert sup2_res.status_code == 201
    sup2 = sup2_res.json()
    assert sup2["meter_type_id"] == mt_id
    assert sup2["uses_readings"] is True
    assert sup2["allocation_mode"] == "meter_readings"

    # Παροχή 3 (ΕΥΔΑΠ με το ίδιο προφίλ)
    sup3 = client.post(
        "/api/shared-supplies",
        json={"building_id": b_id, "allocation_profile_id": prof_id, "name": "ΕΥΔΑΠ"},
    ).json()

    # PUT παροχής μετρητή -> αλλαγή σε μη-μετρητή προφίλ -> μηδενισμός meter_type_id & συγχρονισμός mode
    upd_sup2 = client.put(
        f"/api/shared-supplies/{sup2['id']}",
        json={"allocation_profile_id": prof_id},
    )
    assert upd_sup2.status_code == 200
    assert upd_sup2.json()["allocation_mode"] == "closed_30_70"
    assert upd_sup2.json()["meter_type_id"] is None
    assert upd_sup2.json()["uses_readings"] is False

    # Επαναφορά sup2 σε meter_readings για καθαρότητα
    client.put(
        f"/api/shared-supplies/{sup2['id']}",
        json={"allocation_profile_id": prof_meter_id, "meter_type_id": mt_id},
    )

    # 4. Λογαριασμοί σε διαφορετικές περιόδους & παροχές
    # sup1: 2025-12, 2026-02
    client.post(
        f"/api/shared-supplies/{sup1['id']}/bills",
        json={"bill_type": "Τακτικός", "bill_date": "2025-12-10", "billing_year": 2025, "billing_month": 12, "amount": "100.00"},
    )
    client.post(
        f"/api/shared-supplies/{sup1['id']}/bills",
        json={"bill_type": "Τακτικός", "bill_date": "2026-02-10", "billing_year": 2026, "billing_month": 2, "amount": "100.00"},
    )
    # sup2: 2026-01
    client.post(
        f"/api/shared-supplies/{sup2['id']}/bills",
        json={"bill_type": "Έναντι", "bill_date": "2026-01-15", "billing_year": 2026, "billing_month": 1, "amount": "80.00"},
    )
    # sup3: 2026-04
    client.post(
        f"/api/shared-supplies/{sup3['id']}/bills",
        json={"bill_type": "Τακτικός", "bill_date": "2026-04-05", "billing_year": 2026, "billing_month": 4, "amount": "50.00"},
    )

    # Multi-select supply_ids (sup1 + sup3)
    res_multi = client.get(f"/api/shared-supply-bills?building_id={b_id}&supply_ids={sup1['id']},{sup3['id']}")
    assert res_multi.status_code == 200
    multi_bills = res_multi.json()
    assert len(multi_bills) == 3
    assert {b["shared_supply_id"] for b in multi_bills} == {sup1["id"], sup3["id"]}

    # Επιβεβαίωση δυναμικού closed_owner_pct (20/80) στον λογαριασμό της sup1: 1ος=92€, 2ος=8€
    sup1_feb = next(b for b in multi_bills if b["shared_supply_id"] == sup1["id"] and b["billing_month"] == 2)
    allocs = {a["apartment_id"]: (float(a["amount"]), float(a["owner_amount"])) for a in sup1_feb["allocations"]}
    assert allocs[a1] == (92.0, 0.0)
    assert allocs[a2] == (0.0, 8.0)

    # Μη έγκυρο supply_ids -> 400
    assert client.get(f"/api/shared-supply-bills?supply_ids=abc").status_code == 400

    # Φίλτρο περιόδου Από–Έως: 2026-01 έως 2026-02 -> επιστρέφει μόνο sup2 (2026-01) & sup1 (2026-02)
    res_range = client.get(
        f"/api/shared-supply-bills?building_id={b_id}&from_year=2026&from_month=1&to_year=2026&to_month=2"
    )
    assert res_range.status_code == 200
    range_bills = res_range.json()
    assert len(range_bills) == 2
    assert {(b["billing_year"], b["billing_month"]) for b in range_bills} == {(2026, 1), (2026, 2)}

    # Συνδυασμός supply_ids + Από–Έως (2025-12 έως 2026-02, μόνο sup1)
    res_combo = client.get(
        f"/api/shared-supply-bills?building_id={b_id}&supply_ids={sup1['id']}&from_year=2025&from_month=12&to_year=2026&to_month=2"
    )
    assert res_combo.status_code == 200
    assert len(res_combo.json()) == 2

    # Συμβατότητα με supply_id + year/month
    res_compat = client.get(f"/api/shared-supply-bills?supply_id={sup3['id']}&year=2026&month=4")
    assert res_compat.status_code == 200
    assert len(res_compat.json()) == 1
    assert res_compat.json()[0]["shared_supply_id"] == sup3["id"]



def test_unified_expenses_three_modes_standalone_and_filters(client):
    """Επαλήθευση Βήματος 3: POST /api/shared-supply-bills στα 3 modes (profile, apartments, owner_only), PUT, validations & φίλτρα."""
    b_id, a1, a2 = _setup_building_and_apts(client)
    a3 = client.post(
        "/api/apartments",
        json={
            "building_id": b_id,
            "name": "3ος",
            "owner_name": "Ιδιοκτήτης 3",
            "general_shares": "20.00",
            "heating_shares": "30.00",
            "includes_utilities": True,
            "sort_order": 3,
        },
    ).json()["id"]
    # a1 (60/60) & a3 (20/30) ανοιχτά (Α), a2 (40/40) κλειστό (Κ)
    for apt_id, t_name in [(a1, "Ένοικος 1ου"), (a3, "Ένοικος 3ου")]:
        client.post(
            "/api/leases",
            json={
                "apartment_id": apt_id,
                "tenant_name": t_name,
                "salutation_gender": "κύριος",
                "start_date": "2026-01-01",
                "monthly_rent": "450.00",
            },
        )

    prof_id = client.post(
        "/api/allocation-profiles",
        json={
            "building_id": b_id,
            "name": "Προφίλ 20/80 Έκτακτων",
            "allocation_mode": "closed_30_70",
            "closed_owner_pct": "20.00",
            "members": [
                {"apartment_id": a1, "share_value": "60.0000", "sort_order": 1},
                {"apartment_id": a2, "share_value": "40.0000", "sort_order": 2},
            ],
        },
    ).json()["id"]

    # Validation checks (400)
    assert client.post(
        "/api/shared-supply-bills",
        json={"bill_date": "2026-05-01", "amount": "50.00"},
    ).status_code == 400  # λείπει building_id
    assert client.post(
        "/api/shared-supply-bills",
        json={"building_id": b_id, "allocation_target": "profile", "bill_date": "2026-05-01", "amount": "50.00"},
    ).status_code == 400  # λείπει allocation_profile_id / shared_supply_id
    assert client.post(
        "/api/shared-supply-bills",
        json={"building_id": b_id, "allocation_target": "apartments", "bill_date": "2026-05-01", "amount": "50.00"},
    ).status_code == 400  # λείπουν target_apartment_ids

    # 1. Mode 'profile' (standalone χωρίς παροχή, closed_30_70 20/80: a1=92€, a2=8€ owner)
    r_prof = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": b_id,
            "allocation_target": "profile",
            "allocation_profile_id": prof_id,
            "track_settlement": True,
            "bill_type": "Έκτακτη",
            "bill_date": "2026-05-05",
            "description": "Επισκευή ανελκυστήρα",
            "amount": "100.00",
        },
    )
    assert r_prof.status_code == 201
    b_prof_id = r_prof.json()["id"]

    # 2a. Mode 'apartments' (equal split σε a1 & a3 -> 50€ / 50€)
    r_apt_eq = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": b_id,
            "allocation_target": "apartments",
            "apartment_split_mode": "equal",
            "target_apartment_ids": [a1, a3],
            "track_settlement": True,
            "bill_type": "Έκτακτη",
            "bill_date": "2026-05-06",
            "description": "Αποφράξεις 1ου-3ου",
            "amount": "100.00",
        },
    )
    assert r_apt_eq.status_code == 201
    b_eq_id = r_apt_eq.json()["id"]

    # 2b. Mode 'apartments' (general_shares σε a1=60, a2=40(Κ) -> a1=60€ tenant, a2=40€ owner)
    r_apt_gen = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": b_id,
            "allocation_target": "apartments",
            "apartment_split_mode": "general_shares",
            "target_apartment_ids": [a1, a2],
            "bill_type": "Έκτακτη",
            "bill_date": "2026-05-07",
            "description": "Βάψιμο μπαλκονιών 1ου-2ου",
            "amount": "100.00",
        },
    )
    assert r_apt_gen.status_code == 201
    b_gen_id = r_apt_gen.json()["id"]

    # 2c. Mode 'apartments' (heating_shares σε a1=60, a3=30 -> 2/3 & 1/3 -> 60€ & 30€)
    r_apt_heat = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": b_id,
            "allocation_target": "apartments",
            "apartment_split_mode": "heating_shares",
            "target_apartment_ids": [a1, a3],
            "bill_type": "Έκτακτη",
            "bill_date": "2026-05-08",
            "description": "Εξαέρωση σωμάτων",
            "amount": "90.00",
        },
    )
    assert r_apt_heat.status_code == 201
    b_heat_id = r_apt_heat.json()["id"]

    # 2d. Mode 'apartments' (custom explicit allocations)
    r_apt_cust = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": b_id,
            "allocation_target": "apartments",
            "apartment_split_mode": "custom",
            "bill_type": "Έκτακτη",
            "bill_date": "2026-05-09",
            "description": "Υπόλοιπο Δεξαμενής Νέου Ενοίκου",
            "amount": "75.00",
            "track_settlement": True,
            "allocations": [
                {"apartment_id": a3, "percentage": "100.0000", "amount": "75.00", "owner_amount": "0.00"},
            ],
        },
    )
    assert r_apt_cust.status_code == 201
    b_cust_id = r_apt_cust.json()["id"]

    # 3a. Mode 'owner_only' (building-wide, owner_apartment_id=None, include_in_monthly_sheet forced False)
    r_own_b = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": b_id,
            "allocation_target": "owner_only",
            "include_in_monthly_sheet": True,  # πρέπει να αγνοηθεί -> False
            "bill_type": "Ιδιοκτήτη",
            "bill_date": "2026-05-10",
            "description": "Μόνωση ταράτσας",
            "amount": "500.00",
        },
    )
    assert r_own_b.status_code == 201
    b_own_b_id = r_own_b.json()["id"]

    # 3b. Mode 'owner_only' (συνδεδεμένο με owner_apartment_id=a1)
    r_own_a = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": b_id,
            "allocation_target": "owner_only",
            "owner_apartment_id": a1,
            "bill_type": "Ιδιοκτήτη",
            "bill_date": "2026-05-11",
            "description": "Αντικατάσταση θερμοσίφωνα 1ου",
            "amount": "220.00",
        },
    )
    assert r_own_a.status_code == 201
    b_own_a_id = r_own_a.json()["id"]

    # Επαλήθευση όλων των λογαριασμών του κτηρίου για 2026-05
    all_bills = client.get(f"/api/shared-supply-bills?building_id={b_id}&year=2026&month=5").json()
    by_id = {b["id"]: b for b in all_bills}
    assert len(all_bills) == 7

    # Έλεγχος Mode 1 (profile)
    prof_allocs = {a["apartment_id"]: (float(a["amount"]), float(a["owner_amount"])) for a in by_id[b_prof_id]["allocations"]}
    assert prof_allocs == {a1: (92.0, 0.0), a2: (0.0, 8.0)}
    assert by_id[b_prof_id]["track_settlement"] is True
    assert by_id[b_prof_id]["include_in_monthly_sheet"] is True

    # Έλεγχος Mode 2a (equal)
    eq_allocs = {a["apartment_id"]: (float(a["amount"]), float(a["owner_amount"])) for a in by_id[b_eq_id]["allocations"]}
    assert eq_allocs == {a1: (50.0, 0.0), a3: (50.0, 0.0)}

    # Έλεγχος Mode 2b (general_shares, a2 κλειστό -> owner_amount)
    gen_allocs = {a["apartment_id"]: (float(a["amount"]), float(a["owner_amount"])) for a in by_id[b_gen_id]["allocations"]}
    assert gen_allocs == {a1: (60.0, 0.0), a2: (0.0, 40.0)}

    # Έλεγχος Mode 2c (heating_shares)
    heat_allocs = {a["apartment_id"]: (float(a["amount"]), float(a["owner_amount"])) for a in by_id[b_heat_id]["allocations"]}
    assert heat_allocs == {a1: (60.0, 0.0), a3: (30.0, 0.0)}

    # Έλεγχος Mode 2d (custom)
    cust_allocs = {a["apartment_id"]: (float(a["amount"]), float(a["owner_amount"])) for a in by_id[b_cust_id]["allocations"]}
    assert cust_allocs == {a3: (75.0, 0.0)}

    # Έλεγχος Mode 3a (owner_only building-wide)
    assert by_id[b_own_b_id]["include_in_monthly_sheet"] is False
    assert by_id[b_own_b_id]["allocations"] == []

    # Έλεγχος Mode 3b (owner_only apartment-linked)
    assert by_id[b_own_a_id]["include_in_monthly_sheet"] is False
    assert by_id[b_own_a_id]["owner_apartment_id"] == a1
    assert len(by_id[b_own_a_id]["allocations"]) == 1
    assert float(by_id[b_own_a_id]["allocations"][0]["amount"]) == 0.0
    assert float(by_id[b_own_a_id]["allocations"][0]["owner_amount"]) == 220.0

    # Έλεγχος φίλτρων: allocation_target, track_settlement, owner_only
    only_tracked = client.get(f"/api/shared-supply-bills?building_id={b_id}&track_settlement=true").json()
    assert {b["id"] for b in only_tracked} == {b_prof_id, b_eq_id, b_cust_id}

    only_owner = client.get(f"/api/shared-supply-bills?building_id={b_id}&owner_only=true").json()
    assert {b["id"] for b in only_owner} == {b_own_b_id, b_own_a_id}

    no_owner = client.get(f"/api/shared-supply-bills?building_id={b_id}&owner_only=false").json()
    assert len(no_owner) == 5
    assert b_own_b_id not in {b["id"] for b in no_owner}

    only_apts = client.get(f"/api/shared-supply-bills?building_id={b_id}&allocation_target=apartments").json()
    assert {b["id"] for b in only_apts} == {b_eq_id, b_gen_id, b_heat_id, b_cust_id}

    assert client.get(f"/api/shared-supply-bills?allocation_target=invalid").status_code == 400

    # PUT σε standalone apartments bill -> επανυπολογισμός στα ίδια διαμερίσματα
    upd_eq = client.put(f"/api/shared-supply-bills/{b_eq_id}", json={"amount": "150.00"})
    assert upd_eq.status_code == 200
    eq_after = next(
        b for b in client.get(f"/api/shared-supply-bills?building_id={b_id}&year=2026&month=5").json()
        if b["id"] == b_eq_id
    )
    assert {a["apartment_id"]: float(a["amount"]) for a in eq_after["allocations"]} == {a1: 75.0, a3: 75.0}

    # PUT αλλαγή mode σε owner_only -> include_in_monthly_sheet=False & 100% owner_amount
    upd_own = client.put(
        f"/api/shared-supply-bills/{b_eq_id}",
        json={"allocation_target": "owner_only", "owner_apartment_id": a3},
    )
    assert upd_own.status_code == 200
    eq_own = next(
        b for b in client.get(f"/api/shared-supply-bills?building_id={b_id}&year=2026&month=5").json()
        if b["id"] == b_eq_id
    )
    assert eq_own["include_in_monthly_sheet"] is False
    assert len(eq_own["allocations"]) == 1
    assert float(eq_own["allocations"][0]["amount"]) == 0.0
    assert float(eq_own["allocations"][0]["owner_amount"]) == 150.0


def test_oil_bill_liters_syncs_tank_purchase_lifecycle(client):
    """Επαλήθευση Βήματος 3: καταχώρηση/ενημέρωση/διαγραφή δαπάνης πετρελαίου με liters συγχρονίζει OilPurchase & allocations."""
    b_id, a1, a2 = _setup_building_and_apts(client)
    client.post(
        "/api/leases",
        json={
            "apartment_id": a1,
            "tenant_name": "Ένοικος 1ου",
            "salutation_gender": "κύριος",
            "start_date": "2026-01-01",
            "monthly_rent": "400.00",
        },
    )

    oil_sup_id = client.post(
        "/api/shared-supplies",
        json={
            "building_id": b_id,
            "name": "Πετρέλαιο Θέρμανσης",
            "allocation_mode": "closed_30_70",
            "is_oil": True,
            "include_in_monthly_sheet": True,
            "members": [
                {"apartment_id": a1, "fixed_percentage": "60.0000", "sort_order": 1},
                {"apartment_id": a2, "fixed_percentage": "40.0000", "sort_order": 2},
            ],
        },
    ).json()["id"]

    # Καταχώρηση μέσω ενιαίου POST /api/shared-supply-bills με liters -> αυτόματος συγχρονισμός δεξαμενής (OilPurchase)
    res = client.post(
        "/api/shared-supply-bills",
        json={
            "shared_supply_id": oil_sup_id,
            "bill_type": "Πετρέλαιο",
            "bill_date": "2026-03-10",
            "billing_year": 2026,
            "billing_month": 3,
            "description": "Γέμισμα Δεξαμενής",
            "amount": "650.00",
            "liters": "500.00",
            "level_before_cm": "15.00",
            "level_after_cm": "65.00",
            "track_settlement": True,
        },
    )
    assert res.status_code == 201
    bill_id = res.json()["id"]

    purchases = client.get(f"/api/oil/purchases?building_id={b_id}").json()
    assert len(purchases) == 1
    p = purchases[0]
    assert Decimal(str(p["liters"])) == Decimal("500.00")
    assert Decimal(str(p["total_cost"])) == Decimal("650.00")
    assert Decimal(str(p["price_per_liter"])) == Decimal("1.3000")
    assert Decimal(str(p["level_before_cm"])) == Decimal("15.00")
    assert Decimal(str(p["level_after_cm"])) == Decimal("65.00")

    # Επαλήθευση OilPurchaseAllocation (30/70: a1=88%=572€, a2=12%=78€)
    p_allocs = client.get(f"/api/oil/purchases/{p['id']}/allocations").json()
    assert {a["apartment_id"]: float(a["amount"]) for a in p_allocs} == {a1: 572.0, a2: 78.0}

    # Ενημέρωση δαπάνης -> ενημέρωση OilPurchase
    upd = client.put(f"/api/shared-supply-bills/{bill_id}", json={"amount": "700.00"})
    assert upd.status_code == 200
    purchases_after = client.get(f"/api/oil/purchases?building_id={b_id}").json()
    assert len(purchases_after) == 1
    assert Decimal(str(purchases_after[0]["total_cost"])) == Decimal("700.00")
    assert Decimal(str(purchases_after[0]["price_per_liter"])) == Decimal("1.4000")

    # Διαγραφή δαπάνης -> καθαρισμός ασύνδετου OilPurchase
    assert client.delete(f"/api/shared-supply-bills/{bill_id}").status_code == 204
    assert client.get(f"/api/oil/purchases?building_id={b_id}").json() == []


def test_in_memory_lease_resolution_and_preloaded_distribution(client):
    """Επαλήθευση resolve_active_lease_from_list, build_leases_by_apartment και preloaded cache helpers."""
    from datetime import date
    from types import SimpleNamespace
    from app.calculator import (
        build_leases_by_apartment,
        calculate_bill_distribution,
        get_active_lease,
        resolve_active_lease_from_list,
    )

    # 1. Pure in-memory resolve_active_lease_from_list
    l1 = SimpleNamespace(id=1, start_date=date(2025, 1, 1), end_date=date(2025, 6, 30))
    l2 = SimpleNamespace(id=2, start_date=date(2025, 7, 1), end_date=None)
    l2_dup = SimpleNamespace(id=5, start_date=date(2025, 7, 1), end_date=None)

    assert resolve_active_lease_from_list([], 2025, 5) == ("Κ", False, None)
    assert resolve_active_lease_from_list([l1, l2], 2024, 12) == ("Κ", False, None)
    assert resolve_active_lease_from_list([l1, l2], 2025, 1) == ("Α", True, l1)
    assert resolve_active_lease_from_list([l1, l2], 2025, 6) == ("Α", False, l1)
    # Tie-breaker by id DESC when start_date is identical
    assert resolve_active_lease_from_list([l1, l2, l2_dup], 2025, 7) == ("Α", True, l2_dup)

    # 2. DB parity via build_leases_by_apartment & preloaded calculate_bill_distribution (db=None)
    b_id, a1, a2 = _setup_building_and_apts(client)
    client.post("/api/leases", json={
        "apartment_id": a1,
        "tenant_name": "Ενοικιαστής 1",
        "salutation_gender": "κύριος",
        "monthly_rent": "500.00",
        "start_date": "2026-01-01",
    })

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    try:
        leases_by_apt = build_leases_by_apartment(db, [a1, a2])
        assert build_leases_by_apartment(db, []) == {}
        for aid in (a1, a2):
            for mo in (1, 2):
                st_db, fm_db, l_db = get_active_lease(db, aid, 2026, mo)
                st_mem, fm_mem, l_mem = resolve_active_lease_from_list(leases_by_apt.get(aid, ()), 2026, mo)
                assert (st_mem, fm_mem, l_mem.id if l_mem else None) == (st_db, fm_db, l_db.id if l_db else None)

        # Standalone distribution with db=None using leases_by_apt & apt_names_cache
        fake_profile = SimpleNamespace(
            allocation_mode="closed_30_70",
            closed_owner_pct=Decimal("30.00"),
            members=[
                SimpleNamespace(apartment_id=a1, share_value=Decimal("60.00"), sort_order=1, id=1, apartment=None),
                SimpleNamespace(apartment_id=a2, share_value=Decimal("40.00"), sort_order=2, id=2, apartment=None),
            ],
        )
        fake_bill = SimpleNamespace(
            id=999,
            bill_type="Τακτικός",
            bill_date=date(2026, 2, 15),
            billing_year=2026,
            billing_month=2,
            amount=Decimal("100.00"),
            allocation_target="profile",
            allocation_profile=fake_profile,
            allocation_profile_id=None,
            shared_supply=None,
            readings=[],
            allocations=[],
        )
        res = calculate_bill_distribution(
            fake_bill,
            db=None,
            leases_by_apt=leases_by_apt,
            apt_names_cache={a1: "Α1", a2: "Α2"},
        )
        by_apt = {row["apartment_id"]: row for row in res["breakdown"]}
        assert by_apt[a1]["status"] == "Α"
        assert by_apt[a1]["apartment_name"] == "Α1"
        assert by_apt[a1]["tenant_charge"] == Decimal("88.00")
        assert by_apt[a2]["status"] == "Κ"
        assert by_apt[a2]["owner_charge"] == Decimal("12.00")
    finally:
        db_gen.close()


def test_list_shared_supply_bills_bounded_queries_and_meter_history(client):
    """Επαλήθευση Βήματος 4: φραγμένος αριθμός SQL queries & διατήρηση ιστορικού μετρητών στα GET bills endpoints."""
    b_id, a1, a2 = _setup_building_and_apts(client)
    a3 = client.post(
        "/api/apartments",
        json={
            "building_id": b_id,
            "name": "3ος",
            "owner_name": "Ιδιοκτήτης 3",
            "general_shares": "20.00",
            "heating_shares": "20.00",
            "includes_utilities": True,
            "sort_order": 3,
        },
    ).json()["id"]

    assert client.post("/api/leases", json={"apartment_id": a1, "tenant_name": "Ένοικος 1", "salutation_gender": "κύριος", "start_date": "2026-01-01", "monthly_rent": "450.00"}).status_code == 201
    assert client.post("/api/leases", json={"apartment_id": a2, "tenant_name": "Ένοικος 2", "salutation_gender": "κύριος", "start_date": "2026-01-01", "monthly_rent": "450.00"}).status_code == 201

    mt_id = client.post("/api/meter-types", json={"name": "Ώρες Λειτουργίας", "unit_name": "ώρες", "uses_readings": True}).json()["id"]

    prof_3070 = client.post(
        "/api/allocation-profiles",
        json={
            "building_id": b_id,
            "name": "30/70",
            "allocation_mode": "closed_30_70",
            "closed_owner_pct": "30.00",
            "members": [
                {"apartment_id": a1, "share_value": "40.00", "sort_order": 1},
                {"apartment_id": a2, "share_value": "40.00", "sort_order": 2},
                {"apartment_id": a3, "share_value": "20.00", "sort_order": 3},
            ],
        },
    ).json()["id"]
    prof_meter = client.post(
        "/api/allocation-profiles",
        json={
            "building_id": b_id,
            "name": "Αυτονομία",
            "allocation_mode": "meter_readings",
            "members": [
                {"apartment_id": a1, "share_value": "0.00", "sort_order": 1},
                {"apartment_id": a2, "share_value": "0.00", "sort_order": 2},
                {"apartment_id": a3, "share_value": "0.00", "sort_order": 3},
            ],
        },
    ).json()["id"]

    sup_3070 = client.post(
        "/api/shared-supplies",
        json={"building_id": b_id, "name": "Κοινόχρηστο 30/70", "allocation_profile_id": prof_3070, "allocation_mode": "closed_30_70"},
    ).json()["id"]
    sup_meter = client.post(
        "/api/shared-supplies",
        json={"building_id": b_id, "name": "Φυσικό Αέριο", "meter_type_id": mt_id, "allocation_profile_id": prof_meter, "allocation_mode": "meter_readings"},
    ).json()["id"]

    # 3 διαδοχικοί λογαριασμοί μετρητών (μόνο ο 2ος έχει track_settlement=True)
    meter_bills = [
        ("2026-01-15", "100.00", False, 100, 100, 50),
        ("2026-02-15", "150.00", True, 160, 140, 50),
        ("2026-03-15", "200.00", False, 200, 220, 50),
    ]
    tracked_meter_bill_id = None
    for bdate, amt, tracked, r1, r2, r3 in meter_bills:
        resp = client.post(
            "/api/shared-supply-bills",
            json={
                "building_id": b_id,
                "shared_supply_id": sup_meter,
                "allocation_target": "profile",
                "track_settlement": tracked,
                "bill_type": "Έναντι",
                "bill_date": bdate,
                "amount": amt,
                "readings": [
                    {"apartment_id": a1, "meter_reading": str(r1)},
                    {"apartment_id": a2, "meter_reading": str(r2)},
                    {"apartment_id": a3, "meter_reading": str(r3)},
                ],
            },
        )
        assert resp.status_code == 201
        if tracked:
            tracked_meter_bill_id = resp.json()["id"]

    # Λογαριασμός 30/70 + 2 αυτόνομες δαπάνες (apartments & owner_only)
    assert client.post(
        "/api/shared-supply-bills",
        json={"building_id": b_id, "shared_supply_id": sup_3070, "allocation_target": "profile", "bill_type": "Τακτικός", "bill_date": "2026-02-10", "amount": "100.00"},
    ).status_code == 201
    assert client.post(
        "/api/shared-supply-bills",
        json={"building_id": b_id, "allocation_target": "apartments", "apartment_split_mode": "equal", "target_apartment_ids": [a1, a2], "track_settlement": True, "bill_type": "Έκτακτη", "bill_date": "2026-02-12", "amount": "80.00"},
    ).status_code == 201
    assert client.post(
        "/api/shared-supply-bills",
        json={"building_id": b_id, "allocation_target": "owner_only", "owner_apartment_id": a3, "bill_type": "Ιδιοκτήτη", "bill_date": "2026-02-14", "amount": "120.00"},
    ).status_code == 201

    db_gen = client.app.dependency_overrides[get_db]()
    db = next(db_gen)
    engine = db.get_bind()
    statements: list[str] = []

    def _count(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    try:
        # 1. Όλοι οι λογαριασμοί του κτηρίου
        statements.clear()
        event.listen(engine, "before_cursor_execute", _count)
        try:
            r_all = client.get(f"/api/shared-supply-bills?building_id={b_id}")
        finally:
            event.remove(engine, "before_cursor_execute", _count)
        assert r_all.status_code == 200
        assert len(r_all.json()) == 6
        assert len(statements) < 20, f"Too many queries for list_all: {len(statements)}"

        # 2. Φιλτραρισμένο track_settlement=true -> διατηρεί πλήρες ιστορικό μετρητών σε batch
        statements.clear()
        event.listen(engine, "before_cursor_execute", _count)
        try:
            r_tracked = client.get(f"/api/shared-supply-bills?building_id={b_id}&track_settlement=true")
        finally:
            event.remove(engine, "before_cursor_execute", _count)
        assert r_tracked.status_code == 200
        tracked_items = r_tracked.json()
        assert len(tracked_items) == 2
        meter_item = next(x for x in tracked_items if x["id"] == tracked_meter_bill_id)
        by_apt_cons = {row["apartment_id"]: Decimal(str(row["consumption"])) for row in meter_item["breakdown"]}
        assert by_apt_cons == {a1: Decimal("60.00"), a2: Decimal("40.00"), a3: Decimal("0.00")}
        assert len(statements) < 25, f"Too many queries for filtered track_settlement: {len(statements)}"

        # 3. Endpoint ανά παροχή
        statements.clear()
        event.listen(engine, "before_cursor_execute", _count)
        try:
            r_sup = client.get(f"/api/shared-supplies/{sup_meter}/bills")
        finally:
            event.remove(engine, "before_cursor_execute", _count)
        assert r_sup.status_code == 200
        assert len(r_sup.json()) == 3
        assert len(statements) < 20, f"Too many queries for list_shared_supply_bills: {len(statements)}"
    finally:
        db_gen.close()
