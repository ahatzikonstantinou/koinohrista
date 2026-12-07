from decimal import Decimal


def _seed_building_and_apartments(client):
    bld = client.post(
        "/api/buildings",
        json={"name": "Ευδόξου 26", "city": "Αθήνα", "includes_utilities": True},
    )
    assert bld.status_code == 201
    bld_id = bld.json()["id"]

    apt1 = client.post(
        "/api/apartments",
        json={
            "building_id": bld_id,
            "name": "Α1",
            "sort_order": 1,
            "owner_name": "Ιδιοκτήτης 1",
            "general_shares": "500.0000",
            "heating_shares": "600.0000",
            "includes_utilities": True,
        },
    )
    assert apt1.status_code == 201

    apt2 = client.post(
        "/api/apartments",
        json={
            "building_id": bld_id,
            "name": "Β1",
            "sort_order": 2,
            "owner_name": "Ιδιοκτήτης 2",
            "general_shares": "500.0000",
            "heating_shares": "400.0000",
            "includes_utilities": True,
        },
    )
    assert apt2.status_code == 201

    return bld_id, apt1.json()["id"], apt2.json()["id"]


def test_lease_deposit_fields_and_opening_balance_crud(client):
    _, apt1_id, _ = _seed_building_and_apartments(client)

    res = client.post(
        "/api/leases",
        json={
            "apartment_id": apt1_id,
            "tenant_name": "Νίκος Παπαδόπουλος",
            "start_date": "2025-01-01",
            "monthly_rent": "600.00",
            "opening_balance": "45.50",
            "deposit_amount": "1200.00",
            "deposit_status": "held",
        },
    )
    assert res.status_code == 201
    lease = res.json()
    lease_id = lease["id"]
    assert Decimal(lease["opening_balance"]) == Decimal("45.50")
    assert Decimal(lease["deposit_amount"]) == Decimal("1200.00")
    assert lease["deposit_status"] == "held"

    upd = client.put(
        f"/api/leases/{lease_id}",
        json={
            "end_date": "2025-12-31",
            "deposit_deducted_amount": "150.00",
            "deposit_deduction_notes": "Βάψιμο τοίχου",
            "deposit_returned_amount": "1050.00",
            "deposit_status": "settled",
        },
    )
    assert upd.status_code == 200
    body = upd.json()
    assert Decimal(body["deposit_deducted_amount"]) == Decimal("150.00")
    assert body["deposit_deduction_notes"] == "Βάψιμο τοίχου"
    assert Decimal(body["deposit_returned_amount"]) == Decimal("1050.00")
    assert body["deposit_status"] == "settled"

    bad = client.put(f"/api/leases/{lease_id}", json={"deposit_deducted_amount": "-10.00"})
    assert bad.status_code == 400


def test_lease_renew_and_history_final_end_balance(client):
    bld_id, apt1_id, _ = _seed_building_and_apartments(client)

    lease_res = client.post(
        "/api/leases",
        json={
            "apartment_id": apt1_id,
            "tenant_name": "Μαρία Κώστα",
            "salutation_gender": "F",
            "start_date": "2025-01-01",
            "monthly_rent": "500.00",
            "opening_balance": "20.00",
            "deposit_amount": "1000.00",
            "deposit_status": "held",
        },
    )
    assert lease_res.status_code == 201
    old_lease_id = lease_res.json()["id"]

    # Καταχωρούμε δαπάνη 100€ μόνο στο apt1 (100% χρέωση στον ένοικο)
    bill_res = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": bld_id,
            "allocation_target": "apartments",
            "apartment_split_mode": "equal",
            "target_apartment_ids": [apt1_id],
            "track_settlement": True,
            "bill_type": "Έκτακτη",
            "bill_date": "2025-06-15",
            "billing_year": 2025,
            "billing_month": 6,
            "description": "Επισκευή βρύσης",
            "amount": "100.00",
        },
    )
    assert bill_res.status_code == 201

    # Ο ένοικος πληρώνει 70€ -> αναμενόμενο τελικό υπόλοιπο: 20 + 100 - 70 = 50€
    pay_res = client.post(
        "/api/payments",
        json={
            "apartment_id": apt1_id,
            "billing_year": 2025,
            "billing_month": 6,
            "utilities_payment_date": "2025-06-20",
            "utilities_amount_paid": "70.00",
        },
    )
    assert pay_res.status_code == 201

    # Έλεγχος history πριν την ανανέωση
    hist_before = client.get("/api/leases/history", params={"apartment_id": apt1_id})
    assert hist_before.status_code == 200
    assert len(hist_before.json()) == 1
    assert Decimal(hist_before.json()[0]["final_end_balance"]) == Decimal("50.00")

    # Ανανέωση μισθωτηρίου με +200€ συμπλήρωμα εγγύησης και νέο ενοίκιο 550€
    renew_res = client.post(
        f"/api/leases/{old_lease_id}/renew",
        json={
            "new_start_date": "2026-01-01",
            "monthly_rent": "550.00",
            "additional_deposit": "200.00",
            "carry_balance": True,
            "notes": "Ανανέωση 2ετίας",
        },
    )
    assert renew_res.status_code == 201
    renew_data = renew_res.json()

    assert renew_data["old_lease"]["end_date"] == "2025-12-31"
    assert renew_data["old_lease"]["deposit_status"] == "transferred"
    assert Decimal(renew_data["carried_balance"]) == Decimal("50.00")
    assert Decimal(renew_data["transferred_deposit"]) == Decimal("1200.00")

    new_lease = renew_data["new_lease"]
    assert new_lease["tenant_name"] == "Μαρία Κώστα"
    assert new_lease["start_date"] == "2026-01-01"
    assert new_lease["end_date"] is None
    assert Decimal(new_lease["monthly_rent"]) == Decimal("550.00")
    assert Decimal(new_lease["opening_balance"]) == Decimal("50.00")
    assert Decimal(new_lease["deposit_amount"]) == Decimal("1200.00")
    assert new_lease["deposit_status"] == "held"

    # Έλεγχος history μετά την ανανέωση (2 εγγραφές, με final_end_balance και deposit_status)
    hist_after = client.get("/api/leases/history", params={"apartment_id": apt1_id})
    assert hist_after.status_code == 200
    items = hist_after.json()
    assert len(items) == 2
    by_id = {it["id"]: it for it in items}
    assert by_id[old_lease_id]["deposit_status"] == "transferred"
    assert Decimal(by_id[old_lease_id]["final_end_balance"]) == Decimal("50.00")
    assert by_id[new_lease["id"]]["deposit_status"] == "held"
    assert Decimal(by_id[new_lease["id"]]["final_end_balance"]) == Decimal("50.00")


