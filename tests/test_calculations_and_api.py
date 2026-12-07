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

    mt = client.post("/api/meter-types", json={"name": "Παροχόμετρο", "unit_name": "κυβικά/ώρα", "uses_readings": True})
    assert mt.status_code == 201
    mt_id = mt.json()["id"]

    sup = client.post("/api/shared-supplies", json={
        "building_id": b_id, "meter_type_id": mt_id, "name": "Γεώτρηση Κήπου",
        "allocation_mode": "meter_readings",
        "members": [{"apartment_id": a1}, {"apartment_id": a2}, {"apartment_id": a3}],
    })
    assert sup.status_code == 201
    sup_id = sup.json()["id"]

    # Προστασία διαγραφής τύπου μετρητή όσο χρησιμοποιείται (409)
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


def test_payments_pins_reserved_supply_and_receipt_lock(client):
    b_id = client.post("/api/buildings", json={"name": "Ευδόξου 26", "city": "Αθήνα", "includes_utilities": True}).json()["id"]
    a1 = client.post("/api/apartments", json={
        "building_id": b_id, "name": "Α1", "owner_name": "Ιδιοκτήτης",
        "general_shares": "100.00", "heating_shares": "100.00", "includes_utilities": True, "sort_order": 1,
    }).json()["id"]
    client.post("/api/leases", json={
        "apartment_id": a1, "tenant_name": "Ένοικος Α1",
        "salutation_gender": "κύριος", "start_date": "2026-01-01", "monthly_rent": "400.00",
    })

    sup_oil = client.post("/api/shared-supplies", json={
        "building_id": b_id, "name": "Πετρέλαιο", "allocation_mode": "fixed_pct",
        "is_oil": True, "include_in_monthly_sheet": False,
        "members": [{"apartment_id": a1, "fixed_percentage": "100.00"}],
    }).json()["id"]

    # Bill 1: τακτικό κοινόχρηστο 60€ (Ιανουάριος 2026)
    b1 = client.post("/api/shared-supply-bills", json={
        "building_id": b_id, "allocation_target": "apartments",
        "target_apartment_ids": [a1], "apartment_split_mode": "equal",
        "bill_date": "2026-01-10", "billing_year": 2026, "billing_month": 1,
        "description": "ΔΕΗ Ιανουαρίου", "amount": "60.00",
        "include_in_monthly_sheet": True, "track_settlement": False,
    }).json()["id"]

    # Bill 2: ειδική δαπάνη πετρελαίου 100€ (Φεβρουάριος 2026)
    b2 = client.post("/api/shared-supply-bills", json={
        "building_id": b_id, "shared_supply_id": sup_oil,
        "allocation_target": "apartments", "target_apartment_ids": [a1],
        "apartment_split_mode": "equal",
        "bill_date": "2026-02-05", "billing_year": 2026, "billing_month": 2,
        "description": "Πετρέλαιο Φεβρουαρίου", "amount": "100.00",
        "include_in_monthly_sheet": False, "track_settlement": True,
    }).json()["id"]

    # 1. Validation: sum(pins) > utilities_amount_paid -> 400
    bad_pay = client.post("/api/payments", json={
        "apartment_id": a1, "billing_year": 2026, "billing_month": 2,
        "utilities_payment_date": "2026-02-10", "utilities_amount_paid": "50.00",
        "pins": [{"bill_id": b2, "amount": "60.00"}],
    })
    assert bad_pay.status_code == 400

    # 2. Έγκυρη πληρωμή 80€ με pin 50€ στο b2 -> υπόλοιπα 30€ πάνε FIFO στο b1
    pay_res = client.post("/api/payments", json={
        "apartment_id": a1, "billing_year": 2026, "billing_month": 2,
        "utilities_payment_date": "2026-02-10", "utilities_amount_paid": "80.00",
        "pins": [{"bill_id": b2, "amount": "50.00"}],
    })
    assert pay_res.status_code == 201
    pay_data = pay_res.json()
    pay_id = pay_data["id"]
    allocs = {(a["bill_id"], a["allocation_type"]): float(a["amount"]) for a in pay_data["bill_allocations"]}
    assert allocs == {(b2, "pin"): 50.0, (b1, "fifo"): 30.0}

    # 3. Έκδοση απόδειξης -> κλειδώνει τις αντιστοιχίσεις (is_locked=True)
    rec_res = client.post(f"/api/payments/{pay_id}/create-receipt", json={})
    assert rec_res.status_code == 201
    rec_id = rec_res.json()["id"]

    pays_after = client.get(f"/api/payments?apartment_id={a1}").json()
    assert all(a["is_locked"] is True for a in pays_after[0]["bill_allocations"])

    # 4. Απαγόρευση edit/delete όσο είναι κλειδωμένη (409)
    assert client.put(f"/api/payments/{pay_id}", json={"utilities_amount_paid": "90.00"}).status_code == 409
    assert client.delete(f"/api/payments/{pay_id}").status_code == 409

    # 5. Ακύρωση απόδειξης -> ξεκλειδώνει & επιτρέπει edit/delete
    assert client.delete(f"/api/receipts/{rec_id}").status_code == 204
    upd = client.put(f"/api/payments/{pay_id}", json={
        "utilities_amount_paid": "90.00",
        "pins": [{"bill_id": b2, "amount": "40.00"}],
    })
    assert upd.status_code == 200
    upd_allocs = {(a["bill_id"], a["allocation_type"]): float(a["amount"]) for a in upd.json()["bill_allocations"]}
    assert upd_allocs == {(b2, "pin"): 40.0, (b1, "fifo"): 50.0}
    assert all(a["is_locked"] is False for a in upd.json()["bill_allocations"])

    # 6. Δεσμευμένη προκαταβολή (reserved_supply_id) -> απορροφάται ως 'advance' στο b2
    adv_res = client.post("/api/payments", json={
        "apartment_id": a1, "billing_year": 2026, "billing_month": 2,
        "utilities_payment_date": "2026-02-12", "utilities_amount_paid": "30.00",
        "reserved_supply_id": sup_oil,
    })
    assert adv_res.status_code == 201
    adv_allocs = [(a["bill_id"], a["allocation_type"], float(a["amount"])) for a in adv_res.json()["bill_allocations"]]
    assert adv_allocs == [(b2, "advance", 30.0)]

    assert client.delete(f"/api/payments/{pay_id}").status_code == 204


