from decimal import Decimal


def _setup_building_and_apartments(client, initial_reserve_fund="0.00"):
    bld = client.post(
        "/api/buildings",
        json={
            "name": "Κτήριο Προγραμματισμού",
            "address": "Οδός Δοκιμής 10",
            "includes_utilities": True,
            "initial_reserve_fund": initial_reserve_fund,
        },
    )
    assert bld.status_code in (200, 201), bld.text
    bld_id = bld.json()["id"]

    apt1 = client.post(
        "/api/apartments",
        json={
            "building_id": bld_id,
            "name": "Α1",
            "owner_name": "Ιδιοκτήτης",
            "general_shares": "500.00",
            "heating_shares": "500.00",
            "includes_utilities": True,
        },
    ).json()
    apt2 = client.post(
        "/api/apartments",
        json={
            "building_id": bld_id,
            "name": "Α2",
            "owner_name": "Ιδιοκτήτης",
            "general_shares": "500.00",
            "heating_shares": "500.00",
            "includes_utilities": True,
        },
    ).json()

    # Ενεργά μισθωτήρια
    l1 = client.post(
        "/api/leases",
        json={
            "apartment_id": apt1["id"],
            "tenant_name": "Γιώργος Παπαδόπουλος",
            "start_date": "2026-01-01",
            "monthly_rent": "500.00",
        },
    )
    assert l1.status_code in (200, 201), l1.text

    l2 = client.post(
        "/api/leases",
        json={
            "apartment_id": apt2["id"],
            "tenant_name": "Μαρία Κωνσταντίνου",
            "start_date": "2026-01-01",
            "monthly_rent": "450.00",
        },
    )
    assert l2.status_code in (200, 201), l2.text

    # Προφίλ κατανομής 50/50
    prof = client.post(
        "/api/allocation-profiles",
        json={
            "building_id": bld_id,
            "name": "Κοινόχρηστα 50/50",
            "allocation_mode": "fixed_pct",
            "members": [
                {"apartment_id": apt1["id"], "share_value": "50.0000"},
                {"apartment_id": apt2["id"], "share_value": "50.0000"},
            ],
        },
    )
    assert prof.status_code in (200, 201), prof.text
    prof_id = prof.json()["id"]

    # Πάγια παροχή πετρελαίου
    sup = client.post(
        "/api/shared-supplies",
        json={
            "building_id": bld_id,
            "name": "Πετρέλαιο Θέρμανσης",
            "allocation_profile_id": prof_id,
            "include_in_monthly_sheet": False,
            "is_oil": True,
            "members": [
                {"apartment_id": apt1["id"], "fixed_percentage": "50.0000"},
                {"apartment_id": apt2["id"], "fixed_percentage": "50.0000"},
            ],
        },
    )
    assert sup.status_code in (200, 201), sup.text
    sup_id = sup.json()["id"]

    return {
        "building_id": bld_id,
        "apt1_id": apt1["id"],
        "apt2_id": apt2["id"],
        "lease1_id": l1.json()["id"],
        "lease2_id": l2.json()["id"],
        "profile_id": prof_id,
        "supply_id": sup_id,
    }