def test_lease_renew_without_carry_balance_and_validations(client):
    _, apt1_id, _ = _seed_building_and_apartments(client)
    lease_res = client.post(
        "/api/leases",
        json={
            "apartment_id": apt1_id,
            "tenant_name": "Γιώργος Ιωάννου",
            "start_date": "2025-03-01",
            "monthly_rent": "480.00",
            "opening_balance": "90.00",
            "deposit_amount": "500.00",
        },
    )
    lease_id = lease_res.json()["id"]

    # Αρνητικό συμπλήρωμα εγγύησης -> 400
    bad1 = client.post(
        f"/api/leases/{lease_id}/renew",
        json={"new_start_date": "2026-03-01", "additional_deposit": "-50.00"},
    )
    assert bad1.status_code == 400

    # new_start_date <= old_end_date -> 400
    bad2 = client.post(
        f"/api/leases/{lease_id}/renew",
        json={"old_end_date": "2026-03-01", "new_start_date": "2026-03-01"},
    )
    assert bad2.status_code == 400

    # carry_balance=False -> opening_balance = 0.00
    ok = client.post(
        f"/api/leases/{lease_id}/renew",
        json={"new_start_date": "2026-03-01", "carry_balance": False},
    )
    assert ok.status_code == 201
    assert Decimal(ok.json()["carried_balance"]) == Decimal("0.00")
    assert Decimal(ok.json()["new_lease"]["opening_balance"]) == Decimal("0.00")


