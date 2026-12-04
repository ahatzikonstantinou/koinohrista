from decimal import Decimal
from types import SimpleNamespace
from app.calculator import calculate_closed_redistribution


def test_health_and_request_id(client):
    res = client.get("/api/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok"}
    assert "X-Request-ID" in res.headers


def test_closed_apartment_30_70_redistribution():
    apt_open = SimpleNamespace(id=1, general_shares=Decimal("60.00"))
    apt_closed = SimpleNamespace(id=2, general_shares=Decimal("40.00"))
    statuses = [
        {"apartment": apt_open, "status": "Α", "lease": None, "is_first_month": False},
        {"apartment": apt_closed, "status": "Κ", "lease": None, "is_first_month": False},
    ]
    adjusted = calculate_closed_redistribution(statuses, "general_shares")
    # Κλειστό: 30% * 40 = 12.00 | Ανοιχτό: 60 + 70% * 40 = 88.00 | Σύνολο = 100.00
    assert adjusted[2] == Decimal("12.00")
    assert adjusted[1] == Decimal("88.00")
    assert adjusted[1] + adjusted[2] == Decimal("100.00")


def test_building_apartment_crud_and_delete_protection(client):
    b_res = client.post("/api/buildings", json={"name": "Ευδόξου 26", "city": "Αθήνα", "includes_utilities": True})
    assert b_res.status_code == 201
    b_id = b_res.json()["id"]

    a1 = client.post("/api/apartments", json={
        "building_id": b_id, "name": "Ισόγειο", "owner_name": "Ιδιοκτήτης Α",
        "general_shares": "10.00", "heating_shares": "15.00", "includes_utilities": True, "sort_order": 1,
    })
    assert a1.status_code == 201
    apt_id = a1.json()["id"]

    # Καταχώρηση μισθωτηρίου -> απαγόρευση διαγραφής διαμερίσματος (409)
    lease = client.post("/api/leases", json={
        "apartment_id": apt_id, "tenant_name": "Δοκιμαστικός Ένοικος",
        "salutation_gender": "κύριος", "start_date": "2026-01-01", "monthly_rent": "350.00",
    })
    assert lease.status_code == 201

    del_res = client.delete(f"/api/apartments/{apt_id}")
    assert del_res.status_code == 409


def test_oil_purchase_allocations_and_payment_linking(client):
    b_id = client.post("/api/buildings", json={"name": "Ευδόξου 26", "city": "Αθήνα", "includes_utilities": True}).json()["id"]
    a1 = client.post("/api/apartments", json={
        "building_id": b_id, "name": "1ος", "owner_name": "Ιδιοκτήτης",
        "general_shares": "50.00", "heating_shares": "100.00", "includes_utilities": True, "sort_order": 1,
    }).json()["id"]
    # Διαμέρισμα με 0 χιλιοστά θέρμανσης (δεν πρέπει να μπει στις χρεώσεις αγοράς)
    client.post("/api/apartments", json={
        "building_id": b_id, "name": "Γκαράζ", "owner_name": "Ιδιοκτήτης",
        "general_shares": "50.00", "heating_shares": "0.00", "includes_utilities": True, "sort_order": 2,
    })
    client.post("/api/leases", json={
        "apartment_id": a1, "tenant_name": "Ένοικος 1ου",
        "salutation_gender": "κύριος", "start_date": "2026-01-01", "monthly_rent": "400.00",
    })


    pur = client.post("/api/oil/purchases", json={
        "building_id": b_id, "purchase_date": "2026-03-04", "liters": 500, "total_cost": "600.00",
        "level_before_cm": 10, "level_after_cm": 35,
    })
    assert pur.status_code == 201
    pur_id = pur.json()["id"]

    allocs = client.get(f"/api/oil/purchases/{pur_id}/allocations").json()
    assert len(allocs) == 1
    assert allocs[0]["apartment_id"] == a1
    assert float(allocs[0]["amount"]) == 600.00

    # Ασύνδετη προκαταβολή & σύνδεση με αγορά
    pay = client.post("/api/oil/payments", json={
        "apartment_id": a1, "payment_date": "2026-02-15", "amount": "150.00", "payment_type": "Προκαταβολή",
    }).json()
    link = client.put(f"/api/oil/payments/{pay['id']}", json={"oil_purchase_id": pur_id})
    assert link.status_code == 200
    assert link.json()["oil_purchase_id"] == pur_id

    # Η διαγραφή της αγοράς απαγορεύεται όσο υπάρχει συνδεδεμένη πληρωμή
    assert client.delete(f"/api/oil/purchases/{pur_id}").status_code == 409