def test_recurring_rules_crud_windows_reminders_and_actions(client):
    env = _setup_building_and_apartments(client)
    bld_id = env["building_id"]
    prof_id = env["profile_id"]

    # 1. Δημιουργία windowed rule με πακέτο 2 επισκέψεων (1η επί πληρωμή, 2η δωρεάν/prepaid) + wrap-around
    res = client.post(
        "/api/recurring-rules",
        json={
            "building_id": bld_id,
            "title": "Απεντόμωση Κοινοχρήστων",
            "schedule_type": "windowed",
            "estimated_amount": "80.00",
            "allocation_target": "profile",
            "allocation_profile_id": prof_id,
            "track_settlement": False,
            "windows": [
                {
                    "label": "Επίσκεψη 1 (Πληρωτέα)",
                    "start_month": 5,
                    "end_month": 6,
                    "estimated_amount": "80.00",
                    "is_prepaid_or_free": False,
                    "sort_order": 0,
                },
                {
                    "label": "Επίσκεψη 2 (Προπληρωμένη/Δωρεάν)",
                    "start_month": 9,
                    "end_month": 10,
                    "estimated_amount": "0.00",
                    "is_prepaid_or_free": True,
                    "sort_order": 1,
                },
                {
                    "label": "Χειμερινός Έλεγχος",
                    "start_month": 11,
                    "end_month": 2,
                    "estimated_amount": "40.00",
                    "is_prepaid_or_free": False,
                    "sort_order": 2,
                },
            ],
        },
    )
    assert res.status_code == 201, res.text
    rule = res.json()
    assert len(rule["windows"]) == 3
    w1_id = rule["windows"][0]["id"]
    w2_id = rule["windows"][1]["id"]
    w3_id = rule["windows"][2]["id"]

    # 2. Δημιουργία fixed_cycle rule (κάθε 2 μήνες, anchor=1 -> Ιαν, Μαρ, Μαι, Ιουλ, Σεπ, Νοε)
    fc_res = client.post(
        "/api/recurring-rules",
        json={
            "building_id": bld_id,
            "title": "Καθαρισμός Κλιμακοστασίου",
            "schedule_type": "fixed_cycle",
            "interval_months": 2,
            "anchor_month": 1,
            "estimated_amount": "50.00",
            "allocation_target": "profile",
            "allocation_profile_id": prof_id,
        },
    )
    assert fc_res.status_code == 201, fc_res.text
    fc_rule = fc_res.json()

    # Validation: fixed_cycle χωρίς interval_months -> 400
    bad_fc = client.post(
        "/api/recurring-rules",
        json={
            "building_id": bld_id,
            "title": "Άκυρος κανόνας",
            "schedule_type": "fixed_cycle",
        },
    )
    assert bad_fc.status_code == 400

    # 3. Έλεγχος υπενθυμίσεων ανά μήνα
    # Απρίλιος (4): εκτός παραθύρων και εκτός fixed_cycle (ζυγός μήνας)
    rem_apr = client.get(f"/api/planning/reminders?year=2026&month=4&building_id={bld_id}").json()
    assert rem_apr == []

    # Μάιος (5): ενεργό το w1 (5-6) + το fixed_cycle (μονός μήνας)
    rem_may = client.get(f"/api/planning/reminders?year=2026&month=5&building_id={bld_id}").json()
    assert len(rem_may) == 2
    titles_may = {r["title"] for r in rem_may}
    assert titles_may == {"Απεντόμωση Κοινοχρήστων", "Καθαρισμός Κλιμακοστασίου"}

    # Ιούνιος (6): ακόμα ενεργό το w1 (5-6) γιατί δεν ολοκληρώθηκε, όχι το fixed_cycle
    rem_jun = client.get(f"/api/planning/reminders?year=2026&month=6&building_id={bld_id}").json()
    assert len(rem_jun) == 1
    assert rem_jun[0]["window_id"] == w1_id

    # Ιούλιος (7): το w1 ΛΗΓΕΙ ΑΥΤΟΜΑΤΑ μετά το end_month=6! Μόνο το fixed_cycle μένει
    rem_jul = client.get(f"/api/planning/reminders?year=2026&month=7&building_id={bld_id}").json()
    assert len(rem_jul) == 1
    assert rem_jul[0]["rule_id"] == fc_rule["id"]

    # 4. Action complete στο w1 για 2026 -> εξαφανίζεται από τον Ιούνιο 2026
    act_res = client.post(
        f"/api/recurring-rules/{rule['id']}/action",
        json={
            "action": "complete",
            "occurrence_year": 2026,
            "occurrence_month": 5,
            "window_id": w1_id,
        },
    )
    assert act_res.status_code == 200, act_res.text
    assert act_res.json()["status"] == "completed"

    rem_jun_after = client.get(f"/api/planning/reminders?year=2026&month=6&building_id={bld_id}").json()
    assert rem_jun_after == []

    # 5. Action skip στο fixed_cycle για Ιούλιο 2026 -> εξαφανίζεται από τον Ιούλιο 2026
    skip_res = client.post(
        f"/api/recurring-rules/{fc_rule['id']}/action",
        json={
            "action": "skip",
            "occurrence_year": 2026,
            "occurrence_month": 7,
        },
    )
    assert skip_res.status_code == 200
    assert skip_res.json()["status"] == "skipped"
    assert client.get(f"/api/planning/reminders?year=2026&month=7&building_id={bld_id}").json() == []

    # 6. Wrap-around window (Νοε 2026 – Φεβ 2027)
    rem_jan = client.get(f"/api/planning/reminders?year=2027&month=1&building_id={bld_id}").json()
    w3_rems = [r for r in rem_jan if r["window_id"] == w3_id]
    assert len(w3_rems) == 1
    assert w3_rems[0]["occurrence_year"] == 2026

    # Ολοκλήρωση τον Δεκέμβριο 2026 -> δεν εμφανίζεται τον Ιανουάριο 2027
    client.post(
        f"/api/recurring-rules/{rule['id']}/action",
        json={"action": "complete", "occurrence_year": 2026, "occurrence_month": 12, "window_id": w3_id},
    )
    rem_jan_after = client.get(f"/api/planning/reminders?year=2027&month=1&building_id={bld_id}").json()
    assert not any(r["window_id"] == w3_id for r in rem_jan_after)

    # 7. Prepaid/Free window copy-template
    tpl_free = client.get(
        f"/api/recurring-rules/{rule['id']}/copy-template?year=2026&month=9&window_id={w2_id}"
    )
    assert tpl_free.status_code == 200, tpl_free.text
    assert Decimal(str(tpl_free.json()["amount"])) == Decimal("0.00")
    assert tpl_free.json()["is_prepaid_or_free"] is True

    # 8. Copy-template μετά από καταχώρηση δαπάνης συνδεδεμένης με το rule
    bill_res = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": bld_id,
            "bill_date": "2026-05-15",
            "billing_year": 2026,
            "billing_month": 5,
            "amount": "92.50",
            "description": "Απεντόμωση Άνοιξη 2026",
            "allocation_target": "profile",
            "allocation_profile_id": prof_id,
            "recurring_rule_id": rule["id"],
        },
    )
    assert bill_res.status_code in (200, 201), bill_res.text
    bill_id = bill_res.json()["id"]

    tpl_copy = client.get(
        f"/api/recurring-rules/{rule['id']}/copy-template?year=2027&month=5&window_id={w1_id}"
    )
    assert tpl_copy.status_code == 200
    tpl_data = tpl_copy.json()
    assert tpl_data["source_bill_id"] == bill_id
    assert Decimal(str(tpl_data["amount"])) == Decimal("92.50")
    assert tpl_data["description"] == "Απεντόμωση Άνοιξη 2026"
    assert tpl_data["recurring_rule_id"] == rule["id"]

    # 9. Update & Delete
    upd = client.put(
        f"/api/recurring-rules/{rule['id']}",
        json={
            "title": "Απεντόμωση (Ενημερωμένη)",
            "windows": [{"label": "Μόνο Καλοκαίρι", "start_month": 6, "end_month": 7}],
        },
    )
    assert upd.status_code == 200
    assert upd.json()["title"] == "Απεντόμωση (Ενημερωμένη)"
    assert len(upd.json()["windows"]) == 1

    del_res = client.delete(f"/api/recurring-rules/{fc_rule['id']}")
    assert del_res.status_code == 200