def test_oil_tank_share_preview_and_new_tenant_participation(client):
    bld_id, apt1_id, apt2_id = _seed_building_and_apartments(client)

    # Δημιουργία ενεργού μισθωτηρίου στο apt1
    lease_res = client.post(
        "/api/leases",
        json={
            "apartment_id": apt1_id,
            "tenant_name": "Νέος Ένοικος",
            "start_date": "2026-01-01",
            "monthly_rent": "600.00",
        },
    )
    assert lease_res.status_code == 201

    # Δημιουργία ενιαίας παροχής Πετρελαίου για το κτήριο
    prof = client.post(
        "/api/allocation-profiles",
        json={
            "building_id": bld_id,
            "name": "Θέρμανση",
            "mode": "heating_shares",
            "members": [
                {"apartment_id": apt1_id, "weight": "600.0000"},
                {"apartment_id": apt2_id, "weight": "400.0000"},
            ],
        },
    )
    assert prof.status_code == 201
    oil_sup = client.post(
        "/api/shared-supplies",
        json={
            "building_id": bld_id,
            "name": "Πετρέλαιο",
            "allocation_profile_id": prof.json()["id"],
            "is_oil": True,
        },
    )
    assert oil_sup.status_code == 201
    oil_supply_id = oil_sup.json()["id"]

    # Αγορά πετρελαίου: 1000 lt @ 1.3500 €/lt = 1350€
    purchase = client.post(
        "/api/oil/purchases",
        json={
            "building_id": bld_id,
            "purchase_date": "2025-11-10",
            "liters": "1000.00",
            "price_per_liter": "1.3500",
            "total_cost": "1350.00",
        },
    )
    assert purchase.status_code == 201
    purchase_id = purchase.json()["id"]

    # Καταγραφή μέτρησης υπολοίπου δεξαμενής: 300 lt
    tb = client.post(
        "/api/oil/tank-balances",
        json={
            "oil_purchase_id": purchase_id,
            "measurement_date": "2026-01-02",
            "remaining_cm": "35.00",
            "remaining_liters": "300.00",
            "remaining_value": "405.00",
            "apartment_id": apt1_id,
            "tenant_name": "Νέος Ένοικος",
            "percentage": "60.0000",
            "charge_amount": "243.00",
        },
    )
    assert tb.status_code == 201

    # 1. Auto preview: 300 lt * 1.35 €/lt * (600 / 1000) = 243.00 €
    prev1 = client.get(
        "/api/oil/tank-share-preview",
        params={"building_id": bld_id, "apartment_id": apt1_id},
    )
    assert prev1.status_code == 200
    p1 = prev1.json()
    assert Decimal(p1["remaining_liters"]) == Decimal("300.00")
    assert Decimal(p1["price_per_liter"]) == Decimal("1.3500")
    assert Decimal(p1["remaining_value"]) == Decimal("405.00")
    assert Decimal(p1["percentage"]) == Decimal("60.0000")
    assert Decimal(p1["share_amount"]) == Decimal("243.00")
    assert p1["tenant_name"] == "Νέος Ένοικος"

    # 2. Override query params: 200 lt * 1.50 €/lt * 0.60 = 180.00 €
    prev2 = client.get(
        "/api/oil/tank-share-preview",
        params={
            "building_id": bld_id,
            "apartment_id": apt1_id,
            "remaining_liters": "200.00",
            "price_per_liter": "1.5000",
        },
    )
    assert prev2.status_code == 200
    assert Decimal(prev2.json()["share_amount"]) == Decimal("180.00")

    # 3. Προκαταβολή πετρελαίου 100€ από τον νέο ένοικο (reserved_supply_id = oil_supply_id)
    adv_pay = client.post(
        "/api/payments",
        json={
            "apartment_id": apt1_id,
            "billing_year": 2026,
            "billing_month": 1,
            "utilities_payment_date": "2026-01-03",
            "utilities_amount_paid": "100.00",
            "reserved_supply_id": oil_supply_id,
        },
    )
    assert adv_pay.status_code == 201

    # 4. Δημιουργία συμμετοχής νέου ενοίκου στο υπόλοιπο δεξαμενής (243.00 €)
    part_res = client.post(
        "/api/oil/new-tenant-participation",
        json={
            "building_id": bld_id,
            "apartment_id": apt1_id,
            "bill_date": "2026-01-05",
            "notes": "Συμμετοχή κατά την είσοδο",
        },
    )
    assert part_res.status_code == 201
    part = part_res.json()
    assert part["track_settlement"] is True
    assert part["allocation_target"] == "apartments"
    assert part["shared_supply_id"] == oil_supply_id
    assert Decimal(part["amount"]) == Decimal("243.00")

    # Επαλήθευση ότι εμφανίζεται στα ανεξόφλητα με 100€ απορροφημένα από την προκαταβολή (υπόλοιπο 143€)
    unsettled = client.get("/api/expenses/unsettled", params={"building_id": bld_id})
    assert unsettled.status_code == 200
    matching = [e for e in unsettled.json()["expenses"] if e["bill_id"] == part["bill_id"]]
    assert len(matching) == 1
    assert Decimal(matching[0]["tenants_charge_total"]) == Decimal("243.00")
    assert Decimal(matching[0]["tenants_paid_total"]) == Decimal("100.00")
    assert Decimal(matching[0]["remaining"]) == Decimal("143.00")


def test_oil_departure_refund(client):
    _, apt1_id, _ = _seed_building_and_apartments(client)
    lease_res = client.post(
        "/api/leases",
        json={
            "apartment_id": apt1_id,
            "tenant_name": "Αποχωρήσας Ένοικος",
            "start_date": "2024-01-01",
            "end_date": "2025-12-31",
            "monthly_rent": "550.00",
            "notes": "Αρχική σημείωση",
        },
    )
    assert lease_res.status_code == 201
    lease_id = lease_res.json()["id"]

    ref_res = client.post(
        "/api/oil/departure-refund",
        json={
            "lease_id": lease_id,
            "refund_amount": "162.50",
            "refund_date": "2026-01-10",
            "notes": "Επιστροφή υπολοίπου πετρελαίου δεξαμενής",
        },
    )
    assert ref_res.status_code == 200
    body = ref_res.json()
    assert Decimal(body["oil_refund_amount"]) == Decimal("162.50")
    assert body["oil_refund_date"] == "2026-01-10"
    assert "Αρχική σημείωση" in body["notes"]
    assert "Επιστροφή υπολοίπου πετρελαίου δεξαμενής" in body["notes"]

    # 404 για ανύπαρκτο lease
    missing = client.post(
        "/api/oil/departure-refund",
        json={
            "lease_id": 99999,
            "refund_amount": "50.00",
            "refund_date": "2026-01-10",
        },
    )
    assert missing.status_code == 404
