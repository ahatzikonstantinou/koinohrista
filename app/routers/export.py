from __future__ import annotations

from datetime import datetime
from io import BytesIO
import sqlite3
from tempfile import TemporaryDirectory
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from openpyxl import Workbook
from sqlalchemy.orm import Session

from app.database import DATABASE_PATH, get_db
from app.models.models import (
    Apartment, Building, Lease, NaturalGasBill, OilPayment,
    OilPurchase, OilPurchaseAllocation, OilTankBalance,
    Receipt, TenantPayment, UtilityBill,
)

router = APIRouter()


def _set_cell(ws, r: int, c: int, val) -> None:
    ws.cell(row=r + 1, column=c + 1, value=val)


@router.get("/api/export/db")
def export_sqlite_backup():
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    with TemporaryDirectory(prefix="koinohrista-backup-") as tmp:
        dest_path = Path(tmp) / f"koinohrista_{stamp}.db"
        src_conn = sqlite3.connect(str(DATABASE_PATH))
        dst_conn = sqlite3.connect(str(dest_path))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
        data = dest_path.read_bytes()
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"Content-Disposition": f'attachment; filename="koinohrista_{stamp}.db"'},
    )


@router.get("/api/export/excel")
def export_excel_workbook(db: Session = Depends(get_db)):
    wb = Workbook()
    ws_ten = wb.active
    ws_ten.title = "Ενοικιαστές"
    ws_s1 = wb.create_sheet("Sheet1")
    ws_bells = wb.create_sheet("Κουδούνια")
    ws_bills = wb.create_sheet("Λογαριασμοί κοινοχρήστων")
    ws_oil_p = wb.create_sheet("Αγορές πετρελαίου")
    ws_oil_pay = wb.create_sheet("Πληρωμές πετρελαίου")
    ws_tank = wb.create_sheet("Υπόλοιπο πετρελαίου")
    ws_tp = wb.create_sheet("Πληρωμές Ενοικιαστών")
    ws_rec = wb.create_sheet("Αποδείξεις")
    ws_gas = wb.create_sheet("Φυσικό αέριο")

    buildings = db.query(Building).order_by(Building.id).all()
    apartments = db.query(Apartment).order_by(Apartment.building_id, Apartment.sort_order, Apartment.id).all()
    apt_by_id = {a.id: a for a in apartments}
    bld_by_id = {b.id: b for b in buildings}

    # 1. Κτήρια & Διαμερίσματα (Ενοικιαστές + Sheet1 χιλιοστά)
    _set_cell(ws_ten, 0, 1, "Κτήριο"); _set_cell(ws_ten, 0, 2, "Κοινόχρηστα")
    for idx, b in enumerate(buildings[:2], start=1):
        _set_cell(ws_ten, idx, 1, b.name)
        _set_cell(ws_ten, idx, 2, "Ναι" if b.includes_utilities else "Όχι")

    _set_cell(ws_ten, 6, 2, "Οδός"); _set_cell(ws_ten, 6, 3, "Διαμέρισμα"); _set_cell(ws_ten, 6, 8, "Ιδιοκτήτης")
    s1_row = 4
    for idx, a in enumerate(apartments, start=7):
        b_name = bld_by_id[a.building_id].name if a.building_id in bld_by_id else ""
        _set_cell(ws_ten, idx, 2, b_name)
        _set_cell(ws_ten, idx, 3, a.name)
        _set_cell(ws_ten, idx, 8, a.owner_name)
        if b_name == "Ευδόξου 26" and s1_row <= 14:
            _set_cell(ws_s1, s1_row, 1, a.name)
            _set_cell(ws_s1, s1_row, 12, float(a.general_shares))
            _set_cell(ws_s1, s1_row, 19, float(a.heating_shares))
            s1_row += 1

    # 2. Ιστορικό Μισθωτηρίων
    hist_start = max(22, 7 + len(apartments) + 1)
    _set_cell(ws_ten, hist_start, 0, "ΙΣΤΟΡΙΚΟ")
    headers_hist = ["Γένος", "Ενοικιαστής", "Οδός", "Διαμέρισμα", "Έναρξη", "Λήξη", "Ενοίκιο", "Σημειώσεις", "Κωδικός Πληρωμής"]
    for c, h in enumerate(headers_hist):
        _set_cell(ws_ten, hist_start + 1, c, h)
    for offset, l in enumerate(db.query(Lease).order_by(Lease.id).all(), start=hist_start + 2):
        apt = apt_by_id.get(l.apartment_id)
        if not apt:
            continue
        _set_cell(ws_ten, offset, 0, l.salutation_gender or "")
        _set_cell(ws_ten, offset, 1, l.tenant_name)
        _set_cell(ws_ten, offset, 2, bld_by_id[apt.building_id].name)
        _set_cell(ws_ten, offset, 3, apt.name)
        _set_cell(ws_ten, offset, 4, l.start_date)
        _set_cell(ws_ten, offset, 5, l.end_date)
        _set_cell(ws_ten, offset, 6, float(l.monthly_rent))
        _set_cell(ws_ten, offset, 7, l.notes or "")
        _set_cell(ws_ten, offset, 8, getattr(l, "rent_reference_code", None) or "")

    # 3. Κουδούνια & 4. Λογαριασμοί κοινοχρήστων
    _set_cell(ws_bells, 0, 1, "Επιπλέον Κουδούνι"); _set_cell(ws_bells, 0, 3, "Διαμέρισμα")
    b_row = 1
    for a in apartments:
        if a.extra_doorbell_name and b_row < 12:
            _set_cell(ws_bells, b_row, 1, a.extra_doorbell_name)
            _set_cell(ws_bells, b_row, 3, a.name)
            b_row += 1

    for c, h in enumerate(["Έτος", "Μήνας", "Κτήριο", "Περιγραφή", "Τύπος", "Ημερομηνία", "Ποσό"]):
        _set_cell(ws_bills, 0, c, h)
    for r, bill in enumerate(db.query(UtilityBill).order_by(UtilityBill.billing_year, UtilityBill.billing_month, UtilityBill.sort_order, UtilityBill.id).all(), start=1):
        _set_cell(ws_bills, r, 0, bill.billing_year)
        _set_cell(ws_bills, r, 1, bill.billing_month)
        _set_cell(ws_bills, r, 2, bld_by_id[bill.building_id].name if bill.building_id in bld_by_id else "")
        _set_cell(ws_bills, r, 3, bill.description)
        _set_cell(ws_bills, r, 4, bill.bill_type)
        _set_cell(ws_bills, r, 5, bill.bill_date)
        _set_cell(ws_bills, r, 6, float(bill.amount))

    # 5. Αγορές πετρελαίου & Κατανομές
    purchases = db.query(OilPurchase).order_by(OilPurchase.purchase_date, OilPurchase.id).all()
    p_by_id = {p.id: p for p in purchases}
    for r, p in enumerate(purchases, start=2):
        _set_cell(ws_oil_p, r, 0, p.purchase_date)
        _set_cell(ws_oil_p, r, 1, float(p.liters))
        _set_cell(ws_oil_p, r, 2, float(p.level_before_cm) if p.level_before_cm is not None else None)
        _set_cell(ws_oil_p, r, 3, float(p.level_after_cm) if p.level_after_cm is not None else None)
        _set_cell(ws_oil_p, r, 4, float(p.price_per_liter))
        _set_cell(ws_oil_p, r, 5, float(p.total_cost))

    for r, al in enumerate(db.query(OilPurchaseAllocation).order_by(OilPurchaseAllocation.id).all(), start=2):
        p = p_by_id.get(al.oil_purchase_id); apt = apt_by_id.get(al.apartment_id)
        if not p or not apt:
            continue
        _set_cell(ws_oil_p, r, 12, p.purchase_date)
        _set_cell(ws_oil_p, r, 13, bld_by_id[apt.building_id].name)
        _set_cell(ws_oil_p, r, 14, apt.name)
        _set_cell(ws_oil_p, r, 15, al.tenant_or_owner_name)
        _set_cell(ws_oil_p, r, 16, float(al.percentage))
        _set_cell(ws_oil_p, r, 17, float(al.amount))
        _set_cell(ws_oil_p, r, 18, al.notes or "")

    # 6. Πληρωμές & 7. Υπόλοιπο πετρελαίου
    for r, op in enumerate(db.query(OilPayment).order_by(OilPayment.payment_date, OilPayment.id).all(), start=2):
        apt = apt_by_id.get(op.apartment_id)
        if not apt:
            continue
        ref_p = p_by_id.get(op.oil_purchase_id) if op.oil_purchase_id else None
        _set_cell(ws_oil_pay, r, 0, op.payment_type)
        _set_cell(ws_oil_pay, r, 1, bld_by_id[apt.building_id].name)
        _set_cell(ws_oil_pay, r, 2, apt.name)
        _set_cell(ws_oil_pay, r, 3, op.payer_name or "")
        _set_cell(ws_oil_pay, r, 4, op.payment_date)
        _set_cell(ws_oil_pay, r, 5, float(op.amount))
        _set_cell(ws_oil_pay, r, 6, ref_p.purchase_date if ref_p else None)
        _set_cell(ws_oil_pay, r, 8, op.notes or "")

    for r, tb in enumerate(db.query(OilTankBalance).order_by(OilTankBalance.measurement_date, OilTankBalance.id).all(), start=1):
        apt = apt_by_id.get(tb.apartment_id)
        if not apt:
            continue
        _set_cell(ws_tank, r, 1, tb.measurement_date)
        _set_cell(ws_tank, r, 2, float(tb.remaining_cm))
        _set_cell(ws_tank, r, 3, float(tb.remaining_liters))
        _set_cell(ws_tank, r, 4, float(tb.remaining_value))
        _set_cell(ws_tank, r, 8, bld_by_id[apt.building_id].name)
        _set_cell(ws_tank, r, 9, apt.name)
        _set_cell(ws_tank, r, 10, tb.tenant_name)
        _set_cell(ws_tank, r, 11, float(tb.percentage))
        _set_cell(ws_tank, r, 12, float(tb.charge_amount))
        _set_cell(ws_tank, r, 13, tb.paid_date)

    # 8. Πληρωμές Ενοικιαστών, 9. Αποδείξεις & 10. Κοινές παροχές
    for r, tp in enumerate(db.query(TenantPayment).order_by(TenantPayment.billing_year, TenantPayment.billing_month, TenantPayment.id).all(), start=2):
        apt = apt_by_id.get(tp.apartment_id)
        if not apt:
            continue
        _set_cell(ws_tp, r, 0, tp.billing_year); _set_cell(ws_tp, r, 1, tp.billing_month)
        _set_cell(ws_tp, r, 3, bld_by_id[apt.building_id].name); _set_cell(ws_tp, r, 4, apt.name)
        _set_cell(ws_tp, r, 5, tp.rent_payment_date); _set_cell(ws_tp, r, 6, float(tp.rent_amount_paid))
        _set_cell(ws_tp, r, 7, float(tp.utilities_initial_amount) if tp.utilities_initial_amount is not None else None)
        _set_cell(ws_tp, r, 8, tp.utilities_payment_date); _set_cell(ws_tp, r, 9, float(tp.utilities_amount_paid))
        _set_cell(ws_tp, r, 10, "Ναι" if tp.receipt_printed else "Όχι"); _set_cell(ws_tp, r, 14, tp.notes or "")
        _set_cell(ws_tp, r, 15, getattr(tp, "source", None) or "manual")

    for r, rec in enumerate(db.query(Receipt).order_by(Receipt.id).all(), start=1):
        apt = apt_by_id.get(rec.apartment_id)
        if not apt:
            continue
        _set_cell(ws_rec, r, 0, rec.billing_year); _set_cell(ws_rec, r, 1, rec.billing_month)
        _set_cell(ws_rec, r, 2, bld_by_id[apt.building_id].name); _set_cell(ws_rec, r, 3, apt.name)
        _set_cell(ws_rec, r, 4, rec.tenant_name); _set_cell(ws_rec, r, 5, rec.issue_date)
        _set_cell(ws_rec, r, 6, float(rec.carryover_balance)); _set_cell(ws_rec, r, 7, rec.notes or "")
        _set_cell(ws_rec, r, 8, getattr(rec, "notice_reference_code", None) or "")

    for r, gas in enumerate(db.query(NaturalGasBill).order_by(NaturalGasBill.bill_date, NaturalGasBill.id).all(), start=3):
        _set_cell(ws_gas, r, 0, gas.bill_type); _set_cell(ws_gas, r, 1, gas.bill_date)
        _set_cell(ws_gas, r, 2, gas.period_from); _set_cell(ws_gas, r, 3, gas.period_to)
        _set_cell(ws_gas, r, 4, float(gas.meter_5th)); _set_cell(ws_gas, r, 5, float(gas.meter_4th))
        _set_cell(ws_gas, r, 8, gas.issue_date); _set_cell(ws_gas, r, 9, gas.due_date)
        _set_cell(ws_gas, r, 10, float(gas.amount)); _set_cell(ws_gas, r, 15, gas.payment_date)

    buf = BytesIO(); wb.save(buf); stamp = datetime.now().strftime("%Y-%m-%d")
    return Response(content=buf.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="koinohrista_backup_{stamp}.xlsx"'})