def test_maintenance_tasks_crud_and_convert_to_expense(client):
    env = _setup_building_and_apartments(client)
    bld_id = env["building_id"]
    apt1_id = env["apt1_id"]
    prof_id = env["profile_id"]

    # Create
    t1 = client.post(
        "/api/maintenance-tasks",
        json={
            "building_id": bld_id,
            "apartment_id": apt1_id,
            "title": "Επισκευή βρύσης μπαλκονιού",
            "priority": "high",
            "estimated_cost": "60.00",
            "due_date": "2026-06-20",
        },
    )
    assert t1.status_code == 201, t1.text
    task1 = t1.json()
    assert task1["status"] == "pending"
    assert task1["completed_at"] is None

    # Update status -> in_progress -> completed
    upd = client.put(f"/api/maintenance-tasks/{task1['id']}", json={"status": "in_progress"})
    assert upd.status_code == 200
    assert upd.json()["status"] == "in_progress"
    assert upd.json()["completed_at"] is None

    # Convert to expense (apartments mode -> defaults to task.apartment_id)
    conv = client.post(
        f"/api/maintenance-tasks/{task1['id']}/convert-to-expense",
        json={
            "bill_date": "2026-06-18",
            "amount": "65.00",
            "allocation_target": "apartments",
            "apartment_split_mode": "equal",
            "track_settlement": True,
            "payment_date": "2026-06-18",
        },
    )
    assert conv.status_code == 200, conv.text
    conv_data = conv.json()
    assert conv_data["bill_id"] > 0
    assert conv_data["task"]["status"] == "completed"
    assert conv_data["task"]["linked_bill_id"] == conv_data["bill_id"]
    assert conv_data["task"]["completed_at"] is not None

    # Double conversion rejected
    conv_again = client.post(
        f"/api/maintenance-tasks/{task1['id']}/convert-to-expense",
        json={
            "bill_date": "2026-06-19",
            "amount": "65.00",
            "allocation_target": "profile",
            "allocation_profile_id": prof_id,
        },
    )
    assert conv_again.status_code == 400

    # List with include_completed=False
    active_tasks = client.get(f"/api/maintenance-tasks?building_id={bld_id}&include_completed=false").json()
    assert active_tasks == []

    # Delete
    d_res = client.delete(f"/api/maintenance-tasks/{task1['id']}")
    assert d_res.status_code == 200


