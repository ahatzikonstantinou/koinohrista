from __future__ import annotations

from io import BytesIO
from openpyxl import load_workbook


EXPECTED_SHEETS = [
    "Κτήρια & Διαμερίσματα",
    "Μισθωτήρια",
    "Προφίλ Κατανομής",
    "Παροχές",
    "Λογαριασμοί Παροχών",
    "Χρεώσεις & Ενδείξεις",
    "Πληρωμές Πετρελαίου",
    "Υπόλοιπο Δεξαμενής",
    "Πληρωμές Ενοικιαστών",
    "Αποδείξεις",
    "Αντιστοιχίσεις Πληρωμών",
    "Επαναλαμβανόμενες Δαπάνες",
    "Ημερολόγιο Επαναλαμβανόμενων",
    "Εργασίες Συντήρησης",
]


def test_export_excel_unified_sheets_and_content(client):
    b_resp = client.post(
        "/api/buildings",
        json={"name": "Ευδόξου 26", "includes_utilities": True, "initial_reserve_fund": "350.00"},
    )
    assert b_resp.status_code in (200, 201)
    bld = b_resp.json()

    a_resp = client.post(
        "/api/apartments",
        json={
            "building_id": bld["id"],
            "name": "1ος",
            "owner_name": "Owner 1",
            "general_shares": "100.0000",
            "heating_shares": "100.0000",
            "includes_utilities": True,
            "sort_order": 1,
        },
    )
    assert a_resp.status_code in (200, 201)
    apt = a_resp.json()

    r_lease = client.post(
        "/api/leases",
        json={
            "apartment_id": apt["id"],
            "tenant_name": "Export Tester",
            "salutation_gender": "Κύριος",
            "start_date": "2026-01-01",
            "end_date": "2026-12-31",
            "monthly_rent": "500.00",
            "deposit_amount": "1000.00",
            "deposit_status": "held",
            "notes": "Test lease",
        },
    )
    assert r_lease.status_code in (200, 201)

    prof_resp = client.post(
        "/api/allocation-profiles",
        json={
            "building_id": bld["id"],
            "name": "Γενικά 100%",
            "allocation_mode": "closed_30_70",
            "closed_owner_pct": "25.00",
            "members": [{"apartment_id": apt["id"], "share_value": "100.0000", "sort_order": 1}],
        },
    )
    assert prof_resp.status_code in (200, 201)
    prof = prof_resp.json()

    sup_resp = client.post(
        "/api/shared-supplies",
        json={
            "building_id": bld["id"],
            "supply_type_id": None,
            "meter_type_id": None,
            "allocation_profile_id": prof["id"],
            "name": "Κοινόχρηστο Ρεύμα",
            "allocation_mode": "closed_30_70",
            "include_in_monthly_sheet": True,
            "is_oil": False,
        },
    )
    assert sup_resp.status_code in (200, 201)
    sup = sup_resp.json()

    r_bill = client.post(
        f"/api/shared-supplies/{sup['id']}/bills",
        json={
            "bill_type": "Εκκαθαριστικός",
            "bill_date": "2026-03-15",
            "billing_year": 2026,
            "billing_month": 3,
            "description": "Export Bill Test",
            "amount": "100.00",
            "track_settlement": True,
        },
    )
    assert r_bill.status_code in (200, 201)
    bill_id = r_bill.json()["id"]

    # Standalone owner_only bill (nullable shared_supply_id)
    r_owner_bill = client.post(
        "/api/shared-supply-bills",
        json={
            "building_id": bld["id"],
            "allocation_target": "owner_only",
            "owner_apartment_id": apt["id"],
            "include_in_monthly_sheet": False,
            "track_settlement": False,
            "bill_type": "Έκτακτη",
            "bill_date": "2026-03-18",
            "billing_year": 2026,
            "billing_month": 3,
            "description": "Owner Only Repair",
            "amount": "250.00",
        },
    )
    assert r_owner_bill.status_code in (200, 201)

    r_rule = client.post(
        "/api/recurring-rules",
        json={
            "building_id": bld["id"],
            "shared_supply_id": sup["id"],
            "title": "Ετήσια Συντήρηση",
            "schedule_type": "windowed",
            "estimated_amount": "150.00",
            "allocation_target": "profile",
            "allocation_profile_id": prof["id"],
            "windows": [{"label": "Άνοιξη", "start_month": 3, "end_month": 4, "estimated_amount": "150.00"}],
        },
    )
    assert r_rule.status_code in (200, 201)

    r_task = client.post(
        "/api/maintenance-tasks",
        json={
            "building_id": bld["id"],
            "apartment_id": apt["id"],
            "title": "Έλεγχος αντλίας",
            "priority": "high",
            "status": "pending",
            "estimated_cost": "80.00",
        },
    )
    assert r_task.status_code in (200, 201)

    r_pay = client.post(
        "/api/payments",
        json={
            "apartment_id": apt["id"],
            "billing_year": 2026,
            "billing_month": 3,
            "rent_payment_date": "2026-03-05",
            "rent_amount_paid": "500.00",
            "utilities_payment_date": "2026-03-16",
            "utilities_amount_paid": "100.00",
            "receipt_printed": False,
            "pins": [{"bill_id": bill_id, "amount": "100.00"}],
        },
    )
    assert r_pay.status_code in (200, 201)

    r_rec = client.post(
        "/api/receipts",
        json={
            "apartment_id": apt["id"],
            "billing_year": 2026,
            "billing_month": 3,
            "tenant_name": "Export Tester",
            "issue_date": "2026-03-06",
            "carryover_balance": "0.00",
            "notes": "Receipt note",
        },
    )
    assert r_rec.status_code in (200, 201)

    # Export Excel
    resp = client.get("/api/export/excel")
    assert resp.status_code == 200
    assert "spreadsheetml.sheet" in resp.headers["content-type"]

    wb = load_workbook(BytesIO(resp.content))
    assert wb.sheetnames == EXPECTED_SHEETS

    # Check Κτήρια & Διαμερίσματα includes initial_reserve_fund
    ws_props = wb["Κτήρια & Διαμερίσματα"]
    prop_rows = list(ws_props.iter_rows(min_row=2, values_only=True))
    assert any(r[0] == "Ευδόξου 26" and float(r[9]) == 350.0 for r in prop_rows)

    # Check Μισθωτήρια has no rent_reference_code column and includes deposit fields
    ws_leases = wb["Μισθωτήρια"]
    lease_headers = [cell.value for cell in ws_leases[1]]
    assert "Κωδικός Πληρωμής" not in lease_headers
    assert "rent_reference_code" not in lease_headers
    assert "Εγγύηση" in lease_headers
    lease_rows = list(ws_leases.iter_rows(min_row=2, values_only=True))
    assert any(r[3] == "Export Tester" and float(r[10]) == 1000.0 and r[14] == "held" for r in lease_rows)

    # Check Αποδείξεις has no notice_reference_code column
    ws_rec = wb["Αποδείξεις"]
    rec_headers = [cell.value for cell in ws_rec[1]]
    assert "notice_reference_code" not in rec_headers
    assert "Κωδικός Ειδοποίησης" not in rec_headers
    rec_rows = list(ws_rec.iter_rows(min_row=2, values_only=True))
    assert any(r[4] == "Export Tester" for r in rec_rows)

    # Check Προφίλ Κατανομής (με closed_owner_pct) & Παροχές (με nullable supply_type/meter_type)
    ws_profiles = wb["Προφίλ Κατανομής"]
    prof_headers = [cell.value for cell in ws_profiles[1]]
    assert "Ποσοστό Ιδιοκτήτη Κλειστού (%)" in prof_headers
    prof_rows = list(ws_profiles.iter_rows(min_row=2, values_only=True))
    assert any(r[1] == "Γενικά 100%" and float(r[3]) == 25.0 for r in prof_rows)

    ws_supplies = wb["Παροχές"]
    sup_rows = list(ws_supplies.iter_rows(min_row=2, values_only=True))
    power_row = next((r for r in sup_rows if r[1] == "Κοινόχρηστο Ρεύμα"), None)
    assert power_row is not None
    assert power_row[2] in ("", None)
    assert power_row[3] in ("", None)
    assert power_row[5] == "Όχι"

    bill_rows = list(wb["Λογαριασμοί Παροχών"].iter_rows(min_row=2, values_only=True))
    assert any(r[7] == "Export Bill Test" and r[19] == "profile" and r[24] == "Ναι" for r in bill_rows)
    assert any(r[7] == "Owner Only Repair" and r[19] == "owner_only" and r[22] == "1ος" for r in bill_rows)
    alloc_rows = list(wb["Χρεώσεις & Ενδείξεις"].iter_rows(min_row=2, values_only=True))
    assert len(alloc_rows) >= 1

    # Check new sheets: payment_bill_allocations, recurring rules, maintenance tasks
    pba_rows = list(wb["Αντιστοιχίσεις Πληρωμών"].iter_rows(min_row=2, values_only=True))
    assert any(r[5] == "pin" and float(r[4]) == 100.0 for r in pba_rows)

    rule_rows = list(wb["Επαναλαμβανόμενες Δαπάνες"].iter_rows(min_row=2, values_only=True))
    assert any(r[2] == "Ετήσια Συντήρηση" and r[14] == "Άνοιξη" for r in rule_rows)

    task_rows = list(wb["Εργασίες Συντήρησης"].iter_rows(min_row=2, values_only=True))
    assert any(r[2] == "Έλεγχος αντλίας" and r[4] == "high" for r in task_rows)