def test_unsettled_expenses_and_departed_debt_settlement(client):
    b_id = client.post("/api/buildings", json={"name": "Ευδόξου 26", "city": "Αθήνα", "includes_utilities": True}).json()["id"]
    a1 = client.post("/api/apartments", json={
        "building_id": b_id, "name": "Α1", "owner_name": "Ιδιοκτήτης",
        "general_shares": "100.00", "heating_shares": "100.00", "includes_utilities": True, "sort_order": 1,
    }).json()["id"]

    # Παλιό μισθωτήριο (αποχωρήσας) με εγγύηση 500€
    old_lease = client.post("/api/leases", json={
        "apartment_id": a1, "tenant_name": "Παλιός Ένοικος",
        "start_date": "2025-01-01", "end_date": "2025-06-30", "monthly_rent": "400.00",
        "deposit_amount": "500.00",
    }).json()
    # Νέο ενεργό μισθωτήριο
    client.post("/api/leases", json={
        "apartment_id": a1, "tenant_name": "Νέος Ένοικος",
        "start_date": "2025-07-01", "monthly_rent": "450.00",
    })

    # Δαπάνη στην περίοδο του παλιού ενοίκου (120€)
    old_bill_id = client.post("/api/shared-supply-bills", json={
        "building_id": b_id, "allocation_target": "apartments",
        "target_apartment_ids": [a1], "apartment_split_mode": "equal",
        "bill_date": "2025-05-10", "billing_year": 2025, "billing_month": 5,
        "description": "Παλιό Πετρέλαιο", "amount": "120.00",
        "include_in_monthly_sheet": False, "track_settlement": True,
    }).json()["id"]

    # Δαπάνη στην περίοδο του ενεργού ενοίκου (80€)
    active_bill_id = client.post("/api/shared-supply-bills", json={
        "building_id": b_id, "allocation_target": "apartments",
        "target_apartment_ids": [a1], "apartment_split_mode": "equal",
        "bill_date": "2026-01-10", "billing_year": 2026, "billing_month": 1,
        "description": "Νέο Πετρέλαιο", "amount": "80.00",
        "include_in_monthly_sheet": False, "track_settlement": True,
    }).json()["id"]

    unsettled = client.get(f"/api/expenses/unsettled?building_id={b_id}").json()
    assert unsettled["unsettled_count"] == 1
    assert unsettled["expenses"][0]["bill_id"] == active_bill_id
    assert unsettled["departed_debts_count"] == 1
    assert unsettled["departed_debts"][0]["lease_id"] == old_lease["id"]
    assert float(unsettled["departed_debts"][0]["remaining_debt"]) == 120.0

    # Συμψηφισμός 70€ με εγγύηση
    s1 = client.post("/api/expenses/departed-debts/settle", json={
        "lease_id": old_lease["id"], "bill_id": old_bill_id,
        "amount": "70.00", "settlement_source": "deposit_offset",
        "notes": "Παρακράτηση από εγγύηση",
    })
    assert s1.status_code == 201
    assert float(s1.json()["remaining_balance"]) == 50.0

    # Διαγραφή (write_off) των υπολοίπων 50€
    s2 = client.post("/api/expenses/departed-debts/settle", json={
        "lease_id": old_lease["id"], "bill_id": old_bill_id,
        "amount": "50.00", "settlement_source": "write_off",
        "notes": "Διαγραφή υπολοίπου",
    })
    assert s2.status_code == 201
    assert float(s2.json()["remaining_balance"]) == 0.0

    unsettled_after = client.get(f"/api/expenses/unsettled?building_id={b_id}").json()
    assert unsettled_after["departed_debts_count"] == 0
    assert unsettled_after["unsettled_count"] == 1