def test_dashboard_redesign_special_tracking_unsettled_reserve_and_planning(client):
    env = _setup_building_and_apartments(client, initial_reserve_fund="200.00")
    bld_id = env["building_id"]
    apt1_id = env["apt1_id"]
    apt2_id = env["apt2_id"]
    prof_id = env["profile_id"]
    sup_id = env["supply_id"]

    # 1. Τακτική δαπάνη μηνός (100€ -> 50€ έκαστος, εξοφλημένη από διαχειριστή στον προμηθευτή)
    reg_bill = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": bld_id,
            "bill_date": "2026-05-05",
            "billing_year": 2026,
            "billing_month": 5,
            "amount": "100.00",
            "description": "Ρεύμα Κοινοχρήστων",
            "allocation_target": "profile",
            "allocation_profile_id": prof_id,
            "include_in_monthly_sheet": True,
            "track_settlement": False,
            "payment_date": "2026-05-06",
        },
    )
    assert reg_bill.status_code in (200, 201), reg_bill.text

    # 2. Δαπάνη Ειδικής Παρακολούθησης (Πετρέλαιο 400€ -> 200€ έκαστος, payment_date=2026-05-10)
    oil_bill = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": bld_id,
            "shared_supply_id": sup_id,
            "bill_date": "2026-05-10",
            "billing_year": 2026,
            "billing_month": 5,
            "amount": "400.00",
            "description": "Πετρέλαιο Μαΐου",
            "allocation_target": "profile",
            "allocation_profile_id": prof_id,
            "include_in_monthly_sheet": False,
            "track_settlement": True,
            "payment_date": "2026-05-10",
        },
    )
    assert oil_bill.status_code in (200, 201), oil_bill.text
    oil_bill_id = oil_bill.json()["id"]

    # 3. Δαπάνη Μόνο Ιδιοκτήτη (150€) -> ΔΕΝ πρέπει να αφαιρείται από το Αποθεματικό Κτηρίου!
    owner_bill = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": bld_id,
            "bill_date": "2026-05-11",
            "billing_year": 2026,
            "billing_month": 5,
            "amount": "150.00",
            "description": "Επισκευή Ιδιοκτήτη",
            "allocation_target": "owner_only",
            "payment_date": "2026-05-11",
        },
    )
    assert owner_bill.status_code in (200, 201), owner_bill.text

    # 4. Πληρωμές ενοίκων:
    # Α1 πληρώνει 50€ τακτικά + 120€ pin στο Πετρέλαιο = 170€ + 80€ προκαταβολή πετρελαίου
    p1 = client.post(
        "/api/payments",
        json={
            "apartment_id": apt1_id,
            "billing_year": 2026,
            "billing_month": 5,
            "rent_amount_paid": "500.00",
            "utilities_amount_paid": "170.00",
            "utilities_payment_date": "2026-05-12",
            "pins": [{"bill_id": oil_bill_id, "amount": "120.00"}],
        },
    )
    assert p1.status_code in (200, 201), p1.text

    # Α1 κάνει και μια επιπλέον προκαταβολή 100€ για πετρέλαιο (τα 80€ θα καλύψουν το υπόλοιπο του oil_bill, τα 20€ μένουν ως διαθέσιμη προκαταβολή!)
    p1_adv = client.post(
        "/api/payments",
        json={
            "apartment_id": apt1_id,
            "billing_year": 2026,
            "billing_month": 5,
            "rent_amount_paid": "0.00",
            "utilities_amount_paid": "100.00",
            "utilities_payment_date": "2026-05-15",
            "reserved_supply_id": sup_id,
        },
    )
    assert p1_adv.status_code in (200, 201), p1_adv.text

    # 5. Ενεργή υπενθύμιση & εκκρεμής εργασία για τον Μάιο 2026
    client.post(
        "/api/recurring-rules",
        json={
            "building_id": bld_id,
            "title": "Συντήρηση Καυστήρα",
            "schedule_type": "windowed",
            "windows": [{"label": "Άνοιξη", "start_month": 5, "end_month": 6}],
        },
    )
    client.post(
        "/api/maintenance-tasks",
        json={
            "building_id": bld_id,
            "title": "Αλλαγή λάμπας εισόδου",
            "priority": "normal",
        },
    )

    # 6. Κλήση GET /api/dashboard?year=2026&month=5
    dash_res = client.get("/api/dashboard?year=2026&month=5")
    assert dash_res.status_code == 200, dash_res.text
    dash = dash_res.json()

    # Έλεγχος special_tracking ανά διαμέρισμα
    apt_rows = {r["apartment_id"]: r for r in dash["apartments"]}
    a1 = apt_rows[apt1_id]
    a2 = apt_rows[apt2_id]

    assert Decimal(str(a1["special_tracking"]["charged"])) == Decimal("200.00")
    assert Decimal(str(a1["special_tracking"]["collected"])) == Decimal("200.00")
    assert Decimal(str(a1["special_tracking"]["balance"])) == Decimal("0.00")
    assert Decimal(str(a1["special_tracking"]["advances"])) == Decimal("20.00")
    assert len(a1["special_tracking"]["items"]) == 1
    assert len(a1["special_tracking"]["advance_items"]) == 1

    assert Decimal(str(a2["special_tracking"]["charged"])) == Decimal("200.00")
    assert Decimal(str(a2["special_tracking"]["collected"])) == Decimal("0.00")
    assert Decimal(str(a2["special_tracking"]["balance"])) == Decimal("200.00")
    assert Decimal(str(a2["special_tracking"]["advances"])) == Decimal("0.00")

    # Έλεγχος unsettled_summary
    assert dash["unsettled_count"] == 1
    assert len(dash["unsettled_summary"]) == 1
    uns = dash["unsettled_summary"][0]
    assert uns["bill_id"] == oil_bill_id
    assert uns["period"] == "2026-05"
    assert Decimal(str(uns["total_cost"])) == Decimal("400.00")
    assert Decimal(str(uns["tenants_paid_total"])) == Decimal("200.00")
    assert Decimal(str(uns["remaining"])) == Decimal("200.00")

    # Έλεγχος reserve_fund:
    # initial (200) + utilities_collected (170 + 100 = 270) - paid_building_expenses (100 + 400 = 500; owner_only 150 εξαιρείται) - oil_refunds (0) = -30.00
    rf = next(r for r in dash["reserve_fund"] if r["building_id"] == bld_id)
    assert rf["visible"] is True
    assert Decimal(str(rf["initial_reserve_fund"])) == Decimal("200.00")
    assert Decimal(str(rf["utilities_collected"])) == Decimal("270.00")
    assert Decimal(str(rf["paid_building_expenses"])) == Decimal("500.00")
    assert Decimal(str(rf["oil_refunds"])) == Decimal("0.00")
    assert Decimal(str(rf["balance"])) == Decimal("-30.00")

    # Έλεγχος active_reminders & pending_tasks
    assert len(dash["active_reminders"]) == 1
    assert dash["active_reminders"][0]["title"] == "Συντήρηση Καυστήρα"
    assert len(dash["pending_tasks"]) == 1
    assert dash["pending_tasks"][0]["title"] == "Αλλαγή λάμπας εισόδου"