def test_natural_gas_proportional_billing(client):
    r1 = client.post("/api/gas", json={
        "bill_type": "Εκκαθαριστικός", "bill_date": "2025-11-01", "meter_5th": "0", "meter_4th": "0", "amount": "0",
    })
    assert r1.status_code == 201

    r2 = client.post("/api/gas", json={
        "bill_type": "Εκκαθαριστικός", "bill_date": "2026-01-18",
        "meter_5th": "150.00", "meter_4th": "50.00", "amount": "200.00",
    })
    assert r2.status_code == 201

    bills = client.get("/api/gas").json()
    latest = bills[0]
    assert float(latest["hours_5th"]) == 150.0
    assert float(latest["hours_4th"]) == 50.0
    assert float(latest["percentage_5th"]) == 75.0
    assert float(latest["amount_5th"]) == 150.00
    assert float(latest["amount_4th"]) == 50.00


def test_doorbells_and_template_html_preview(client):
    b_id = client.post("/api/buildings", json={"name": "Ευδόξου 26", "city": "Αθήνα", "includes_utilities": True}).json()["id"]
    apt_id = client.post("/api/apartments", json={
        "building_id": b_id, "name": "3ος εξωτερικό", "owner_name": "Ιδιοκτήτης",
        "general_shares": "10.00", "heating_shares": "10.00", "includes_utilities": True, "sort_order": 1,
    }).json()["id"]
    client.post("/api/leases", json={
        "apartment_id": apt_id, "tenant_name": "Αρσένιος Γιαρμενίτης",
        "salutation_gender": "κύριος", "start_date": "2026-01-01", "monthly_rent": "450.00",
    })

    client.put(f"/api/doorbells/{apt_id}", json={"extra_doorbell_name": "Δήμητρα Παναγάκη"})
    bells = client.get(f"/api/doorbells?building_id={b_id}&year=2026&month=11").json()
    assert len(bells) == 1
    assert "3ος εξ" in bells[0]["label_text"]

    preview = client.post("/api/templates/receipt/preview-html", json={
        "template_body": "<div>{{owner_name}} - {{salutation_accusative}} - {{rent_paid_amount}}</div>",
        "context": {"apartment_id": apt_id, "year": 2026, "month": 11},
    })
    assert preview.status_code == 200
    assert "τον κύριο Αρσένιο Γιαρμενίτη" in preview.text


def test_shared_supplies_custom_types_and_delete_protection(client):
    b_id = client.post("/api/buildings", json={"name": "Ποσειδώνος 65", "city": "Αθήνα", "includes_utilities": False}).json()["id"]
    a1 = client.post("/api/apartments", json={"building_id": b_id, "name": "Α1", "owner_name": "Ιδ1"}).json()["id"]
    a2 = client.post("/api/apartments", json={"building_id": b_id, "name": "Α2", "owner_name": "Ιδ2"}).json()["id"]
    a3 = client.post("/api/apartments", json={"building_id": b_id, "name": "Α3", "owner_name": "Ιδ3"}).json()["id"]

    st = client.post("/api/supply-types", json={"name": "Γεώτρηση"})
    assert st.status_code == 201
    st_id = st.json()["id"]

    mt = client.post("/api/meter-types", json={"name": "Παροχόμετρο", "unit_name": "κυβικά/ώρα", "uses_readings": True})
    assert mt.status_code == 201
    mt_id = mt.json()["id"]

    sup = client.post("/api/shared-supplies", json={
        "building_id": b_id, "supply_type_id": st_id, "meter_type_id": mt_id, "name": "Γεώτρηση Κήπου",
        "members": [{"apartment_id": a1}, {"apartment_id": a2}, {"apartment_id": a3}],
    })
    assert sup.status_code == 201
    sup_id = sup.json()["id"]

    # Προστασία διαγραφής τύπου παροχής & μετρητή όσο χρησιμοποιούνται (409)
    assert client.delete(f"/api/supply-types/{st_id}").status_code == 409
    assert client.delete(f"/api/meter-types/{mt_id}").status_code == 409

    # Αρχική & εκκαθαριστική μέτρηση σε 3 διαμερίσματα (100, 50, 50 -> 50%, 25%, 25%)
    client.post(f"/api/shared-supplies/{sup_id}/bills", json={
        "bill_type": "Εκκαθαριστικός", "bill_date": "2026-01-01", "amount": "0",
        "readings": [{"apartment_id": a1, "meter_reading": "0"}, {"apartment_id": a2, "meter_reading": "0"}, {"apartment_id": a3, "meter_reading": "0"}],
    })
    client.post(f"/api/shared-supplies/{sup_id}/bills", json={
        "bill_type": "Εκκαθαριστικός", "bill_date": "2026-02-01", "amount": "200.00",
        "readings": [{"apartment_id": a1, "meter_reading": "100"}, {"apartment_id": a2, "meter_reading": "50"}, {"apartment_id": a3, "meter_reading": "50"}],
    })
    bills = client.get(f"/api/shared-supplies/{sup_id}/bills").json()
    amounts = {x["apartment_id"]: float(x["amount"]) for x in bills[0]["breakdown"]}
    assert amounts == {a1: 100.0, a2: 50.0, a3: 50.0}
    assert client.delete(f"/api/shared-supplies/{sup_id}").status_code == 409