def test_reserve_fund_visibility_and_oil_refund_deduction(client):
    # Κτήριο με μηδενικό αρχικό αποθεματικό και καμία κίνηση -> visible=False
    bld = client.post(
        "/api/buildings",
        json={
            "name": "Κενό Κτήριο",
            "address": "Οδός Μηδέν 1",
            "includes_utilities": True,
            "initial_reserve_fund": "0.00",
        },
    ).json()
    apt = client.post(
        "/api/apartments",
        json={
            "building_id": bld["id"],
            "name": "Β1",
            "owner_name": "Ιδιοκτήτης",
            "general_shares": "1000.00",
            "heating_shares": "1000.00",
        },
    ).json()

    dash0 = client.get("/api/dashboard?year=2026&month=5").json()
    rf0 = next(r for r in dash0["reserve_fund"] if r["building_id"] == bld["id"])
    assert rf0["visible"] is False
    assert Decimal(str(rf0["balance"])) == Decimal("0.00")

    # Επιστροφή πετρελαίου σε ληγμένο μισθωτήριο -> αφαιρείται από reserve_fund & visible=True
    lease = client.post(
        "/api/leases",
        json={
            "apartment_id": apt["id"],
            "tenant_name": "Αποχωρήσας Ένοικος",
            "start_date": "2025-01-01",
            "end_date": "2026-04-30",
            "monthly_rent": "400.00",
        },
    ).json()
    ref_res = client.post(
        "/api/oil/departure-refund",
        json={
            "lease_id": lease["id"],
            "refund_amount": "75.50",
            "refund_date": "2026-05-02",
            "notes": "Επιστροφή δεξαμενής",
        },
    )
    assert ref_res.status_code == 200, ref_res.text

    dash1 = client.get("/api/dashboard?year=2026&month=5").json()
    rf1 = next(r for r in dash1["reserve_fund"] if r["building_id"] == bld["id"])
    assert rf1["visible"] is True
    assert Decimal(str(rf1["oil_refunds"])) == Decimal("75.50")
    assert Decimal(str(rf1["balance"])) == Decimal("-75.50")
